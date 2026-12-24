package cn.wu.agent;

import java.io.IOException;
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.security.ProtectionDomain;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

import org.objectweb.asm.ClassReader;
import org.objectweb.asm.ClassVisitor;
import org.objectweb.asm.ClassWriter;
import org.objectweb.asm.MethodVisitor;
import org.objectweb.asm.Opcodes;
import org.objectweb.asm.Type;

/**
 * 记录 agent：在方法入口/出口插静态调用，不改控制流、不加局部变量。
 *
 * 用法：
 *   -javaagent:agent.jar=out=<jsonl>,run=<id>,ver=<ver>,hooks=<hooks文件>
 *
 * hooks 文件每行五个字段：
 *   STAGE|mode|internal/ClassName|methodName|descriptor
 * mode：
 *   enter  方法入口，记一个阶段事件（也是 attempt 计数的来源）
 *   exit   每个返回点，记返回值：boolean 记 true/false，引用类型记 null/non-null
 *   arg0   方法入口，记第一个参数的类型（用于 recover(IOException) 这类"异常是什么"）
 *
 * 作用：把各版本内部方法映射到同一套阶段名，并记录"判定成了什么"，
 * 使"同一请求第 k 次发送走到哪些阶段、每处判定取了什么值"在两个版本之间可比。
 */
public final class StageAgent {

  private static final String RECORDER = "cn/wu/agent/Recorder";

  public static void premain(String args, Instrumentation inst) {
    System.err.println("[stage-agent] premain invoked, args=" + args);
    Map<String, String> a = parse(args);
    String out = a.getOrDefault("out", "agent-events.jsonl");
    String run = a.getOrDefault("run", "unknown");
    String ver = a.getOrDefault("ver", "unknown");
    String hooksFile = a.get("hooks");
    String statesFile = a.get("states");
    Recorder.init(out, run, ver);
    Recorder.internal("AGENT_START", "ver=" + ver + " hooks=" + hooksFile
        + (statesFile != null ? " states=" + statesFile : ""));

    List<Hook> hooks = new ArrayList<>();
    try {
      if (hooksFile != null) {
        for (String line : Files.readAllLines(Paths.get(hooksFile), StandardCharsets.UTF_8)) {
          String s = line.trim();
          if (s.isEmpty() || s.startsWith("#")) continue;
          String[] p = s.split("\\|");
          if (p.length < 5) continue;
          hooks.add(new Hook(p[0].trim(), p[1].trim(), p[2].trim(), p[3].trim(), p[4].trim()));
        }
      }
    } catch (IOException e) {
      Recorder.internal("AGENT_ERROR", "hooks read failed: " + e);
    }
    Recorder.internal("HOOK_TABLE_LOADED", "entries=" + hooks.size());

    List<StateSpec> stateSpecs = new ArrayList<>();
    try {
      if (statesFile != null) {
        for (String line : Files.readAllLines(Paths.get(statesFile), StandardCharsets.UTF_8)) {
          String s = line.trim();
          if (s.isEmpty() || s.startsWith("#")) continue;
          String[] p = s.split("\\|");
          if (p.length < 6) continue;
          // An alias such as @LIB_CALL resolves to one enter-hook owner in this JAR.
          String owner = p[1].trim();
          if (owner.startsWith("@")) {
            Set<String> owners = new HashSet<>();
            for (Hook h : hooks) {
              if (h.mode.equals("enter") && h.stage.equals(owner.substring(1))) owners.add(h.owner);
            }
            if (owners.size() != 1) {
              Recorder.internal("STATE_HOOK_MISSING", "unresolved owner " + owner + " for " + s);
              continue;
            }
            owner = owners.iterator().next();
          }
          stateSpecs.add(new StateSpec(
              p[0].trim(), owner, p[2].trim(), p[3].trim(), p[4].trim(), p[5].trim()));
        }
        Recorder.internal("STATE_SPEC_LOADED", "entries=" + stateSpecs.size());
      }
    } catch (IOException e) {
      Recorder.internal("AGENT_ERROR", "states read failed: " + e);
    }

    inst.addTransformer(new Transformer(hooks, stateSpecs), false);
  }

  private static Map<String, String> parse(String args) {
    Map<String, String> m = new HashMap<>();
    if (args == null) return m;
    for (String kv : args.split(",")) {
      int i = kv.indexOf('=');
      if (i > 0) m.put(kv.substring(0, i).trim(), kv.substring(i + 1).trim());
    }
    return m;
  }

  static final class Hook {
    final String stage;
    final String mode;
    final String owner;
    final String method;
    final String desc;

    Hook(String stage, String mode, String owner, String method, String desc) {
      this.stage = stage;
      this.mode = mode;
      this.owner = owner;
      this.method = method;
      this.desc = desc;
    }

    boolean matches(String name, String d) {
      return method.equals(name) && ("*".equals(desc) || desc.equals(d));
    }

    String key() {
      return stage + "/" + mode;
    }
  }

  /** M2 白名单字段采集规则：STAGE|owner/Class|method|desc|origin|fieldPath */
  static final class StateSpec {
    final String stage;
    final String owner;
    final String method;
    final String desc;
    final String origin;
    final String fieldPath;

    StateSpec(String stage, String owner, String method, String desc,
              String origin, String fieldPath) {
      this.stage = stage;
      this.owner = owner;
      this.method = method;
      this.desc = desc;
      this.origin = origin;
      this.fieldPath = fieldPath;
    }

    boolean matches(String name, String d) {
      return method.equals(name) && ("*".equals(desc) || desc.equals(d));
    }

    String key() {
      return stage + "|" + method + desc + "|" + origin + ":" + fieldPath;
    }
  }

  /** 在方法入口采集白名单字段快照；置于 EnterAdapter 外层以确保 SEND_REQ attempt 已递增。 */
  static final class StateSnapshotAdapter extends MethodVisitor {
    private final String stage;
    private final String ownerClass;
    private final String methodName;
    private final String desc;
    private final String specs;
    private final boolean isStatic;
    private final boolean hasRefArg0;
    private final boolean readArg1Bool;

    StateSnapshotAdapter(MethodVisitor mv, String stage, String ownerInternal,
                         String methodName, String desc, String specs, boolean isStatic) {
      super(Opcodes.ASM9, mv);
      this.stage = stage;
      this.ownerClass = ownerInternal.replace('/', '.');
      this.methodName = methodName;
      this.desc = desc;
      this.specs = specs;
      this.isStatic = isStatic;
      this.hasRefArg0 = firstArgIsRef(desc);
      Type[] args = Type.getArgumentTypes(desc);
      this.readArg1Bool = specs.contains("ARG1_BOOL:@parameter1") && hasRefArg0
          && args.length >= 2 && args[1].getSort() == Type.BOOLEAN;
    }

    private static boolean firstArgIsRef(String d) {
      if (d == null || d.length() < 3 || d.charAt(0) != '(') return false;
      char c = d.charAt(1);
      return c == 'L' || c == '[';
    }

    @Override
    public void visitCode() {
      super.visitCode();
      super.visitLdcInsn(stage);
      super.visitLdcInsn(ownerClass);
      super.visitLdcInsn(methodName);
      super.visitLdcInsn(desc);
      super.visitLdcInsn(specs);
      if (isStatic) {
        super.visitInsn(Opcodes.ACONST_NULL);
      } else {
        super.visitVarInsn(Opcodes.ALOAD, 0);
      }
      if (hasRefArg0) {
        super.visitVarInsn(Opcodes.ALOAD, isStatic ? 0 : 1);
      } else {
        super.visitInsn(Opcodes.ACONST_NULL);
      }
      // Only a reference followed by a boolean is supported. Never read a
      // guessed local slot for another descriptor. -1 means unavailable.
      if (readArg1Bool) {
        super.visitVarInsn(Opcodes.ILOAD, isStatic ? 1 : 2);
      } else {
        super.visitInsn(Opcodes.ICONST_M1);
      }
      super.visitMethodInsn(Opcodes.INVOKESTATIC, RECORDER, "snapshot",
          "(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;"
              + "Ljava/lang/String;Ljava/lang/Object;Ljava/lang/Object;I)V",
          false);
    }
  }

  /** 入口插桩：只压一个常量，不动栈上已有内容。 */
  static final class EnterAdapter extends MethodVisitor {
    private final String stage;

    EnterAdapter(MethodVisitor mv, String stage) {
      super(Opcodes.ASM9, mv);
      this.stage = stage;
    }

    @Override
    public void visitCode() {
      super.visitCode();
      super.visitLdcInsn(stage);
      super.visitMethodInsn(Opcodes.INVOKESTATIC, RECORDER, "stage", "(Ljava/lang/String;)V", false);
    }
  }

  /** 第一个参数类型（异常类名通常就在这里）。 */
  static final class Arg0Adapter extends MethodVisitor {
    private final String stage;
    private final int local;

    Arg0Adapter(MethodVisitor mv, String stage, int local) {
      super(Opcodes.ASM9, mv);
      this.stage = stage;
      this.local = local;
    }

    @Override
    public void visitCode() {
      super.visitCode();
      super.visitLdcInsn(stage);
      super.visitVarInsn(Opcodes.ALOAD, local);
      super.visitMethodInsn(Opcodes.INVOKESTATIC, RECORDER, "argType",
          "(Ljava/lang/String;Ljava/lang/Object;)V", false);
    }
  }

  /** 返回点插桩：先 DUP 保住返回值，再取类型/值，最后交回原返回指令。 */
  static final class ExitAdapter extends MethodVisitor {
    private final String stage;
    private final String retType;

    ExitAdapter(MethodVisitor mv, String stage, String desc) {
      super(Opcodes.ASM9, mv);
      this.stage = stage;
      this.retType = desc.substring(desc.indexOf(')') + 1);
    }

    @Override
    public void visitInsn(int opcode) {
      if (opcode == Opcodes.RETURN) {
        super.visitLdcInsn(stage);
        super.visitMethodInsn(Opcodes.INVOKESTATIC, RECORDER, "resultVoid",
            "(Ljava/lang/String;)V", false);
      } else if (opcode == Opcodes.IRETURN && "Z".equals(retType)) {
        // 栈：[int] -> [int], [int, int], [int, int, stage] -> swap -> 调用后留一个 int
        super.visitInsn(Opcodes.DUP);
        super.visitLdcInsn(stage);
        super.visitInsn(Opcodes.SWAP);
        super.visitMethodInsn(Opcodes.INVOKESTATIC, RECORDER, "resultBool",
            "(Ljava/lang/String;I)V", false);
      } else if (opcode == Opcodes.ARETURN) {
        super.visitInsn(Opcodes.DUP);
        super.visitLdcInsn(stage);
        super.visitInsn(Opcodes.SWAP);
        super.visitMethodInsn(Opcodes.INVOKESTATIC, RECORDER, "resultRef",
            "(Ljava/lang/String;Ljava/lang/Object;)V", false);
      }
      super.visitInsn(opcode);
    }
  }

  static final class Transformer implements ClassFileTransformer {
    private final Map<String, List<Hook>> byClass = new HashMap<>();
    private final Map<String, List<StateSpec>> statesByClass = new HashMap<>();
    private final Set<String> seen = new HashSet<>();

    Transformer(List<Hook> hooks, List<StateSpec> stateSpecs) {
      for (Hook h : hooks) {
        byClass.computeIfAbsent(h.owner, k -> new ArrayList<>()).add(h);
      }
      for (StateSpec sp : stateSpecs) {
        statesByClass.computeIfAbsent(sp.owner, k -> new ArrayList<>()).add(sp);
      }
    }

    @Override
    public byte[] transform(ClassLoader loader, String className, Class<?> redef,
                            ProtectionDomain pd, byte[] buf) {
      if (className == null) return null;
      if (className.startsWith("cn/wu/agent/")) return null;
      List<Hook> hooks = byClass.get(className);
      List<StateSpec> specs = statesByClass.get(className);
      if (hooks == null && specs == null) return null;

      synchronized (seen) {
        if (seen.contains(className)) return null;
        seen.add(className);
      }

      try {
        ClassReader cr = new ClassReader(buf);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        Map<String, Boolean> applied = new HashMap<>();
        Map<String, Boolean> appliedStates = new HashMap<>();
        ClassVisitor cv = new ClassVisitor(Opcodes.ASM9, cw) {
          @Override
          public MethodVisitor visitMethod(int access, String name, String desc,
                                          String sig, String[] ex) {
            MethodVisitor mv = super.visitMethod(access, name, desc, sig, ex);
            List<Hook> hit = new ArrayList<>();
            if (hooks != null) {
              for (Hook h : hooks) {
                if (h.matches(name, desc)) hit.add(h);
              }
            }
            List<StateSpec> stateHit = new ArrayList<>();
            if (specs != null) {
              for (StateSpec sp : specs) {
                if (sp.matches(name, desc)) stateHit.add(sp);
              }
            }
            if (hit.isEmpty() && stateHit.isEmpty()) return mv;
            // 一个方法可能同时挂 enter/exit/arg0 与 state snapshot
            MethodVisitor chain = mv;
            boolean isStatic = (access & Opcodes.ACC_STATIC) != 0;
            int argLocal = isStatic ? 0 : 1;
            for (int i = 0; i < hit.size(); i++) {
              Hook h = hit.get(i);
              applied.put(h.key(), true);
              switch (h.mode) {
                case "exit": chain = new ExitAdapter(chain, h.stage, desc); break;
                case "arg0": chain = new Arg0Adapter(chain, h.stage, argLocal); break;
                default: chain = new EnterAdapter(chain, h.stage); break;
              }
            }
            if (!stateHit.isEmpty()) {
              Map<String, StringBuilder> grouped = new HashMap<>();
              for (StateSpec sp : stateHit) {
                appliedStates.put(sp.key(), true);
                StringBuilder sb = grouped.computeIfAbsent(sp.stage, k -> new StringBuilder());
                if (sb.length() > 0) sb.append(';');
                sb.append(sp.origin).append(':').append(sp.fieldPath);
              }
              for (Map.Entry<String, StringBuilder> entry : grouped.entrySet()) {
                chain = new StateSnapshotAdapter(
                    chain, entry.getKey(), className, name, desc,
                    entry.getValue().toString(), isStatic);
              }
            }
            return chain;
          }
        };
        cr.accept(cv, 0);
        if (hooks != null) {
          for (Hook h : hooks) {
            Recorder.internal(applied.containsKey(h.key()) ? "HOOK_APPLIED" : "HOOK_MISSING",
                h.stage + "/" + h.mode + " <- " + className + "#" + h.method + h.desc);
          }
        }
        if (specs != null) {
          for (StateSpec sp : specs) {
            Recorder.internal(
                appliedStates.containsKey(sp.key()) ? "STATE_HOOK_APPLIED" : "STATE_HOOK_MISSING",
                sp.stage + "/" + sp.origin + ":" + sp.fieldPath + " <- " + className + "#" + sp.method + sp.desc);
          }
        }
        return cw.toByteArray();
      } catch (Throwable t) {
        Recorder.internal("AGENT_ERROR", className + ": " + t);
        return null;
      }
    }
  }
}
