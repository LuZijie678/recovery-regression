package cn.wu.m1.gt;

import com.github.gumtreediff.actions.ChawatheScriptGenerator;
import com.github.gumtreediff.actions.EditScript;
import com.github.gumtreediff.actions.model.Action;
import com.github.gumtreediff.gen.jdt.JdtTreeGenerator;
import com.github.gumtreediff.matchers.MappingStore;
import com.github.gumtreediff.matchers.Matcher;
import com.github.gumtreediff.matchers.Matchers;
import com.github.gumtreediff.tree.Tree;
import com.github.gumtreediff.tree.TreeContext;

import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.Deque;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * M1 最小示例：把一个 Java 源文件的新旧两版解析成 AST，做节点匹配，得到编辑脚本，
 * 再把每个编辑动作归到它所在的方法上，输出「哪些方法被改了、改了几处」。
 *
 * 用法：
 *   java cn.wu.m1.gt.GumTreeMin <旧版本.java> <新版本.java> [关注的方法名...]
 */
public final class GumTreeMin {

    /** 一个源文件 + 行号索引。GumTree 的 pos 是字符偏移，查行号要自己算。 */
    static final class Src {
        final String shortName;
        final String text;
        final int[] lineStarts;

        Src(String shortName, String text) {
            this.shortName = shortName;
            this.text = text;
            List<Integer> ls = new ArrayList<>();
            ls.add(0);
            for (int i = 0; i < text.length(); i++) {
                if (text.charAt(i) == '\n') ls.add(i + 1);
            }
            int[] arr = new int[ls.size()];
            for (int i = 0; i < arr.length; i++) arr[i] = ls.get(i);
            this.lineStarts = arr;
        }

        int lineOf(int pos) {
            if (pos < 0) return -1;
            int lo = 0, hi = lineStarts.length - 1;
            while (lo < hi) {
                int mid = (lo + hi + 1) >>> 1;
                if (lineStarts[mid] <= pos) lo = mid; else hi = mid - 1;
            }
            return lo + 1;
        }
    }

    static PrintStream out = System.out;

    public static void main(String[] args) throws Exception {
        if (args.length < 2) {
            System.out.println("usage: GumTreeMin <old.java> <new.java> [focusMethod...]");
            return;
        }
        Path pOld = Paths.get(args[0]);
        Path pNew = Paths.get(args[1]);
        Set<String> focus = new LinkedHashSet<>();
        for (int i = 2; i < args.length; i++) focus.add(args[i]);

        // 控制台编码在 Windows 上不可靠（GBK/UTF-8 混用），报告一律写 UTF-8 文件。
        String reportPath = System.getProperty("m1.report", "gumtree-report.txt");
        final java.io.File reportFile = new java.io.File(reportPath);
        if (reportFile.getParentFile() != null) reportFile.getParentFile().mkdirs();
        out = new PrintStream(new java.io.FileOutputStream(reportFile), true, StandardCharsets.UTF_8);
        try {
            run(pOld, pNew, focus);
        } finally {
            out.flush();
            out.close();
        }
        System.out.println("[ok] report -> " + reportFile.getName());
    }

    static void run(Path pOld, Path pNew, Set<String> focus) throws Exception {

        Src oldSrc = new Src(pOld.getFileName().toString(),
                new String(Files.readAllBytes(pOld), StandardCharsets.UTF_8));
        Src newSrc = new Src(pNew.getFileName().toString(),
                new String(Files.readAllBytes(pNew), StandardCharsets.UTF_8));

        // 1) 解析成两棵树
        TreeContext ctxOld;
        TreeContext ctxNew;
        try {
            ctxOld = new JdtTreeGenerator().generateFrom().file(pOld);
            ctxNew = new JdtTreeGenerator().generateFrom().file(pNew);
        } catch (Throwable t) {
            out.println("解析失败：" + t);
            t.printStackTrace(out);
            return;
        }
        Tree rootOld = ctxOld.getRoot();
        Tree rootNew = ctxNew.getRoot();

        out.println("=== 1. 解析 ===");
        out.println("  旧版 " + oldSrc.shortName + "  节点数=" + count(rootOld));
        out.println("  新版 " + newSrc.shortName + "  节点数=" + count(rootNew));

        // 2) 节点匹配
        Matcher matcher = Matchers.getInstance().getMatcher();
        out.println();
        out.println("=== 2. 匹配 ===");
        out.println("  匹配器=" + matcher.getClass().getName());
        MappingStore ms = matcher.match(rootOld, rootNew);
        out.println("  匹配对数=" + ms.size()
                + "（旧版覆盖率 " + pct(ms.size(), count(rootOld))
                + "%，新版覆盖率 " + pct(ms.size(), count(rootNew)) + "%）");

        // 3) 编辑脚本
        EditScript script = new ChawatheScriptGenerator().computeActions(ms);
        out.println();
        out.println("=== 3. 编辑脚本 ===");
        Map<String, Integer> byKind = new LinkedHashMap<>();
        for (Action a : script) byKind.merge(a.getName(), 1, Integer::sum);
        out.println("  动作总数=" + script.size() + "  分类=" + byKind);

        // 4) 按方法名归并。分组键只用方法名：加行号会把同一个方法在新旧两侧拆成两组，
        //    用「方法名+参数个数」又会在"插入一个参数"时撞车（旧 recover/2 撞新 recover/2）。
        //    重载的区分放到附注里。附注的签名集合取自两版 AST 本身，而不是取自动作 —— 否则
        //    "该方法内部没有动作"会被误显示成"方法不存在"。
        Map<String, java.util.TreeSet<Integer>> sigOld = allMethodSignatures(rootOld, oldSrc);
        Map<String, java.util.TreeSet<Integer>> sigNew = allMethodSignatures(rootNew, newSrc);

        Map<String, List<Action>> byMethod = new LinkedHashMap<>();
        for (Action a : script) {
            Tree n = a.getNode();
            boolean isOld = belongsTo(n, rootOld);
            Tree m = enclosingMethod(n);
            String key = (m == null) ? "<文件级>" : methodName(m, isOld ? oldSrc : newSrc);
            byMethod.computeIfAbsent(key, k -> new ArrayList<>()).add(a);
        }

        List<Map.Entry<String, List<Action>>> entries = new ArrayList<>(byMethod.entrySet());
        entries.sort(Comparator.<Map.Entry<String, List<Action>>>comparingInt(e -> -e.getValue().size())
                .thenComparing(Map.Entry::getKey));

        out.println();
        out.println("=== 4. 按方法归并（这是 M1 想要的「变更方法集」）===");
        out.printf("  %-24s %6s  %-22s %s%n", "方法", "改动数", "参数个数(旧->新)", "动作构成");
        for (Map.Entry<String, List<Action>> e : entries) {
            Map<String, Integer> kinds = new LinkedHashMap<>();
            for (Action a : e.getValue()) kinds.merge(a.getName(), 1, Integer::sum);
            String ar = "";
            if (!"<文件级>".equals(e.getKey())) {
                ar = fmt(sigOld.get(e.getKey())) + " -> " + fmt(sigNew.get(e.getKey()));
            }
            out.printf("  %-24s %6d  %-22s %s%n", e.getKey(), e.getValue().size(), ar, kinds);
        }

        // 5) 逐条明细：没指定关注方法时全打印，指定了只打印这些方法（外加 <文件级>）
        out.println();
        out.println("=== 5. 逐条改动 ===");
        Set<String> hitFocus = new LinkedHashSet<>();
        boolean printedAny = false;
        for (Map.Entry<String, List<Action>> e : entries) {
            String key = e.getKey();
            boolean wanted = focus.isEmpty() || "<文件级>".equals(key);
            if (!wanted) {
                for (String f : focus) {
                    if (key.equals(f)) { wanted = true; hitFocus.add(f); }
                }
            }
            if (!wanted) continue;
            printedAny = true;
            out.println("  -- " + key + "（" + e.getValue().size() + " 处）--");
            for (Action a : e.getValue()) {
                Tree n = a.getNode();
                // 一侧的改动可能来自旧版也可能来自新版，只能逐条判断。
                boolean isOld = belongsTo(n, rootOld);
                Src s = isOld ? oldSrc : newSrc;
                StringBuilder sb = new StringBuilder();
                sb.append("     [").append(a.getName()).append("] ").append(n.getType().name);
                if (n.hasLabel() && !n.getLabel().isEmpty()) sb.append(" \"").append(n.getLabel()).append('"');
                sb.append("  @L").append(s.lineOf(n.getPos()));
                if ("update-node".equals(a.getName())) {
                    Tree mapped = isOld ? ms.getDstForSrc(n) : ms.getSrcForDst(n);
                    if (mapped != null) {
                        sb.append("   ").append(n.getLabel()).append("  ->  ").append(mapped.getLabel());
                    }
                }
                out.println(sb);
            }
        }
        if (!printedAny) out.println("  （没有可打印的改动）");
        for (String f : focus) {
            if (!hitFocus.contains(f)) out.println("  注意：没找到方法 " + f + " 的改动");
        }
    }

    /** n 是否属于 oldTree（沿 parent 走到根比对身份）。 */
    static boolean belongsTo(Tree n, Tree root) {
        Tree cur = n;
        while (cur.getParent() != null) cur = cur.getParent();
        return cur == root;
    }

    /** 向上找最近的方法/构造器/初始化块节点。 */
    static Tree enclosingMethod(Tree n) {
        Tree cur = n;
        while (cur != null) {
            String t = cur.getType().name;
            if ("MethodDeclaration".equals(t) || "ConstructorDeclaration".equals(t)
                    || "Initializer".equals(t) || "AnnotationTypeMemberDeclaration".equals(t)) {
                return cur;
            }
            cur = cur.getParent();
        }
        return null;
    }

    /** 方法的参数个数（JDT 的 MethodDeclaration 直接子节点里 SingleVariableDeclaration 的数目）。 */
    static int arity(Tree method) {
        int n = 0;
        for (Tree c : method.getChildren()) {
            if ("SingleVariableDeclaration".equals(c.getType().name)) n++;
        }
        return n;
    }

    static String fmt(java.util.TreeSet<Integer> s) {
        return (s == null || s.isEmpty()) ? "-" : s.toString();
    }

    /** 遍历整棵树，收集「方法名 -> 该名字出现的所有参数个数」，用来表达重载变化。 */
    static Map<String, java.util.TreeSet<Integer>> allMethodSignatures(Tree root, Src src) {
        Map<String, java.util.TreeSet<Integer>> res = new LinkedHashMap<>();
        Deque<Tree> st = new ArrayDeque<>();
        st.push(root);
        while (!st.isEmpty()) {
            Tree t = st.pop();
            if ("MethodDeclaration".equals(t.getType().name)
                    || "ConstructorDeclaration".equals(t.getType().name)) {
                res.computeIfAbsent(methodName(t, src), k -> new java.util.TreeSet<>()).add(arity(t));
            }
            for (Tree c : t.getChildren()) st.push(c);
        }
        return res;
    }

    /**
     * GumTree 的 JDT 访问器不给 MethodDeclaration 打 label。取名字要小心：
     * 方法节点的 pos 从 javadoc 开头算起，javadoc 里可能有 "{@link #recover(IOException)}"
     * 这种带括号的引用，所以「截到第一个 '(' 再取最后一个标识符」会抓错名字。
     * 可靠做法是取 MethodDeclaration 的直接子节点里第一个 SimpleName —— 那就是方法名
     * （返回类型是 PrimitiveType/SimpleType，参数在 SingleVariableDeclaration 里面）。
     */
    static String methodName(Tree method, Src src) {
        if (method.hasLabel() && !method.getLabel().isEmpty()) return method.getLabel();
        for (Tree c : method.getChildren()) {
            if ("SimpleName".equals(c.getType().name) && c.hasLabel() && !c.getLabel().isEmpty()) {
                return c.getLabel();
            }
        }
        return method.getType().name;
    }

    static int count(Tree root) {
        int n = 0;
        Deque<Tree> st = new ArrayDeque<>();
        st.push(root);
        while (!st.isEmpty()) {
            Tree t = st.pop();
            n++;
            for (Tree c : t.getChildren()) st.push(c);
        }
        return n;
    }

    static String pct(int a, int b) {
        return b == 0 ? "0" : String.format("%.1f", 100.0 * a / b);
    }
}
