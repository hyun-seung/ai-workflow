import com.sun.source.tree.AnnotationTree;
import com.sun.source.tree.BlockTree;
import com.sun.source.tree.CatchTree;
import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.ConditionalExpressionTree;
import com.sun.source.tree.EnhancedForLoopTree;
import com.sun.source.tree.IdentifierTree;
import com.sun.source.tree.IfTree;
import com.sun.source.tree.ImportTree;
import com.sun.source.tree.LambdaExpressionTree;
import com.sun.source.tree.MemberSelectTree;
import com.sun.source.tree.MethodInvocationTree;
import com.sun.source.tree.MethodTree;
import com.sun.source.tree.ModifiersTree;
import com.sun.source.tree.ParameterizedTypeTree;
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
import com.sun.source.util.Trees;

import javax.tools.Diagnostic;
import javax.tools.JavaCompiler;
import javax.tools.SimpleJavaFileObject;
import javax.tools.ToolProvider;
import javax.tools.StandardJavaFileManager;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

class BackendReview extends TreePathScanner<Void, Boolean> {
    private final int index;
    private final CompilationUnitTree unit;
    private final SourcePositions positions;

    BackendReview(int index, CompilationUnitTree unit, SourcePositions positions) {
        this.index = index;
        this.unit = unit;
        this.positions = positions;
    }

    private void report(String rule, Tree... markers) {
        StringBuilder result = new StringBuilder(index + " " + rule);
        for (Tree marker : markers) {
            long offset = positions.getStartPosition(unit, marker);
            result.append(' ').append(unit.getLineMap().getLineNumber(offset));
        }
        System.out.println(result);
    }

    private static String simpleName(Tree type) {
        String name = type.toString();
        return name.substring(name.lastIndexOf('.') + 1);
    }

    @Override
    public Void visitClass(ClassTree tree, Boolean parent) {
        boolean boot = tree.getModifiers().getAnnotations().stream()
            .anyMatch(a -> simpleName(a.getAnnotationType()).equals("SpringBootApplication"));
        return super.visitClass(tree, boot);
    }

    @Override
    public Void visitVariable(VariableTree tree, Boolean boot) {
        // At parse time javac leaves inferred local types and implicit lambda parameters null.
        if (!boot && tree.getType() == null && tree.getInitializer() != null) {
            report("explicit_type", tree);
        }
        return super.visitVariable(tree, boot);
    }

    @Override
    public Void visitEnhancedForLoop(EnhancedForLoopTree tree, Boolean boot) {
        if (!boot && tree.getVariable().getType() == null) {
            report("explicit_type", tree.getVariable());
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
                new BackendReview(i, unit, Trees.instance(task).getSourcePositions()).scan(unit, false);
            }
        }
    }
}
