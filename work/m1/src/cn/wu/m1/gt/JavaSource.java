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
    final Map<Tree, MethodInvocation> invocations = new LinkedHashMap<>();
    final List<ASTNode> types = new ArrayList<>();
    final List<MethodDeclaration> declarations = new ArrayList<>();
    private final List<Initialization> initializations = new ArrayList<>();
    private final Map<ASTNode, String> binaryNames = new IdentityHashMap<>();
    private final Map<String, String> bindingBinaryNames = new HashMap<>();

    JavaSource(JsonObject side, String path) throws IOException {
        this(side, path, JarClassIndex.EMPTY);
    }

    @SuppressWarnings("deprecation") // Match GumTree 3's JDT frontend grammar and offsets.
    JavaSource(JsonObject side, String path, JarClassIndex jarIndex) throws IOException {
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
                if (node instanceof MethodDeclaration || node instanceof FieldDeclaration || node instanceof Statement
                        || node instanceof MethodInvocation || types.contains(node)) {
                    nodes.put(new NodeKey(node.getClass().getSimpleName(), node.getStartPosition(), node.getLength()), node);
                }
            }
        });
        if (!malformed.isEmpty()) {
            throw new SourceSyntaxException("JDT recovered a malformed syntax tree.",
                    unit.getLineNumber(malformed.get(0).getStartPosition()));
        }
        resolveBinaryNames(jarIndex == null ? JarClassIndex.EMPTY : jarIndex);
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
            if (candidate instanceof MethodInvocation invocation) {
                invocations.put(node, invocation);
            }
        }
        for (Tree comment : comments) {
            comment.getParent().getChildren().remove(comment);
            comment.setParent(null);
        }
    }

    private record NodeKey(String type, int position, int length) {}

    record StatementRange(int start_line, int end_line) {}

    StatementRange statementRange(Tree tree) {
        if (tree == null || owners.containsKey(tree)) return null;
        Statement statement = statements.get(statements.containsKey(tree) ? tree : statementOf(tree));
        // Never use a compound statement's body as evidence for its header.
        ASTNode region = statement;
        if (statement == null) {
            // Field initializers have no enclosing Statement, but execute in <init> or <clinit>.
            if (inLambda(tree)) return null;
            for (Initialization init : initializations) {
                if (init.code() instanceof Expression && contains(init.code(), tree.getPos())
                        && init.owner() == owners.get(ownerOf(tree))) {
                    region = init.code().getParent();
                    break;
                }
            }
        } else if (statement instanceof IfStatement branch) region = branch.getExpression();
        else if (statement instanceof WhileStatement loop) region = loop.getExpression();
        else if (statement instanceof EnhancedForStatement loop) region = loop.getExpression();
        else if (statement instanceof ForStatement loop) region = loop.getExpression();
        else if (statement instanceof SwitchStatement branch) region = branch.getExpression();
        else if (!(statement instanceof ExpressionStatement || statement instanceof VariableDeclarationStatement
                || statement instanceof ReturnStatement || statement instanceof ThrowStatement
                || statement instanceof ConstructorInvocation || statement instanceof SuperConstructorInvocation
                || statement instanceof AssertStatement)) return null;
        if (region == null) return null;
        int first = unit.getLineNumber(region.getStartPosition());
        int last = unit.getLineNumber(region.getStartPosition() + region.getLength() - 1);
        int line = unit.getLineNumber(tree.getPos());
        return first < last && first <= line && line <= last ? new StatementRange(first, last) : null;
    }

    // Evidence for an indirect seed must describe this side's AST, not the action on its peer.
    Map<String, Object> seedHint(Tree tree) {
        if (tree == null || inLambda(tree)) return null;
        if (tree.getType().name.equals("ClassInstanceCreation") && statementRange(tree) != null
                && NodeFinder.perform(unit, tree.getPos(), tree.getLength()) instanceof ClassInstanceCreation creation) {
            if (creation.getAnonymousClassDeclaration() != null) {
                // javac adds captured parameters. Do not guess their types or order.
                String owner = binaryName(creation.getAnonymousClassDeclaration());
                if (owner == null) {
                    IMethodBinding ctor = creation.resolveConstructorBinding();
                    ITypeBinding type = ctor == null || ctor.isRecovered() ? null : ctor.getDeclaringClass();
                    owner = binaryName(type);
                }
                return owner == null ? null : orderedMap("basis", "ANONYMOUS_CREATION", "owner", owner);
            }
            IMethodBinding ctor = creation.resolveConstructorBinding();
            if (ctor == null || ctor.isRecovered()) return null;
            ITypeBinding type = ctor.getDeclaringClass();
            if (type == null || type.isRecovered() || binaryName(type) == null) return null;
            String target = constructorKey(ctor);
            return target == null ? null : orderedMap("basis", "CONSTRUCTOR_CALL", "target", target);
        }
        Statement stmt = statements.get(tree);
        if (stmt instanceof BreakStatement jump && jump.getLabel() == null) return jumpHint(stmt, false);
        if (stmt instanceof ContinueStatement jump && jump.getLabel() == null) return jumpHint(stmt, true);
        if (stmt == null) stmt = statements.get(statementOf(tree));
        if (stmt instanceof VariableDeclarationStatement decl && decl.fragments().size() == 1
                && decl.fragments().get(0) instanceof VariableDeclarationFragment var
                && var.getInitializer() instanceof NullLiteral
                && (statements.get(tree) == decl || contains(var, tree.getPos()))) {
            return nullUse(decl, var);
        }
        return null;
    }

    private int firstLine(ASTNode node) { return unit.getLineNumber(node.getStartPosition()); }
    private int lastLine(ASTNode node) { return unit.getLineNumber(node.getStartPosition() + node.getLength() - 1); }

    private Map<String, Object> jumpHint(Statement jump, boolean nextIteration) {
        ASTNode parent = jump.getParent();
        while (parent instanceof Block) parent = parent.getParent();
        Expression test;
        if (parent instanceof IfStatement branch) test = branch.getExpression();
        else if (!nextIteration && parent instanceof SwitchStatement sw) test = sw.getExpression();
        else return null;
        ASTNode target = parent;
        while (!(target instanceof ForStatement || target instanceof EnhancedForStatement
                || target instanceof WhileStatement || target instanceof DoStatement
                || !nextIteration && target instanceof SwitchStatement)) {
            if (!(target instanceof Statement)) return null;
            target = target.getParent();
        }
        return orderedMap("basis", "JUMP_GUARD", "jump", nextIteration ? "CONTINUE" : "BREAK",
                "switch", parent instanceof SwitchStatement,
                "start_line", firstLine(test), "end_line", lastLine(test),
                "scope_start", firstLine(target), "scope_end", lastLine(target));
    }

    private Map<String, Object> nullUse(VariableDeclarationStatement decl, VariableDeclarationFragment var) {
        if (!(decl.getParent() instanceof Block block)) return null;
        int index = block.statements().indexOf(decl);
        if (index < 0 || index + 1 >= block.statements().size()) return null;
        Object next = block.statements().get(index + 1);
        IVariableBinding binding = var.resolveBinding();
        if (binding == null || binding.isRecovered()) return null;
        // Direct argument of the next return, with no intervening write.
        if (next instanceof ReturnStatement ret && ret.getExpression() instanceof MethodInvocation call
                && (binding.isEffectivelyFinal() || Modifier.isFinal(binding.getModifiers()))) {
            String target = invocationKey(call.resolveMethodBinding());
            if (target == null) return null;
            for (int i = 0; i < call.arguments().size(); i++) {
                if (call.arguments().get(i) instanceof SimpleName arg && binding.isEqualTo(arg.resolveBinding()))
                    return orderedMap("basis", "NULL_ARGUMENT", "target", target, "argument", i,
                            "start_line", firstLine(call), "end_line", lastLine(call));
            }
        }
        // If the sole RHS call throws, its assignment has not executed on entry to the catch.
        if (next instanceof TryStatement attempt && attempt.resources().isEmpty()
                && attempt.getBody().statements().size() == 1 && attempt.catchClauses().size() == 1
                && attempt.getBody().statements().get(0) instanceof ExpressionStatement expr
                && expr.getExpression() instanceof Assignment assign && assign.getOperator() == Assignment.Operator.ASSIGN
                && assign.getLeftHandSide() instanceof SimpleName lhs && binding.isEqualTo(lhs.resolveBinding())
                && assign.getRightHandSide() instanceof MethodInvocation rhs
                && attempt.catchClauses().get(0) instanceof CatchClause caught && !caught.getBody().statements().isEmpty()
                && caught.getBody().statements().get(0) instanceof IfStatement guard
                && guard.getExpression() instanceof InfixExpression cmp
                && (cmp.getOperator() == InfixExpression.Operator.NOT_EQUALS || cmp.getOperator() == InfixExpression.Operator.EQUALS)
                && cmp.getLeftOperand() instanceof SimpleName name && binding.isEqualTo(name.resolveBinding())
                && cmp.getRightOperand() instanceof NullLiteral && !cmp.hasExtendedOperands()) {
            String target = invocationKey(rhs.resolveMethodBinding());
            if (target != null) return orderedMap("basis", "NULL_GUARD", "target", target,
                    "call_line", firstLine(rhs), "start_line", firstLine(cmp), "end_line", lastLine(cmp));
        }
        return null;
    }

    record SourceInvocation(int end_line, String target) {}

    SourceInvocation sourceInvocation(Tree tree) {
        if (inLambda(tree)) {
            // Stop at the nearest lambda so its body cannot borrow an outer call.
            for (Tree current = tree; current != null; current = current.getParent()) {
                if (current.getType().name.equals("LambdaExpression")) break;
                MethodInvocation call = invocations.get(current);
                if (call != null) {
                    int line = unit.getLineNumber(tree.getPos());
                    if (unit.getLineNumber(call.getName().getStartPosition()) == line
                            && unit.getLineNumber(call.getStartPosition() + call.getLength() - 1) == line) {
                        String target = invocationKey(call.resolveMethodBinding());
                        if (target != null) return new SourceInvocation(line, target);
                    }
                    break;
                }
            }
        }
        Statement statement = statements.get(tree);
        if (statement instanceof ExpressionStatement
                || statement instanceof VariableDeclarationStatement
                || statement instanceof ReturnStatement) {
            int first = unit.getLineNumber(statement.getStartPosition());
            int last = unit.getLineNumber(statement.getStartPosition() + statement.getLength() - 1);
            if (first >= last && !inLambda(tree)) return null;
            List<IMethodBinding> calls = new ArrayList<>();
            statement.accept(new ASTVisitor() {
                @Override public boolean visit(MethodInvocation call) {
                    if (unit.getLineNumber(call.getName().getStartPosition()) == first) {
                        calls.add(call.resolveMethodBinding());
                    }
                    return true;
                }
                @Override public boolean visit(SuperMethodInvocation call) {
                    if (unit.getLineNumber(call.getName().getStartPosition()) == first) {
                        calls.add(call.resolveMethodBinding());
                    }
                    return true;
                }
                @Override public boolean visit(AnonymousClassDeclaration nested) { return false; }
                @Override public boolean visit(LambdaExpression nested) { return false; }
            });
            if (calls.size() != 1) return null;
            String target = invocationKey(calls.get(0));
            return target == null ? null : new SourceInvocation(last, target);
        }
        MethodInvocation call = invocations.get(tree);
        if (call == null && tree != null && tree.getParent() != null) {
            MethodInvocation parentCall = invocations.get(tree.getParent());
            if (parentCall != null && parentCall.getName().getStartPosition() == tree.getPos()
                    && parentCall.getName().getLength() == tree.getLength()) {
                call = parentCall;
            }
        }
        if (call != null) {
            Tree enclosingTree = statementOf(tree);
            if (enclosingTree == null) return null;
            Statement enclosing = statements.get(enclosingTree);
            int nodeLine = unit.getLineNumber(tree.getPos());
            int nameLine = unit.getLineNumber(call.getName().getStartPosition());
            int last = unit.getLineNumber(enclosing.getStartPosition() + enclosing.getLength() - 1);
            if (nodeLine != nameLine || nodeLine >= last) return null;
            String target = invocationKey(call.resolveMethodBinding());
            return target == null ? null : new SourceInvocation(last, target);
        }
        return null;
    }

    boolean inLambda(Tree node) {
        if (node == null) return false;
        for (Tree current = node.getParent(); current != null; current = current.getParent()) {
            if (current.getType().name.equals("LambdaExpression")) return true;
            if (methods.containsKey(current) || owners.containsKey(current)) return false;
        }
        return false;
    }

    private Tree statementOf(Tree node) {
        for (Tree current = node == null ? null : node.getParent(); current != null; current = current.getParent()) {
            if (statements.containsKey(current)) return current;
            if (methods.containsKey(current) || owners.containsKey(current)
                    || current.getType().name.equals("LambdaExpression")) return null;
        }
        return null;
    }

    /** Standalone AST statement headers that emit no independent JVM bytecode instruction on their line. */
    boolean isStructuralOnly(Tree node) {
        Statement statement = statements.get(node);
        if (statement == null) return false;
        int start = statement.getStartPosition();
        int first = unit.getLineNumber(start);
        int lineStart = unit.getPosition(first, 0);
        int lineEnd = unit.getPosition(first + 1, 0);
        if (lineEnd < 0) lineEnd = text.length();
        if (!text.substring(lineStart, start).isBlank()) return false;
        String rest = text.substring(start, lineEnd).strip();
        if (statement instanceof TryStatement tryStmt) {
            return tryStmt.resources().isEmpty() && rest.matches("try\\s*\\{\\s*(?://.*)?");
        }
        if (statement instanceof SwitchCase) {
            int end = start + statement.getLength();
            if (unit.getLineNumber(end - 1) != first) return false;
            return text.substring(end, lineEnd).strip().matches("(?:|//.*)");
        }
        if (statement instanceof DoStatement) {
            return rest.matches("do\\s*\\{\\s*(?://.*)?");
        }
        if (statement instanceof WhileStatement whileStmt) {
            return whileStmt.getExpression() instanceof BooleanLiteral literal && literal.booleanValue()
                    && rest.matches("while\\s*\\(\\s*true\\s*\\)\\s*\\{\\s*(?://.*)?");
        }
        if (statement instanceof ForStatement forStmt) {
            return forStmt.initializers().isEmpty() && forStmt.getExpression() == null && forStmt.updaters().isEmpty()
                    && rest.matches("for\\s*\\(\\s*;\\s*;\\s*\\)\\s*\\{\\s*(?://.*)?");
        }
        if (statement instanceof VariableDeclarationStatement decl) {
            int end = start + statement.getLength();
            if (unit.getLineNumber(end - 1) != first) return false;
            for (Object fragment : decl.fragments()) {
                if (((VariableDeclarationFragment) fragment).getInitializer() != null) return false;
            }
            return text.substring(end, lineEnd).strip().matches("(?:|//.*)");
        }
        if (statement instanceof EmptyStatement) {
            return rest.matches(";\\s*(?://.*)?");
        }
        return false;
    }

    private String invocationKey(IMethodBinding binding) {
        if (binding == null || binding.isRecovered()) return null;
        binding = binding.getMethodDeclaration();
        ITypeBinding owner = binding.getDeclaringClass();
        String ownerName = binaryName(owner);
        if (ownerName == null) return null;
        String signature = descriptor(binding, false);
        return signature == null ? null : ownerName + "#" + binding.getName() + signature;
    }

    private String constructorKey(IMethodBinding ctor) {
        if (ctor == null || ctor.isRecovered()) return null;
        ITypeBinding type = ctor.getDeclaringClass();
        if (type == null || type.isRecovered() || type.isLocal() || type.isAnonymous()) return null;
        String ownerName = binaryName(type);
        if (ownerName == null) return null;
        String desc = descriptor(ctor.getMethodDeclaration(), true);
        return desc == null ? null : ownerName + "#<init>" + desc;
    }

    private static boolean sameRange(Tree tree, ASTNode node) {
        return tree.getPos() == node.getStartPosition() && tree.getLength() == node.getLength();
    }

    Map<String, Object> localTarget(Tree node) {
        if (node == null) return null;
        Tree statement = statements.containsKey(node) ? node : statementOf(node);
        if (!(statements.get(statement) instanceof VariableDeclarationStatement declaration)
                || declaration.fragments().size() != 1) return null;
        VariableDeclarationFragment variable = (VariableDeclarationFragment) declaration.fragments().get(0);
        // GumTree can anchor a move or an initializer edit on just the fragment or its name.
        // A use of the same name elsewhere must never inherit the declaration's definitions.
        if (node != statement && !(node.getParent() == statement && sameRange(node, declaration.getType()))
                && !(node.getType().name.equals("VariableDeclarationFragment") && sameRange(node, variable))
                && !(node.getType().name.equals("SimpleName") && sameRange(node, variable.getName()))
                && !(variable.getInitializer() instanceof NullLiteral literal && sameRange(node, literal))) return null;
        IVariableBinding binding = variable.resolveBinding();
        if (binding == null || binding.isRecovered()) return null;
        boolean nullInitial = variable.getInitializer() instanceof NullLiteral;
        if (variable.getInitializer() != null && !nullInitial) return null;
        MethodDeclaration method = methods.get(methodOf(node));
        if (method == null) return null;
        List<Map<String, Object>> definitions = new ArrayList<>();
        method.accept(new ASTVisitor() {
            @Override public boolean visit(Assignment assignment) {
                if (!(assignment.getLeftHandSide() instanceof SimpleName name)
                        || !binding.isEqualTo(name.resolveBinding())) return true;
                Expression rhs = assignment.getRightHandSide();
                String invoke = rhs instanceof MethodInvocation call ? invocationKey(call.resolveMethodBinding()) : null;
                IBinding reference = rhs instanceof SimpleName simple ? simple.resolveBinding()
                        : rhs instanceof FieldAccess field ? field.resolveFieldBinding() : null;
                String field = reference instanceof IVariableBinding fieldBinding ? fieldSignature(fieldBinding) : null;
                int line = unit.getLineNumber(assignment.getStartPosition());
                Map<String, Object> evidence = Map.of();
                if (assignment.getOperator() == Assignment.Operator.ASSIGN) {
                    if (invoke != null) evidence = orderedMap("line", line, "invoke", invoke);
                    else if (field != null) evidence = orderedMap("line", line, "field", field);
                    else if (rhs instanceof ClassInstanceCreation creation && creation.getAnonymousClassDeclaration() == null) {
                        String target = constructorKey(creation.resolveConstructorBinding());
                        if (target != null) evidence = orderedMap("line", line, "constructor", target);
                    } else if (rhs instanceof StringLiteral literal) {
                        evidence = orderedMap("line", line, "string", literal.getLiteralValue());
                    } else if (rhs instanceof NullLiteral) {
                        evidence = orderedMap("line", line, "null", true);
                    }
                }
                definitions.add(evidence);
                return true;
            }
            @Override public boolean visit(AnonymousClassDeclaration nested) { return false; }
            @Override public boolean visit(LambdaExpression nested) { return false; }
        });
        if (definitions.isEmpty() || definitions.stream().anyMatch(Map::isEmpty)) return null;
        // A literal alone cannot establish which local the declaration describes.
        if (definitions.stream().allMatch(d -> d.containsKey("string") || d.containsKey("null"))) return null;
        var target = orderedMap("basis", "LOCAL_DEFINITION", "name", variable.getName().getIdentifier(), "definitions", definitions);
        if (nullInitial) target.put("null_initializer", true);
        return target;
    }

    Map<String, Object> declarationTarget(Tree node) {
        if (node == null) return null;
        if (methods.containsKey(node) || node.getType().name.equals("Modifier") && methods.containsKey(node.getParent())) {
            return orderedMap("basis", "METHOD_ENTRY");
        }
        FieldDeclaration field = fields.get(node);
        if (field == null) return localTarget(node);
        if (binaryName(declaringType(field)) == null) return null;
        List<String> signatures = new ArrayList<>();
        for (Object item : field.fragments()) {
            String signature = fieldSignature(((VariableDeclarationFragment) item).resolveBinding());
            if (signature == null) return null;
            signatures.add(signature);
        }
        return orderedMap("basis", "FIELD_ACCESS", "fields", signatures);
    }

    private static Map<String, Object> orderedMap(Object... pairs) {
        Map<String, Object> map = new LinkedHashMap<>();
        for (int i = 0; i < pairs.length; i += 2) {
            map.put((String) pairs[i], pairs[i + 1]);
        }
        return map;
    }

    private String fieldSignature(IVariableBinding binding) {
        if (binding == null || binding.isRecovered() || !binding.isField() || binding.getDeclaringClass() == null) return null;
        ITypeBinding type = binding.getType().getErasure();
        ITypeBinding base = type.isArray() ? type.getElementType() : type;
        String name = base.isPrimitive() ? base.getName() : binaryName(base);
        String owner = binaryName(binding.getDeclaringClass());
        if (typeDescriptor(type) == null || name == null || owner == null) return null;
        return "<" + owner + ": " + name + "[]".repeat(type.getDimensions()) + " " + binding.getName() + ">";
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
            if (owner == null || owner.isLocal() || owner.isAnonymous()) return null;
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
        if (isLocalOrAnonymous(owner)) return List.of();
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
                .map(this::descriptor).toList();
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

    private static boolean isLocalOrAnonymous(ASTNode owner) {
        if (owner instanceof AnonymousClassDeclaration) return true;
        return owner instanceof AbstractTypeDeclaration named
                && !named.isPackageMemberTypeDeclaration() && !named.isMemberTypeDeclaration();
    }

    private static ITypeBinding resolveTypeBinding(ASTNode node) {
        if (node instanceof AbstractTypeDeclaration named) return named.resolveBinding();
        if (node instanceof AnonymousClassDeclaration anon) return anon.resolveBinding();
        return null;
    }

    private void recordBinaryName(ASTNode owner, String name) {
        if (owner == null || name == null) return;
        binaryNames.put(owner, name);
        ITypeBinding binding = resolveTypeBinding(owner);
        if (binding != null && !binding.isRecovered() && binding.getKey() != null) {
            bindingBinaryNames.put(binding.getKey(), name);
        }
    }

    private void resolveBinaryNames(JarClassIndex jarIndex) {
        Map<ASTNode, List<AnonymousClassDeclaration>> anonymousChildren = new IdentityHashMap<>();
        Map<ASTNode, Map<String, List<AbstractTypeDeclaration>>> localChildren = new IdentityHashMap<>();
        for (ASTNode type : types) {
            ASTNode enclosing = declaringType(type);
            if (enclosing == null) continue;
            if (type instanceof AnonymousClassDeclaration anon) {
                anonymousChildren.computeIfAbsent(enclosing, ignored -> new ArrayList<>()).add(anon);
            } else if (type instanceof AbstractTypeDeclaration named
                    && !named.isPackageMemberTypeDeclaration() && !named.isMemberTypeDeclaration()) {
                localChildren.computeIfAbsent(enclosing, ignored -> new LinkedHashMap<>())
                        .computeIfAbsent(named.getName().getIdentifier(), ignored -> new ArrayList<>())
                        .add(named);
            }
        }
        Map<ASTNode, List<MethodDeclaration>> methodsByOwner = new IdentityHashMap<>();
        for (MethodDeclaration method : declarations) {
            if (!method.isConstructor()) {
                methodsByOwner.computeIfAbsent(declaringType(method), ignored -> new ArrayList<>()).add(method);
            }
        }
        var pkg = unit.getPackage();
        String pkgPrefix = pkg == null ? "" : pkg.getName().getFullyQualifiedName() + '.';
        // types is in AST pre-order, so enclosing types are resolved before their nested types.
        for (ASTNode type : types) {
            if (type instanceof AbstractTypeDeclaration named) {
                if (named.isPackageMemberTypeDeclaration()) {
                    recordBinaryName(named, pkgPrefix + named.getName().getIdentifier());
                } else if (named.isMemberTypeDeclaration()) {
                    String prefix = binaryNames.get(declaringType(named));
                    if (prefix != null) recordBinaryName(named, prefix + '$' + named.getName().getIdentifier());
                }
            }
            String ownerName = binaryNames.get(type);
            if (ownerName == null) continue;
            List<AnonymousClassDeclaration> anons = anonymousChildren.get(type);
            if (anons != null && !anons.isEmpty()) {
                resolveNestedGroup(ownerName, anons, null, jarIndex, methodsByOwner);
            }
            Map<String, List<AbstractTypeDeclaration>> locals = localChildren.get(type);
            if (locals != null) {
                for (var entry : locals.entrySet()) {
                    resolveNestedGroup(ownerName, entry.getValue(), entry.getKey(), jarIndex, methodsByOwner);
                }
            }
        }
    }

    private void resolveNestedGroup(String ownerName, List<? extends ASTNode> nodes, String localName,
                                    JarClassIndex jarIndex, Map<ASTNode, List<MethodDeclaration>> methodsByOwner) {
        List<String> predicted = new ArrayList<>(nodes.size());
        for (int i = 0; i < nodes.size(); i++) {
            predicted.add(localName == null
                    ? ownerName + '$' + (i + 1)
                    : ownerName + '$' + (i + 1) + localName);
        }
        if (jarIndex.isEmpty() || !jarIndex.contains(ownerName)) {
            for (int i = 0; i < nodes.size(); i++) recordBinaryName(nodes.get(i), predicted.get(i));
            return;
        }
        List<JarClassIndex.ClassInfo> rawCandidates = localName == null
                ? jarIndex.anonymousOf(ownerName)
                : jarIndex.localsOf(ownerName, localName);
        List<JarClassIndex.ClassInfo> candidates = rawCandidates.stream()
                .filter(info -> !info.synthetic()).toList();
        if (candidates.isEmpty()) {
            // Stand-in JARs in unit tests may contain class entries without valid bytecode.
            for (int i = 0; i < nodes.size(); i++) {
                String candidate = predicted.get(i);
                if (jarIndex.contains(candidate) && jarIndex.info(candidate) == null) {
                    recordBinaryName(nodes.get(i), candidate);
                }
            }
            return;
        }
        List<List<JarClassIndex.ClassInfo>> consistent = new ArrayList<>(nodes.size());
        for (ASTNode node : nodes) {
            List<JarClassIndex.ClassInfo> matches = new ArrayList<>();
            for (JarClassIndex.ClassInfo info : candidates) {
                if (matchesClassInfo(node, info, methodsByOwner)) matches.add(info);
            }
            consistent.add(matches);
        }
        String[] assigned = new String[nodes.size()];
        Set<String> used = new HashSet<>();
        boolean progress;
        do {
            progress = false;
            for (int i = 0; i < nodes.size(); i++) {
                if (assigned[i] != null) continue;
                List<JarClassIndex.ClassInfo> remaining = consistent.get(i).stream()
                        .filter(info -> !used.contains(info.binaryName())).toList();
                if (remaining.size() == 1) {
                    assigned[i] = remaining.get(0).binaryName();
                    used.add(assigned[i]);
                    progress = true;
                }
            }
        } while (progress);
        for (int i = 0; i < nodes.size(); i++) {
            if (assigned[i] != null) continue;
            String expected = predicted.get(i);
            boolean allowed = !used.contains(expected) && consistent.get(i).stream()
                    .anyMatch(info -> info.binaryName().equals(expected));
            if (allowed) {
                assigned[i] = expected;
                used.add(expected);
            }
        }
        for (int i = 0; i < nodes.size(); i++) {
            if (assigned[i] != null) recordBinaryName(nodes.get(i), assigned[i]);
        }
    }

    private boolean matchesClassInfo(ASTNode node, JarClassIndex.ClassInfo info,
                                     Map<ASTNode, List<MethodDeclaration>> methodsByOwner) {
        ASTNode span = node instanceof AnonymousClassDeclaration && node.getParent() != null
                ? node.getParent() : node;
        if (info.minLine() > 0) {
            int start = firstLine(span);
            int end = lastLine(span);
            if (info.minLine() < start || info.maxLine() > end) return false;
        }
        for (MethodDeclaration method : methodsByOwner.getOrDefault(node, List.of())) {
            String name = method.getName().getIdentifier();
            String desc = descriptor(method);
            if (desc != null) {
                if (!info.methods().contains(name + desc)) return false;
            } else if (!info.methodNames().contains(name)) {
                return false;
            }
        }
        ITypeBinding binding = resolveTypeBinding(node);
        if (binding != null && !binding.isRecovered()) {
            ITypeBinding superType = binding.getSuperclass();
            if (superType != null && !superType.isRecovered()) {
                String superBinary = binaryName(superType);
                if (superBinary != null && !superBinary.equals(info.superName())) return false;
            }
            for (ITypeBinding iface : binding.getInterfaces()) {
                if (iface == null || iface.isRecovered()) continue;
                String ifaceBinary = binaryName(iface);
                if (ifaceBinary != null && !info.interfaces().contains(ifaceBinary)) return false;
            }
        }
        return true;
    }

    String binaryName(ASTNode owner) {
        return owner == null ? null : binaryNames.get(owner);
    }

    private String binaryName(ITypeBinding binding) {
        if (binding == null || binding.isRecovered()) return null;
        ITypeBinding erased = binding.getErasure();
        if (erased == null || erased.isRecovered()) return null;
        String key = erased.getKey();
        if (key != null && bindingBinaryNames.containsKey(key)) return bindingBinaryNames.get(key);
        String name = erased.getBinaryName();
        return name == null || name.isBlank() ? null : name;
    }

    static String methodName(MethodDeclaration method) {
        if (method == null) return null;
        return method.isConstructor() ? "<init>" : method.getName().getIdentifier();
    }

    String descriptor(MethodDeclaration method) {
        if (method == null) return null;
        IMethodBinding binding = method.resolveBinding();
        if (binding == null || binding.isRecovered()) return null;
        if (method.isConstructor()) {
            ASTNode owner = declaringType(method);
            if (binaryName(owner) == null || isLocalOrAnonymous(owner)) return null;
        }
        return descriptor(binding, method.isConstructor());
    }

    private String descriptor(IMethodBinding binding, boolean constructor) {
        StringBuilder result = new StringBuilder("(");
        if (constructor) {
            ITypeBinding declaring = binding.getDeclaringClass();
            if (declaring == null) return null;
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
        String returns = constructor ? "V" : typeDescriptor(binding.getReturnType());
        return returns == null ? null : result.append(')').append(returns).toString();
    }

    private String typeDescriptor(ITypeBinding binding) {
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
        String binary = binaryName(erased);
        return binary == null || binary.isBlank() ? null : 'L' + binary.replace('.', '/') + ';';
    }
}
