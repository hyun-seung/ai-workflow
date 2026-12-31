import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import request_router as router


class GuidanceTests(unittest.TestCase):
    def cli(self, *args, code=0):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/request_router.py"),
                                 *args], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stderr)
        if code:
            self.assertEqual(result.stdout, "")
            return result
        return json.loads(result.stdout)

    def test_editable_html_document_includes_web_and_content_without_profiles(self):
        before = {p: (ROOT / p).read_bytes() for p in ("workflow.json", "routing-catalog.json")}
        with patch("subprocess.run", side_effect=AssertionError("unexpected execution")):
            result = router.artifact_guidance(["web-ui", "technical-document", "web-ui"])
        self.assertEqual(result["skills"], [dict(role="frontend", tags=["web"]),
                                           dict(role="technical-writer", tags=[])])
        self.assertEqual(len(result["documents"]), 4)
        self.assertEqual(result["status"], "selected_not_applied")
        self.assertEqual(result["execution"], "current")
        self.assertEqual(result["router_model_calls"], 0)
        self.assertNotIn("model", result)
        self.assertNotIn("effort", result)
        for name in result["documents"]:
            self.assertTrue((ROOT / name).is_file())
        self.assertEqual(before, {p: (ROOT / p).read_bytes() for p in before})

    def test_text_only_change_does_not_select_ui(self):
        result = self.cli("guidance", "--artifact", "technical-document")
        self.assertEqual(result["documents"], ["roles/technical-writer.md",
                                              ".agents/skills/ai-role-technical-writer/SKILL.md"])
        self.assertEqual(result["skills"], [dict(role="technical-writer", tags=[])])

    def test_verification_adds_review_without_losing_implementation_guidance(self):
        result = self.cli("guidance", "--artifact", "web-ui", "--artifact", "verification")
        self.assertEqual([r["role"] for r in result["skills"]], ["frontend", "verifier"])
        self.assertEqual(len(result["documents"]), 4)
        self.assertNotIn("independent_review_passed", result)

    def test_direct_mode_preserves_execution_and_allows_required_guidance(self):
        request = dict(version=1, session_id="fixture", request_id="fixture", revision=1,
                       controls=dict(mode="direct", delegation="forbid"),
                       current=dict(role=None, model="example-model", effort="medium"))
        before = router.route(request, lambda: self.fail("unexpected profile selection"))
        result = router.artifact_guidance(["backend"])
        self.assertEqual(result["skills"], [dict(role="backend", tags=["code-quality"])])
        after = router.route(request, lambda: self.fail("unexpected profile selection"))
        self.assertEqual(before, after)
        self.assertEqual(after["action"], "direct")

    def test_all_known_changes_have_existing_bounded_instruction_paths(self):
        mapping = json.loads((ROOT / "routing-catalog.json").read_text())["artifact_guidance"]
        result = router.artifact_guidance(list(mapping))
        self.assertEqual(len(result["skills"]), 7)
        self.assertEqual(len(result["documents"]), 14)
        self.assertFalse(any(Path(p).is_absolute() or ".." in Path(p).parts for p in result["documents"]))

    def test_missing_unknown_or_misplaced_selection_is_refused(self):
        for artifacts in (None, [], ["unknown"], ["../secret"], ["web-ui"] * 9, "web-ui", [None]):
            with self.subTest(artifacts=artifacts), self.assertRaises(ValueError):
                router.artifact_guidance(artifacts)
        self.cli("guidance", code=2)
        self.cli("guidance", "--artifact", "unknown", code=2)
        self.cli("catalog", "--artifact", "web-ui", code=2)
        self.cli("guidance", "--artifact", "web-ui", "--include-guidance", code=2)

    def test_selected_documents_reach_refresh_and_web_skill_query(self):
        import workflow_refresh as refresh
        selected = self.cli("guidance", "--artifact", "web-ui", "--artifact", "technical-document")
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder).resolve()
            parent.chmod(0o700)
            options = dict(root=ROOT, project=ROOT, consumer="fixture", task="html",
                           state_dir=parent / "workflow-refresh", documents=selected["documents"])
            checked = refresh.refresh("check", **options, prepare_state=True)
            self.assertEqual(checked["status"], "read_required")
            self.assertTrue(set(selected["documents"]).issubset(checked["read_required"]))
            for name in selected["documents"]:
                self.assertTrue((ROOT / name).read_text())
            acknowledged = refresh.refresh("ack", **options, observation=checked["observation"])
            self.assertEqual(acknowledged["status"], "acknowledged")
            self.assertEqual(refresh.refresh("check", **options)["read_required"], [])
        query = selected["skills"][0]
        command = [sys.executable, "-B", str(ROOT / "scripts/skill_catalog.py"),
                   "select", "--role", query["role"], "--tag", query["tags"][0]]
        result = subprocess.run(command, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        catalog = json.loads(result.stdout)
        self.assertIn("skills", catalog)
        self.assertIn("not_installed", catalog)
