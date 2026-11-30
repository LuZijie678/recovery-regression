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
    Recorder.init(out, run, ver);
    Recorder.internal("AGENT_START", "ver=" + ver + " hooks=" + hooksFile);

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
    inst.addTransformer(new Transformer(hooks), false);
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
    private final Set<String> seen = new HashSet<>();

    Transformer(List<Hook> hooks) {
      for (Hook h : hooks) {
        byClass.computeIfAbsent(h.owner, k -> new ArrayList<>()).add(h);
      }
    }

    @Override
    public byte[] transform(ClassLoader loader, String className, Class<?> redef,
                            ProtectionDomain pd, byte[] buf) {
      if (className == null) return null;
      if (className.startsWith("cn/wu/agent/")) return null;
      List<Hook> hooks = byClass.get(className);
      if (hooks == null) return null;

      synchronized (seen) {
        if (seen.contains(className)) return null;
        seen.add(className);
      }

      try {
        ClassReader cr = new ClassReader(buf);
        ClassWriter cw = new ClassWriter(cr, ClassWriter.COMPUTE_MAXS);
        Map<String, Boolean> applied = new HashMap<>();
        ClassVisitor cv = new ClassVisitor(Opcodes.ASM9, cw) {
          @Override
          public MethodVisitor visitMethod(int access, String name, String desc,
                                          String sig, String[] ex) {
            MethodVisitor mv = super.visitMethod(access, name, desc, sig, ex);
            List<Hook> hit = new ArrayList<>();
            for (Hook h : hooks) {
              if (h.matches(name, desc)) hit.add(h);
            }
            if (hit.isEmpty()) return mv;
            // 一个方法可能同时挂 enter/exit/arg0，按顺序套成一条链
            MethodVisitor chain = mv;
            int argLocal = (access & Opcodes.ACC_STATIC) != 0 ? 0 : 1;
            for (int i = 0; i < hit.size(); i++) {
              Hook h = hit.get(i);
              applied.put(h.key(), true);
              switch (h.mode) {
                case "exit": chain = new ExitAdapter(chain, h.stage, desc); break;
                case "arg0": chain = new Arg0Adapter(chain, h.stage, argLocal); break;
                default: chain = new EnterAdapter(chain, h.stage); break;
              }
            }
            return chain;
          }
        };
        cr.accept(cv, 0);
        for (Hook h : hooks) {
          Recorder.internal(applied.containsKey(h.key()) ? "HOOK_APPLIED" : "HOOK_MISSING",
              h.stage + "/" + h.mode + " <- " + className + "#" + h.method + h.desc);
        }
        return cw.toByteArray();
      } catch (Throwable t) {
        Recorder.internal("AGENT_ERROR", className + ": " + t);
        return null;
      }
    }
  }
}
