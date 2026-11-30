package cn.wu.faultsvr;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * 固定故障服务端：不依赖任何被测库，两个版本共用同一份实现与同一份故障计划。
 *
 * 启动：java cn.wu.faultsvr.FixedHttpServer --plan p.txt --log e.jsonl [--port 0] [--run id]
 * 输出：第一行 LISTENING|port=xxxxx
 *
 * 每个请求到达时按 (X-Logical 头, 该 logical 的第几次到达) 查故障计划，执行动作并记事件。
 */
public final class FixedHttpServer {

  private static final int MAX_HEADER = 64 * 1024;

  private final FaultPlan plan;
  private final EventLog log;
  private final ServerSocket server;
  private final Map<String, AtomicInteger> attempts = new ConcurrentHashMap<>();
  private final AtomicInteger connSeq = new AtomicInteger();
  private final AtomicInteger globalSeq = new AtomicInteger();

  private FixedHttpServer(FaultPlan plan, EventLog log, int port) throws IOException {
    this.plan = plan;
    this.log = log;
    this.server = new ServerSocket();
    this.server.setReuseAddress(true);
    this.server.bind(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), port), 64);
  }

  public static void main(String[] args) throws Exception {
    String planFile = null, logFile = null, run = "unknown";
    int port = 0;
    for (int i = 0; i < args.length - 1; i++) {
      switch (args[i]) {
        case "--plan": planFile = args[++i]; break;
        case "--log": logFile = args[++i]; break;
        case "--run": run = args[++i]; break;
        case "--port": port = Integer.parseInt(args[++i]); break;
        default: break;
      }
    }
    if (planFile == null || logFile == null) {
      System.err.println("usage: --plan <file> --log <file> [--port n] [--run id]");
      System.exit(2);
    }
    String planText = new String(Files.readAllBytes(Paths.get(planFile)), StandardCharsets.UTF_8);
    FaultPlan plan = FaultPlan.parse(planText);
    EventLog log = new EventLog(Paths.get(logFile), run);
    FixedHttpServer srv = new FixedHttpServer(plan, log, port);
    log.event("server_listening", "port", String.valueOf(srv.server.getLocalPort()), "plan_entries",
        String.valueOf(plan.size()));
    System.out.println("LISTENING|port=" + srv.server.getLocalPort());
    System.out.flush();
    srv.serve();
  }

  private void serve() throws IOException {
    while (!server.isClosed()) {
      Socket sock;
      try {
        sock = server.accept();
      } catch (IOException e) {
        if (server.isClosed()) return;
        continue;
      }
      int connId = connSeq.incrementAndGet();
      Thread t = new Thread(() -> handle(sock, connId), "conn-" + connId);
      t.setDaemon(true);
      t.start();
    }
  }

  private void handle(Socket sock, int connId) {
    try {
      sock.setSoTimeout(0);
      sock.setTcpNoDelay(true);
      InputStream in = new BufferedInputStream(sock.getInputStream());
      OutputStream out = sock.getOutputStream();
      while (true) {
        boolean keepAlive = serveOne(in, out, sock, connId);
        if (!keepAlive) break;
      }
    } catch (IOException e) {
      log.event("conn_close", "conn", String.valueOf(connId), "reason", "io:" + e.getClass().getSimpleName());
    } finally {
      try { sock.close(); } catch (IOException ignored) { }
    }
  }

  /** 返回是否继续复用本连接。 */
  private boolean serveOne(InputStream in, OutputStream out, Socket sock, int connId) throws IOException {
    String requestLine = readLine(in);
    if (requestLine == null) {
      log.event("conn_close", "conn", String.valueOf(connId), "reason", "client_eof");
      return false;
    }
    if (requestLine.isEmpty()) return true;

    Map<String, String> headers = new LinkedHashMap<>();
    String line;
    int headerBytes = requestLine.length();
    while ((line = readLine(in)) != null && !line.isEmpty()) {
      headerBytes += line.length();
      if (headerBytes > MAX_HEADER) throw new IOException("header too large");
      int c = line.indexOf(':');
      if (c > 0) {
        headers.put(line.substring(0, c).trim().toLowerCase(), line.substring(c + 1).trim());
      }
    }
    if (line == null) {
      log.event("conn_close", "conn", String.valueOf(connId), "reason", "client_eof_in_headers");
      return false;
    }

    byte[] body = readBody(in, headers);
    String[] parts = requestLine.split(" ");
    String method = parts.length > 0 ? parts[0] : "?";
    String path = parts.length > 1 ? parts[1] : "?";

    String logical = headers.getOrDefault("x-logical", "-");
    int attempt = attempts.computeIfAbsent(logical, k -> new AtomicInteger()).incrementAndGet();
    int seq = globalSeq.incrementAndGet();

    FaultPlan.Entry e = plan.lookup(logical, attempt);
    String action = e == null ? "normal" : e.action;

    log.event("request", "conn", String.valueOf(connId), "seq", String.valueOf(seq),
        "logical", logical, "attempt", String.valueOf(attempt), "method", method, "path", path,
        "body_len", String.valueOf(body.length), "body_md5", md5(body),
        "plan_action", e == null ? "none" : e.describe(),
        "request_body_read", "true");

    if (e == null) {
      writeStatus(out, 200, "no-plan-entry");
      return true;
    }

    switch (action) {
      case "normal":
      case "status": {
        writeStatus(out, e.code, e.body);
        log.event("response_sent", "conn", String.valueOf(connId), "seq", String.valueOf(seq),
            "status", String.valueOf(e.code), "body_len", String.valueOf(utf8(e.body).length));
        boolean clientWantsClose = "close".equalsIgnoreCase(headers.getOrDefault("connection", ""));
        return !clientWantsClose;
      }
      case "withhold": {
        log.event("fault_begin", "conn", String.valueOf(connId), "seq", String.valueOf(seq),
            "fault", "withhold", "ms", String.valueOf(e.arg));
        sleep(e.arg);
        log.event("fault_end", "conn", String.valueOf(connId), "seq", String.valueOf(seq),
            "fault", "withhold", "socket_open", String.valueOf(!sock.isClosed()));
        return false;
      }
      case "close": {
        log.event("fault_begin", "conn", String.valueOf(connId), "seq", String.valueOf(seq),
            "fault", "close");
        return false;
      }
      case "reset": {
        log.event("fault_begin", "conn", String.valueOf(connId), "seq", String.valueOf(seq),
            "fault", "reset");
        try {
          sock.setSoLinger(true, 0); // 关连接时发 RST，而不是 FIN
        } catch (Exception ignored) { }
        return false;
      }
      case "truncate": {
        log.event("fault_begin", "conn", String.valueOf(connId), "seq", String.valueOf(seq),
            "fault", "truncate", "bytes", String.valueOf(e.arg));
        String head = "HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 4096\r\n\r\n";
        byte[] all = utf8(head + "0123456789abcdefghijklmnopqrstuvwxyz");
        int n = Math.min(e.arg, all.length);
        out.write(all, 0, n);
        out.flush();
        log.event("response_partial", "conn", String.valueOf(connId), "bytes", String.valueOf(n));
        return false;
      }
      default:
        writeStatus(out, 200, "unknown-action");
        return true;
    }
  }

  private static void writeStatus(OutputStream out, int code, String body) throws IOException {
    byte[] b = utf8(body == null ? "" : body);
    String head = "HTTP/1.1 " + code + " " + reason(code) + "\r\n"
        + "Content-Type: text/plain; charset=utf-8\r\n"
        + "Content-Length: " + b.length + "\r\n"
        + "Connection: keep-alive\r\n"
        + (code == 407 ? "Proxy-Authenticate: Basic realm=\"harness\"\r\n" : "")
        + "\r\n";
    out.write(utf8(head));
    out.write(b);
    out.flush();
  }

  private static String reason(int code) {
    switch (code) {
      case 200: return "OK";
      case 408: return "Request Timeout";
      case 407: return "Proxy Authentication Required";
      case 503: return "Service Unavailable";
      default: return "Status";
    }
  }

  private static byte[] readBody(InputStream in, Map<String, String> headers) throws IOException {
    String te = headers.getOrDefault("transfer-encoding", "");
    if (te.toLowerCase().contains("chunked")) {
      ByteArrayOutputStream bos = new ByteArrayOutputStream();
      while (true) {
        String sizeLine = readLine(in);
        if (sizeLine == null) break;
        int semi = sizeLine.indexOf(';');
        if (semi >= 0) sizeLine = sizeLine.substring(0, semi);
        int size = Integer.parseInt(sizeLine.trim(), 16);
        if (size == 0) {
          readLine(in); // 尾随 CRLF
          break;
        }
        byte[] chunk = new byte[size];
        int off = 0;
        while (off < size) {
          int r = in.read(chunk, off, size - off);
          if (r < 0) break;
          off += r;
        }
        bos.write(chunk, 0, off);
        readLine(in);
      }
      return bos.toByteArray();
    }
    String cl = headers.get("content-length");
    if (cl == null) return new byte[0];
    int n = Integer.parseInt(cl.trim());
    byte[] body = new byte[n];
    int off = 0;
    while (off < n) {
      int r = in.read(body, off, n - off);
      if (r < 0) break;
      off += r;
    }
    return body;
  }

  private static String readLine(InputStream in) throws IOException {
    ByteArrayOutputStream bos = new ByteArrayOutputStream(64);
    int c;
    while ((c = in.read()) != -1) {
      if (c == '\n') {
        byte[] b = bos.toByteArray();
        int len = b.length;
        if (len > 0 && b[len - 1] == '\r') len--;
        return new String(b, 0, len, StandardCharsets.ISO_8859_1);
      }
      bos.write(c);
      if (bos.size() > MAX_HEADER) throw new IOException("line too long");
    }
    if (bos.size() == 0) return null;
    return new String(bos.toByteArray(), StandardCharsets.ISO_8859_1);
  }

  private static byte[] utf8(String s) {
    return s.getBytes(StandardCharsets.UTF_8);
  }

  private static String md5(byte[] data) {
    try {
      MessageDigest md = MessageDigest.getInstance("MD5");
      byte[] d = md.digest(data);
      StringBuilder sb = new StringBuilder();
      for (byte b : d) sb.append(String.format("%02x", b));
      return sb.toString();
    } catch (Exception e) {
      return "na";
    }
  }

  private static void sleep(long ms) {
    try {
      Thread.sleep(ms);
    } catch (InterruptedException ignored) {
      Thread.currentThread().interrupt();
    }
  }

  static List<String> unused() {
    return new ArrayList<>();
  }
}
