package cn.wu.m1.soot;

import soot.Body;
import soot.G;
import soot.Scene;
import soot.SootClass;
import soot.SootMethod;
import soot.Unit;
import soot.Value;
import soot.jimple.GotoStmt;
import soot.jimple.IfStmt;
import soot.jimple.LookupSwitchStmt;
import soot.jimple.ReturnStmt;
import soot.jimple.ReturnVoidStmt;
import soot.jimple.TableSwitchStmt;
import soot.jimple.ThrowStmt;
import soot.options.Options;
import soot.toolkits.graph.ExceptionalUnitGraph;
import soot.toolkits.graph.UnitGraph;
import soot.toolkits.graph.pdg.HashMutablePDG;
import soot.toolkits.graph.pdg.ProgramDependenceGraph;
import soot.toolkits.graph.pdg.PDGNode;
import soot.toolkits.scalar.SimpleLocalDefs;

import java.io.FileOutputStream;
import java.io.PrintStream;
import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;
import java.util.regex.Pattern;

/**
 * M1 最小示例：用 Soot 把 OkHttp 的某个方法变成 Jimple，抽出 CFG（含异常边），
 * 再从 return 出发做一次反向切片，最后打印 Soot 自带 PDG 的反向依赖闭包。
 *
 * 用法：
 *   java cn.wu.m1.soot.SootMin <classpath> <全限定类名> <方法名>
 * 例：
 *   java cn.wu.m1.soot.SootMin "okhttp-3.2.0.jar;okio-1.6.0.jar" \
 *        okhttp3.internal.http.StreamAllocation recover
 */
public final class SootMin {

    static PrintStream out = System.out;

    public static void main(String[] args) throws Throwable {
        if (args.length < 3) {
            System.out.println("usage: SootMin <classpath> <fully.qualified.Class> <methodName>");
            return;
        }
        String reportPath = System.getProperty("m1.report", "soot-report.txt");
        java.io.File f = new java.io.File(reportPath);
        if (f.getParentFile() != null) f.getParentFile().mkdirs();
        out = new PrintStream(new FileOutputStream(f), true, StandardCharsets.UTF_8);
        try {
            run(args[0], args[1], args[2]);
        } catch (Throwable t) {
            out.println("失败：" + t);
            t.printStackTrace(out);
            throw t;
        } finally {
            out.flush();
            out.close();
        }
        System.out.println("[ok] report -> " + f.getName());
    }

    private static String displayClasspath(String classpath) {
        Path workingDirectory = Path.of("").toAbsolutePath();
        Path repo = Path.of(System.getProperty("m1.repoRoot", workingDirectory.toString()));
        Path assets = Path.of(System.getProperty("m1.assetsRoot", repo.resolve(".assets").toString()));
        List<String> display = new ArrayList<>();
        for (String entry : classpath.split(Pattern.quote(File.pathSeparator))) {
            if (entry.equals("VIRTUAL_FS_FOR_JDK")) {
                display.add(entry);
                continue;
            }
            Path path = workingDirectory.resolve(entry).normalize();
            if (path.startsWith(repo)) {
                display.add(repo.relativize(path).toString().replace('\\', '/'));
            } else if (path.startsWith(assets)) {
                display.add("<RECOVERY_ASSETS>/" + assets.relativize(path).toString().replace('\\', '/'));
            } else {
                display.add("<TargetClassPath>/" + path.getFileName());
            }
        }
        return String.join(File.pathSeparator, display);
    }

    static void run(String classpath, String className, String methodName) {
        // ---- 载入 ----
        G.reset();
        Options.v().set_src_prec(Options.src_prec_class);
        Options.v().set_allow_phantom_refs(true);
        // JDK 9+ 没有 rt.jar：prepend_classpath(true) 让 Soot 从 java.home 里的虚拟文件系统
        // 读 java.lang.* 等基本类。注意不要设 soot_modulepath —— 一旦设了，Soot 会把
        // soot_classpath 整个丢掉（只剩 jmods + VIRTUAL_FS_FOR_JDK），我们自己的 jar 就找不到了。
        Options.v().set_prepend_classpath(true);
        Options.v().set_soot_classpath(classpath);
        Options.v().set_output_format(Options.output_format_jimple);
        Options.v().set_keep_line_number(true);
        Options.v().set_keep_offset(true);

        SootClass sc = Scene.v().loadClassAndSupport(className);
        out.println("=== 0. 载入 ===");
        out.println("  classpath base=repository root (direct Java invocation: working directory)");
        out.println("  soot classpath=" + displayClasspath(Scene.v().getSootClassPath()));
        out.println("  载入后 phantom=" + sc.isPhantom() + " 方法数=" + sc.getMethodCount());
        sc.setApplicationClass();
        Scene.v().loadNecessaryClasses();

        out.println("  loadNecessaryClasses 后 phantom=" + sc.isPhantom()
                + " 方法数=" + sc.getMethodCount());
        out.println("  类=" + sc.getName() + "  是否应用类=" + sc.isApplicationClass());
        out.println("  方法清单：");
        for (SootMethod m : sc.getMethods()) {
            out.println("    " + m.getSubSignature() + "   abstract=" + m.isAbstract()
                    + " native=" + m.isNative());
        }

        List<SootMethod> targets = new ArrayList<>();
        for (SootMethod m : sc.getMethods()) {
            if (m.getName().equals(methodName)) targets.add(m);
        }
        if (targets.isEmpty()) {
            out.println();
            throw new IllegalArgumentException("No method " + methodName + " in " + className);
        }

        for (SootMethod m : targets) {
            out.println();
            out.println("############ " + m.getSignature() + " ############");
            if (m.isAbstract() || m.isNative()) {
                out.println("  （无方法体）");
                continue;
            }
            Body body = m.retrieveActiveBody();

            // ---- 1. Jimple ----
            out.println();
            out.println("=== 1. Jimple（局部变量 " + body.getLocals().size()
                    + " 个，语句 " + body.getUnits().size() + " 条）===");
            int i = 0;
            List<Unit> ordered = new ArrayList<>();
            for (Unit u : body.getUnits()) {
                ordered.add(u);
                out.printf("  [%02d] L%-4s %s%n", i++, lineOf(u), u);
            }
            out.println("  局部变量：" + body.getLocals());

            // ---- 2. CFG ----
            UnitGraph g = new ExceptionalUnitGraph(body);
            out.println();
            out.println("=== 2. CFG（ExceptionalUnitGraph，含异常边）===");
            out.println("  入口=" + headLabels(g.getHeads()) + "  出口=" + headLabels(g.getTails()));
            if (!body.getTraps().isEmpty()) {
                out.println("  异常表：" + body.getTraps());
            }
            for (Unit u : ordered) {
                Set<Unit> exc = (g instanceof ExceptionalUnitGraph)
                        ? new LinkedHashSet<>(((ExceptionalUnitGraph) g).getExceptionalSuccsOf(u))
                        : new LinkedHashSet<>();
                out.println("  [" + pad(ordered.indexOf(u)) + "] " + shortUnit(u));
                for (Unit s : g.getSuccsOf(u)) {
                    out.println("         -> [" + pad(ordered.indexOf(s)) + "] " + shortUnit(s)
                            + (exc.contains(s) ? "   (异常边)" : ""));
                }
                if (isBranch(u)) {
                    out.println("         （分支语句）");
                }
            }

            // ---- 3. 反向可达切片 ----
            List<Unit> exits = new ArrayList<>();
            for (Unit u : ordered) {
                if (u instanceof ReturnStmt || u instanceof ReturnVoidStmt || u instanceof ThrowStmt) {
                    exits.add(u);
                }
            }
            Set<Unit> reach = backwardReach(g, exits);
            out.println();
            out.println("=== 3. 反向可达集（切片的最粗近似）===");
            out.println("  锚点（return/throw）：" + exits.size() + " 条");
            out.println("  可达语句数=" + reach.size() + " / " + ordered.size());
            for (Unit u : ordered) {
                out.println("    " + (reach.contains(u) ? "KEEP " : "DROP ") + shortUnit(u));
            }
            List<Unit> dropped = new ArrayList<>();
            for (Unit u : ordered) if (!reach.contains(u)) dropped.add(u);
            out.println("  被排除：" + (dropped.isEmpty() ? "（无，整段可达）" : dropped.toString()));

            // ---- 4. def-use 数据依赖闭包 ----
            dataDependencyClosure(body, g, exits, ordered);

            // ---- 5. Soot 自带 PDG ----
            pdgDemo(body);
        }
    }

    /** 从 return 使用的局部变量出发，沿 reaching-def 递归，得到纯数据依赖闭包。 */
    static void dataDependencyClosure(Body body, UnitGraph g, List<Unit> exits, List<Unit> ordered) {
        out.println();
        out.println("=== 4. 返回值的数据依赖闭包（def-use）===");
        SimpleLocalDefs defs;
        try {
            defs = new SimpleLocalDefs(g);
        } catch (Throwable t) {
            out.println("  SimpleLocalDefs 构造失败：" + t);
            return;
        }
        for (Unit ret : exits) {
            if (!(ret instanceof ReturnStmt)) {
                out.println("  " + shortUnit(ret) + "：无返回值，数据依赖为空");
                continue;
            }
            Value op = ((ReturnStmt) ret).getOp();
            out.println("  " + shortUnit(ret) + "   返回表达式=" + op
                    + "（" + op.getClass().getSimpleName() + "）");
            Set<Unit> closure = new LinkedHashSet<>();
            Deque<Object[]> work = new ArrayDeque<>();
            work.push(new Object[]{op, ret});
            int guard = 0;
            while (!work.isEmpty() && guard++ < 20000) {
                Object[] item = work.pop();
                Value v = (Value) item[0];
                Unit site = (Unit) item[1];
                if (v instanceof soot.Local) {
                    // 注意：Local 的 getUseBoxes() 是空的（变量本身不是一个「使用盒子」），
                    // 必须直接用 getDefsOfAt 找它的定值点，否则闭包永远为空。
                    List<Unit> ds;
                    try {
                        ds = defs.getDefsOfAt((soot.Local) v, site);
                    } catch (Throwable t) {
                        continue;
                    }
                    for (Unit d : ds) {
                        if (closure.add(d)) {
                            for (Object ub : d.getUseBoxes()) {
                                work.push(new Object[]{((soot.ValueBox) ub).getValue(), d});
                            }
                        }
                    }
                } else {
                    for (Object box : v.getUseBoxes()) {
                        work.push(new Object[]{((soot.ValueBox) box).getValue(), site});
                    }
                }
            }
            out.println("    闭包大小=" + closure.size());
            for (Unit d : closure) {
                out.println("      <- [" + pad(ordered.indexOf(d)) + "] " + shortUnit(d));
            }
            if (closure.isEmpty()) {
                out.println("      （空：这条 return 返回的是常量，" +
                        "取值完全由「走哪条控制流」决定，没有任何变量参与计算）");
            }
        }
    }

    /** Soot 4.5 自带 PDG：从 return 所在的基本块反向走依赖边 = 语句级后向切片。 */
    static void pdgDemo(Body body) {
        out.println();
        out.println("=== 5. Soot 自带 PDG（HashMutablePDG）===");
        ProgramDependenceGraph pdg;
        try {
            pdg = new HashMutablePDG(new ExceptionalUnitGraph(body));
        } catch (Throwable t) {
            out.println("  PDG 构造失败：" + t.getClass().getName() + ": " + t.getMessage());
            return;
        }
        soot.toolkits.graph.BlockGraph bg = pdg.getBlockGraph();
        out.println("  PDG 基本块数=" + bg.size());

        // Soot 的 PDG 只把依赖边存在"主导者"那一侧（m_dependents），m_backDependents 常常是空的。
        // 所以后向切片不能直接用 getBackDependets()，要自己建反向索引。
        List<PDGNode> all = new ArrayList<>();
        java.util.Map<PDGNode, List<PDGNode>> rev = new java.util.IdentityHashMap<>();
        int edgeCount = 0;
        for (PDGNode n : pdg) {
            all.add(n);
            List<PDGNode> ds = n.getDependents();
            if (ds == null) continue;
            for (PDGNode d : ds) {
                rev.computeIfAbsent(d, k -> new ArrayList<>()).add(n);
                edgeCount++;
            }
        }
        out.println("  PDG 节点(含 region)=" + all.size() + "  单向依赖边=" + edgeCount
                + "  有反向边的目标节点=" + rev.size());

        // getPDGNode 只接受基本块（Block），传 Unit 会返回 null —— 必须先把语句映射到块。
        List<PDGNode> anchors = new ArrayList<>();
        List<Unit> anchorUnits = new ArrayList<>();
        for (Unit u : body.getUnits()) {
            if (!(u instanceof ReturnStmt || u instanceof ReturnVoidStmt || u instanceof ThrowStmt)) continue;
            soot.toolkits.graph.Block blk = blockOf(bg, u);
            if (blk == null) {
                out.println("  " + shortUnit(u) + "：找不到所属基本块");
                continue;
            }
            PDGNode n = pdg.getPDGNode(blk);
            if (n == null) {
                out.println("  " + shortUnit(u) + "：块 " + blk + " 没有 PDG 节点");
                continue;
            }
            anchors.add(n);
            anchorUnits.add(u);
        }
        if (anchors.isEmpty()) {
            out.println("  没有可用锚点，跳过");
            return;
        }

        Set<Unit> unionUnits = new LinkedHashSet<>();
        for (int k = 0; k < anchors.size(); k++) {
            List<PDGNode> slice = backwardSlice(anchors.get(k), rev);
            Set<Unit> us = new LinkedHashSet<>();
            for (PDGNode n : slice) us.addAll(unitsOf(n));
            unionUnits.addAll(us);
            out.println();
            out.println("  锚点「" + shortUnit(anchorUnits.get(k)) + "」的后向切片："
                    + slice.size() + " 个 PDG 节点 / " + us.size() + " 条语句");
            for (PDGNode n : slice) {
                out.println("    " + pdgLabel(n));
                for (Unit u : unitsOf(n)) out.println("        " + shortUnit(u));
            }
        }

        List<Unit> excluded = new ArrayList<>();
        for (Unit u : body.getUnits()) if (!unionUnits.contains(u)) excluded.add(u);
        out.println();
        out.println("  全部锚点合起来的切片语句=" + unionUnits.size() + " / " + body.getUnits().size()
                + "，被排除 " + excluded.size() + " 条：");
        for (Unit u : excluded) out.println("    [排除] " + shortUnit(u));
    }

    /** 从 anchor 沿反向边做闭包 = 后向切片。 */
    static List<PDGNode> backwardSlice(PDGNode anchor, java.util.Map<PDGNode, List<PDGNode>> rev) {
        Set<PDGNode> seen = new LinkedHashSet<>();
        List<PDGNode> order = new ArrayList<>();
        Deque<PDGNode> st = new ArrayDeque<>();
        st.push(anchor);
        while (!st.isEmpty()) {
            PDGNode n = st.pop();
            if (!seen.add(n)) continue;
            order.add(n);
            List<PDGNode> prev = rev.get(n);
            if (prev == null) continue;
            for (PDGNode p : prev) if (!seen.contains(p)) st.push(p);
        }
        return order;
    }

    static soot.toolkits.graph.Block blockOf(soot.toolkits.graph.BlockGraph bg, Unit u) {
        for (soot.toolkits.graph.Block b : bg) {
            for (Unit bu : b) if (bu == u) return b;
        }
        return null;
    }

    static String pdgLabel(PDGNode n) {
        return n.getType() + " " + n.toShortString();
    }

    @SuppressWarnings("unchecked")
    static List<Unit> unitsOf(PDGNode n) {
        List<Unit> res = new ArrayList<>();
        Object o = n.getNode();
        if (o instanceof soot.toolkits.graph.Block) {
            for (Unit u : ((soot.toolkits.graph.Block) o)) res.add(u);
        } else if (o instanceof Unit) {
            res.add((Unit) o);
        }
        return res;
    }

    static Set<Unit> backwardReach(UnitGraph g, List<Unit> anchors) {
        Set<Unit> visited = new LinkedHashSet<>();
        Deque<Unit> st = new ArrayDeque<>(anchors);
        while (!st.isEmpty()) {
            Unit u = st.pop();
            if (!visited.add(u)) continue;
            for (Unit p : g.getPredsOf(u)) if (!visited.contains(p)) st.push(p);
        }
        return visited;
    }

    static boolean isBranch(Unit u) {
        return u instanceof IfStmt || u instanceof GotoStmt || u instanceof TableSwitchStmt
                || u instanceof LookupSwitchStmt || u instanceof ThrowStmt;
    }

    static int lineOf(Unit u) {
        try {
            return u.getJavaSourceStartLineNumber();
        } catch (Throwable t) {
            return -1;
        }
    }

    static String shortUnit(Unit u) {
        String s = u.toString().replace('\n', ' ');
        return s.length() > 110 ? s.substring(0, 107) + "..." : s;
    }

    static String headLabels(List<Unit> us) {
        StringBuilder sb = new StringBuilder();
        for (Unit u : us) sb.append('[').append(shortUnit(u)).append(']');
        return sb.toString();
    }

    static String pad(int i) {
        return i < 10 ? "0" + i : String.valueOf(i);
    }
}
