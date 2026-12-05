package cn.wu.m1.gt;

import com.github.gumtreediff.gen.jdt.JdtTreeGenerator;
import com.github.gumtreediff.tree.Tree;
import com.google.gson.JsonObject;
import org.eclipse.jdt.core.JavaCore;
import org.eclipse.jdt.core.compiler.IProblem;
import org.eclipse.jdt.core.dom.*;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;

final class JavaSource {
    record Location(String path, String binary_class_name, String method_name,
                    String method_descriptor, Integer line, Integer column) {}

    static final class SourceSyntaxException extends IOException {
        final int line;

        SourceSyntaxException(String message, int line) {
            super(message);
            this.line = line;
        }
    }

    private record Initialization(ASTNode code, ASTNode owner, boolean staticCode) {}

    final String path;
    final String text;
    final CompilationUnit unit;
    final Tree root;
    final Map<Tree, MethodDeclaration> methods = new LinkedHashMap<>();
    final Map<Tree, FieldDeclaration> fields = new LinkedHashMap<>();
    final Map<Tree, ASTNode> owners = new IdentityHashMap<>();
    final Map<Tree, Statement> statements = new LinkedHashMap<>();
    final List<ASTNode> types = new ArrayList<>();
    final List<MethodDeclaration> declarations = new ArrayList<>();
    private final List<Initialization> initializations = new ArrayList<>();

    @SuppressWarnings("deprecation") // Match GumTree 3's JDT frontend grammar and offsets.
    JavaSource(JsonObject side, String path) throws IOException {
        this.path = path;
        Path file = Path.of(side.get("root").getAsString()).resolve(path);
        text = Files.readString(file);
        ASTParser parser = ASTParser.newParser(AST.JLS14);
        Map<String, String> options = JavaCore.getOptions();
        JavaCore.setComplianceOptions(JavaCore.VERSION_14, options);
        options.put(JavaCore.COMPILER_DOC_COMMENT_SUPPORT, JavaCore.ENABLED);
        parser.setCompilerOptions(options);
        String[] sources = strings(side, "source_roots");
        String[] encodings = new String[sources.length];
        Arrays.fill(encodings, "UTF-8");
        parser.setEnvironment(strings(side, "classpath"), sources, encodings, true);
        String unitName = path;
        int bestRoot = -1;
        for (String source : sources) {
            Path sourceRoot = Path.of(source);
            if (file.startsWith(sourceRoot) && sourceRoot.getNameCount() > bestRoot) {
                unitName = sourceRoot.relativize(file).toString().replace('\\', '/');
                bestRoot = sourceRoot.getNameCount();
            }
        }
        parser.setUnitName(unitName);
        parser.setSource(text.toCharArray());
        parser.setResolveBindings(true);
        parser.setBindingsRecovery(true);
        unit = (CompilationUnit) parser.createAST(null);
        for (IProblem problem : unit.getProblems()) {
            int id = problem.getID();
            if (problem.isError() && ((id & (IProblem.Syntax | IProblem.PreviewRelated)) != 0
                    || id == IProblem.FeatureNotSupported)) {
                throw new SourceSyntaxException(problem.getMessage(), problem.getSourceLineNumber());
            }
        }
        root = new JdtTreeGenerator().generateFrom().string(text).getRoot();

        Map<NodeKey, ASTNode> nodes = new HashMap<>();
        List<ASTNode> malformed = new ArrayList<>();
        unit.accept(new ASTVisitor() {
            @Override public void preVisit(ASTNode node) {
                if ((node.getFlags() & ASTNode.MALFORMED) != 0) malformed.add(node);
                if (node instanceof AbstractTypeDeclaration || node instanceof AnonymousClassDeclaration) {
                    types.add(node);
                }
                if (node instanceof MethodDeclaration method) declarations.add(method);
                if (node instanceof Initializer init) {
                    initializations.add(new Initialization(init.getBody(), declaringType(init), Modifier.isStatic(init.getModifiers())));
                }
                if (node instanceof VariableDeclarationFragment variable && variable.getParent() instanceof FieldDeclaration field
                        && variable.getInitializer() != null) {
                    IVariableBinding binding = variable.resolveBinding();
                    ASTNode owner = declaringType(field);
                    boolean staticField = Modifier.isStatic(field.getModifiers()) || owner instanceof TypeDeclaration type && type.isInterface();
                    // ConstantValue fields are initialized without a JVM instruction at this source location.
                    if (!staticField || !Modifier.isFinal(field.getModifiers()) && !(owner instanceof TypeDeclaration type && type.isInterface())
                            || binding != null && binding.getConstantValue() == null) {
                        initializations.add(new Initialization(variable.getInitializer(), owner, staticField));
                    }
                }
                if (node instanceof MethodDeclaration || node instanceof FieldDeclaration || node instanceof Statement || types.contains(node)) {
                    nodes.put(new NodeKey(node.getClass().getSimpleName(), node.getStartPosition(), node.getLength()), node);
                }
            }
        });
        if (!malformed.isEmpty()) {
            throw new SourceSyntaxException("JDT recovered a malformed syntax tree.",
                    unit.getLineNumber(malformed.get(0).getStartPosition()));
        }
        List<Tree> comments = new ArrayList<>();
        for (Tree node : root.preOrder()) {
            if (node.getType().name.equals("Javadoc")) comments.add(node);
            ASTNode candidate = nodes.get(new NodeKey(node.getType().name, node.getPos(), node.getLength()));
            if (candidate instanceof MethodDeclaration method) methods.put(node, method);
            if (candidate instanceof FieldDeclaration field) fields.put(node, field);
            if (candidate instanceof AbstractTypeDeclaration || candidate instanceof AnonymousClassDeclaration) {
                owners.put(node, candidate);
            }
            if (candidate instanceof Statement statement && !(candidate instanceof Block)) {
                statements.put(node, statement);
            }
        }
        for (Tree comment : comments) {
            comment.getParent().getChildren().remove(comment);
            comment.setParent(null);
        }
    }

    private record NodeKey(String type, int position, int length) {}

    Map<String, Object> declarationTarget(Tree node) {
        if (node == null) return null;
        if (methods.containsKey(node) || node.getType().name.equals("Modifier") && methods.containsKey(node.getParent())) {
            return Map.of("basis", "METHOD_ENTRY");
        }
        FieldDeclaration field = fields.get(node);
        if (field == null || binaryName(declaringType(field)) == null) return null;
        List<String> signatures = new ArrayList<>();
        for (Object item : field.fragments()) {
            IVariableBinding binding = ((VariableDeclarationFragment) item).resolveBinding();
            if (binding == null || binding.isRecovered() || binding.getDeclaringClass() == null) return null;
            ITypeBinding type = binding.getType().getErasure();
            ITypeBinding base = type.isArray() ? type.getElementType() : type;
            String name = base.isPrimitive() ? base.getName() : base.getBinaryName();
            String owner = binding.getDeclaringClass().getBinaryName();
            if (typeDescriptor(type) == null || name == null || owner == null) return null;
            signatures.add("<" + owner + ": " + name + "[]".repeat(type.getDimensions()) + " " + binding.getName() + ">");
        }
        return Map.of("basis", "FIELD_ACCESS", "fields", signatures);
    }

    private static String[] strings(JsonObject side, String key) {
        var values = side.getAsJsonArray(key);
        String[] result = new String[values.size()];
        for (int i = 0; i < result.length; i++) result[i] = values.get(i).getAsString();
        return result;
    }

    Tree methodOf(Tree node) {
        for (Tree current = node; current != null; current = current.getParent()) {
            if (methods.containsKey(current)) return current;
            if (owners.containsKey(current)) return null;
        }
        return null;
    }

    Tree ownerOf(Tree node) {
        for (Tree current = node; current != null; current = current.getParent()) {
            if (owners.containsKey(current)) return current;
        }
        return null;
    }

    Tree formalOf(Tree node) {
        for (Tree current = node; current != null; current = current.getParent()) {
            if (methods.containsKey(current.getParent())) {
                return current.getType().name.equals("SingleVariableDeclaration") ? current : null;
            }
        }
        return null;
    }

    Integer formalIndex(Tree formal) {
        if (formal == null) return null;
        MethodDeclaration method = methods.get(formal.getParent());
        int implicit = 0;
        if (method.isConstructor()) {
            IMethodBinding binding = method.resolveBinding();
            ITypeBinding owner = binding == null ? null : binding.getDeclaringClass();
            if (owner == null) return null;
            if (owner.isEnum()) implicit = 2;
            else if (owner.isMember() && !Modifier.isStatic(owner.getModifiers())) implicit = 1;
        }
        var parameters = method.parameters();
        for (int i = 0; i < parameters.size(); i++) {
            if (((SingleVariableDeclaration) parameters.get(i)).getStartPosition() == formal.getPos()) return implicit + i;
        }
        return null;
    }

    Location at(Tree node) {
        ASTNode owner = owners.get(ownerOf(node));
        MethodDeclaration method = methods.get(methodOf(node));
        int position = node.getPos();
        if (methods.containsKey(node)) position = method.getName().getStartPosition();
        if (owners.get(node) instanceof AbstractTypeDeclaration named) position = named.getName().getStartPosition();
        return at(position, owner, method);
    }

    Location at(int position) {
        ASTNode owner = null;
        for (ASTNode type : types) if (contains(type, position)) owner = type;
        MethodDeclaration method = null;
        for (MethodDeclaration candidate : declarations) {
            if (declaringType(candidate) == owner && contains(candidate, position)) method = candidate;
        }
        return at(position, owner, method);
    }

    private Location at(int position, ASTNode owner, MethodDeclaration method) {
        int line = unit.getLineNumber(position);
        int column = unit.getColumnNumber(position);
        String name = methodName(method);
        String signature = descriptor(method);
        if (method == null && owner != null) {
            for (Initialization initialization : initializations) {
                if (initialization.owner() != owner || !contains(initialization.code(), position)) continue;
                name = initialization.staticCode() ? "<clinit>" : "<init>";
                List<String> candidates = initialization.staticCode() ? List.of("()V") : initializerConstructors(owner);
                signature = candidates.size() == 1 ? candidates.get(0) : null;
                break;
            }
        }
        return new Location(path, binaryName(owner), name, signature,
                line > 0 ? line : null, column >= 0 ? column + 1 : null);
    }

    private List<String> initializerConstructors(ASTNode owner) {
        var constructors = declarations.stream()
                .filter(method -> method.isConstructor() && declaringType(method) == owner).toList();
        if (constructors.isEmpty() && owner instanceof AbstractTypeDeclaration named && binaryName(owner) != null) {
            ITypeBinding binding = named.resolveBinding();
            if (binding == null || binding.isRecovered()) return List.of();
            if (binding.isEnum()) return List.of("(Ljava/lang/String;I)V");
            if (!binding.isMember() || Modifier.isStatic(binding.getModifiers())) return List.of("()V");
            String outer = typeDescriptor(binding.getDeclaringClass());
            return outer == null ? List.of() : List.of('(' + outer + ")V");
        }
        return constructors.stream().filter(method -> method.getBody() != null && (method.getBody().statements().isEmpty()
                || !(method.getBody().statements().get(0) instanceof ConstructorInvocation)))
                .map(JavaSource::descriptor).toList();
    }

    String textOf(Tree node) {
        int start = node.getPos();
        int end = node.getEndPos();
        return start >= 0 && start <= end && end <= text.length() ? text.substring(start, end) : null;
    }

    private static boolean contains(ASTNode node, int position) {
        return node.getStartPosition() <= position && position < node.getStartPosition() + node.getLength();
    }

    static ASTNode declaringType(ASTNode node) {
        for (ASTNode parent = node.getParent(); parent != null; parent = parent.getParent()) {
            if (parent instanceof AbstractTypeDeclaration || parent instanceof AnonymousClassDeclaration) return parent;
        }
        return null;
    }

    static String binaryName(ASTNode owner) {
        if (!(owner instanceof AbstractTypeDeclaration named)) return null;
        if (!named.isPackageMemberTypeDeclaration() && !named.isMemberTypeDeclaration()) return null;
        ASTNode enclosing = declaringType(named);
        if (enclosing != null) {
            String prefix = binaryName(enclosing);
            return prefix == null ? null : prefix + '$' + named.getName().getIdentifier();
        }
        var pkg = ((CompilationUnit) named.getRoot()).getPackage();
        return (pkg == null ? "" : pkg.getName().getFullyQualifiedName() + '.') + named.getName().getIdentifier();
    }

    static String methodName(MethodDeclaration method) {
        if (method == null) return null;
        return method.isConstructor() ? "<init>" : method.getName().getIdentifier();
    }

    static String descriptor(MethodDeclaration method) {
        if (method == null) return null;
        IMethodBinding binding = method.resolveBinding();
        if (binding == null || binding.isRecovered()) return null;
        StringBuilder result = new StringBuilder("(");
        if (method.isConstructor()) {
            ITypeBinding declaring = binding.getDeclaringClass();
            if (declaring == null || binaryName(declaringType(method)) == null) return null;
            if (declaring.isEnum()) {
                result.append("Ljava/lang/String;I");
            } else if (declaring.isMember() && !Modifier.isStatic(declaring.getModifiers())) {
                String outer = typeDescriptor(declaring.getDeclaringClass());
                if (outer == null) return null;
                result.append(outer);
            }
        }
        for (ITypeBinding parameter : binding.getParameterTypes()) {
            String type = typeDescriptor(parameter);
            if (type == null) return null;
            result.append(type);
        }
        String returns = method.isConstructor() ? "V" : typeDescriptor(binding.getReturnType());
        return returns == null ? null : result.append(')').append(returns).toString();
    }

    private static String typeDescriptor(ITypeBinding binding) {
        if (binding == null || binding.isRecovered()) return null;
        ITypeBinding erased = binding.getErasure();
        if (erased == null || erased.isRecovered()) return null;
        if (erased.isArray()) {
            String element = typeDescriptor(erased.getElementType());
            return element == null ? null : "[".repeat(erased.getDimensions()) + element;
        }
        if (erased.isPrimitive()) return switch (erased.getName()) {
            case "void" -> "V";
            case "boolean" -> "Z";
            case "byte" -> "B";
            case "char" -> "C";
            case "short" -> "S";
            case "int" -> "I";
            case "long" -> "J";
            case "float" -> "F";
            case "double" -> "D";
            default -> null;
        };
        String binary = erased.getBinaryName();
        return binary == null || binary.isBlank() ? null : 'L' + binary.replace('.', '/') + ';';
    }
}
