import com.sun.source.tree.BlockTree;
import com.sun.source.tree.CatchTree;
import com.sun.source.tree.ClassTree;
import com.sun.source.tree.CompilationUnitTree;
import com.sun.source.tree.EnhancedForLoopTree;
import com.sun.source.tree.IfTree;
import com.sun.source.tree.ParameterizedTypeTree;
import com.sun.source.tree.StatementTree;
import com.sun.source.tree.Tree;
import com.sun.source.tree.VariableTree;
import com.sun.source.util.JavacTask;
import com.sun.source.util.SourcePositions;
import com.sun.source.util.TreeScanner;
import com.sun.source.util.Trees;

import javax.tools.Diagnostic;
import javax.tools.JavaCompiler;
import javax.tools.SimpleJavaFileObject;
import javax.tools.ToolProvider;
import javax.tools.StandardJavaFileManager;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.List;

class BackendReview extends TreeScanner<Void, Boolean> {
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

    @Override
    public Void visitParameterizedType(ParameterizedTypeTree tree, Boolean boot) {
        List<? extends Tree> args = tree.getTypeArguments();
        if (simpleName(tree.getType()).equals("Map") && args.size() == 2
                && simpleName(args.get(0)).equals("String") && simpleName(args.get(1)).equals("Object")) {
            report("dynamic_map", tree);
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
