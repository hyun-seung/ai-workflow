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
        item, = self.cli("review", "A.java")["candidates"]
        self.assertEqual((item["declaration_line"], item["line"], item["reason"]), (2, 3, "key_branch"))
        all_rows = self.cli("review", "--current-files", "A.java")["candidates"]
        self.assertEqual([r["context"] for r in all_rows], ["key_dependency", "unknown", "unknown"])
