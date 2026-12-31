import com.sun.source.tree.AnnotationTree;
import com.sun.source.tree.BlockTree;
import com.sun.source.tree.BinaryTree;
import com.sun.source.tree.CatchTree;
import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.ConditionalExpressionTree;
import com.sun.source.tree.EnhancedForLoopTree;
import com.sun.source.tree.IdentifierTree;
import com.sun.source.tree.IfTree;
import com.sun.source.tree.ImportTree;
import com.sun.source.tree.LambdaExpressionTree;
import com.sun.source.tree.LiteralTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.tree.MemberReferenceTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.ModifiersTree;
import com.sun.source.tree.NewClassTree;
import com.sun.source.tree.ParameterizedTypeTree;
import com.sun.source.tree.ParenthesizedTree;
import com.sun.source.tree.StatementTree;
import com.sun.source.tree.SwitchExpressionTree;
import com.sun.source.tree.SwitchTree;
import com.sun.source.tree.Tree;
import com.sun.source.tree.TypeCastTree;
import com.sun.source.tree.VariableTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreePath;
import com.sun.source.util.TreePathScanner;
import com.sun.source.util.TreeScanner;
import com.sun.source.util.Trees;

import javax.tools.Diagnostic;
import javax.tools.JavaCompiler;
import javax.tools.SimpleJavaFileObject;
import javax.tools.ToolProvider;
import javax.tools.StandardJavaFileManager;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

class BackendReview extends TreePathScanner<Void, Boolean> {
    private static final Pattern TRIVIA = Pattern.compile("\\s++|//[^\\r\\n]*+|/\\*.*?\\*/", Pattern.DOTALL);
    private final int index;
    private final CompilationUnitTree unit;
    private final SourcePositions positions;
    private final String source;
    private final Map<String, List<Tree>> strings = new LinkedHashMap<>();

    BackendReview(int index, CompilationUnitTree unit, SourcePositions positions, String source) {
        this.index = index;
        this.unit = unit;
        this.positions = positions;
        this.source = source;
    }

    private long start(Tree tree) {
        return positions.getStartPosition(unit, tree);
    }

    // javac exposes the operands, but not the operator or the inferred var token.
    private int tokenAfter(Tree previous) {
        int offset = Math.toIntExact(positions.getEndPosition(unit, previous));
        Matcher trivia = TRIVIA.matcher(source);
        while (trivia.region(offset, source.length()).lookingAt()) {
            offset = trivia.end();
        }
        return offset;
    }

    private void reportAt(String rule, long... offsets) {
        StringBuilder result = new StringBuilder(index + " " + rule);
        for (long offset : offsets) {
            result.append(' ').append(unit.getLineMap().getLineNumber(offset));
        }
        System.out.println(result);
    }

    private void report(String rule, Tree... markers) {
        long[] offsets = new long[markers.length];
        for (int i = 0; i < markers.length; i++) offsets[i] = start(markers[i]);
        reportAt(rule, offsets);
    }

    private static String simpleName(Tree type) {
        String name = type.toString();
        return name.substring(name.lastIndexOf('.') + 1);
    }

    @Override
    public Void visitConditionalExpression(ConditionalExpressionTree tree, Boolean boot) {
        reportAt("ternary_expression", start(tree), tokenAfter(tree.getCondition()),
                start(tree.getTrueExpression()), tokenAfter(tree.getTrueExpression()), start(tree.getFalseExpression()));
        return super.visitConditionalExpression(tree, boot);
    }

    @Override
    public Void visitBinary(BinaryTree tree, Boolean boot) {
        if (tree.getKind() != Tree.Kind.EQUAL_TO && tree.getKind() != Tree.Kind.NOT_EQUAL_TO) {
            return super.visitBinary(tree, boot);
        }
        Tree left = unparenthesized(tree.getLeftOperand());
        Tree right = unparenthesized(tree.getRightOperand());
        if (left.getKind() == Tree.Kind.NULL_LITERAL || right.getKind() == Tree.Kind.NULL_LITERAL) {
            reportAt("direct_null_comparison", start(tree), start(left),
                    tokenAfter(tree.getLeftOperand()), start(tree.getRightOperand()), start(right));
        }
        return super.visitBinary(tree, boot);
    }

    private static Tree unparenthesized(Tree tree) {
        while (tree instanceof ParenthesizedTree parentheses) tree = parentheses.getExpression();
        return tree;
    }

    @Override
    public Void visitLiteral(LiteralTree tree, Boolean boot) {
        if (tree.getValue() instanceof String value && value.matches("[A-Za-z_][A-Za-z0-9_.:-]{2,}")) {
            // Annotation values and named constants already have a distinct contract.
            boolean excluded = false;
            for (TreePath path = getCurrentPath().getParentPath(); path != null; path = path.getParentPath()) {
                Tree parent = path.getLeaf();
                if (parent instanceof AnnotationTree) { excluded = true; break; }
                if (parent instanceof VariableTree variable
                        && variable.getModifiers().getFlags().contains(javax.lang.model.element.Modifier.STATIC)
                        && variable.getModifiers().getFlags().contains(javax.lang.model.element.Modifier.FINAL)) {
                    excluded = true; break;
                }
                if (parent instanceof MethodTree || parent instanceof ClassTree) break;
            }
            if (!excluded) strings.computeIfAbsent(value, key -> new ArrayList<>()).add(tree);
        }
        return super.visitLiteral(tree, boot);
    }

    private void reportRepeatedStrings() {
        for (List<Tree> occurrences : strings.values()) {
            if (occurrences.size() > 1) {
                report("repeated_string", occurrences.toArray(Tree[]::new));
            }
        }
    }

    @Override
    public Void visitMethodInvocation(MethodInvocationTree tree, Boolean boot) {
        if (tree.getMethodSelect() instanceof MemberSelectTree target && tree.getArguments().size() == 1) {
            Tree argument = unparenthesized(tree.getArguments().get(0));
            String method = target.getIdentifier().toString();
            if (method.equals("orElse") && (argument instanceof MethodInvocationTree || argument instanceof NewClassTree)) {
                report("fallback_call:eager_call", tree, argument);
            }
            if (method.equals("orElseGet") && argument instanceof MemberReferenceTree) {
                report("fallback_call:deferred_call", tree, argument);
            }
            if (method.equals("orElseGet") && argument instanceof LambdaExpressionTree lambda) {
                List<Tree> calls = new ArrayList<>();
                new TreeScanner<Void, Void>() {
                    @Override
                    public Void visitMethodInvocation(MethodInvocationTree call, Void unused) {
                        calls.add(call);
                        return super.visitMethodInvocation(call, unused);
                    }
                    @Override
                    public Void visitNewClass(NewClassTree creation, Void unused) {
                        calls.add(creation);
                        return super.visitNewClass(creation, unused);
                    }
                }.scan(lambda.getBody(), null);
                if (!calls.isEmpty()) {
                    calls.add(0, tree);
                    report("fallback_call:deferred_call", calls.toArray(Tree[]::new));
                }
            }
        }
        return super.visitMethodInvocation(tree, boot);
    }

    @Override
    public Void visitClass(ClassTree tree, Boolean parent) {
        boolean boot = tree.getModifiers().getAnnotations().stream()
            .anyMatch(a -> simpleName(a.getAnnotationType()).equals("SpringBootApplication"));
        return super.visitClass(tree, boot);
    }

    private void reportInferredType(VariableTree variable) {
        ModifiersTree modifiers = variable.getModifiers();
        long offset = start(variable);
        if (start(modifiers) >= 0) {
            offset = tokenAfter(modifiers);
        }
        reportAt("explicit_type", offset);
    }

    @Override
    public Void visitVariable(VariableTree tree, Boolean boot) {
        // At parse time javac leaves inferred local types and implicit lambda parameters null.
        if (!boot && tree.getType() == null && tree.getInitializer() != null) {
            reportInferredType(tree);
        }
        return super.visitVariable(tree, boot);
    }

    @Override
    public Void visitEnhancedForLoop(EnhancedForLoopTree tree, Boolean boot) {
        if (!boot && tree.getVariable().getType() == null) {
            reportInferredType(tree.getVariable());
        }
        return super.visitEnhancedForLoop(tree, boot);
    }

    // Associate evidence only with an unambiguous local/parameter in this method.
    private record Use(String reason, Tree marker) {}

    private static class MapUses extends TreePathScanner<Void, Void> {
        private final Map<String, Integer> declarations = new HashMap<>();
        private final Map<String, Use> reads = new HashMap<>();
        private final Map<String, Use> keys = new HashMap<>();
        private final Map<String, Use> outputs = new HashMap<>();

        @Override
        public Void visitClass(ClassTree tree, Void unused) {
            return null;
        }

        @Override
        public Void visitVariable(VariableTree tree, Void unused) {
            declarations.merge(tree.getName().toString(), 1, Integer::sum);
            return super.visitVariable(tree, unused);
        }

        private String readReason() {
            TreePath path = getCurrentPath();
            boolean direct = true;
            while (path.getParentPath() != null) {
                Tree child = path.getLeaf();
                path = path.getParentPath();
                Tree parent = path.getLeaf();
                if (direct && parent instanceof TypeCastTree) return "key_cast";
                if (parent.getKind() != Tree.Kind.PARENTHESIZED) direct = false;
                if ((parent instanceof IfTree branch && branch.getCondition() == child)
                        || (parent instanceof ConditionalExpressionTree choice && choice.getCondition() == child)
                        || (parent instanceof SwitchTree cases && cases.getExpression() == child)
                        || (parent instanceof SwitchExpressionTree expr && expr.getExpression() == child)) {
                    return "key_branch";
                }
                if (parent instanceof StatementTree || parent instanceof LambdaExpressionTree) break;
            }
            return null;
        }

        @Override
        public Void visitMethodInvocation(MethodInvocationTree call, Void unused) {
            if (!(call.getMethodSelect() instanceof MemberSelectTree target) || call.getArguments().isEmpty()) {
                return super.visitMethodInvocation(call, unused);
            }
            String operation = target.getIdentifier().toString();
            if (target.getExpression() instanceof IdentifierTree id
                    && List.of("get", "getOrDefault", "containsKey").contains(operation)
                    && call.getArguments().get(0).getKind() == Tree.Kind.STRING_LITERAL) {
                String name = id.getName().toString();
                keys.putIfAbsent(name, new Use("key_read", call));
                String reason = readReason();
                if (reason != null) reads.putIfAbsent(name, new Use(reason, call));
            }
            int last = call.getArguments().size() - 1;
            if (List.of("writeValueAsString", "writeValueAsBytes", "writeValue").contains(operation)
                    && call.getArguments().get(last) instanceof IdentifierTree id) {
                outputs.putIfAbsent(id.getName().toString(), new Use("json_write", call));
            }
            return super.visitMethodInvocation(call, unused);
        }

        Use evidence(String name) {
            if (declarations.getOrDefault(name, 0) != 1) return null;
            return reads.getOrDefault(name, outputs.getOrDefault(name, keys.get(name)));
        }
    }

    private final Map<Tree, MapUses> methodUses = new HashMap<>();

    private Tree annotation(ModifiersTree modifiers, String qualified) {
        for (AnnotationTree annotation : modifiers.getAnnotations()) {
            String type = annotation.getAnnotationType().toString();
            if (type.equals(qualified)) return annotation;
            if (!qualified.endsWith("." + type)) continue;
            for (ImportTree item : unit.getImports()) {
                String imported = item.getQualifiedIdentifier().toString();
                if (imported.equals(qualified) || imported.equals(qualified.substring(0, qualified.lastIndexOf('.')) + ".*")) {
                    return annotation;
                }
            }
        }
        return null;
    }

    private Use mapContext(Tree map) {
        boolean signature = false;
        String variable = null;
        for (TreePath path = getCurrentPath().getParentPath(); path != null; path = path.getParentPath()) {
            Tree owner = path.getLeaf();
            if (owner instanceof VariableTree var) {
                if (var.getType() == map) variable = var.getName().toString();
                Tree json = annotation(var.getModifiers(), "com.fasterxml.jackson.annotation.JsonValue");
                if (json != null) return new Use("json_annotation", json);
            }
            if (owner instanceof MethodTree method) {
                signature = method.getBody() == null;
                if (!signature && variable != null) {
                    MapUses uses = methodUses.get(method);
                    if (uses == null) {
                        uses = new MapUses();
                        uses.scan(path, null);
                        methodUses.put(method, uses);
                    }
                    Use evidence = uses.evidence(variable);
                    if (evidence != null) return evidence;
                }
                Tree json = annotation(method.getModifiers(), "com.fasterxml.jackson.annotation.JsonValue");
                if (json != null && method.getReturnType() == map) return new Use("json_annotation", json);
            }
            if (owner instanceof ClassTree type) {
                if (signature && type.getKind() == Tree.Kind.INTERFACE) {
                    Tree mapper = annotation(type.getModifiers(), "org.apache.ibatis.annotations.Mapper");
                    if (mapper != null) return new Use("mapper_signature", mapper);
                }
                break;
            }
        }
        return new Use("unknown", map);
    }

    @Override
    public Void visitParameterizedType(ParameterizedTypeTree tree, Boolean boot) {
        List<? extends Tree> args = tree.getTypeArguments();
        if (simpleName(tree.getType()).equals("Map") && args.size() == 2
                && simpleName(args.get(0)).equals("String") && simpleName(args.get(1)).equals("Object")) {
            Use context = mapContext(tree);
            report("dynamic_map:" + context.reason(), tree, context.marker());
        }
        return super.visitParameterizedType(tree, boot);
    }

    @Override
    public Void visitCatch(CatchTree tree, Boolean boot) {
        if (tree.getBlock().getStatements().isEmpty()) {
            report("ignored_exception", tree, tree.getBlock());
        }
        return super.visitCatch(tree, boot);
    }

    @Override
    public Void visitIf(IfTree tree, Boolean boot) {
        StatementTree alternative = tree.getElseStatement();
        StatementTree last = tree.getThenStatement();
        if (last instanceof BlockTree block && !block.getStatements().isEmpty()) {
            last = block.getStatements().get(block.getStatements().size() - 1);
        }
        if (alternative != null && !(alternative instanceof IfTree)) {
            switch (last.getKind()) {
                case RETURN, THROW, CONTINUE, BREAK -> report("else_after_exit", alternative, last);
            }
        }
        return super.visitIf(tree, boot);
    }

    public static void main(String[] args) throws Exception {
        JavaCompiler compiler = ToolProvider.getSystemJavaCompiler();
        String[] sources = new String(System.in.readAllBytes(), StandardCharsets.UTF_8).split("\0", -1);
        try (StandardJavaFileManager manager = compiler.getStandardFileManager(null, null, StandardCharsets.UTF_8)) {
            for (int i = 0; i < sources.length; i++) {
                String text = sources[i];
                SimpleJavaFileObject file = new SimpleJavaFileObject(URI.create("string:///Input.java"),
                        SimpleJavaFileObject.Kind.SOURCE) {
                    public CharSequence getCharContent(boolean ignoreErrors) { return text; }
                };
                JavacTask task = (JavacTask) compiler.getTask(null, manager, diagnostic -> {
                    if (diagnostic.getKind() == Diagnostic.Kind.ERROR) {
                        throw new IllegalArgumentException("Cannot parse input");
                    }
                }, List.of("-proc:none"), null, List.of(file));
                CompilationUnitTree unit = task.parse().iterator().next();
                BackendReview review = new BackendReview(i, unit, Trees.instance(task).getSourcePositions(), text);
                review.scan(unit, false);
                review.reportRepeatedStrings();
            }
        }
    }
}
