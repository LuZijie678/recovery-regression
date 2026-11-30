package cn.wu.faultsvr;

import java.io.IOException;
import java.io.OutputStream;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;

/** JSONL 事件日志，一个 run 一个文件。 */
public final class EventLog {
  private final Writer writer;
  private final String run;

  public EventLog(Path path, String run) throws IOException {
    Files.createDirectories(path.getParent());
    this.writer = Files.newBufferedWriter(path, StandardCharsets.UTF_8,
        StandardOpenOption.CREATE, StandardOpenOption.APPEND);
    this.run = run;
  }

  public synchronized void event(String ev, String... kv) {
    StringBuilder sb = new StringBuilder(160);
    sb.append("{\"t\":").append(System.currentTimeMillis());
    sb.append(",\"src\":\"server\",\"run\":\"").append(esc(run)).append('"');
    sb.append(",\"ev\":\"").append(esc(ev)).append('"');
    for (int i = 0; i + 1 < kv.length; i += 2) {
      sb.append(",\"").append(esc(kv[i])).append("\":");
      String v = kv[i + 1];
      if (v != null && (v.matches("-?\\d+") || "true".equals(v) || "false".equals(v))) {
        sb.append(v);
      } else {
        sb.append('"').append(esc(v == null ? "" : v)).append('"');
      }
    }
    sb.append('}');
    try {
      writer.write(sb.toString());
      writer.write('\n');
      writer.flush();
    } catch (IOException e) {
      System.err.println("event log write failed: " + e);
    }
  }

  private static String esc(String s) {
    StringBuilder sb = new StringBuilder(s.length() + 8);
    for (int i = 0; i < s.length(); i++) {
      char c = s.charAt(i);
      switch (c) {
        case '"': sb.append("\\\""); break;
        case '\\': sb.append("\\\\"); break;
        case '\n': sb.append("\\n"); break;
        case '\r': sb.append("\\r"); break;
        case '\t': sb.append("\\t"); break;
        default:
          if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
          else sb.append(c);
      }
    }
    return sb.toString();
  }

  public synchronized void close() {
    try {
      writer.flush();
      writer.close();
    } catch (IOException ignored) {
    }
  }

  public static Path defaultPath(String dir, String name) {
    return Paths.get(dir, name);
  }

  static void writeAll(OutputStream out, byte[] data) throws IOException {
    out.write(data);
    out.flush();
  }
}
