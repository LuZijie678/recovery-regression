package cn.wu.agent;

import java.io.BufferedWriter;
import java.io.IOException;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardOpenOption;
import java.util.HashMap;
import java.util.IdentityHashMap;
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
  private static final IdentityHashMap<Object, String> OBJECT_IDS = new IdentityHashMap<>();
  private static int nextObjectId = 1;
  private static final int MAX_OBJECT_IDS = 4096;
  private static final int MAX_STRING_LEN = 128;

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

  /**
   * M2 白名单字段/基本类型运行态快照采集。
   * specs 格式：多条用 ';' 分隔，每条为 origin:fieldPath（如 THIS_FIELD:client.retryOnConnectionFailure）。
   * 仅采集有限白名单字段，不序列化堆，不修改被测对象状态。
   */
  public static void snapshot(String stage, String ownerClass, String methodName, String desc,
                              String specs, Object selfObj, Object arg0Obj, int arg1Bool) {
    if (out == null || specs == null || specs.isEmpty()) return;
    String logical = LOGICAL.get();
    int attempt = currentAttempt(logical);
    StringBuilder bindings = new StringBuilder(256);
    bindings.append('[');
    boolean first = true;
    String[] items = specs.split(";");
    for (String item : items) {
      String trimmed = item.trim();
      if (trimmed.isEmpty()) continue;
      int colon = trimmed.indexOf(':');
      if (colon <= 0) continue;
      String origin = trimmed.substring(0, colon).trim();
      String fieldPath = trimmed.substring(colon + 1).trim();
      if (!first) bindings.append(',');
      first = false;
      appendBinding(bindings, origin, ownerClass, fieldPath, selfObj, arg0Obj, arg1Bool);
    }
    bindings.append(']');
    snapshotEvent(stage, logical, attempt, ownerClass, methodName, desc, bindings.toString());
  }

  private static void appendBinding(StringBuilder sb, String origin, String ownerClass,
                                    String fieldPath, Object selfObj, Object arg0Obj, int arg1Bool) {
    String resolvedOwner = ownerClass;
    String jvmType = "Ljava/lang/Object;";
    String valueKind = "UNKNOWN";
    String valueJson = "null";
    String objectId = null;

    try {
      Object root = null;
      Class<?> staticOwner = null;
      if ("THIS_FIELD".equals(origin)) {
        root = selfObj;
        if (root != null) resolvedOwner = root.getClass().getName();
      } else if ("ARG_FIELD".equals(origin) || "ARG0_FIELD".equals(origin)) {
        root = arg0Obj;
        if (root != null) resolvedOwner = root.getClass().getName();
      } else if ("STATIC_FIELD".equals(origin)) {
        ClassLoader cl = selfObj != null ? selfObj.getClass().getClassLoader()
            : (arg0Obj != null ? arg0Obj.getClass().getClassLoader() : Recorder.class.getClassLoader());
        staticOwner = Class.forName(ownerClass, false, cl);
      }

      // Parameter names stay distinct from fields of the method receiver.
      String lookup = fieldPath;
      if ("ARG0_FIELD".equals(origin) && lookup.startsWith("@parameter0.")) {
        lookup = lookup.substring("@parameter0.".length());
      }
      if ("ARG1_BOOL".equals(origin)) {
        jvmType = "Z";
        if ("@parameter1".equals(fieldPath) && (arg1Bool == 0 || arg1Bool == 1)) {
          valueKind = "BOOL";
          valueJson = arg1Bool == 1 ? "true" : "false";
        } else {
          valueJson = quote("ARGUMENT_UNAVAILABLE:" + fieldPath);
        }
      } else if ("@class".equals(fieldPath) || "@self".equals(fieldPath)
          || ("ARG0_FIELD".equals(origin) && "@parameter0".equals(fieldPath))) {
        if (root == null) {
          valueKind = "NULL";
          valueJson = "null";
        } else {
          jvmType = descriptorOf(root.getClass());
          valueKind = "@class".equals(fieldPath) ? "RUNTIME_TYPE" : "NON_NULL_REF";
          valueJson = quote(root.getClass().getName());
          objectId = objectIdOf(root);
        }
      } else {
        String[] segments = lookup.split("\\.");
        Object cur = root;
        Class<?> curClass = staticOwner;
        Field lastField = null;
        boolean missing = false;
        boolean hitNull = false;

        for (int i = 0; i < segments.length && i < 4; i++) {
          String seg = segments[i].trim();
          if (seg.isEmpty()) continue;
          if (i == 0 && staticOwner != null) {
            lastField = findField(staticOwner, seg);
            if (lastField == null) { missing = true; break; }
            resolvedOwner = lastField.getDeclaringClass().getName();
            jvmType = descriptorOf(lastField.getType());
            cur = lastField.get(null);
          } else {
            if (cur == null) { hitNull = true; break; }
            curClass = cur.getClass();
            // A subclass may hide a field (e.g. FixedLengthSource.this$0).
            // For "this", begin at the class declaring the intercepted method.
            if (i == 0 && "THIS_FIELD".equals(origin)) {
              while (curClass != null && !curClass.getName().equals(ownerClass)) {
                curClass = curClass.getSuperclass();
              }
            }
            lastField = findField(curClass, seg);
            if (lastField == null) { missing = true; break; }
            resolvedOwner = lastField.getDeclaringClass().getName();
            jvmType = descriptorOf(lastField.getType());
            cur = lastField.get(cur);
          }
        }

        if (segments.length > 4) {
          valueKind = "UNKNOWN";
          valueJson = quote("FIELD_DEPTH_LIMIT:" + fieldPath);
        } else if (missing) {
          valueKind = "UNKNOWN";
          valueJson = quote("FIELD_NOT_FOUND:" + fieldPath);
        } else if (hitNull) {
          valueKind = "UNKNOWN";
          valueJson = quote("NULL_PARENT:" + fieldPath);
        } else if (cur == null) {
          valueKind = "NULL";
          valueJson = "null";
        } else if (cur instanceof Boolean) {
          valueKind = "BOOL";
          valueJson = ((Boolean) cur).booleanValue() ? "true" : "false";
        } else if (cur instanceof Integer || cur instanceof Short || cur instanceof Byte) {
          valueKind = "INT";
          valueJson = String.valueOf(((Number) cur).intValue());
        } else if (cur instanceof Long) {
          valueKind = "LONG";
          valueJson = String.valueOf(((Long) cur).longValue());
        } else if (cur instanceof String) {
          String s = (String) cur;
          if (s.length() > MAX_STRING_LEN) {
            valueKind = "UNKNOWN";
            valueJson = quote("STRING_LIMIT:" + fieldPath);
          } else {
            valueKind = "STRING_CONST";
            valueJson = quote(s);
          }
        } else if (cur instanceof Enum<?>) {
          valueKind = "STRING_CONST";
          valueJson = quote(((Enum<?>) cur).name());
        } else if (cur instanceof Class<?>) {
          valueKind = "RUNTIME_TYPE";
          valueJson = quote(((Class<?>) cur).getName());
        } else {
          valueKind = "NON_NULL_REF";
          valueJson = quote(cur.getClass().getName());
          objectId = objectIdOf(cur);
        }
      }
    } catch (Throwable t) {
      valueKind = "UNKNOWN";
      valueJson = quote("CAPTURE_ERROR:" + t.getClass().getSimpleName());
    }

    boolean argument = "ARG0_FIELD".equals(origin) || "ARG1_BOOL".equals(origin);
    sb.append("{\"origin\":").append(quote(argument ? "ARG_FIELD" : origin));
    sb.append(",\"owner_class\":").append(quote(resolvedOwner));
    sb.append(",\"field_name\":").append(quote(fieldPath));
    sb.append(",\"jvm_type\":").append(quote(jvmType));
    sb.append(",\"value_kind\":").append(quote(valueKind));
    sb.append(",\"value\":").append(valueJson);
    if (objectId != null) {
      sb.append(",\"object_id\":").append(quote(objectId));
    }
    sb.append('}');
  }

  private static Field findField(Class<?> cls, String name) {
    Class<?> cur = cls;
    while (cur != null && cur != Object.class) {
      try {
        Field f = cur.getDeclaredField(name);
        f.setAccessible(true);
        return f;
      } catch (NoSuchFieldException e) {
        cur = cur.getSuperclass();
      } catch (Throwable t) {
        return null;
      }
    }
    return null;
  }

  private static String descriptorOf(Class<?> c) {
    if (c == boolean.class) return "Z";
    if (c == int.class) return "I";
    if (c == long.class) return "J";
    if (c == short.class) return "S";
    if (c == byte.class) return "B";
    if (c == char.class) return "C";
    if (c == float.class) return "F";
    if (c == double.class) return "D";
    if (c == void.class) return "V";
    if (c.isArray()) return c.getName().replace('.', '/');
    return "L" + c.getName().replace('.', '/') + ";";
  }

  private static synchronized String objectIdOf(Object obj) {
    String id = OBJECT_IDS.get(obj);
    if (id != null) return id;
    if (OBJECT_IDS.size() >= MAX_OBJECT_IDS) {
      return "obj-overflow";
    }
    id = "obj-" + (nextObjectId++);
    OBJECT_IDS.put(obj, id);
    return id;
  }

  private static synchronized void snapshotEvent(String stage, String logical, int attempt,
                                                 String ownerClass, String methodName,
                                                 String desc, String bindingsJson) {
    if (out == null) return;
    StringBuilder sb = new StringBuilder(320);
    sb.append("{\"t\":").append(System.currentTimeMillis());
    sb.append(",\"src\":\"agent\",\"run\":").append(quote(run));
    sb.append(",\"ver\":").append(quote(ver));
    sb.append(",\"ev\":\"STATE_SNAPSHOT\"");
    sb.append(",\"stage\":").append(quote(stage));
    sb.append(",\"logical\":").append(quote(logical == null ? "-" : logical));
    sb.append(",\"attempt\":").append(attempt);
    sb.append(",\"thread\":").append(quote(Thread.currentThread().getName()));
    sb.append(",\"capture_location\":{\"class_name\":").append(quote(ownerClass));
    sb.append(",\"method_name\":").append(quote(methodName));
    sb.append(",\"descriptor\":").append(quote(desc)).append('}');
    sb.append(",\"bindings\":").append(bindingsJson);
    sb.append('}');
    try {
      out.write(sb.toString());
      out.write('\n');
      out.flush();
    } catch (IOException e) {
      // 记录失败不影响被测程序
    }
  }

  private static String quote(String s) {
    return "\"" + esc(s == null ? "" : s) + "\"";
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
