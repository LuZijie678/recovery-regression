package cn.wu.m1.soot;

import com.google.gson.*;
import org.objectweb.asm.ClassReader;
import org.objectweb.asm.ClassVisitor;
import org.objectweb.asm.Label;
import org.objectweb.asm.Handle;
import org.objectweb.asm.Type;
import org.objectweb.asm.MethodVisitor;
import org.objectweb.asm.Opcodes;
import soot.*;
import soot.jimple.*;
import soot.options.Options;
import soot.tagkit.BytecodeOffsetTag;
import soot.toolkits.graph.ExceptionalUnitGraph;
import soot.toolkits.scalar.SimpleLocalDefs;
import soot.util.backend.ASMBackendUtils;

import java.io.File;
import java.nio.file.*;
import java.util.*;
import java.util.jar.JarFile;

/** Extract one side in a fresh JVM. Unit numbers in this intermediate file are method-local. */
public final class JimpleGraph {
    private static final Gson JSON = new GsonBuilder().disableHtmlEscaping().create();
    private final List<SootClass> owners = new ArrayList<>();
    private final List<Object> methods = new ArrayList<>();
    private final List<Object> diagnostics = new ArrayList<>();
    private final Map<String, Map<String, List<Integer>>> bytecodeCalls = new HashMap<>();
    private final Map<String, Integer> candidates = new HashMap<>();
    private final Map<String, Set<String>> virtualRefs = new TreeMap<>();
    private final List<String> expanded = new ArrayList<>();
    private record Factory(String caller, String signature, String target, int tag) {}
    private final Map<Factory, String> factories = new HashMap<>();
    private final Set<String> localMethods = new HashSet<>();

    private static String key(SootMethodRef ref) {
        return ref.getDeclaringClass().getName() + "#" + ref.getName() + ASMBackendUtils.toTypeDesc(ref);
    }

    private void note(String code, String subject, String message) {
        Map<String, Object> entry = new LinkedHashMap<>();
        entry.put("code", code);
        entry.put("subject", subject);
        entry.put("message", message);
        diagnostics.add(entry);
    }

    public static void main(String[] args) throws Exception {
        JsonObject req = new JsonParser().parse(Files.readString(Path.of(args[0]))).getAsJsonObject();
        JimpleGraph analysis = new JimpleGraph();
        analysis.run(req);
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("methods", analysis.methods);
        payload.put("expanded_owners", analysis.expanded);
        payload.put("diagnostics", analysis.diagnostics);
        try (var out = Files.newBufferedWriter(Path.of(args[1]))) {
            JSON.toJson(payload, out);
        }
    }

    private void run(JsonObject req) throws Exception {
        String jar = req.get("jar").getAsString();
        if (req.has("local_methods")) {
            req.getAsJsonArray("local_methods").forEach(key -> localMethods.add(key.getAsString()));
        }
        List<String> cp = new ArrayList<>(List.of(jar));
        req.getAsJsonArray("classpath").forEach(p -> cp.add(p.getAsString()));
        G.reset();
        Options opt = Options.v();
        opt.set_prepend_classpath(true);
        opt.set_soot_classpath(String.join(File.pathSeparator, cp));
        opt.set_src_prec(Options.src_prec_class);
        opt.set_allow_phantom_refs(true);
        opt.set_keep_line_number(true);
        opt.set_keep_offset(true);
        // Keep the actual bootstrap handle instead of Soot's generated factory stub.
        opt.setPhaseOption("jb", "model-lambdametafactory:false");
        // Preserve assignments that would disappear under local constant/copy folding.
        for (String phase : List.of("jb.sils", "jb.a", "jb.cp", "jb.dae", "jb.cp-ule", "jb.ule"))
            opt.setPhaseOption(phase, "enabled:false");
        try (JarFile archive = new JarFile(jar)) {
            Set<String> roots = new TreeSet<>();
            req.getAsJsonArray("owners").forEach(item -> roots.add(item.getAsString()));
            int limit = req.has("owner_limit") ? req.get("owner_limit").getAsInt() : 0;
            for (String name : roots) {
                if (archive.getEntry(name.replace('.', '/') + ".class") == null) {
                    note("CLASS_NOT_IN_ARTIFACT", name, "Requested owner has no class file in this JAR.");
                } else {
                    loadOwner(archive, name);
                }
            }
            // Snapshot once: newly discovered helpers cannot recursively expand the scope.
            if (limit > 0) findFinalTargets(archive, roots);
            else candidates.clear();
            candidates.keySet().removeAll(roots);
            List<String> extra = candidates.keySet().stream()
                    .sorted(Comparator.<String>comparingInt(candidates::get).thenComparing(Comparator.naturalOrder()))
                    .toList();
            for (String name : extra) {
                if (archive.getEntry(name.replace('.', '/') + ".class") == null) continue;
                if (expanded.size() == limit) {
                    note("OWNER_LIMIT", name, "Additional same-JAR owner limit reached.");
                    break;
                }
                if (loadOwner(archive, name)) expanded.add(name);
            }
        }
        Scene.v().loadNecessaryClasses();
        for (SootClass owner : owners) {
            for (SootMethod m : new ArrayList<>(owner.getMethods())) {
                if (!m.isConcrete()) continue;
                try {
                    methods.add(method(m));
                } catch (RuntimeException e) {
                    note("GRAPH_UNAVAILABLE", key(m.makeRef()), e.toString());
                }
            }
        }
    }

    // An invokevirtual can also be direct when its target method or class is final.
    private void findFinalTargets(JarFile archive, Set<String> roots) throws java.io.IOException {
        for (var ref : virtualRefs.entrySet()) {
            String owner = ref.getKey();
            if (roots.contains(owner) || candidates.containsKey(owner)) continue;
            var entry = archive.getEntry(owner.replace('.', '/') + ".class");
            if (entry == null) continue;
            try (var stream = archive.getInputStream(entry)) {
                ClassReader reader = new ClassReader(stream);
                reader.accept(new ClassVisitor(Opcodes.ASM9) {
                    @Override public MethodVisitor visitMethod(int access, String name, String desc,
                                                               String signature, String[] exceptions) {
                        if (ref.getValue().contains(name + desc)
                                && ((reader.getAccess() | access) & Opcodes.ACC_FINAL) != 0)
                            candidates.put(owner, 2);
                        return null;
                    }
                }, ClassReader.SKIP_CODE | ClassReader.SKIP_DEBUG | ClassReader.SKIP_FRAMES);
            }
        }
    }

    private boolean loadOwner(JarFile archive, String name) throws java.io.IOException {
        var entry = archive.getEntry(name.replace('.', '/') + ".class");
        if (entry == null) return false;
        SootClass owner = Scene.v().loadClassAndSupport(name);
        if (owner.isPhantom()) {
            note("GRAPH_UNAVAILABLE", name, "Phantom owner.");
            return false;
        }
        owner.setApplicationClass();
        owners.add(owner);
        try (var stream = archive.getInputStream(entry)) {
            readBytecodeCalls(name, new ClassReader(stream));
        }
        return true;
    }

    private void readBytecodeCalls(String owner, ClassReader reader) {
        reader.accept(new ClassVisitor(Opcodes.ASM9) {
            @Override public MethodVisitor visitMethod(int access, String name, String descriptor,
                                                       String signature, String[] exceptions) {
                var calls = new HashMap<String, List<Integer>>();
                bytecodeCalls.put(owner + "#" + name + descriptor, calls);
                return new MethodVisitor(Opcodes.ASM9) {
                    private int line;
                    @Override public void visitLineNumber(int value, Label start) { line = value; }
                    @Override public void visitMethodInsn(int opcode, String targetOwner, String targetName,
                                                          String targetDescriptor, boolean isInterface) {
                        String binary = targetOwner.replace('/', '.');
                        if (targetDescriptor.startsWith("()") && !targetDescriptor.endsWith("V")) {
                            candidates.merge(binary, targetDescriptor.equals("()Z") ? 1 : 2, Math::min);
                        } else if (opcode == Opcodes.INVOKESTATIC || opcode == Opcodes.INVOKESPECIAL) {
                            candidates.merge(binary, 2, Math::min);
                        } else if (opcode == Opcodes.INVOKEVIRTUAL) {
                            virtualRefs.computeIfAbsent(binary, ignored -> new HashSet<>()).add(targetName + targetDescriptor);
                        }
                        String target = binary + "#" + targetName + targetDescriptor;
                        calls.computeIfAbsent(target, ignored -> new ArrayList<>()).add(line);
                    }
                    @Override public void visitInvokeDynamicInsn(String sam, String desc, Handle bootstrap,
                                                                  Object... args) {
                        if (!bootstrap.getOwner().equals("java/lang/invoke/LambdaMetafactory")
                                || !Set.of("metafactory", "altMetafactory").contains(bootstrap.getName())
                                || args.length < 3 || !(args[0] instanceof Type erased)
                                || !(args[1] instanceof Handle impl)) return;
                        String targetOwner = impl.getOwner().replace('/', '.');
                        candidates.put(targetOwner, 0);
                        String target = targetOwner + "#" + impl.getName() + impl.getDesc();
                        Factory factory = new Factory(owner + "#" + name + descriptor, sam + desc, target, impl.getTag());
                        factories.put(factory, Type.getReturnType(desc).getClassName() + "#" + sam + erased.getDescriptor());
                    }
                };
            }
        }, ClassReader.SKIP_FRAMES);
    }

    private static void localWrite(Map<String,Object> node, Local local, AssignStmt write,
                                   ExceptionalUnitGraph cfg, SimpleLocalDefs defs) {
        Value value = write.getRightOp();
        if (value instanceof Local temp) {
            // A copy must follow its producer on every incoming path.
            List<Unit> predecessors = cfg.getPredsOf(write);
            if (predecessors.size() != 1) return;
            Unit previous = predecessors.get(0);
            List<Unit> reaching = defs.getDefsOfAt(temp, write);
            if (reaching.size() != 1) return;
            Unit origin = reaching.get(0);
            if (previous instanceof InvokeStmt call && call.getInvokeExpr() instanceof SpecialInvokeExpr init
                    && init.getBase() == temp && init.getMethodRef().getName().equals("<init>")
                    && origin instanceof AssignStmt allocation && allocation.getRightOp() instanceof NewExpr created
                    && created.getBaseType().equals(init.getMethodRef().getDeclaringClass().getType())) {
                node.put("constructor", key(init.getMethodRef()));
                node.put("allocation_line", origin.getJavaSourceStartLineNumber());
                node.put("local_definition", local.getName());
                return;
            }
            if (origin != previous || !(origin instanceof AssignStmt assignment)
                    || origin.getJavaSourceStartLineNumber() != write.getJavaSourceStartLineNumber()) return;
            value = assignment.getRightOp();
        }
        if (value instanceof StringConstant literal) node.put("string_constant", literal.value);
        else if (value instanceof NullConstant) node.put("null_constant", true);
        else return;
        node.put("local_definition", local.getName());
    }

    private Map<String,Object> method(SootMethod m) {
        String methodKey = key(m.makeRef());
        Body body = m.retrieveActiveBody();
        ExceptionalUnitGraph cfg = new ExceptionalUnitGraph(body);
        SimpleLocalDefs defs = new SimpleLocalDefs(cfg);
        List<Unit> units = new ArrayList<>();
        Map<Unit,Integer> index = new IdentityHashMap<>();
        for (Unit u : body.getUnits()) {
            index.put(u, units.size());
            units.add(u);
        }
        Map<String, Integer> invocationCounts = new HashMap<>();
        for (Unit unit : units) {
            if (unit instanceof Stmt statement && statement.containsInvokeExpr()) {
                invocationCounts.merge(key(statement.getInvokeExpr().getMethodRef()), 1, Integer::sum);
            }
        }
        List<Object> nodes = new ArrayList<>();
        List<Object> branches = new ArrayList<>();
        Set<List<Object>> edges = new LinkedHashSet<>();
        var ambient = soot.toolkits.exceptions.UnitThrowAnalysis.v().mightThrow(Jimple.v().newNopStmt());
        for (int i = 0; i < units.size(); i++) {
            Stmt s = (Stmt)units.get(i);
            Map<String,Object> n = new LinkedHashMap<>();
            nodes.add(n);
            n.put("text", s.toString());
            int line = s.getJavaSourceStartLineNumber();
            if (line > 0) n.put("line", line);
            if (s.getTag(BytecodeOffsetTag.NAME) instanceof BytecodeOffsetTag t)
                n.put("bytecode_offset", t.getBytecodeOffset());
            n.put("kind", kind(s));
            if (s instanceof IdentityStmt id) {
                if (id.getRightOp() instanceof ParameterRef p) n.put("formal", p.getIndex());
                if (id.getRightOp() instanceof ThisRef) n.put("formal", -1);
            }
            if (s.containsInvokeExpr()) {
                n.put("invoke", call(s.getInvokeExpr(), s, m, defs, index));
                List<Integer> nullArguments = new ArrayList<>();
                for (int arg = 0; arg < s.getInvokeExpr().getArgCount(); arg++) {
                    if (s.getInvokeExpr().getArg(arg) instanceof NullConstant) nullArguments.add(arg);
                }
                if (!nullArguments.isEmpty()) n.put("null_arguments", nullArguments);
                String target = key(s.getInvokeExpr().getMethodRef());
                var lines = bytecodeCalls.getOrDefault(methodKey, Map.of()).getOrDefault(target, List.of());
                if (invocationCounts.get(target) == 1 && lines.size() == 1 && lines.get(0) > 0 && lines.get(0) != line) {
                    n.put("bytecode_call_line", lines.get(0));
                }
            }
            if (localMethods.contains(methodKey) && s instanceof AssignStmt assignment
                    && assignment.getLeftOp() instanceof Local local) {
                Value rhs = assignment.getRightOp();
                if (rhs instanceof FieldRef || s.containsInvokeExpr()) {
                    n.put("local_definition", local.getName());
                } else {
                    localWrite(n, local, assignment, cfg, defs);
                }
            }
            if (s instanceof IfStmt branch) {
                if (branch.getCondition() instanceof ConditionExpr condition
                        && condition.getOp1() instanceof NullConstant && condition.getOp2() instanceof NullConstant)
                    n.put("null_comparison", true);
                branches.add(List.of(i, index.get(branch.getTarget()), "TRUE"));
                Unit next = body.getUnits().getSuccOf(s);
                if (next != null) branches.add(List.of(i, index.get(next), "FALSE"));
            } else if (s instanceof SwitchStmt branch) {
                for (int k = 0; k < branch.getTargets().size(); k++) {
                    int value = branch instanceof TableSwitchStmt table ? table.getLowIndex() + k
                            : ((LookupSwitchStmt)branch).getLookupValue(k);
                    branches.add(List.of(i, index.get(branch.getTarget(k)), Integer.toString(value)));
                }
                branches.add(List.of(i, index.get(branch.getDefaultTarget()), "DEFAULT"));
            }
            for (Unit t : cfg.getUnexceptionalSuccsOf(s)) {
                boolean target = s.getUnitBoxes().stream().anyMatch(b -> b.getUnit() == t);
                String type = (s instanceof IfStmt || target) ? "BRANCH" : "NORMAL";
                edges.add(List.of(i, index.get(t), type));
            }
            for (Unit t : cfg.getExceptionalSuccsOf(s))
                edges.add(List.of(i, index.get(t), "EXCEPTION"));
            for (var dest : cfg.getExceptionDests(s)) {
                if (dest.getTrap() != null && !dest.getThrowables().isEmpty())
                    edges.add(List.of(i, index.get(dest.getHandlerNode()), "CAUGHT_VALUE"));
                if (dest.getTrap() == null && !dest.getThrowables().isEmpty() && !dest.getThrowables().equals(ambient))
                    n.put("escapes", true);
            }
            for (ValueBox box : s.getUseBoxes()) {
                if (box.getValue() instanceof Local local)
                    for (Unit d : defs.getDefsOfAt(local, s)) edges.add(List.of(index.get(d), i, "DATA_LOCAL"));
            }
            heapKeys(n, "reads", s.getUseBoxes());
            heapKeys(n, "writes", s.getDefBoxes());
        }
        List<Object> traps = new ArrayList<>();
        for (Trap t : body.getTraps())
            traps.add(List.of(index.get(t.getBeginUnit()), index.get(t.getEndUnit()),
                    index.get(t.getHandlerUnit()), t.getException().getName()));
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("method", key(m.makeRef()));
        result.put("units", nodes);
        result.put("edges", edges);
        result.put("traps", traps);
        result.put("branches", branches);
        return result;
    }

    private static void heapKeys(Map<String,Object> n, String key, List<ValueBox> boxes) {
        Set<String> keys = new TreeSet<>();
        for (ValueBox box : boxes) {
            Value v = box.getValue();
            if (v instanceof FieldRef f) keys.add(f.getFieldRef().getSignature());
            if (v instanceof ArrayRef) keys.add("[]");
        }
        if (!keys.isEmpty()) n.put(key, keys);
    }

    private static String kind(Stmt s) {
        if (s instanceof IfStmt || s instanceof SwitchStmt) return "GUARD";
        if (s instanceof ThrowStmt) return "THROW";
        if (s instanceof ReturnStmt || s instanceof ReturnVoidStmt) return "RETURN";
        if (s.containsInvokeExpr()) return "CALL";
        return "UNIT";
    }

    private Factory factory(InvokeExpr invoke, SootMethod caller) {
        if (!(invoke instanceof DynamicInvokeExpr dyn) || dyn.getBootstrapArgCount() < 2
                || !dyn.getBootstrapMethodRef().getDeclaringClass().getName().equals("java.lang.invoke.LambdaMetafactory")
                || !(dyn.getBootstrapArg(1) instanceof MethodHandle handle) || !handle.isMethodRef()) return null;
        SootMethodRef ref = dyn.getMethodRef();
        Factory id = new Factory(key(caller.makeRef()), ref.getName() + ASMBackendUtils.toTypeDesc(ref),
                key(handle.getMethodRef()), handle.getKind());
        return factories.containsKey(id) ? id : null;
    }

    // Follow only single reaching definitions. A merge, field or escaping value is ambiguous.
    private Stmt factorySite(InstanceInvokeExpr invoke, Stmt site, SootMethod caller, SimpleLocalDefs defs) {
        Value base = invoke.getBase();
        Set<Unit> seen = new HashSet<>();
        while (base instanceof Local local && seen.add(site)) {
            List<Unit> origins = defs.getDefsOfAt(local, site);
            if (origins.size() != 1 || !(origins.get(0) instanceof AssignStmt assignment)) return null;
            if (assignment.getRightOp() instanceof DynamicInvokeExpr dyn) {
                Factory id = factory(dyn, caller);
                return id != null && key(invoke.getMethodRef()).equals(factories.get(id)) ? assignment : null;
            }
            base = assignment.getRightOp();
            if (base instanceof CastExpr cast) base = cast.getOp();
            site = assignment;
        }
        return null;
    }

    private List<Integer> origins(Value value, Stmt site, SimpleLocalDefs defs, Map<Unit,Integer> index) {
        return value instanceof Local local
                ? defs.getDefsOfAt(local, site).stream().map(index::get).toList() : List.of();
    }

    private Map<String,Object> call(InvokeExpr invoke, Stmt site, SootMethod caller, SimpleLocalDefs defs,
                                    Map<Unit,Integer> index) {
        SootMethodRef ref = invoke.getMethodRef();
        Map<String,Object> call = new LinkedHashMap<>();
        call.put("declared", key(ref));
        Factory id = factory(invoke, caller);
        if (id != null) {
            call.put("lambda_target", id.target());
            call.put("sam", factories.get(id));
            call.put("handle_kind", id.tag());
        }
        Stmt origin = invoke instanceof InstanceInvokeExpr instance ? factorySite(instance, site, caller, defs) : null;
        Set<String> targets = new TreeSet<>();
        String resolution;
        try {
            SootMethod decl = invoke instanceof DynamicInvokeExpr ? null : ref.tryResolve();
            if (id != null) {
                resolution = "LAMBDA_FACTORY";
            } else if (origin != null) {
                DynamicInvokeExpr dyn = (DynamicInvokeExpr) origin.getInvokeExpr();
                Factory impl = factory(dyn, caller);
                targets.add(impl.target());
                call.put("lambda_factory", index.get(origin));
                // Virtual method references can dispatch to an override.
                resolution = impl.tag() == Opcodes.H_INVOKEVIRTUAL || impl.tag() == Opcodes.H_INVOKEINTERFACE
                        ? "SCOPED_VIRTUAL" : "DIRECT";
            } else if (decl == null || decl.isPhantom()) {
                resolution = "UNRESOLVED";
            } else if (invoke instanceof StaticInvokeExpr || invoke instanceof SpecialInvokeExpr
                    || decl.isFinal() || decl.isPrivate() || ref.getDeclaringClass().isFinal()) {
                SootMethod target = invoke instanceof SpecialInvokeExpr
                        ? Scene.v().getOrMakeFastHierarchy().resolveSpecialDispatch(decl, caller) : decl;
                if (target != null && target.isConcrete()) targets.add(key(target.makeRef()));
                resolution = "DIRECT";
            } else {
                FastHierarchy hierarchy = Scene.v().getOrMakeFastHierarchy();
                for (SootClass receiver : owners) {
                    if (!receiver.isConcrete() || !hierarchy.canStoreClass(receiver, ref.getDeclaringClass())) continue;
                    SootMethod t = hierarchy.resolveConcreteDispatch(receiver, ref);
                    if (t != null && t.isConcrete()) targets.add(key(t.makeRef()));
                }
                resolution = "SCOPED_VIRTUAL";
            }
        } catch (RuntimeException e) {
            resolution = "UNRESOLVED";
            call.put("detail", e.toString());
        }
        call.put("resolution", resolution);
        call.put("targets", targets);
        Map<Integer,List<Integer>> actuals = new TreeMap<>();
        if (origin != null) {
            DynamicInvokeExpr dyn = (DynamicInvokeExpr) origin.getInvokeExpr();
            int tag = factory(dyn, caller).tag();
            int parameter = tag == Opcodes.H_INVOKESTATIC || tag == Opcodes.H_NEWINVOKESPECIAL ? 0 : -1;
            for (Value capture : dyn.getArgs()) actuals.put(parameter++, origins(capture, origin, defs, index));
            for (Value arg : invoke.getArgs()) actuals.put(parameter++, origins(arg, site, defs, index));
        } else {
            for (int i = invoke instanceof InstanceInvokeExpr ? -1 : 0; i < invoke.getArgCount(); i++) {
                Value v = i == -1 ? ((InstanceInvokeExpr)invoke).getBase() : invoke.getArg(i);
                actuals.put(i, origins(v, site, defs, index));
            }
        }
        call.put("actual_defs", actuals);
        return call;
    }
}
