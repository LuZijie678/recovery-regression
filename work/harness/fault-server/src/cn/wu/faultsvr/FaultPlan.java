package cn.wu.faultsvr;

import java.util.ArrayList;
import java.util.List;

/**
 * 故障计划：按 (logical, attempt) 查到该次请求要执行的动作。
 *
 * 文件格式（# 开头为注释，空行忽略）：
 *   logical  attempt  action  [args...]
 * 例：
 *   L0 1 normal 200 "seed connection pool"
 *   L1 1 normal 200 "seed connection pool"
 *   L1 2 withhold 3000
 *   L1 3 normal 200 "third call"
 *   *  * normal 200 "fallback"
 *
 * action 取值：
 *   normal <status> <body...>   正常响应并保持连接
 *   status <code>               同 normal，状态码自定
 *   withhold <ms>               读完请求后暂不响应，睡 ms 毫秒再关连接
 *   close                       读完请求后立刻关连接
 *   truncate <bytes>            先发 bytes 个字节的头，然后关连接
 *   die                         接受连接后立刻关闭（请求不会被读到）
 */
public final class FaultPlan {

  public static final class Entry {
    public final String logical;   // "*" 表示任意
    public final int attempt;     // -1 表示任意
    public final String action;
    public final int code;        // normal/status 用
    public final String body;     // normal/status 用
    public final int arg;         // withhold 毫秒 / truncate 字节

    Entry(String logical, int attempt, String action, int code, String body, int arg) {
      this.logical = logical;
      this.attempt = attempt;
      this.action = action;
      this.code = code;
      this.body = body;
      this.arg = arg;
    }

    public String describe() {
      switch (action) {
        case "normal":
        case "status":
          return action + "(" + code + ")";
        case "withhold":
          return "withhold(" + arg + "ms)";
        case "truncate":
          return "truncate(" + arg + "B)";
        default:
          return action;
      }
    }
  }

  private final List<Entry> entries = new ArrayList<>();
  private final Entry fallback;

  private FaultPlan(List<Entry> entries, Entry fallback) {
    this.entries.addAll(entries);
    this.fallback = fallback;
  }

  public static FaultPlan parse(String text) {
    List<Entry> list = new ArrayList<>();
    Entry fallback = null;
    for (String raw : text.split("\\R")) {
      String line = raw.trim();
      if (line.isEmpty() || line.startsWith("#")) continue;
      String[] tok = tokenize(line);
      if (tok.length < 3) continue;
      String logical = tok[0];
      String att = tok[1];
      int attempt = "*".equals(att) ? -1 : Integer.parseInt(att);
      String action = tok[2];
      int code = 200;
      int arg = 0;
      StringBuilder body = new StringBuilder();
      if ("normal".equals(action) || "status".equals(action)) {
        code = Integer.parseInt(tok[3]);
        for (int i = 4; i < tok.length; i++) {
          if (body.length() > 0) body.append(' ');
          body.append(tok[i]);
        }
      } else if ("withhold".equals(action) || "truncate".equals(action)) {
        arg = Integer.parseInt(tok[3]);
      }
      Entry e = new Entry(logical, attempt, action, code, body.toString(), arg);
      if ("*".equals(logical) && attempt == -1) {
        fallback = e;
      } else {
        list.add(e);
      }
    }
    return new FaultPlan(list, fallback);
  }

  /** 支持双引号包住带空格的 body。 */
  private static String[] tokenize(String line) {
    List<String> out = new ArrayList<>();
    StringBuilder cur = new StringBuilder();
    boolean quoted = false;
    for (int i = 0; i < line.length(); i++) {
      char c = line.charAt(i);
      if (c == '"') {
        quoted = !quoted;
      } else if (Character.isWhitespace(c) && !quoted) {
        if (cur.length() > 0) {
          out.add(cur.toString());
          cur.setLength(0);
        }
      } else {
        cur.append(c);
      }
    }
    if (cur.length() > 0) out.add(cur.toString());
    return out.toArray(new String[0]);
  }

  /** 先精确匹配，再逻辑通配，最后全局兜底。 */
  public Entry lookup(String logical, int attempt) {
    Entry byAttemptAny = null;
    for (Entry e : entries) {
      if (!e.logical.equals(logical) && !"*".equals(e.logical)) continue;
      if (e.attempt == attempt && e.logical.equals(logical)) return e;
      if (e.attempt == attempt && "*".equals(e.logical)) byAttemptAny = e;
    }
    if (byAttemptAny != null) return byAttemptAny;
    for (Entry e : entries) {
      if (e.attempt == -1 && e.logical.equals(logical)) return e;
    }
    return fallback;
  }

  public int size() {
    return entries.size() + (fallback == null ? 0 : 1);
  }
}
