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
