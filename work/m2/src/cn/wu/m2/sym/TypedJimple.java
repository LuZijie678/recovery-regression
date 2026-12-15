package cn.wu.m2.sym;

import com.google.gson.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import soot.*;
import soot.jimple.*;
import soot.options.Options;

/** Isolated Soot frontend. A JVM sees exactly one version of the target classes. */
@SuppressWarnings("deprecation")
public final class TypedJimple {
    private static final Gson JSON = new GsonBuilder().disableHtmlEscaping().create();
    private final IdentityHashMap<Unit, Integer> pc = new IdentityHashMap<>();

    private static Map<String,Object> obj(Object... pairs) {
        Map<String,Object> out = new LinkedHashMap<>();
        for (int i=0; i<pairs.length; i+=2) out.put((String)pairs[i], pairs[i+1]);
        return out;
    }

    private static String desc(Type t) {
        if (t instanceof ArrayType a) return "[".repeat(a.numDimensions) + desc(a.baseType);
        if (t instanceof RefType r) return "L" + r.getClassName().replace('.', '/') + ";";
        return switch(t.toString()) {
            case "void" -> "V"; case "boolean" -> "Z"; case "byte" -> "B";
            case "char" -> "C"; case "short" -> "S"; case "int" -> "I";
            case "long" -> "J"; case "float" -> "F"; case "double" -> "D";
            default -> throw new IllegalArgumentException("unsupported JVM descriptor");
        };
    }

    private static String key(SootMethodRef m) {
        StringBuilder s = new StringBuilder(m.getDeclaringClass().getName())
            .append('#').append(m.getName()).append('(');
        for (Type t : m.getParameterTypes()) s.append(desc(t));
        return s.append(')').append(desc(m.getReturnType())).toString();
    }

    private Map<String,Object> value(Value v) {
        Map<String,Object> out;
        if (v instanceof Local x) out = obj("k","local","name",x.getName());
        else if (v instanceof ParameterRef x) out = obj("k","param","index",x.getIndex());
        else if (v instanceof ThisRef) out = obj("k","this");
        else if (v instanceof CaughtExceptionRef) out = obj("k","caught");
        else if (v instanceof IntConstant x) out = obj("k","const","value",x.value);
        else if (v instanceof LongConstant x) out = obj("k","const","value",x.value);
        else if (v instanceof StringConstant x) out = obj("k","const","value",x.value);
        else if (v instanceof NullConstant) out = obj("k","null");
        else if (v instanceof NewExpr x) out = obj("k","new","class",x.getBaseType().getClassName());
        else if (v instanceof InstanceOfExpr x)
            out = obj("k","instanceof","arg",value(x.getOp()),"target",x.getCheckType().toString());
        else if (v instanceof CastExpr x) out = obj("k","cast","arg",value(x.getOp()));
        else if (v instanceof NegExpr x) out = obj("k","neg","arg",value(x.getOp()));
        else if (v instanceof LengthExpr x) out = obj("k","length","arg",value(x.getOp()));
        else if (v instanceof ArrayRef x) out = obj("k","array","base",value(x.getBase()),"index",value(x.getIndex()));
        else if (v instanceof BinopExpr x)
            out = obj("k","bin","op",x.getSymbol().trim(),"a",value(x.getOp1()),"b",value(x.getOp2()));
        else if (v instanceof FieldRef x) {
            out = obj("k","field","owner",x.getFieldRef().declaringClass().getName(),
                      "name",x.getFieldRef().name(),"signature",x.getFieldRef().getSignature());
            if (x instanceof InstanceFieldRef f) out.put("base",value(f.getBase()));
        } else if (v instanceof InvokeExpr x) {
            out = obj("k","invoke","method",key(x.getMethodRef()),
                      "direct", x instanceof StaticInvokeExpr || x instanceof SpecialInvokeExpr,
                      "args", x.getArgs().stream().map(this::value).toList());
            if (x instanceof InstanceInvokeExpr f) out.put("base",value(f.getBase()));
        } else out = obj("k","unsupported","kind",v.getClass().getSimpleName());
        out.put("type",v.getType().toString());
        return out;
    }

    private Map<String,Object> step(Unit u) {
        Map<String,Object> r;
        if (u instanceof DefinitionStmt x)
            r = obj("op","assign","lhs",value(x.getLeftOp()),"rhs",value(x.getRightOp()));
        else if (u instanceof InvokeStmt x) r = obj("op","invoke","rhs",value(x.getInvokeExpr()));
        else if (u instanceof IfStmt x) r = obj("op","if","arg",value(x.getCondition()),"target",pc.get(x.getTarget()));
        else if (u instanceof GotoStmt x) r = obj("op","goto","target",pc.get(x.getTarget()));
        else if (u instanceof ReturnStmt x) r = obj("op","return","arg",value(x.getOp()));
        else if (u instanceof ReturnVoidStmt) r = obj("op","return");
        else if (u instanceof ThrowStmt x) r = obj("op","throw","arg",value(x.getOp()));
        else if (u instanceof SwitchStmt x) {
            Map<String,Integer> cases = new LinkedHashMap<>();
            for (int i=0; i<x.getTargets().size(); ++i) {
                int k = x instanceof LookupSwitchStmt l ? l.getLookupValue(i) : ((TableSwitchStmt)x).getLowIndex()+i;
                cases.put(Integer.toString(k),pc.get(x.getTarget(i)));
            }
            r = obj("op","switch","arg",value(x.getKey()),"cases",cases,"default",pc.get(x.getDefaultTarget()));
        } else if (u instanceof NopStmt) r = obj("op","nop");
        else r = obj("op","unsupported","kind",u.getClass().getSimpleName());
        r.put("line",u.getJavaSourceStartLineNumber());
        r.put("text",u.toString()); // identity check only, never parse text for semantics
        return r;
    }

    private Map<String,Object> method(SootMethod m) {
        Body b = m.retrieveActiveBody();
        pc.clear();
        for (Unit u : b.getUnits()) pc.put(u,pc.size());
        List<Object> steps = new ArrayList<>(), traps = new ArrayList<>();
        for (Unit u : b.getUnits()) steps.add(step(u));
        for (Trap t : b.getTraps())
            traps.add(obj("begin",pc.get(t.getBeginUnit()),"end",pc.get(t.getEndUnit()),
                          "handler",pc.get(t.getHandlerUnit()),"type",t.getException().getName()));
        return obj("units",steps,"traps",traps,"result",m.getReturnType().toString(),
                   "closed",m.isFinal() || m.isPrivate() || m.isStatic() || m.getDeclaringClass().isFinal());
    }

    public static void main(String[] args) throws Exception {
        JsonObject request = new JsonParser().parse(Files.readString(Path.of(args[0]))).getAsJsonObject();
        Options o = Options.v();
        o.set_prepend_classpath(true);
        o.set_soot_classpath(request.get("classpath").getAsString());
        o.set_src_prec(Options.src_prec_class);
        o.set_allow_phantom_refs(true);
        o.set_keep_line_number(true);
        o.set_keep_offset(true);
        // Same Jimple phase settings as the frozen M1 graph builder.
        o.setPhaseOption("jb","model-lambdametafactory:false");
        for (String p : List.of("jb.sils","jb.a","jb.cp","jb.dae","jb.cp-ule","jb.ule"))
            o.setPhaseOption(p,"enabled:false");
        Set<String> requested = new TreeSet<>(), owners = new TreeSet<>();
        for (JsonElement e : request.getAsJsonArray("methods")) {
            String name = e.getAsString();
            requested.add(name);
            owners.add(name.substring(0,name.indexOf('#')));
        }
        List<SootClass> classes = new ArrayList<>();
        Map<String,Object> methods = new TreeMap<>();
        for (String owner : owners) {
            SootClass c = Scene.v().loadClassAndSupport(owner);
            if (!c.isPhantom()) { c.setApplicationClass(); classes.add(c); }
        }
        Scene.v().loadNecessaryClasses();
        TypedJimple exporter = new TypedJimple();
        for (SootClass c : classes) for (SootMethod m : new ArrayList<>(c.getMethods())) {
            String id = key(m.makeRef());
            if (!requested.contains(id) || !m.isConcrete()) continue;
            try { methods.put(id,exporter.method(m)); }
            catch (RuntimeException ex) { methods.put(id,obj("error",ex.getClass().getSimpleName())); }
        }
        try (Writer out = Files.newBufferedWriter(Path.of(args[1]),StandardCharsets.UTF_8)) {
            JSON.toJson(methods,out);
        }
    }
}
