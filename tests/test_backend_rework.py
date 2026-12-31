import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import backend_rework as rework


class ReworkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.project = root / "project"
        self.project.mkdir()
        self.records = root / "private"

    def record(self, work, second, action, **fields):
        with patch.object(rework.io, "now", return_value=f"2026-01-01T00:00:{second:02d}Z"):
            return rework.measure(self.project, self.records, work, dict(action=action, **fields))

    def summary(self):
        return rework.measure(self.project, self.records)

    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/backend_rework.py"),
                                 "--records-dir", str(self.records), *args], cwd=self.project,
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, code, result)
        return json.loads(result.stdout)

    def test_cli_no_confirmation_is_not_zero_and_new_work_is_separate(self):
        self.assertIsNone(self.cli("summary")["rework_percent"])
        self.assertFalse(self.records.exists())
        self.cli("submit", "private-key", "--snapshot", "a" * 64)
        self.assertIsNone(self.summary()["rework_percent"])
        self.cli("note", "private-key", "--reason", "new_requirement")
        self.cli("accept", "private-key")
        self.assertEqual(self.cli("status", "private-key")["phase"], "accepted")
        result = self.summary()
        self.assertEqual(result["rework_percent"], 0)
        self.assertEqual(result["confirmed_reasons"], {"new_requirement": 1})
        self.assertIsNone(result["mean_correction_seconds"])
        path, = self.records.glob("*.json")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn("private-key", path.read_text())
        self.assertNotIn(str(self.project), path.read_text())

    def test_repeated_rounds_count_once_and_only_active_intervals_accumulate(self):
        for work in ("one", "two", "open"):
            self.record(work, 0, "submit", snapshot="a" * 64)
        self.record("one", 2, "accept")
        self.record("two", 4, "start", reason="omission")
        self.record("two", 9, "pause")
        self.record("two", 14, "resume")
        self.record("two", 24, "resubmit", snapshot="b" * 64, time_missing=False)
        self.record("two", 40, "start", reason="recurrence")
        self.record("two", 49, "resubmit", snapshot="c" * 64, time_missing=False)
        accepted = self.record("two", 59, "accept")
        self.assertEqual(accepted["paused_seconds"], 5)
        self.record("open", 42, "start", reason="defect")
        result = self.summary()
        self.assertEqual((result["submitted"], result["confirmed"], result["reworked"]), (3, 2, 1))
        self.assertEqual(result["open_with_corrections"], 1)
        self.assertEqual(result["correction_rounds"], 2)
        self.assertEqual(result["rework_percent"], 50)
        self.assertEqual(result["median_correction_seconds"], 24)
        self.assertEqual(result["confirmed_reasons"], {"omission": 1, "recurrence": 1})

    def test_missing_time_does_not_erase_rework_or_bias_duration(self):
        for i, seconds in enumerate((2, 3, 10, 0)):
            key = str(i)
            self.record(key, 0, "submit", snapshot="a" * 64)
            self.record(key, 1, "start", reason="defect")
            self.record(key, 1 + seconds, "resubmit", snapshot="b" * 64, time_missing=i == 3)
            self.record(key, 15, "accept")
        result = self.summary()
        self.assertEqual(result["rework_percent"], 100)
        self.assertEqual((result["timed_reworked"], result["missing_time"]), (3, 1))
        self.assertEqual(result["mean_correction_seconds"], 5)
        self.assertEqual(result["median_correction_seconds"], 3)

    def test_bad_transitions_and_clock_reversal_leave_records_intact(self):
        self.record("task", 1, "submit", snapshot="a" * 64)
        self.record("task", 3, "start", reason="defect")
        path, = self.records.glob("*.json")
        original = path.read_bytes()
        for second, action, fields in [(2, "pause", {}), (3, "accept", {}), (4, "submit", {}),
                                       (5, "resubmit", dict(snapshot="a" * 64, time_missing=False)),
                                       (6, "resubmit", dict(snapshot="b" * 64, time_missing=1))]:
            with self.subTest(action=action), self.assertRaises(ValueError):
                self.record("task", second, action, **fields)
            self.assertEqual(original, path.read_bytes())

    def test_confirmation_is_final_and_project_isolated(self):
        self.record("id", 0, "submit", snapshot="a" * 64)
        self.record("id", 2, "accept")
        with self.assertRaises(ValueError):
            self.record("id", 3, "start", reason="defect")
        other = self.project.parent / "other"
        other.mkdir()
        self.assertEqual(rework.measure(other, self.records)["submitted"], 0)

    def test_accept_only_the_revision_the_user_reviewed(self):
        first, latest = "a" * 64, "b" * 64
        self.cli("submit", "one", "--snapshot", first)
        self.cli("start", "one", "--reason", "recurrence")
        self.cli("resubmit", "one", "--snapshot", latest)
        path, = self.records.glob("*.json")
        before = path.read_bytes()
        stale = self.cli("accept", "one", "--snapshot", first, code=2)
        self.assertEqual(stale["reason"], "submission_changed")
        self.assertEqual(path.read_bytes(), before)
        self.assertIsNone(self.summary()["rework_percent"])
        self.cli("accept", "one", "--snapshot", latest)
        status = self.cli("status", "one")
        self.assertEqual((status["first_snapshot"], status["latest_snapshot"]), (first, latest))
        self.assertEqual(status["phase"], "accepted")
        self.assertEqual(self.summary()["confirmed_reasons"], {"recurrence": 1})

    def test_corrupt_record_is_not_rewritten_or_counted(self):
        self.record("id", 1, "submit", snapshot="a" * 64)
        path, = self.records.glob("*.json")
        broken = path.read_text().replace('"submit"', '"accept"')
        path.write_text(broken)
        self.assertEqual(self.cli("summary", code=2)["status"], "unverified")
        with self.assertRaises(ValueError):
            self.record("another", 1, "submit", snapshot="b" * 64)
        self.assertEqual(path.read_text(), broken)

    def test_unsafe_destinations_are_refused(self):
        with self.assertRaises(ValueError):
            rework.measure(self.project, self.project / "records")
        self.records.mkdir(mode=0o700)
        alias = self.records.parent / "alias"
        alias.symlink_to(self.records)
        with self.assertRaises(ValueError):
            rework.measure(self.project, alias)
        self.records.chmod(0o755)
        with self.assertRaises(ValueError):
            self.summary()


class BackendConnectionTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.project = Path(root.name).resolve() / "project"
        self.project.mkdir()
        self.file = self.project / "example.py"
        self.file.write_text("x = 1\n")
        self.directory = self.project.parent / "journal"
        self.options = ["--records-dir", str(self.directory), "--submit", "one"]

    def review(self, *options, files=("example.py",), code=0):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/backend_check.py"),
                                 "review", "--current-files", *options, "--", *files],
                                capture_output=True, cwd=self.project, timeout=10, text=True)
        self.assertEqual(result.returncode, code, result)
        return json.loads(result.stdout)

    def prepare(self, *options, status="available", code=0, role="backend"):
        import backend_check
        from contextlib import redirect_stdout
        from io import StringIO

        # Exercise actual CLI routing without requiring a private catalog in CI.
        argv = ["prepare", "--role", role, "--project", str(self.project),
                "--work", "one", "--records-dir", str(self.directory), *options]
        with patch.object(backend_check, "prepare", return_value={"status": status}), redirect_stdout(StringIO()) as out:
            self.assertEqual(backend_check.main(argv), code)
        return json.loads(out.getvalue())["rework"]

    def test_preparation_and_review_automate_one_round_without_inferring_acceptance(self):
        self.assertEqual(self.prepare()["phase"], "new")
        self.assertNotIn("rework", self.review())
        self.assertFalse(self.directory.exists())
        first = self.review(*self.options)
        self.assertEqual(first["rework"]["action"], "submit")
        path, = self.directory.glob("*.json")
        original = path.read_bytes()
        self.assertFalse(self.review(*self.options)["rework"]["recorded"])
        self.assertEqual(self.prepare(role="verifier")["phase"], "pending")
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.prepare("--correction", "omission")["phase"], "active")
        active = path.read_bytes()
        self.assertFalse(self.prepare("--correction", "omission")["recorded"])
        self.assertEqual(self.prepare("--correction", "defect", code=2)["status"], "unverified")
        self.assertEqual(self.review(*self.options, code=2)["rework"]["reason"], "unchanged_submission")
        self.assertEqual(path.read_bytes(), active)
        self.file.write_text("x = 2\n")
        result = self.review(*self.options, "--time-missing")
        self.assertEqual(result["rework"]["action"], "resubmit")
        self.assertEqual(result["rework"]["rounds"], 1)
        self.assertIsNone(result["rework"]["correction_seconds"])
        self.assertEqual(result["rework"]["phase"], "pending")
        self.assertFalse(self.review(*self.options, "--time-missing")["rework"]["recorded"])
        self.assertEqual(self.review(*self.options, code=2)["rework"]["reason"], "different_time_coverage")
        self.assertIsNone(rework.measure(self.project, self.directory)["rework_percent"])
        rework.measure(self.project, self.directory, "one", {"action": "accept"})
        self.assertEqual(rework.measure(self.project, self.directory)["missing_time"], 1)
        self.assertEqual(self.review(*self.options, code=2)["rework"]["reason"], "work_closed")

    def test_no_implicit_correction_or_write_on_failed_checks(self):
        self.assertEqual(self.prepare("--correction", "defect", code=2)["reason"], "unknown_work")
        self.assertEqual(self.review(*self.options, "--time-missing", code=2)["rework"]["status"], "unverified")
        self.assertFalse(list(self.directory.glob("*.json")))
        self.review(*self.options)
        path, = self.directory.glob("*.json")
        original = path.read_bytes()
        self.file.write_text("x = 2\n")
        self.assertEqual(self.review(*self.options, code=2)["rework"]["reason"], "no_correction_started")
        self.assertFalse(self.prepare("--correction", "defect", status="incomplete", code=1)["recorded"])
        (self.project / "notes.md").touch()
        partial = self.review(*self.options, files=("example.py", "notes.md"), code=1)
        self.assertFalse(partial["rework"]["recorded"])
        self.file.write_text("try:\n")
        self.assertEqual(self.review(*self.options, code=2)["reason"], "python_parse_failed")
        self.assertEqual(path.read_bytes(), original)

    def test_current_files_scan_is_explicit_and_never_claims_a_diff(self):
        self.file.write_text("try:\n    call()\nexcept OSError:\n    pass\n")
        result = self.review(files=("example.py", "./example.py"))
        self.assertEqual(result["scope"], "current_files")
        self.assertIsNone(result["base"])
        self.assertEqual(len(result["files"]), 1)
        self.assertIsNone(result["files"][0]["added_lines"])
        self.assertEqual(result["candidates"][0]["rule"], "ignored_exception")
        self.assertEqual(self.review(files=("missing.py",), code=2)["status"], "unverified")
        (self.project / "link.py").symlink_to(self.file)
        self.assertEqual(self.review(files=("link.py",), code=2)["status"], "unverified")
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/backend_check.py"),
                                 "review", "example.py"], capture_output=True, cwd=self.project,
                                timeout=10, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)["reason"], "git_baseline_unavailable")
