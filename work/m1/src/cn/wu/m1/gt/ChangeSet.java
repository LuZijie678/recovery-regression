package cn.wu.m1.gt;

import com.github.gumtreediff.actions.ChawatheScriptGenerator;
import com.github.gumtreediff.actions.model.*;
import com.github.gumtreediff.gen.SyntaxException;
import com.github.gumtreediff.matchers.MappingStore;
import com.github.gumtreediff.matchers.Matchers;
import com.github.gumtreediff.tree.Tree;
import com.google.gson.*;
import org.eclipse.jdt.core.dom.AbstractTypeDeclaration;
import org.eclipse.jdt.core.dom.ASTNode;
import org.eclipse.jdt.core.dom.Comment;
import org.eclipse.jdt.core.dom.MethodInvocation;
import org.eclipse.jdt.core.dom.ReturnStatement;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.charset.CharacterCodingException;
import java.util.*;
import java.util.function.Function;
import java.util.regex.Pattern;

import static cn.wu.m1.gt.JavaSource.Location;

/** Produces the schema v1 handoff for M1's bytecode analysis. */
public final class ChangeSet {
    private record FilePair(String old_path, String new_path, String match_basis) {}
    private record Change(String id, String kind, String scope, Location old_location,
                          Location new_location, String match_basis, String ast_node_type,
                          ParameterIndices parameter_indices, Map<String, Object> declaration_targets,
                          JavaSource.SourceInvocation old_source_invocation,
                          JavaSource.SourceInvocation new_source_invocation,
                          Boolean old_in_lambda, Boolean new_in_lambda,
                          JavaSource.StatementRange old_enclosing_statement,
                          JavaSource.StatementRange new_enclosing_statement,
                          Map<String, Object> old_seed_hint, Map<String, Object> new_seed_hint) {}
    private record EditEvidence(JavaSource.SourceInvocation invocation, Boolean inLambda,
                                JavaSource.StatementRange range, Map<String, Object> hint) {
        static final EditEvidence EMPTY = new EditEvidence(null, null, null, null);

        static EditEvidence of(JavaSource source, Tree node) {
            if (node == null) return EMPTY;
            return new EditEvidence(source.sourceInvocation(node), source.inLambda(node) ? Boolean.TRUE : null,
                    source.statementRange(node), source.seedHint(node));
        }
    }
    private record ParameterIndices(Integer old_index, Integer new_index) {}
    private record Correspondence(Location old_location, Location new_location, String match_basis) {}
    private record StatementCorrespondence(Location old_location, Location new_location, String match_basis,
                                            JavaSource.SourceInvocation old_source_invocation,
                                            JavaSource.SourceInvocation new_source_invocation,
                                            Boolean old_in_lambda, Boolean new_in_lambda) {}
    private record Diagnostic(String code, String side, String message, String change_id, Location location) {}
    private record MethodKey(String owner, String name, String descriptor) {}
    private record MoveCandidate(Location location, String text) {}
    private record EditAnchor(Tree counterpart, String basis) {}
    private static final Pattern DESCRIPTOR_TYPE = Pattern.compile("\\[*(?:[BCDFIJSZ]|L[^;]+;)");

    private final Set<Location> oldGuardLocations = new HashSet<>();
    private final Set<Location> newGuardLocations = new HashSet<>();
    private final Set<Location> oldStructuralLocations = new HashSet<>();
    private final Set<Location> newStructuralLocations = new HashSet<>();
    private final List<FilePair> files = new ArrayList<>();
    private final List<Change> changes = new ArrayList<>();
    private final List<Correspondence> methods = new ArrayList<>();
    private final List<StatementCorrespondence> statements = new ArrayList<>();
    private final List<Diagnostic> diagnostics = new ArrayList<>();
    private final List<MoveCandidate> deleted = new ArrayList<>();
    private final List<MoveCandidate> added = new ArrayList<>();

    public static void main(String[] args) throws IOException {
        JsonObject request = new JsonParser().parse(Files.readString(Path.of(args[0]))).getAsJsonObject();
        ChangeSet result = new ChangeSet();
        JarClassIndex oldJar = loadJar(request.getAsJsonObject("old"));
        JarClassIndex newJar = loadJar(request.getAsJsonObject("new"));
        for (JsonElement item : request.getAsJsonArray("files")) {
            JsonArray file = item.getAsJsonArray();
            FilePair pair = new FilePair(string(file, 0), string(file, 1), string(file, 2));
            result.files.add(pair);
            JavaSource old = result.read(request, "old", pair.old_path(), oldJar);
            JavaSource next = result.read(request, "new", pair.new_path(), newJar);
            collectGuardLocations(old, result.oldGuardLocations);
            collectGuardLocations(next, result.newGuardLocations);
            collectStructuralLocations(old, result.oldStructuralLocations);
            collectStructuralLocations(next, result.newStructuralLocations);
            if (old != null && next != null) {
                result.compare(old, next, pair, lines(file.get(3)), lines(file.get(4)));
            }
            if (old != null && pair.new_path() == null) result.wholeFile(old, "DELETE");
            if (next != null && pair.old_path() == null) result.wholeFile(next, "ADD");
        }
        result.reportUnmatchedMoves();
        Gson gson = new GsonBuilder().serializeNulls().disableHtmlEscaping().setPrettyPrinting().create();
        JsonObject output = new JsonObject();
        output.addProperty("schema_version", 1);
        output.add("old_version", request.get("old_version"));
        output.add("new_version", request.get("new_version"));
        output.add("file_mappings", gson.toJsonTree(result.files));
        output.add("method_mappings", gson.toJsonTree(result.methods));
        JsonArray edits = gson.toJsonTree(result.changes).getAsJsonArray();
        for (int i = 0; i < edits.size(); i++) {
            JsonObject row = edits.get(i).getAsJsonObject();
            Change change = result.changes.get(i);
            if ("CODE".equals(change.scope())) result.markGuards(row, change.old_location(), change.new_location());
            if (row.get("parameter_indices").isJsonNull()) row.remove("parameter_indices");
            if (row.getAsJsonObject("declaration_targets").size() == 0) row.remove("declaration_targets");
            for (String field : List.of("old_source_invocation", "new_source_invocation",
                    "old_in_lambda", "new_in_lambda", "old_enclosing_statement", "new_enclosing_statement",
                    "old_seed_hint", "new_seed_hint")) {
                if (row.get(field).isJsonNull()) row.remove(field);
            }
        }
        output.add("changes", edits);
        JsonArray statementRows = gson.toJsonTree(result.statements).getAsJsonArray();
        for (int i = 0; i < statementRows.size(); i++) {
            JsonObject row = statementRows.get(i).getAsJsonObject();
            StatementCorrespondence pair = result.statements.get(i);
            result.markGuards(row, pair.old_location(), pair.new_location());
            for (String field : List.of("old_source_invocation", "new_source_invocation",
                    "old_in_lambda", "new_in_lambda")) {
                if (row.get(field).isJsonNull()) row.remove(field);
            }
        }
        output.add("statement_mappings", statementRows);
        JsonArray diagnostics = request.getAsJsonArray("diagnostics");
        for (Diagnostic diagnostic : result.diagnostics) diagnostics.add(gson.toJsonTree(diagnostic));
        output.add("diagnostics", diagnostics);
        Files.writeString(Path.of(args[1]), gson.toJson(output) + "\n");
    }

    // Restrict the hint to a standalone, single-line if header. A handler or another
    // statement explicitly written on the same line must keep its original candidates.
    private static void collectGuardLocations(JavaSource source, Set<Location> locations) {
        if (source == null) return;
        for (Tree statement : source.statements.keySet()) {
            Tree condition = ifCondition(statement);
            if (condition == null) continue;
            int start = statement.getPos(), end = condition.getEndPos();
            int first = source.unit.getLineNumber(start);
            if (first != source.unit.getLineNumber(end - 1)) continue;
            int lineStart = source.unit.getPosition(first, 0);
            int lineEnd = source.unit.getPosition(first + 1, 0);
            if (lineEnd < 0) lineEnd = source.text.length();
            String tail = source.text.substring(end, lineEnd).strip();
            if (!source.text.substring(lineStart, start).isBlank() || !tail.matches("\\)\\s*\\{?")) continue;
            // Nested executable bodies can contain statements with their own source roles.
            if (condition.getDescendants().stream().anyMatch(n -> Set.of("LambdaExpression",
                    "AnonymousClassDeclaration", "SwitchExpression").contains(n.getType().name))) continue;
            locations.add(source.at(statement));
            for (Tree node : condition.preOrder()) locations.add(source.at(node));
        }
    }

    private static void collectStructuralLocations(JavaSource source, Set<Location> locations) {
        if (source == null) return;
        for (Tree statement : source.statements.keySet()) {
            if (source.isStructuralOnly(statement)) locations.add(source.at(statement));
        }
    }

    private void markGuards(JsonObject row, Location old, Location next) {
        if (oldGuardLocations.contains(old)) row.addProperty("old_source_role", "IF_HEADER");
        else if (oldStructuralLocations.contains(old)) row.addProperty("old_source_role", "STRUCTURAL_ONLY");
        if (newGuardLocations.contains(next)) row.addProperty("new_source_role", "IF_HEADER");
        else if (newStructuralLocations.contains(next)) row.addProperty("new_source_role", "STRUCTURAL_ONLY");
    }

    private static String string(JsonArray array, int index) {
        return array.get(index).isJsonNull() ? null : array.get(index).getAsString();
    }

    private static Set<Integer> lines(JsonElement element) {
        Set<Integer> values = new HashSet<>();
        for (JsonElement value : element.getAsJsonArray()) values.add(value.getAsInt());
        return values;
    }

    private static JarClassIndex loadJar(JsonObject side) throws IOException {
        if (side == null || !side.has("jar") || side.get("jar").isJsonNull()) return JarClassIndex.EMPTY;
        return JarClassIndex.load(Path.of(side.get("jar").getAsString()));
    }

    private JavaSource read(JsonObject request, String side, String path, JarClassIndex jarIndex) throws IOException {
        if (path == null) return null;
        try {
            return new JavaSource(request.getAsJsonObject(side), path, jarIndex);
        } catch (JavaSource.SourceSyntaxException error) {
            note("SOURCE_PARSE_FAILED", side.toUpperCase(Locale.ROOT), error.getMessage(), null,
                    new Location(path, null, null, null, error.line > 0 ? error.line : null, null));
            return null;
        } catch (SyntaxException | CharacterCodingException error) {
            note("SOURCE_PARSE_FAILED", side.toUpperCase(Locale.ROOT), "GumTree JDT could not parse the UTF-8 source.",
                    null, new Location(path, null, null, null, null, null));
            return null;
        }
    }

    private void compare(JavaSource old, JavaSource next, FilePair pair, Set<Integer> oldLines, Set<Integer> newLines) {
        var matcher = Matchers.getInstance().getMatcher();
        MappingStore initial = matcher.match(old.root, next.root);
        MappingStore mapping = new MappingStore(old.root, next.root);
        mapping.addMapping(old.root, next.root);
        Set<Tree> oldNodes = identityNodes(old.root);
        Set<Tree> newNodes = identityNodes(next.root);
        // Scope GumTree's file-wide candidates to declarations that can share the same owner.
        for (var entry : initial) {
            Tree before = entry.first;
            Tree after = entry.second;
            if (old.methodOf(before) != null || next.methodOf(after) != null) continue;
            if (sameOwner(old, before, next, after)) mapping.addMapping(before, after);
        }
        Map<String, Tree> oldTypes = namedTypes(old, oldNodes);
        Map<String, Tree> newTypes = namedTypes(next, newNodes);
        for (var entry : oldTypes.entrySet()) {
            Tree after = newTypes.get(entry.getKey());
            if (after == null) continue;
            Tree before = entry.getValue();
            link(mapping, before, after);
            anchorUnchangedHeader(old, before, next, after, mapping);
        }

        Map<Tree, Tree> methods = pairMethods(old, next);
        Set<Tree> possibleMovedBodies = findMovedBodies(old, next, methods);
        Set<Tree> ambiguousStatements = Collections.newSetFromMap(new IdentityHashMap<>());
        for (var entry : methods.entrySet()) {
            Tree before = entry.getKey();
            Tree after = entry.getValue();
            Location oldLocation = old.at(before);
            Location newLocation = next.at(after);
            boolean signatureChanged = !Objects.equals(oldLocation.method_descriptor(), newLocation.method_descriptor());
            this.methods.add(new Correspondence(oldLocation, newLocation,
                    signatureChanged ? "PARAMETER_AND_BODY_EVIDENCE" : "EXACT_JVM_METHOD_ID"));
            if (signatureChanged) {
                note("METHOD_SIGNATURE_CHANGED", "BOTH", "Unique method pair supported by parameter and body evidence.",
                        null, oldLocation);
            }
            if (before.isIsomorphicTo(after)) {
                linkSubtree(mapping, before, after);
                continue;
            }
            MappingStore local = matcher.match(before, after);
            Set<Tree> oldSubtree = identityNodes(before);
            Set<Tree> newSubtree = identityNodes(after);
            for (var candidate : local) {
                if (oldSubtree.contains(candidate.first) && newSubtree.contains(candidate.second)
                        && old.methodOf(candidate.first) == before && next.methodOf(candidate.second) == after) {
                    link(mapping, candidate.first, candidate.second);
                }
            }
            link(mapping, before, after);
            refineAligned(mapping, before, after);
            if (possibleMovedBodies.contains(before)) {
                before.getChildren().stream().filter(node -> node.getType().name.equals("Block"))
                        .forEach(body -> unlinkSubtree(mapping, body));
                continue;
            }
            rejectConditionalSplit(old, before, next, after, mapping, ambiguousStatements, true);
            rejectConditionalSplit(next, after, old, before, mapping, ambiguousStatements, false);
        }

        // Chawathe uses the mapping for edits as well as statement correspondences.
        // Remove unsupported candidates before generating either output.
        pruneUnsupportedMoves(old, next, mapping);

        for (var entry : old.statements.entrySet()) {
            Tree before = entry.getKey();
            Tree after = mapping.getDstForSrc(before);
            if (after != null && next.statements.containsKey(after) && reliableStatement(before, after, mapping)) {
                Location oldLocation = old.at(before);
                Location newLocation = next.at(after);
                if (complete(oldLocation) && complete(newLocation)) {
                    String basis = sameText(old, before, next, after) ? "IDENTICAL_STATEMENT_TEXT" : "GUMTREE_STATEMENT";
                    statements.add(new StatementCorrespondence(oldLocation, newLocation, basis,
                            old.sourceInvocation(before), next.sourceInvocation(after),
                            old.inLambda(before) ? Boolean.TRUE : null,
                            next.inLambda(after) ? Boolean.TRUE : null));
                    continue;
                }
                if (oldLines.contains(oldLocation.line()) || newLines.contains(newLocation.line())) {
                    note("STATEMENT_MAPPING_UNRESOLVED", "BOTH", "Mapped statement lacks a JVM method location.",
                            null, oldLocation);
                }
            } else if (methods.containsKey(old.methodOf(before)) && after != null) {
                note("STATEMENT_MAPPING_UNRESOLVED", "BOTH", "Candidate does not have a mapped parent or an identical subtree.",
                        null, old.at(before));
            }
        }

        if (!old.path.equals(next.path)) {
            emit("MOVE", "CODE", old.at(0), next.at(0), pair.match_basis(), "CompilationUnit");
        }
        Set<List<Location>> emitted = new HashSet<>();
        for (Action action : new ChawatheScriptGenerator().computeActions(mapping)) {
            Tree before = action instanceof Insert ? null : action.getNode();
            Tree after = action instanceof Insert ? action.getNode()
                    : before == null ? null : mapping.getDstForSrc(before);
            if (before != null && !oldNodes.contains(before) || after != null && !newNodes.contains(after)) continue;
            if (hasAncestor(before, ambiguousStatements) || hasAncestor(after, ambiguousStatements)) continue;
            String kind = action instanceof Insert ? "ADD" : action instanceof Delete ? "DELETE"
                    : action instanceof Move ? "MOVE" : "UPDATE";
            if (before == null && coveredByUnmappedAncestor(after, next, mapping, false)
                    || after == null && coveredByUnmappedAncestor(before, old, mapping, true)) continue;
            Location oldLocation = before == null ? null : old.at(before);
            Location newLocation = after == null ? null : next.at(after);
            boolean oldChanged = oldLocation != null && oldLines.contains(oldLocation.line());
            boolean newChanged = newLocation != null && newLines.contains(newLocation.line());
            if (!oldChanged && !newChanged) continue;
            if (action instanceof Move && sameText(old, before, next, after)
                    && (before.getType().name.equals("ImportDeclaration")
                    && before.getParent() == old.root && after.getParent() == next.root
                    || mapping.getDstForSrc(before.getParent()) == after.getParent()
                    && relativeOrderPreserved(before, after, mapping)
                    || (!old.statements.containsKey(before) && !old.methods.containsKey(before)
                    && Objects.equals(oldLocation.line(), newLocation.line())
                    && Objects.equals(oldLocation.column(), newLocation.column())))) continue;
            String basis = "GUMTREE_EDIT_SCRIPT";
            Tree oldAnchor = before;
            Tree newAnchor = after;
            Tree oldFormal = old.formalOf(before);
            Tree newFormal = next.formalOf(after);
            if (before == null || after == null) {
                boolean removing = after == null;
                Tree edited = removing ? before : after;
                Tree formal = removing ? oldFormal : newFormal;
                EditAnchor anchor = null;
                if (formal == null) {
                    anchor = enclosingModifiedAnchor(edited, removing ? old : next,
                            removing ? next : old, mapping, removing);
                } else if (edited != formal) {
                    Tree paired = removing ? mapping.getDstForSrc(formal) : mapping.getSrcForDst(formal);
                    JavaSource other = removing ? next : old;
                    if (paired != null && other.formalOf(paired) == paired) {
                        if (removing) newFormal = paired;
                        else oldFormal = paired;
                        anchor = new EditAnchor(paired, "GUMTREE_MAPPED_PARAMETER_EDIT");
                    }
                }
                if (anchor != null) {
                    if (removing) {
                        newAnchor = anchor.counterpart();
                        newLocation = next.at(newAnchor);
                    } else {
                        oldAnchor = anchor.counterpart();
                        oldLocation = old.at(oldAnchor);
                    }
                    kind = "UPDATE";
                    basis = anchor.basis();
                }
            }
            if (emitted.add(Arrays.asList(oldLocation, newLocation))) {
                Integer oldParameter = old.formalIndex(oldFormal);
                Integer newParameter = next.formalIndex(newFormal);
                var indices = oldParameter == null && newParameter == null ? null
                        : new ParameterIndices(oldParameter, newParameter);
                Map<String, Object> targets = new LinkedHashMap<>();
                // A mapped counterpart can supply local definitions, never a synthetic method/field edit.
                var left = before == null ? old.localTarget(oldAnchor) : old.declarationTarget(before);
                var right = after == null ? next.localTarget(newAnchor) : next.declarationTarget(after);
                if (left != null) targets.put("old", left);
                if (right != null) targets.put("new", right);
                emit(kind, "CODE", oldLocation, newLocation, basis, action.getNode().getType().name, indices, targets,
                        EditEvidence.of(old, oldAnchor), EditEvidence.of(next, newAnchor));
            }
        }
        commentChanges(old, next, oldLines, newLines, methods);
        collectUnmapped(old, mapping, true, oldLines, deleted);
        collectUnmapped(next, mapping, false, newLines, added);
    }

    private static EditAnchor enclosingModifiedAnchor(Tree edited, JavaSource side, JavaSource other,
                                                       MappingStore mapping, boolean old) {
        if (side.statements.containsKey(edited) || side.methods.containsKey(edited)) return null;
        Tree closest = null;
        for (Tree cursor = edited.getParent(); cursor != null; cursor = cursor.getParent()) {
            Tree paired = old ? mapping.getDstForSrc(cursor) : mapping.getSrcForDst(cursor);
            if (closest == null) closest = paired;
            if (side.statements.containsKey(cursor)) {
                if (paired == null || !other.statements.containsKey(paired)) return null;
                Tree src = old ? cursor : paired;
                Tree dst = old ? paired : cursor;
                if (!reliableStatement(src, dst, mapping)) return null;
                Tree anchor = hasAncestor(closest, Set.of(paired)) ? closest : paired;
                return new EditAnchor(anchor, "GUMTREE_MAPPED_STATEMENT_EDIT");
            }
            if (side.methods.containsKey(cursor)) {
                return paired != null && other.methods.containsKey(paired) && edited.getParent() == cursor
                        ? new EditAnchor(paired, "GUMTREE_MAPPED_METHOD_EDIT") : null;
            }
            if (side.owners.containsKey(cursor)) return null;
        }
        return null;
    }

    private static void refineAligned(MappingStore mapping, Tree before, Tree after) {
        for (Tree left : before.getChildren()) {
            List<Tree> sameShape = after.getChildren().stream().filter(left::isIsomorphicTo).toList();
            if (sameShape.size() == 1 && before.getChildren().stream().filter(left::isIsomorphicTo).count() == 1) {
                linkSubtree(mapping, left, sameShape.get(0));
            }
        }
        // Multiple IfStatement siblings can be distinguished by their full condition.
        Set<Tree> guarded = Collections.newSetFromMap(new IdentityHashMap<>());
        for (Tree left : before.getChildren()) {
            Tree condition = ifCondition(left);
            if (condition == null) continue;
            var candidates = after.getChildren().stream().filter(node -> sameCondition(condition, node)).toList();
            if (candidates.size() != 1 || before.getChildren().stream().filter(node -> sameCondition(condition, node)).count() != 1) continue;
            Tree right = candidates.get(0);
            link(mapping, left, right);
            guarded.add(left);
            if (!left.isIsomorphicTo(right)) refineAligned(mapping, left, right);
        }
        for (Tree left : before.getChildren()) {
            if (guarded.contains(left)) continue;
            if (before.getChildren().stream().filter(left::hasSameType).count() != 1) continue;
            var candidates = after.getChildren().stream().filter(left::hasSameType).toList();
            if (candidates.size() != 1) continue;
            Tree right = candidates.get(0);
            Tree currentRight = mapping.getDstForSrc(left);
            Tree currentLeft = mapping.getSrcForDst(right);
            if (!mapping.has(left, right) && (supportedExactMatch(left, currentRight, mapping)
                    || supportedExactMatch(currentLeft, right, mapping))) continue;
            link(mapping, left, right);
            if (!left.isIsomorphicTo(right)) refineAligned(mapping, left, right);
        }
    }

    private static Tree ifCondition(Tree node) {
        return node.getType().name.equals("IfStatement") && !node.isLeaf() ? node.getChild(0) : null;
    }

    private static boolean sameCondition(Tree condition, Tree node) {
        Tree candidate = ifCondition(node);
        return candidate != null && condition.isIsomorphicTo(candidate);
    }

    private static boolean supportedExactMatch(Tree before, Tree after, MappingStore mapping) {
        return before != null && after != null && before.isIsomorphicTo(after) && !unsupportedMove(before, after, mapping);
    }

    private static boolean unsupportedMove(Tree before, Tree after, MappingStore mapping) {
        if (mapping.getDstForSrc(before.getParent()) == after.getParent()) return false;
        if (!before.isIsomorphicTo(after)) return true;
        Tree oldGuard = enclosingIf(before);
        Tree newGuard = enclosingIf(after);
        return oldGuard != null && newGuard != null && mapping.getDstForSrc(oldGuard) != newGuard;
    }

    private void pruneUnsupportedMoves(JavaSource old, JavaSource next, MappingStore mapping) {
        Set<Tree> reported = Collections.newSetFromMap(new IdentityHashMap<>());
        List<Tree> rejected = new ArrayList<>();
        do {
            rejected.clear();
            for (Tree before : old.root.preOrder()) {
                Tree after = mapping.getDstForSrc(before);
                if (after != null && old.methodOf(before) != null && next.methodOf(after) != null
                        && unsupportedMove(before, after, mapping)) rejected.add(before);
            }
            for (Tree before : rejected) {
                Tree after = mapping.getDstForSrc(before);
                mapping.removeMapping(before, after);
                Tree statement = before;
                while (statement != null && !old.statements.containsKey(statement)) statement = statement.getParent();
                if (statement != null && reported.add(statement)) {
                    Location candidate = next.at(after);
                    note("STATEMENT_MAPPING_UNRESOLVED", "BOTH",
                            "GumTree candidate at NEW " + candidate.path() + ':' + candidate.line()
                                    + " has no corroborating statement or guard context.", null, old.at(statement));
                }
            }
        } while (!rejected.isEmpty());
    }

    private static Tree enclosingIf(Tree node) {
        for (Tree parent = node.getParent(); parent != null; parent = parent.getParent()) {
            if (ifCondition(parent) != null) return parent;
        }
        return null;
    }

    private static void linkSubtree(MappingStore mapping, Tree before, Tree after) {
        link(mapping, before, after);
        for (int i = 0; i < before.getChildren().size(); i++) {
            linkSubtree(mapping, before.getChild(i), after.getChild(i));
        }
    }

    private static void unlinkSubtree(MappingStore mapping, Tree root) {
        for (Tree node : root.preOrder()) {
            Tree destination = mapping.getDstForSrc(node);
            if (destination != null) mapping.removeMapping(node, destination);
        }
    }

    private static boolean relativeOrderPreserved(Tree before, Tree after, MappingStore mapping) {
        for (Tree sibling : before.getParent().getChildren()) {
            Tree mapped = mapping.getDstForSrc(sibling);
            if (mapped != null && mapped.getParent() == after.getParent()
                    && (sibling.positionInParent() < before.positionInParent())
                    != (mapped.positionInParent() < after.positionInParent())) return false;
        }
        return true;
    }

    private static boolean coveredByUnmappedAncestor(Tree node, JavaSource source, MappingStore mapping, boolean old) {
        if (node == null || source.methods.containsKey(node) || source.statements.containsKey(node)) return false;
        Tree parent = node.getParent();
        return parent != null && (old ? !mapping.isSrcMapped(parent) : !mapping.isDstMapped(parent));
    }

    private static boolean complete(Location location) {
        return location.binary_class_name() != null && location.method_descriptor() != null && location.line() != null;
    }

    private static boolean reliableStatement(Tree before, Tree after, MappingStore mapping) {
        return before.isIsomorphicTo(after) || mapping.getDstForSrc(before.getParent()) == after.getParent();
    }

    private static boolean hasAncestor(Tree node, Set<Tree> ancestors) {
        for (Tree current = node; current != null; current = current.getParent()) {
            if (ancestors.contains(current)) return true;
        }
        return false;
    }

    private void rejectConditionalSplit(JavaSource conditional, Tree method, JavaSource branch, Tree branchMethod,
                                        MappingStore mapping, Set<Tree> rejected, boolean old) {
        for (Tree statement : conditional.statements.keySet()) {
            if (conditional.methodOf(statement) != method || !conditionalReturn(statement)) continue;
            Tree paired = old ? mapping.getDstForSrc(statement) : mapping.getSrcForDst(statement);
            if (paired == null || conditionalReturn(paired)) continue;
            boolean competingReturn = branch.statements.keySet().stream().anyMatch(candidate ->
                    candidate != paired && branch.methodOf(candidate) == branchMethod && candidate.hasSameType(statement)
                            && !(old ? mapping.isDstMapped(candidate) : mapping.isSrcMapped(candidate)));
            if (!competingReturn) continue;
            if (old) {
                unlinkSubtree(mapping, statement);
            } else {
                for (Tree node : statement.preOrder()) {
                    Tree origin = mapping.getSrcForDst(node);
                    if (origin != null) mapping.removeMapping(origin, node);
                }
            }
            rejected.add(statement);
            Location location = conditional.at(statement);
            String id = emit("UPDATE", "CODE", old ? location : null, old ? null : location, null, statement.getType().name);
            note("STATEMENT_MAPPING_UNRESOLVED", old ? "NEW" : "OLD",
                    "Conditional return has multiple candidate returns across the restructuring.", id, branch.at(paired));
        }
    }

    private static boolean conditionalReturn(Tree statement) {
        return statement.getType().name.equals("ReturnStatement") && statement.getChildren().stream()
                .anyMatch(child -> child.getType().name.equals("ConditionalExpression"));
    }

    private Map<Tree, Tree> pairMethods(JavaSource old, JavaSource next) {
        Map<MethodKey, List<Tree>> oldGroups = groupMethods(old);
        Map<MethodKey, List<Tree>> newGroups = groupMethods(next);
        Map<Tree, Tree> result = new LinkedHashMap<>();
        Set<Tree> used = Collections.newSetFromMap(new IdentityHashMap<>());
        Set<Tree> conflicting = Collections.newSetFromMap(new IdentityHashMap<>());
        for (var item : oldGroups.entrySet()) {
            MethodKey key = item.getKey();
            List<Tree> candidates = newGroups.getOrDefault(key, List.of());
            if (key.descriptor() == null || item.getValue().size() != 1 || candidates.size() != 1) continue;
            Tree before = item.getValue().get(0);
            Tree after = candidates.get(0);
            if (!sameNonemptyBody(old, before, next, after)
                    && (hasOtherBodyMatch(old, before, next, after) || hasOtherBodyMatch(next, after, old, before))) {
                conflicting.add(before);
                used.add(after);
                note("METHOD_MAPPING_UNRESOLVED", "BOTH", "Exact JVM method identity conflicts with an unchanged body in another overload.",
                        null, old.at(before));
                continue;
            }
            result.put(before, after);
            used.add(after);
        }
        Map<Tree, List<Tree>> signatureCandidates = new LinkedHashMap<>();
        Map<Tree, Integer> incoming = new IdentityHashMap<>();
        for (Tree before : old.methods.keySet()) {
            if (result.containsKey(before) || conflicting.contains(before)) continue;
            Location location = old.at(before);
            List<Tree> candidates = next.methods.keySet().stream()
                    .filter(node -> !used.contains(node) && sameMethodGroup(location, next.at(node))).toList();
            if (candidates.isEmpty()) continue;
            var supported = candidates.stream().filter(after ->
                    singleParameterEdit(location.method_descriptor(), next.at(after).method_descriptor())
                            && sharedBody(old, before, next, after)).toList();
            signatureCandidates.put(before, supported);
            supported.forEach(after -> incoming.merge(after, 1, Integer::sum));
        }
        signatureCandidates.forEach((before, candidates) -> {
            if (candidates.size() == 1 && incoming.get(candidates.get(0)) == 1) {
                result.put(before, candidates.get(0));
            } else {
                note("METHOD_MAPPING_UNRESOLVED", "BOTH", "Remaining same-name method candidates cannot be paired uniquely by signature and body evidence.",
                        null, old.at(before));
            }
        });
        return result;
    }

    private static boolean hasOtherBodyMatch(JavaSource source, Tree original, JavaSource other, Tree proposed) {
        Location location = source.at(original);
        return other.methods.keySet().stream().anyMatch(candidate -> candidate != proposed
                && sameMethodGroup(location, other.at(candidate)) && sameNonemptyBody(source, original, other, candidate));
    }

    private static boolean sameNonemptyBody(JavaSource first, Tree left, JavaSource second, Tree right) {
        var before = first.methods.get(left).getBody();
        var after = second.methods.get(right).getBody();
        return before != null && after != null && !before.statements().isEmpty() && before.toString().equals(after.toString());
    }

    private static boolean singleParameterEdit(String old, String next) {
        if (old == null || next == null) return false;
        int oldEnd = old.indexOf(')');
        int newEnd = next.indexOf(')');
        if (!old.substring(oldEnd).equals(next.substring(newEnd))) return false;
        var before = DESCRIPTOR_TYPE.matcher(old.substring(1, oldEnd)).results().map(match -> match.group()).toList();
        var after = DESCRIPTOR_TYPE.matcher(next.substring(1, newEnd)).results().map(match -> match.group()).toList();
        var shorter = before.size() < after.size() ? before : after;
        var longer = before.size() < after.size() ? after : before;
        if (longer.size() != shorter.size() + 1) return false;
        int matched = 0;
        for (String type : longer) {
            if (matched < shorter.size() && type.equals(shorter.get(matched))) matched++;
        }
        return matched == shorter.size();
    }

    private static boolean sharedBody(JavaSource old, Tree before, JavaSource next, Tree after) {
        var left = old.methods.get(before).getBody();
        var right = next.methods.get(after).getBody();
        if (left == null || right == null) return false;
        for (Object a : left.statements()) {
            for (Object b : right.statements()) {
                if (a.toString().equals(b.toString())) return true;
            }
        }
        return left.statements().size() == 1 && right.statements().size() == 1
                && left.statements().get(0) instanceof ReturnStatement a
                && right.statements().get(0) instanceof ReturnStatement b
                && a.getExpression() instanceof MethodInvocation x && b.getExpression() instanceof MethodInvocation y
                && x.getName().getIdentifier().equals(y.getName().getIdentifier())
                && Objects.equals(Objects.toString(x.getExpression(), null), Objects.toString(y.getExpression(), null));
    }

    private Set<Tree> findMovedBodies(JavaSource old, JavaSource next, Map<Tree, Tree> methods) {
        Set<Tree> result = Collections.newSetFromMap(new IdentityHashMap<>());
        Set<Tree> paired = new HashSet<>(methods.values());
        var unpaired = next.methods.keySet().stream().filter(method -> !paired.contains(method)).toList();
        for (Tree before : old.methods.keySet()) {
            if (methods.containsKey(before)) continue;
            Location origin = old.at(before);
            if (!complete(origin)) continue;
            var candidates = unpaired.stream().filter(candidate -> {
                Location target = next.at(candidate);
                return origin.binary_class_name().equals(target.binary_class_name())
                        && origin.method_descriptor().equals(target.method_descriptor())
                        && !origin.method_name().equals(target.method_name())
                        && sameNonemptyBody(old, before, next, candidate);
            }).map(next::at).toList();
            if (!candidates.isEmpty()) {
                note("MOVE_MAPPING_UNRESOLVED", "OLD", "Identical body in unpaired NEW method(s): " + candidates.stream()
                        .map(location -> location.method_name() + ':' + location.line()).toList(), null, origin);
            }
        }
        for (var pair : methods.entrySet()) {
            Tree before = pair.getKey();
            var body = bodyStatements(old, before);
            if (body.size() < 3) continue;
            long sameMethodOverlap = overlap(body, bodyStatements(next, pair.getValue()));
            if (sameMethodOverlap == body.size()) continue;
            List<Location> candidates = new ArrayList<>();
            Location origin = old.at(before);
            for (Tree method : unpaired) {
                Location location = next.at(method);
                if (!Objects.equals(origin.binary_class_name(), location.binary_class_name())) continue;
                long candidateOverlap = overlap(body, bodyStatements(next, method));
                if (candidateOverlap * 3 >= body.size() * 2 && candidateOverlap > sameMethodOverlap) {
                    candidates.add(location);
                }
            }
            if (!candidates.isEmpty()) {
                result.add(before);
                String message = "Body statements overlap more with unpaired NEW method(s): " + candidates.stream()
                        .map(location -> location.method_name() + ':' + location.line()).toList();
                note("MOVE_MAPPING_UNRESOLVED", "OLD", message, null, origin);
            }
        }
        return result;
    }

    private static Set<String> bodyStatements(JavaSource source, Tree node) {
        var body = source.methods.get(node).getBody();
        Set<String> statements = new HashSet<>();
        if (body != null) for (Object statement : body.statements()) statements.add(statement.toString());
        return statements;
    }

    private static long overlap(Set<String> left, Set<String> right) {
        return left.stream().filter(right::contains).count();
    }

    private static Map<MethodKey, List<Tree>> groupMethods(JavaSource source) {
        Map<MethodKey, List<Tree>> groups = new LinkedHashMap<>();
        for (Tree method : source.methods.keySet()) {
            Location loc = source.at(method);
            if (loc.binary_class_name() == null) continue;
            var key = new MethodKey(loc.binary_class_name(), loc.method_name(), loc.method_descriptor());
            groups.computeIfAbsent(key, ignored -> new ArrayList<>()).add(method);
        }
        return groups;
    }

    private static boolean sameMethodGroup(Location first, Location second) {
        return first.binary_class_name() != null && Objects.equals(first.binary_class_name(), second.binary_class_name())
                && Objects.equals(first.method_name(), second.method_name());
    }

    private static boolean sameOwner(JavaSource old, Tree before, JavaSource next, Tree after) {
        Tree left = old.ownerOf(before);
        Tree right = next.ownerOf(after);
        if (left == null || right == null) return left == right;
        String leftName = old.binaryName(old.owners.get(left));
        return leftName != null && leftName.equals(next.binaryName(next.owners.get(right)));
    }

    private static Map<String, Tree> namedTypes(JavaSource source, Set<Tree> nodes) {
        Map<String, Tree> result = new LinkedHashMap<>();
        for (Tree node : source.root.preOrder()) {
            if (!nodes.contains(node)) continue;
            ASTNode owner = source.owners.get(node);
            if (!(owner instanceof AbstractTypeDeclaration)) continue;
            String name = source.binaryName(owner);
            if (name != null) result.put(name, node);
        }
        return result;
    }

    private static void anchorUnchangedHeader(JavaSource old, Tree before, JavaSource next, Tree after, MappingStore mapping) {
        for (Tree left : before.getChildren()) {
            String kind = left.getType().name;
            if (!Set.of("Modifier", "TYPE_DECLARATION_KIND", "SimpleName").contains(kind)) continue;
            var candidates = after.getChildren().stream().filter(right -> left.isIsomorphicTo(right)
                    && sameText(old, left, next, right)).toList();
            if (candidates.size() == 1 && before.getChildren().stream().filter(left::isIsomorphicTo).count() == 1) {
                link(mapping, left, candidates.get(0));
            }
        }
    }

    private static boolean sameText(JavaSource old, Tree before, JavaSource next, Tree after) {
        String text = old.textOf(before);
        return text != null && text.equals(next.textOf(after));
    }

    private static Set<Tree> identityNodes(Tree root) {
        Set<Tree> nodes = Collections.newSetFromMap(new IdentityHashMap<>());
        root.preOrder().forEach(nodes::add);
        return nodes;
    }

    private static void link(MappingStore mapping, Tree before, Tree after) {
        Tree previousNew = mapping.getDstForSrc(before);
        if (previousNew != null) mapping.removeMapping(before, previousNew);
        Tree previousOld = mapping.getSrcForDst(after);
        if (previousOld != null) mapping.removeMapping(previousOld, after);
        mapping.addMapping(before, after);
    }

    private void wholeFile(JavaSource source, String kind) {
        boolean isOld = kind.equals("DELETE");
        fileLocation(kind, source.at(0), "CompilationUnit");
        for (var declarations : List.of(source.methods.keySet(), source.fields.keySet())) {
            for (Tree node : declarations) {
                Location loc = source.at(node);
                var target = source.declarationTarget(node);
                emit(kind, "CODE", isOld ? loc : null, isOld ? null : loc, "FILE_DIFF", node.getType().name,
                        null, target == null ? Map.of() : Map.of(isOld ? "old" : "new", target));
            }
        }
        for (Tree statement : source.statements.keySet()) {
            Location loc = source.at(statement);
            EditEvidence evidence = EditEvidence.of(source, statement);
            emit(kind, "CODE", isOld ? loc : null, isOld ? null : loc, "FILE_DIFF", statement.getType().name,
                    null, Map.of(), isOld ? evidence : EditEvidence.EMPTY, isOld ? EditEvidence.EMPTY : evidence);
        }
        for (Object item : source.unit.getCommentList()) {
            Comment comment = (Comment) item;
            Location loc = source.at(comment.getStartPosition());
            emit(kind, "COMMENT", isOld ? loc : null, isOld ? null : loc, "FILE_DIFF", comment.getClass().getSimpleName());
        }
        collectUnmapped(source, null, isOld, null, isOld ? deleted : added);
    }

    private void fileLocation(String kind, Location loc, String type) {
        boolean isOld = kind.equals("DELETE");
        emit(kind, "CODE", isOld ? loc : null, isOld ? null : loc, "FILE_DIFF", type);
    }

    private record CommentKey(MethodKey owner, String type, String text, int unchangedLinesBeforeHunk) {}
    private record CommentAnchor(Location location, String prefix, String suffix) {}

    private static MethodKey methodKey(Location location) {
        return new MethodKey(location.binary_class_name(), location.method_name(), location.method_descriptor());
    }

    private static Map<CommentKey, List<CommentAnchor>> changedComments(JavaSource source, Set<Integer> changedLines,
                                                                       Map<MethodKey, MethodKey> mappedMethods) {
        List<Integer> edits = changedLines.stream().sorted().toList();
        Map<CommentKey, List<CommentAnchor>> result = new LinkedHashMap<>();
        for (Object entry : source.unit.getCommentList()) {
            Comment comment = (Comment) entry;
            int start = comment.getStartPosition();
            int end = start + comment.getLength();
            Location loc = source.at(start);
            MethodKey owner = methodKey(loc);
            int last = source.unit.getLineNumber(end - 1);
            int index = Collections.binarySearch(edits, loc.line());
            if (index < 0) index = -index - 1;
            if (index == edits.size() || edits.get(index) > last) continue;

            int changedLine = edits.get(index);
            // Both sides of a diff hunk follow the same number of unchanged lines.
            int unchangedLinesBeforeHunk = changedLine - 1 - index;
            int nextLine = source.unit.getPosition(last + 1, 0);
            String prefix = source.text.substring(start - loc.column() + 1, start).strip();
            String suffix = source.text.substring(end, nextLine < 0 ? source.text.length() : nextLine).strip();
            String text = source.text.substring(start, end).replace("\r\n", "\n");
            var key = new CommentKey(mappedMethods.getOrDefault(owner, owner), comment.getClass().getSimpleName(),
                    text, unchangedLinesBeforeHunk);
            if (changedLine != loc.line()) {
                loc = new Location(loc.path(), loc.binary_class_name(), loc.method_name(), loc.method_descriptor(),
                        changedLine, 1);
            }
            result.computeIfAbsent(key, ignored -> new ArrayList<>()).add(new CommentAnchor(loc, prefix, suffix));
        }
        return result;
    }

    private static void matchCommentContext(List<CommentAnchor> before, List<CommentAnchor> after,
                                            Function<CommentAnchor, String> contextOf) {
        Map<String, Deque<CommentAnchor>> candidates = new HashMap<>();
        for (CommentAnchor anchor : after) {
            String context = contextOf.apply(anchor);
            if (!context.isBlank()) candidates.computeIfAbsent(context, ignored -> new ArrayDeque<>()).addLast(anchor);
        }
        Set<CommentAnchor> matched = new HashSet<>();
        before.removeIf(anchor -> {
            Deque<CommentAnchor> matches = candidates.get(contextOf.apply(anchor));
            if (matches == null || matches.isEmpty()) return false;
            matched.add(matches.removeFirst());
            return true;
        });
        after.removeIf(matched::contains);
    }

    private void commentChanges(JavaSource old, JavaSource next, Set<Integer> oldLines, Set<Integer> newLines,
                                Map<Tree, Tree> methods) {
        Map<MethodKey, MethodKey> aliases = new HashMap<>();
        methods.forEach((before, after) -> aliases.put(methodKey(next.at(after)), methodKey(old.at(before))));
        var before = changedComments(old, oldLines, Map.of());
        var after = changedComments(next, newLines, aliases);
        before.forEach((key, locations) -> {
            var matches = after.get(key);
            if (matches != null) {
                if (locations.size() > 1 || matches.size() > 1) {
                    matchCommentContext(locations, matches, anchor -> anchor.prefix() + '\n' + anchor.suffix());
                    matchCommentContext(locations, matches, CommentAnchor::suffix);
                    matchCommentContext(locations, matches, CommentAnchor::prefix);
                }
                // Remaining identical comments in this hunk are paired in source order.
                int count = Math.min(locations.size(), matches.size());
                locations.subList(0, count).clear();
                matches.subList(0, count).clear();
            }
            for (CommentAnchor anchor : locations) {
                emit("DELETE", "COMMENT", anchor.location(), null, "JDT_COMMENT_TEXT", key.type());
            }
        });
        after.forEach((key, locations) -> {
            for (CommentAnchor anchor : locations) {
                emit("ADD", "COMMENT", null, anchor.location(), "JDT_COMMENT_TEXT", key.type());
            }
        });
    }

    private static void collectUnmapped(JavaSource source, MappingStore mapping, boolean old, Set<Integer> lines,
                                        List<MoveCandidate> candidates) {
        for (Tree tree : source.statements.keySet()) {
            boolean matched = mapping != null && (old ? mapping.isSrcMapped(tree) : mapping.isDstMapped(tree));
            String text = source.textOf(tree);
            if (matched || text == null || tree.getChildren().stream().allMatch(Tree::isLeaf)) continue;
            Location loc = source.at(tree);
            if (complete(loc) && (lines == null || lines.contains(loc.line()))) candidates.add(new MoveCandidate(loc, text.strip()));
        }
    }

    private void reportUnmatchedMoves() {
        Map<String, List<MoveCandidate>> byText = new HashMap<>();
        for (MoveCandidate candidate : added) byText.computeIfAbsent(candidate.text(), ignored -> new ArrayList<>()).add(candidate);
        for (MoveCandidate before : deleted) {
            var candidates = byText.getOrDefault(before.text(), List.of()).stream()
                    .filter(after -> !sameRoutine(before.location(), after.location())).toList();
            if (!candidates.isEmpty()) {
                String message = "Identical text in unmatched NEW statements: " + candidates.stream()
                        .map(after -> after.location().path() + ':' + after.location().line()).distinct().toList();
                note("MOVE_MAPPING_UNRESOLVED", "OLD", message, null, before.location());
            }
        }
    }

    private static boolean sameRoutine(Location before, Location after) {
        return before.path().equals(after.path()) && Objects.equals(before.binary_class_name(), after.binary_class_name())
                && Objects.equals(before.method_name(), after.method_name())
                && Objects.equals(before.method_descriptor(), after.method_descriptor());
    }

    private String emit(String kind, String scope, Location old, Location next, String basis, String type) {
        return emit(kind, scope, old, next, basis, type, null, Map.of());
    }

    private String emit(String kind, String scope, Location old, Location next, String basis, String type,
                        ParameterIndices indices, Map<String, Object> targets) {
        return emit(kind, scope, old, next, basis, type, indices, targets, EditEvidence.EMPTY, EditEvidence.EMPTY);
    }

    private String emit(String kind, String scope, Location old, Location next, String basis, String type,
                        ParameterIndices indices, Map<String, Object> targets,
                        EditEvidence before, EditEvidence after) {
        String id = "c" + (changes.size() + 1);
        changes.add(new Change(id, kind, scope, old, next, basis, type, indices, targets,
                before.invocation(), after.invocation(), before.inLambda(), after.inLambda(),
                before.range(), after.range(), before.hint(), after.hint()));
        if (scope.equals("CODE")) {
            if (old != null && !complete(old) && !(type.equals("FieldDeclaration") && targets.containsKey("old"))) missingLocation("OLD", id, old);
            if (next != null && !complete(next) && !(type.equals("FieldDeclaration") && targets.containsKey("new"))) missingLocation("NEW", id, next);
        }
        return id;
    }

    private void missingLocation(String side, String id, Location location) {
        String reason = location.method_name() == null ? "No enclosing JVM method was identified for this edit."
                : "Could not resolve complete JVM method coordinates from this source and classpath.";
        note("JVM_LOCATION_UNRESOLVED", side, reason, id, location);
    }

    private void note(String code, String side, String message, String id, Location location) {
        diagnostics.add(new Diagnostic(code, side, message, id, location));
    }
}
