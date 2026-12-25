package cn.wu.hc5;

import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.security.ProtectionDomain;
import org.objectweb.asm.ClassReader;
import org.objectweb.asm.ClassVisitor;
import org.objectweb.asm.ClassWriter;
import org.objectweb.asm.MethodVisitor;
import org.objectweb.asm.Opcodes;
import org.objectweb.asm.Type;

/** Observe only the classic CONNECT code and its runtime. Never replace library calls. */
public final class TunnelAgent implements Opcodes {
    static final String CLASS = "org/apache/hc/client5/http/impl/classic/";
    static final String OBS = "cn/wu/hc5/TunnelLog";

    public static void premain(String options, Instrumentation inst) {
        inst.addTransformer(new ClassFileTransformer() {
            public byte[] transform(ClassLoader loader, String name, Class<?> type,
                                    ProtectionDomain domain, byte[] bytes) {
                boolean tunnel = (CLASS + "ConnectExec").equals(name);
                boolean runtime = (CLASS + "InternalExecRuntime").equals(name);
                boolean pool = "org/apache/hc/client5/http/impl/io/PoolingHttpClientConnectionManager".equals(name);
                boolean incoming = "org/apache/hc/core5/http/impl/io/IncomingHttpEntity".equals(name);
                boolean stream = "org/apache/hc/core5/http/impl/io/ContentLengthInputStream".equals(name);
                if (!tunnel && !runtime && !pool && !incoming && !stream) return null;
                ClassReader reader = new ClassReader(bytes);
                ClassWriter writer = new ClassWriter(reader, ClassWriter.COMPUTE_MAXS);
                reader.accept(new ClassVisitor(ASM9, writer) {
                    @Override public MethodVisitor visitMethod(int access, String method, String desc,
                                                               String signature, String[] exceptions) {
                        MethodVisitor mv = super.visitMethod(access, method, desc, signature, exceptions);
                        if (tunnel && method.equals("createTunnelToTarget")
                                && desc.equals(TunnelLog.DESC)) return new TunnelCalls(mv);
                        if (incoming && method.equals("getContent") && desc.equals("()Ljava/io/InputStream;")) {
                            return new MethodVisitor(ASM9, mv) {
                                @Override public void visitInsn(int opcode) {
                                    if (opcode == ARETURN) {
                                        mv.visitVarInsn(ALOAD, 0);
                                        record(mv, "content.entity");
                                        mv.visitInsn(DUP);
                                        record(mv, "content.stream");
                                    }
                                    super.visitInsn(opcode);
                                }
                            };
                        }
                        boolean release = pool && method.equals("release")
                                && desc.startsWith("(Lorg/apache/hc/client5/http/io/ConnectionEndpoint;");
                        boolean discard = runtime && method.equals("discardEndpoint")
                                && desc.equals("(Lorg/apache/hc/client5/http/io/ConnectionEndpoint;)V");
                        boolean close = stream && method.equals("close") && desc.equals("()V");
                        boolean disconnect = runtime && method.equals("disconnectEndpoint") && desc.equals("()V");
                        if (release || discard || close || disconnect) {
                            return new MethodVisitor(ASM9, mv) {
                                @Override public void visitMethodInsn(int op, String owner, String n, String d, boolean itf) {
                                    if (disconnect && n.equals("close") && d.equals("()V")
                                            && owner.endsWith("/ConnectionEndpoint")) {
                                        mv.visitInsn(DUP);
                                        record(mv, "endpoint.close");
                                    }
                                    super.visitMethodInsn(op, owner, n, d, itf);
                                }

                                @Override public void visitInsn(int opcode) {
                                    if (opcode == RETURN) {
                                        mv.visitVarInsn(ALOAD, release || discard ? 1 : 0);
                                        record(mv, release ? "pool.release" : close ? "stream.close" : "runtime." + method);
                                    }
                                    super.visitInsn(opcode);
                                }
                            };
                        }
                        return mv;
                    }
                }, 0);
                return writer.toByteArray();
            }
        });
    }

    static void record(MethodVisitor mv, String label) {
        mv.visitLdcInsn(label);
        mv.visitMethodInsn(INVOKESTATIC, OBS, "ref", "(Ljava/lang/Object;Ljava/lang/String;)V", false);
    }

    private static final class TunnelCalls extends MethodVisitor {
        TunnelCalls(MethodVisitor mv) { super(ASM9, mv); }

        void ref(String label) {
            mv.visitInsn(DUP);
            record(mv, label);
        }

        @Override public void visitCode() {
            super.visitCode();
            String[] labels = {"this", "exchangeId", "route", "request", "execRuntime", "context"};
            for (int i = 0; i < labels.length; i++) {
                mv.visitVarInsn(ALOAD, i);
                record(mv, labels[i]);
            }
        }

        @Override public void visitFieldInsn(int opcode, String owner, String name, String desc) {
            super.visitFieldInsn(opcode, owner, name, desc);
            if (opcode == GETSTATIC && desc.startsWith("L")) {
                ref("<" + owner.replace('/', '.') + ": " + Type.getType(desc).getClassName() + " " + name + ">");
            }
        }

        @Override public void visitMethodInsn(int opcode, String owner, String name, String desc, boolean itf) {
            boolean entity = owner.endsWith("/EntityUtils") && (name.equals("consume") || name.equals("toString"));
            boolean disconnect = name.equals("disconnectEndpoint");
            if (entity || disconnect || name.equals("getCode") || name.equals("getEntity")) ref("before." + name);
            super.visitMethodInsn(opcode, owner, name, desc, itf);
            if (entity || disconnect) {
                mv.visitLdcInsn("after." + name);
                mv.visitMethodInsn(INVOKESTATIC, OBS, "mark", "(Ljava/lang/String;)V", false);
            }
            switch (name) {
                case "execute": ref("tunnelResponse"); break;
                case "getEntity": ref("responseEntity"); break;
                case "getRequestConfig": ref("requestConfig"); break;
                case "getTargetHost": ref("targetHost"); break;
                case "getProxyHost": ref("proxyHost"); break;
                case "getAuthExchange": ref("proxyAuthExchange"); break;
                case "append": ref("stringBuilder"); break;
                case "getCode": case "keepAlive": case "isAuthenticationEnabled":
                case "isChallenged": case "updateAuthState":
                    mv.visitInsn(DUP);
                    mv.visitLdcInsn(name);
                    mv.visitMethodInsn(INVOKESTATIC, OBS, "number", "(ILjava/lang/String;)V", false);
                    break;
                default: break;
            }
        }
    }
}
