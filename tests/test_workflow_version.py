"""Finite release-file and explicit local CLI contracts."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import workflow_version as wv


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.path = self.root / 'VERSION'

    def test_actual_authority(self):
        root = Path(__file__).resolve().parents[1]
        raw = (root / 'VERSION').read_bytes()
        # The explicit release file is authoritative across future releases.
        # Read it independently rather than using the observer/parser as an oracle.
        self.assertRegex(raw, rb'\A(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\n?\Z')
        expected_version = raw.decode('ascii').removesuffix('\n')
        observed = wv.observe_version(root)
        self.assertEqual(observed, {'status': 'readable', 'version': expected_version,
                                    'sha256': hashlib.sha256(raw).hexdigest()})
        self.assertTrue(wv.valid_observation(observed))

    def test_normal_syntax_and_exact_bytes(self):
        for raw in (b'0.0.1', b'12.3.4\n'):
            self.path.write_bytes(raw)
            value = wv.observe_version(self.root)
            self.assertEqual(value['status'], 'readable')
            self.assertTrue(wv.valid_observation(value))
        for raw in (b'01.0.1', b'v0.0.1', b'0.0.1-rc1', b'0.0.1+build',
                    b' 0.0.1', b'0.0.1\n\n', b'0.0.1\r\n', b'\xff', b''):
            self.path.write_bytes(raw)
            self.assertEqual(wv.observe_version(self.root)['status'], 'malformed')

    def test_missing_unreadable_size_and_special_files(self):
        self.assertEqual(wv.observe_version(self.root), {'status': 'missing'})
        self.path.write_bytes(b'x' * 65)
        self.assertEqual(wv.observe_version(self.root), {'status': 'unreadable'})
        self.path.write_text('0.0.1\n')
        self.path.chmod(0)
        self.assertEqual(wv.observe_version(self.root), {'status': 'unreadable'})
        self.path.unlink()
        os.mkfifo(self.path)
        self.assertEqual(wv.observe_version(self.root), {'status': 'unreadable'})
        self.path.unlink()
        self.path.mkdir()
        self.assertEqual(wv.observe_version(self.root), {'status': 'unreadable'})

    def test_links_rejected_and_contents_private(self):
        target = self.root / 'secret'
        target.write_text('SECRET DO NOT LEAK')
        self.path.symlink_to(target)
        self.assertEqual(wv.observe_version(self.root), {'status': 'unreadable'})
        self.path.unlink()
        os.link(target, self.path)
        result = wv.local_version(root=self.root)
        self.assertEqual(result['release']['status'], 'unreadable')
        self.assertNotIn('SECRET', json.dumps(result))
        self.assertNotIn(str(self.root), json.dumps(result))

    def test_cli_other_project_cwd_and_errors(self):
        project = self.root / 'project'
        project.mkdir()
        self.path.write_text('0.0.1\n')
        command = [sys.executable, wv.__file__, '--root', str(self.root)]
        result = subprocess.run(command, cwd=project, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)['release']['version'], '0.0.1')
        self.path.write_text('SECRET')
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn('SECRET', result.stdout + result.stderr)
        result = subprocess.run([sys.executable, wv.__file__, '--secret'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {'error': 'invalid_arguments'})
        self.assertEqual(result.stderr, '')

    def test_optional_git_absent_clean_dirty_exact_root(self):
        self.path.write_text('0.0.1\n')
        self.assertNotIn('git', wv.local_version(root=self.root))
        self.assertEqual(wv.local_version(root=self.root, git=True)['git']['status'], 'unknown')
        def git(*args):
            result = subprocess.run(['git', '-C', str(self.root), *args], capture_output=True)
            self.assertEqual(result.returncode, 0)
        git('init', '-q')
        git('add', 'VERSION')
        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
            '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture')
        self.assertFalse(wv.local_version(root=self.root, git=True)['git']['tracked_dirty'])
        self.path.write_text('0.0.2\n')
        self.assertTrue(wv.local_version(root=self.root, git=True)['git']['tracked_dirty'])
        child = self.root / 'child'
        child.mkdir()
        self.assertEqual(wv.local_version(root=child, git=True)['git']['status'], 'unknown')


if __name__ == '__main__':
    unittest.main()
