package cn.wu.agent;

import java.io.BufferedWriter;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;
import java.util.HashMap;
import java.util.Map;

/**
 * agent 与被测程序共用的记录入口。
 *
 * 记录粒度：一次逻辑业务请求（logical）下，库内部执行到哪些阶段（stage），
 * 以及这是该 logical 的第几次发送（attempt）。
 *
 * 阶段名是跨版本的规范名，具体方法由 hooks 表映射，见 hooks/ 下的版本文件。
 */
public final class Recorder {

  private static BufferedWriter out;
  private static String run = "unknown";
  private static String ver = "unknown";

  private static final ThreadLocal<String> LOGICAL = new ThreadLocal<>();
  private static final Map<String, int[]> SEND_COUNT = new HashMap<>();

  private Recorder() { }

  public static synchronized void init(String file, String runId, String version) {
    if (out != null) return;
    run = runId;
    ver = version;
    try {
      Path p = Paths.get(file);
      if (p.getParent() != null) Files.createDirectories(p.getParent());
      out = Files.newBufferedWriter(p, StandardCharsets.UTF_8,
          StandardOpenOption.CREATE, StandardOpenOption.APPEND);
    } catch (IOException e) {
      System.err.println("Recorder init failed: " + e);
    }
  }

  /** 业务请求边界：驱动在调用 execute() 之前声明，agent 之后记的所有阶段都归属它。 */
  public static void beginCall(String logical) {
    LOGICAL.set(logical);
    synchronized (SEND_COUNT) {
      SEND_COUNT.put(logical, new int[] {0});
    }
    event("CALL_BEGIN", logical, 0, "");
  }

  public static void endCall() {
    String logical = LOGICAL.get();
    event("CALL_END", logical, currentAttempt(logical), "");
    LOGICAL.remove();
  }

  /** 由注入代码调用。 */
  public static void stage(String stage) {
    String logical = LOGICAL.get();
    int attempt;
    if ("SEND_REQ".equals(stage)) {
      attempt = nextSend(logical);
    } else {
      attempt = currentAttempt(logical);
    }
    event(stage, logical, attempt, "");
  }

  public static void stage(String stage, String detail) {
    String logical = LOGICAL.get();
    int attempt = "SEND_REQ".equals(stage) ? nextSend(logical) : currentAttempt(logical);
    event(stage, logical, attempt, detail);
  }

  /** agent 自身诊断事件（hook 是否命中、agent 是否启动）。 */
  public static void internal(String ev, String detail) {
    event(ev, "-", 0, detail);
  }

  /** 方法返回 boolean：记成 true/false（例如 StreamAllocation.recover 的可恢复判定）。 */
  public static void resultBool(String stage, int value) {
    event(stage, LOGICAL.get(), currentAttempt(LOGICAL.get()), value != 0 ? "true" : "false");
  }

  /** 方法返回引用：记 null / non-null（例如 HttpEngine.recover 返回 null 表示不重试）。 */
  public static void resultRef(String stage, Object value) {
    event(stage, LOGICAL.get(), currentAttempt(LOGICAL.get()), value == null ? "null" : "non-null");
  }

  /** 方法返回 void：只记一次"到这里返回了"。 */
  public static void resultVoid(String stage) {
    event(stage, LOGICAL.get(), currentAttempt(LOGICAL.get()), "void");
  }

  /** 记第一个参数的类型（例如 recover 收到的异常是什么类）。 */
  public static void argType(String stage, Object value) {
    String detail = value == null ? "null" : value.getClass().getName();
    event(stage, LOGICAL.get(), currentAttempt(LOGICAL.get()), detail);
  }

  /** 驱动侧标注（例如断言完成、进入下一阶段）。 */
  public static void marker(String name, String detail) {
    event(name, LOGICAL.get(), currentAttempt(LOGICAL.get()), detail);
  }

  private static int nextSend(String logical) {
    if (logical == null) logical = "-";
    synchronized (SEND_COUNT) {
      int[] c = SEND_COUNT.computeIfAbsent(logical, k -> new int[] {0});
      c[0]++;
      return c[0];
    }
  }

  private static int currentAttempt(String logical) {
    if (logical == null) return 0;
    synchronized (SEND_COUNT) {
      int[] c = SEND_COUNT.get(logical);
      return c == null ? 0 : c[0];
    }
  }

  private static synchronized void event(String ev, String logical, int attempt, String detail) {
    if (out == null) return;
    StringBuilder sb = new StringBuilder(128);
    sb.append("{\"t\":").append(System.currentTimeMillis());
    sb.append(",\"src\":\"agent\",\"run\":\"").append(esc(run)).append('"');
    sb.append(",\"ver\":\"").append(esc(ver)).append('"');
    sb.append(",\"ev\":\"").append(esc(ev)).append('"');
    sb.append(",\"logical\":\"").append(esc(logical == null ? "-" : logical)).append('"');
    sb.append(",\"attempt\":").append(attempt);
    sb.append(",\"thread\":\"").append(esc(Thread.currentThread().getName())).append('"');
    if (detail != null && !detail.isEmpty()) {
      sb.append(",\"detail\":\"").append(esc(detail)).append('"');
    }
    sb.append('}');
    try {
      out.write(sb.toString());
      out.write('\n');
      out.flush();
    } catch (IOException e) {
      // 记录失败不影响被测程序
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
        default: sb.append(c);
      }
    }
    return sb.toString();
  }
}
