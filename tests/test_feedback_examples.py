import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from feedback_examples import verify, MAX_BYTES


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "view.tsx"
        self.before = b"export const message = 'before';"
        self.after = b"export const message = 'after';"
        self.path.write_bytes(self.before)
        self.git("init", "-q")
        self.git("add", "view.tsx")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "before")
        self.commit = self.git("rev-parse", "HEAD").decode().strip()
        self.path.write_bytes(self.after)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, timeout=10)

    def verify(self, **overrides):
        args = dict(project=self.root, base=self.commit, name="view.tsx",
                    before_sha256=hashlib.sha256(self.before).hexdigest(),
                    after_sha256=hashlib.sha256(self.after).hexdigest())
        return verify(**dict(args, **overrides))

    def test_pair_and_replay_are_read_only_and_content_is_not_exported(self):
        before = self.git("status", "--porcelain")
        result = self.verify()
        self.assertEqual(result, self.verify())
        self.assertEqual(len(result["change_sha256"]), 64)
        self.assertNotIn("view.tsx", json.dumps(result))
        self.assertNotIn("export", json.dumps(result))
        self.assertEqual(before, self.git("status", "--porcelain"))
        self.assertEqual(self.path.read_bytes(), self.after)

    def test_wrong_hash_base_or_current_file_cannot_pass(self):
        for args in (dict(base="HEAD"), dict(base="0"*40), dict(before_sha256="0"*64),
                     dict(after_sha256="0"*64), dict(name="absent.md"),
                     dict(after_sha256=hashlib.sha256(self.before).hexdigest())):
            with self.subTest(args=args), self.assertRaises((ValueError, subprocess.CalledProcessError)):
                self.verify(**args)
        self.path.write_bytes(b"later")
        with self.assertRaises(ValueError):
            self.verify()

    def test_symlink_and_traversal_refused(self):
        (self.root / "link.tsx").symlink_to(self.path)
        for name in ("link.tsx", "../view.tsx", str(self.path)):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.verify(name=name)

    def test_git_environment_cannot_redirect_project(self):
        with patch.dict(os.environ, GIT_DIR=str(self.root/"absent"), GIT_WORK_TREE="/"):
            self.assertEqual(self.verify()["observed_sha256"], hashlib.sha256(self.after).hexdigest())

    def test_current_size_limit(self):
        self.path.write_bytes(b"x" * (MAX_BYTES + 1))
        with self.assertRaises(ValueError):
            self.verify()

    def test_binary_identity_is_supported_without_format_validation(self):
        self.path.write_bytes(b"\0\1before")
        self.git("add", "view.tsx")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "binary identity fixture")
        commit = self.git("rev-parse", "HEAD").decode().strip()
        self.path.write_bytes(b"\0\1after")
        result = self.verify(base=commit, before_sha256=hashlib.sha256(b"\0\1before").hexdigest(),
                             after_sha256=hashlib.sha256(b"\0\1after").hexdigest())
        self.assertEqual(result["observed_sha256"], hashlib.sha256(b"\0\1after").hexdigest())
