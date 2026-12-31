import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import backend_check as checks


class PreparationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "skills").mkdir()
        shutil.copy(ROOT / "skills/catalog.json", self.root / "skills/catalog.json")
        self.guide = self.root / ".ai-role-feedback.local.md"
        self.registry = checks.catalog.state_path(self.root)
        self.entries = {}

    def install(self, name, status="pilot", mode="skill"):
        specs = checks.catalog.load(self.root)[0]["skills"]
        spec = next(s for s in specs if s["id"] == name)
        spec["mode"] = mode
        location = checks.catalog.location(spec, status)
        folder = self.root / location
        folder.mkdir(parents=True)
        source = folder / "SKILL.md"
        source.write_text("---\nname: example\ndescription: Test fixture\n---\n")
        self.entries[name] = dict(spec=spec, status=status, location=location,
                                  files=checks.catalog.inventory(folder))
        self.registry.write_text(json.dumps(dict(version=1, skills=self.entries, history=[])))
        return source

    def test_empty_checkout_is_not_ready(self):
        result = checks.prepare(self.root, "backend", ["spring-boot"])
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["missing_required"], ["clean-code", "spring-boot"])

    def test_only_selected_stack_is_required(self):
        self.install("clean-code")
        result = checks.prepare(self.root, "backend", [])
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["feedback"]["status"], "not_connected")
        self.assertEqual(checks.prepare(self.root, "backend", ["spring-boot"])["missing_required"], ["spring-boot"])
        self.install("spring-boot", "active")
        self.assertEqual(checks.prepare(self.root, "verifier", ["spring-boot"])["status"], "available")

    def test_wrong_mode_and_disabled_do_not_count(self):
        self.install("clean-code", mode="reference-only")
        self.install("spring-boot", "disabled")
        self.assertEqual(checks.prepare(self.root, "backend", ["spring-boot"])["missing_required"],
                         ["clean-code", "spring-boot"])

    def test_missing_optional_lookup_is_visible(self):
        self.install("clean-code")
        result = checks.prepare(self.root, "backend", ["api"])
        self.assertEqual(result["unmatched_tags"], ["api"])
        self.assertEqual(result["missing_required"], [])
        self.assertEqual(result["status"], "incomplete")

    def test_integrity_failure(self):
        self.install("clean-code").write_text("modified")
        with self.assertRaises(ValueError):
            checks.prepare(self.root, "backend", [])

    def test_logging_reference_is_opt_in_for_both_roles(self):
        self.install("clean-code")
        missing = checks.prepare(self.root, "backend", ["logging"])
        self.assertEqual(missing["status"], "incomplete")
        self.assertEqual(missing["unmatched_tags"], ["logging"])
        source = self.install("logging-patterns", mode="reference-only")
        for role in ("backend", "verifier"):
            with self.subTest(role=role):
                normal = checks.prepare(self.root, role, [])
                self.assertEqual([s["id"] for s in normal["skills"]], ["clean-code"])
                selected = checks.prepare(self.root, role, ["logging"])
                self.assertEqual(selected["status"], "available")
                logging = next(s for s in selected["skills"] if s["id"] == "logging-patterns")
                self.assertEqual(logging["mode"], "reference-only")
        source.write_text("changed")
        self.assertEqual(checks.prepare(self.root, "backend", [])["status"], "available")
        with self.assertRaises(ValueError):
            checks.prepare(self.root, "backend", ["logging"])

    def test_disabled_logging_reference_does_not_satisfy_selected_tag(self):
        self.install("clean-code")
        self.install("logging-patterns", status="disabled", mode="reference-only")
        selected = checks.prepare(self.root, "verifier", ["logging"])
        self.assertEqual(selected["status"], "incomplete")
        self.assertEqual(selected["unmatched_tags"], ["logging"])

    def test_linked_feedback_requires_actual_input_or_exclusion(self):
        self.install("clean-code")
        self.guide.touch()
        self.assertEqual(checks.prepare(self.root, "backend", [])["status"], "incomplete")
        empty = checks.prepare(self.root, "backend", [], io.BytesIO(b"[]"))
        self.assertEqual(empty["feedback"]["status"], "empty")
        self.assertEqual(empty["status"], "available")
        self.assertEqual(checks.prepare(self.root, "backend", [], excluded=True)["feedback"]["status"], "excluded")

    def test_verifier_can_consider_backend_examples(self):
        notes = [{"role": "backend", "note": "Check order", "example": {"before":"a","after":"b","check":"c"}},
                 {"role": "verifier", "note": "Check failure"}]
        raw = json.dumps(notes).encode()
        result = checks.feedback(self.root, "verifier", io.BytesIO(raw), False)
        self.assertEqual(result["private_brief"], notes)
        for invalid in (raw, b"", b"{}", b"[null]", b" " * 65537, b'[{"role":"backend","note":""}]'):
            with self.subTest(length=len(invalid)), self.assertRaises(ValueError):
                checks.feedback(self.root, "backend", io.BytesIO(invalid), False)

    def test_feedback_distinguishes_repeated_directions_from_accepted_examples(self):
        accepted = dict(role="backend", note="Order", outcome="accepted",
                        example=dict(before="a", after="b", check="check order"))
        returned = dict(role="backend", note="Scope", repeated=True, outcome="omission")
        def prepare(notes):
            return checks.feedback(self.root, "verifier", io.BytesIO(json.dumps(notes).encode()), False)

        self.assertEqual(prepare([returned, accepted])["private_brief"], [returned, accepted])
        for invalid in (dict(returned, repeated=1), dict(returned, outcome="tested"),
                        dict(returned, outcome="accepted"), dict(accepted, outcome="recurrence"),
                        dict(accepted, source_sha256="a" * 64)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                prepare([invalid])


class ReviewTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.git("init", "-q")
        self.old = self.root / "old.py"
        self.old.write_text("try:\n    run()\nexcept Exception:\n    pass\n")
        self.git("add", "old.py")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "baseline")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True).stdout

    def cli(self, *args, status=0, data=None):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/backend_check.py"), *args],
                                cwd=self.root, input=data, capture_output=True, timeout=40)
        self.assertEqual(result.returncode, status, result)
        self.assertNotIn(b"SECRET", result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_snapshot_identifies_the_complete_set_and_current_contents(self):
        new = self.root / "new.py"
        new.write_text("x = 1\n")
        def snapshot(*files):
            return checks.review(self.root, "HEAD", files)["snapshot"]

        first = snapshot("new.py", "old.py")
        self.assertRegex(first, "^[0-9a-f]{64}$")
        self.assertEqual(first, snapshot("old.py", "new.py", "new.py"))
        self.assertNotEqual(first, snapshot("new.py"))
        new.write_text("x = 2\n")
        self.assertNotEqual(first, snapshot("old.py", "new.py"))
        self.old.unlink()
        self.assertIsNone(snapshot("old.py", "new.py"))

    def test_changed_staged_and_new_only(self):
        self.old.write_text(self.old.read_text() + "x = 1\n")
        self.git("add", "old.py")
        (self.root / "new file.py").write_text(
            "def f(x):\n    if x:\n        return 1\n    else:\n        return 2\n")
        before = self.git("status", "--porcelain")
        result = self.cli("review", "old.py", "new file.py")
        self.assertEqual(result["candidates"], [{"file":"new file.py","line":5,"rule":"else_after_exit"}])
        self.assertEqual(result["files"][0]["added_lines"], 1)
        self.assertIsNone(result["files"][1]["base_sha256"])
        self.assertEqual(before, self.git("status", "--porcelain"))

    def test_unstaged_new_swallowed_exception(self):
        self.old.write_text(self.old.read_text() + "try:\n    save()\nexcept Exception:\n    pass\n")
        self.assertEqual(self.cli("review", "old.py")["candidates"],
                         [{"file":"old.py", "line":8, "rule":"ignored_exception"}])

    def test_review_after_commit_uses_specified_base(self):
        before = self.old.read_bytes()
        self.old.write_text(self.old.read_text() + "try:\n    send()\nexcept TimeoutError:\n    pass\n")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qam", "candidate")
        self.assertEqual(self.cli("review", "old.py")["candidates"], [])
        result = self.cli("review", "--base", "HEAD^", "--", "old.py")
        self.assertEqual(result["files"][0]["base_sha256"], hashlib.sha256(before).hexdigest())
        self.assertEqual(result["files"][0]["sha256"], hashlib.sha256(self.old.read_bytes()).hexdigest())
        self.assertEqual([c["line"] for c in result["candidates"]], [8])

    def test_empty_baseline_is_distinct_from_a_new_file(self):
        self.old.write_bytes(b"")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qam", "empty file")
        self.old.write_bytes(b"answer = 1\r\n")
        entry = self.cli("review", "old.py")["files"][0]
        self.assertEqual(entry["base_sha256"], hashlib.sha256(b"").hexdigest())
        self.assertEqual(entry["sha256"], hashlib.sha256(b"answer = 1\r\n").hexdigest())

    def test_no_false_clean_for_unreadable_scope(self):
        (self.root / "link.py").symlink_to(self.old)
        (self.root / "bad.py").write_text("SECRET = (")
        for name in ("../old.py", "bad.py", "link.py", "absent.py"):
            with self.subTest(name=name):
                self.assertEqual(self.cli("review", name, status=2)["status"], "unverified")
        self.old.unlink()
        (self.root / "sample.kt").touch()
        self.assertEqual(self.cli("review", "old.py", "sample.kt", status=1)["status"], "partial")

    def test_invalid_private_input_never_echoed(self):
        self.assertEqual(self.cli("prepare", "--role", "backend", "--feedback-stdin",
                                  status=2, data=b"SECRET")["status"], "unverified")

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_java_uses_syntax_and_enclosing_class(self):
        (self.root / "App.java").write_text("""@SpringBootApplication
class App {
    void main() { var boot = 1; }
    class Nested { void f() { var nested = 2; } }
}
class Service {
    String s = "var notCode = 3;"; // Map<String,Object>
    java.util.Map<String, Object> data;
    int f(boolean b) {
        int i;
        if (b) i = 3; else i = 1;
        if (!b) { throw new IllegalArgumentException(); }
        else { return i; }
    }
    void g() { for (var x : items) consume(x); }
}
""")
        (self.root / "Other.java").write_text(
            "class Other { void f(){ try { run(); } catch (Exception e) {} } }")
        result = self.cli("review", "App.java", "Other.java")
        self.assertEqual([(c["file"], c["line"], c["rule"]) for c in result["candidates"]], [
            ("App.java", 4, "explicit_type"), ("App.java", 8, "dynamic_map"),
            ("App.java", 13, "else_after_exit"), ("App.java", 15, "explicit_type"),
            ("Other.java", 1, "ignored_exception")])
        self.assertFalse(list(self.root.glob("*.class")))

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_java_parse_failure_is_not_a_clean_result(self):
        (self.root / "Broken.java").write_text("class SECRET {")
        result = self.cli("review", "Broken.java", status=2)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["reason"], "jdk_or_java_parse_failed")

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_documented_refactoring_preserves_the_useful_else(self):
        guide = (ROOT / "examples/backend-quality-trial/README.md").read_text(encoding="utf-8")
        section = guide.split("## Java 읽기 예시", 1)[1].split("\n## ", 1)[0]
        before, after = re.findall(r"```java\n(.*?)\n```", section, re.DOTALL)
        for name, method in [("Before", before), ("After", after)]:
            (self.root / (name + ".java")).write_text("class " + name + " {\n" + method + "\n}")
        result = self.cli("review", "Before.java", "After.java")
        self.assertEqual([(c["file"], c["rule"]) for c in result["candidates"]],
                         [("Before.java", "else_after_exit")] * 2)

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_map_context_separates_keys_from_boundaries_without_source_text(self):
        (self.root / "Maps.java").write_text("""import org.apache.ibatis.annotations.Mapper;
@Mapper interface Port {
    List<Map<String,Object>> rows();
}
class Use {
    Map<String,Object> field;
    void branch(Map<String,Object> row) {
        json.writeValueAsBytes(row);
        if (row.containsKey("SECRET")) return;
    }
    void cast(Map<String,Object> row) {
        String name = (String) (row.get("SECRET"));
    }
    void convert(Map<String,Object> row) {
        String value = (String) convert(row.get("SECRET"));
    }
    void output(Map<String,Object> data) { json.writeValueAsString(data); }
    void other(Map<String,Object> data) { unrelated.get("SECRET"); }
    void dynamic(Map<String,Object> row) { if (row.get(key) != null) act(); }
}
record Body(@com.fasterxml.jackson.annotation.JsonValue Map<String,Object> values) {}
""")
        result = self.cli("review", "Maps.java")
        rows = [r for r in result["candidates"] if r["rule"] == "dynamic_map"]
        self.assertEqual([(r["context"], r["reason"], r["evidence_line"]) for r in rows], [
            ("boundary", "mapper_signature", 2), ("unknown", "unknown", None),
            ("key_dependency", "key_branch", 9), ("key_dependency", "key_cast", 12),
            ("key_read", "key_read", 15), ("boundary", "json_write", 17),
            ("unknown", "unknown", None), ("unknown", "unknown", None),
            ("boundary", "json_annotation", 21)])

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_new_branch_on_unchanged_map_and_ambiguous_names(self):
        path = self.root / "A.java"
        path.write_text("""class A {
    void run(Map<String,Object> row) {
        act();
    }
    void nested() {
        { Map<String,Object> row = one(); if (row.containsKey("a")) act(); }
        { Map<String,Object> row = two(); json.writeValueAsString(row); }
    }
}""")
        self.git("add", "A.java")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "base")
        path.write_text(path.read_text().replace('        act();', '        if (row.get("k") != null) act();'))
        item, = [c for c in self.cli("review", "A.java")["candidates"] if c["rule"] == "dynamic_map"]
        self.assertEqual((item["declaration_line"], item["line"], item["reason"]), (2, 3, "key_branch"))
        all_rows = self.cli("review", "--current-files", "A.java")["candidates"]
        self.assertEqual([r["context"] for r in all_rows if r["rule"] == "dynamic_map"],
                         ["key_dependency", "unknown", "unknown"])

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_logging_style_is_detected_and_fixed_without_touching_source(self):
        path = self.root / "Logging.java"
        path.write_text("""class Logging {
    String format(Object value, boolean console) {
        var label = "duration";
        return value == null ? label : console ? "console" : "file";
    }
}""")
        bad = path.read_bytes()
        result = self.cli("review", "--enforce-rule", "explicit_type",
                          "--enforce-rule", "ternary_expression",
                          "--enforce-rule", "direct_null_comparison", "Logging.java", status=1)
        self.assertEqual(result["status"], "style_failed")
        self.assertEqual({c["rule"] for c in result["violations"]}, set(checks.STYLE_RULES))
        self.assertEqual(sum(c["rule"] == "ternary_expression" for c in result["violations"]), 2)
        self.assertEqual(path.read_bytes(), bad)
        path.write_text("""class Logging {
    String format(Object value, boolean console) {
        String label = "duration";
        if (java.util.Objects.isNull(value)) return label;
        if (console) return "console";
        return "file";
    }
}""")
        result = self.cli("review", "--enforce-rule", "explicit_type",
                          "--enforce-rule", "ternary_expression",
                          "--enforce-rule", "direct_null_comparison", "Logging.java")
        self.assertEqual(result["status"], "scanned")
        self.assertEqual(result["violations"], [])

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_new_ternary_branch_is_checked_after_previous_cleanup(self):
        path = self.root / "Log.java"
        path.write_text("""class Log {
    String format(boolean console) {
        return console
            ? "console"
            : "file";
    }
}""")
        self.git("add", "Log.java")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "previous source")
        path.write_text(path.read_text().replace('"console"', '"terminal"'))
        result = self.cli("review", "--enforce-rule", "ternary_expression", "Log.java", status=1)
        self.assertEqual(result["violations"][0]["line"], 4)
        path.write_text(path.read_text().replace('"terminal"', '"console"') + "\n// unrelated\n")
        self.assertEqual(self.cli("review", "--enforce-rule", "ternary_expression", "Log.java")["violations"], [])
        self.assertEqual(self.cli("review", "--current-files", "--enforce-rule", "ternary_expression",
                                  "Log.java", status=1)["status"], "style_failed")

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_multiline_style_tokens_on_changed_lines_block_submission(self):
        path = self.root / "Choices.java"
        original = """class Choices {
    boolean choose(boolean a, boolean b, boolean c) {
        return a /* ? */
            &&
            b
            ||
            c;
    }
    boolean same(Object value, Object other) {
        return value
            == ((
                other
            ));
    }
    void run() {
        final /* var */
            int count = 1;
    }
}"""
        path.write_text(original)
        self.git("add", path.name)
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "before")
        path.write_text(original.replace("&&", "?").replace("||", ":")
                        .replace("    other", "    null").replace("int count", "var count"))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        journal = Path(folder.name).resolve()
        result = self.cli("review", "--enforce-rule", "explicit_type",
                          "--enforce-rule", "ternary_expression", "--enforce-rule", "direct_null_comparison",
                          "--submit", "work-01", "--records-dir", str(journal), path.name, status=1)
        self.assertEqual([(v["rule"], v["line"]) for v in result["violations"]],
                         [("ternary_expression", 4), ("direct_null_comparison", 12), ("explicit_type", 17)])
        self.assertFalse(result["rework"]["recorded"])
        self.assertEqual(list(journal.iterdir()), [])

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_multiline_null_operator_and_comment_only_edits(self):
        path = self.root / "Compare.java"
        original = """class Compare {
    boolean same(Object value) {
        return value
            /* == */
            !=
            null;
    }
    boolean choose(boolean a, boolean b, boolean c) {
        return a
            // ?
            ? b : c;
    }
}"""
        path.write_text(original)
        self.git("add", path.name)
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "before")
        comments = original.replace("/* == */", "/* != */").replace("// ?", "// ? :")
        path.write_text(comments)
        args = ("review", "--enforce-rule", "direct_null_comparison", "--enforce-rule", "ternary_expression")
        self.assertEqual(self.cli(*args, path.name)["candidates"], [])
        path.write_text(comments.replace("!=\n", "==\n"))
        result = self.cli(*args, path.name, status=1)
        self.assertEqual(result["violations"], [{"file": path.name, "rule": "direct_null_comparison", "line": 5}])

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_repeated_keys_are_advisory_and_do_not_expose_literal_values(self):
        path = self.root / "Store.java"
        path.write_text("""@Name("SECRET") class Store {
    static final String FIRST = "SECRET", SECOND = "SECRET";
    String read() { return redis.get("SECRET"); }
    void write() { redis.set("SECRET", value); }
}""")
        result = self.cli("review", "--enforce-rule", "explicit_type", "Store.java")
        item, = result["candidates"]
        self.assertEqual(item["rule"], "repeated_string")
        self.assertEqual(item["related_lines"], [3, 4])
        self.assertEqual(item["occurrences"], 2)
        self.assertEqual(result["violations"], [])
        path.write_text(path.read_text().replace('redis.get("SECRET")', 'redis.get(FIRST)')
                        .replace('redis.set("SECRET", value)', 'redis.set(FIRST, value)'))
        self.assertEqual(self.cli("review", "Store.java")["candidates"], [])

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_null_ternary_comments_strings_generics_and_standard_api_are_not_findings(self):
        (self.root / "Safe.java").write_text("""class Safe {
    String description = "if (x == null) ? a : b";
    char punctuation = '?';
    List<?> values;
    // value != null ? "a" : "b"
    boolean valid(Object value) { return Objects.nonNull(value); }
    boolean same(int x, int y) { return x == y; }
}""")
        result = self.cli("review", "--enforce-rule", "ternary_expression",
                          "--enforce-rule", "direct_null_comparison", "Safe.java")
        self.assertEqual(result["candidates"], [])

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_gate_blocks_presentation_journal_and_preserves_partial_and_parse_failures(self):
        path = self.root / "Bad.java"
        path.write_text("class Bad { boolean f(Object x) { return null != x; } }")
        journal = self.root / "records"
        journal.mkdir()
        args = ("review", "--enforce-rule", "direct_null_comparison")
        result = self.cli(*args, "--project", str(self.root), "--submit", "work-01",
                          "--records-dir", str(journal), "Bad.java", status=1)
        self.assertEqual(result["rework"], {"recorded": False, "reason": "incomplete_check"})
        self.assertEqual(list(journal.iterdir()), [])
        (self.root / "other.kt").touch()
        self.assertEqual(self.cli(*args, "Bad.java", "other.kt", status=1)["status"], "partial")
        path.write_text("class Bad {")
        self.assertEqual(self.cli(*args, "Bad.java", status=2)["status"], "unverified")

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_parentheses_do_not_hide_null_comparison(self):
        (self.root / "Nullable.java").write_text("""class Nullable {
    boolean absent(Object value) { return (value) == ((null)); }
    boolean present(Object value) { return ((null)) != (value); }
}""")
        result = self.cli("review", "--enforce-rule", "direct_null_comparison", "Nullable.java", status=1)
        self.assertEqual([c["line"] for c in result["violations"]], [2, 3])

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_duplicate_added_to_existing_literal_is_reported_at_changed_occurrence(self):
        path = self.root / "Keys.java"
        path.write_text("""class Keys {
    Object read() { return get("field_name"); }
    void run() { act(); }
}""")
        self.git("add", "Keys.java")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "first occurrence")
        path.write_text(path.read_text().replace("act()", 'set("field_name", value)'))
        item, = self.cli("review", "Keys.java")["candidates"]
        self.assertEqual((item["rule"], item["line"], item["related_lines"]), ("repeated_string", 3, [2, 3]))
        (self.root / "Separate.java").write_text('class Separate { String s = "field_name"; }')
        self.assertEqual(self.cli("review", "Separate.java")["candidates"], [])

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_fallback_calls_distinguish_eager_and_deferred_without_claiming_io(self):
        (self.root / "Fallback.java").write_text("""class Fallback {
    Object eager() { return cache.orElse(load()); }
    Object lazy() { return cache.orElseGet(() -> load()); }
    Object block() { return cache.orElseGet(() -> { return load(); }); }
    Object reference() { return cache.orElseGet(this::load); }
    Object construct() { return cache.orElse(new Item()); }
    Object parentheses() { return cache.orElse((load())); }
    Object constant() { return cache.orElse(null); }
    Object simple() { return cache.orElseGet(() -> DEFAULT); }
    String text = "cache.orElse(SECRET())";
    // cache.orElseGet(() -> SECRET());
}""")
        result = self.cli("review", "Fallback.java")
        self.assertEqual([(c["line"], c["rule"], c.get("reason")) for c in result["candidates"]], [
            (2, "fallback_call", "eager_call"),
            (3, "fallback_call", "deferred_call"),
            (4, "fallback_call", "deferred_call"),
            (5, "fallback_call", "deferred_call"),
            (6, "fallback_call", "eager_call"),
            (7, "fallback_call", "eager_call")])
        self.assertEqual(result["status"], "scanned")

    @unittest.skipUnless(shutil.which("javac"), "requires a JDK 17+")
    def test_fallback_body_change_is_reviewed_and_explicit_branch_removes_candidate(self):
        path = self.root / "Read.java"
        path.write_text("""class Read {
    Object value() {
        return cached.orElseGet(() -> {
            return load();
        });
    }
}""")
        self.git("add", "Read.java")
        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "fallback before")
        path.write_text(path.read_text().replace("load()", "readStore()"))
        item, = self.cli("review", "Read.java")["candidates"]
        self.assertEqual((item["line"], item["reason"]), (4, "deferred_call"))
        path.write_text("""class Read {
    Object value() {
        Optional<Item> value = cached;
        if (value.isPresent()) return value.get();
        return readStore();
    }
}""")
        self.assertEqual(self.cli("review", "Read.java")["candidates"], [])
