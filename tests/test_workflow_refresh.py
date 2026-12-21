"""Contract tests for local guidance selection, declaration, and preservation."""
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import workflow_refresh as wr


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / 'common'
        self.project = self.base / 'project'
        self.state = self.base / 'workflow-refresh'
        for p in (self.root, self.project, self.state):
            p.mkdir(mode=0o700)
        for name in wr.CORE:
            self.write(name, 'core ' + name)
        self.write('roles/backend.md', 'role v1')
        self.kw = dict(root=self.root, project=self.project, state_dir=self.state,
                       consumer='chat-A', task='task-1')

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def call(self, action='check', **extra):
        return wr.refresh(action, **(self.kw | extra))

    def ack(self, **extra):
        result = self.call(**extra)
        return self.call('ack', observation=result['observation'], **extra)

    def test_check_is_not_ack_and_replay(self):
        result = self.call(documents=['roles/backend.md'])
        self.assertTrue(result['first_use'])
        self.assertEqual(result['status'], 'read_required')
        state = json.loads((self.state / 'refresh.json').read_text())
        self.assertIsNone(state['tasks']['task-1']['acknowledged'])
        self.assertEqual(self.call()['observation'], result['observation'])
        ack = self.call('ack', observation=result['observation'])
        self.assertEqual(ack, self.call('ack', observation=result['observation']))
        self.assertEqual(self.call()['status'], 'acknowledged')
        self.assertEqual((self.state / 'refresh.json').stat().st_mode & 0o777, 0o600)

    def test_scheduled_runs_keep_external_state_and_separate_run_acknowledgements(self):
        inside = self.project / 'run'
        inside.mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, 'unsafe_state_directory'):
            self.call(state_dir=inside / 'workflow-refresh', prepare_state=True)
        self.assertFalse((inside / 'workflow-refresh').exists())
        for job in ('guidance', 'skills'):
            parent = self.base / job
            parent.mkdir(mode=0o700)
            args = dict(state_dir=parent / 'workflow-refresh', consumer='automation-' + job,
                        task='run-1', documents=['roles/backend.md'])
            first = self.call(prepare_state=True, **args)
            self.call('ack', observation=first['observation'], **args)
            self.assertEqual(self.call(**args)['status'], 'acknowledged')
            second_args = args | {'task': 'run-2'}
            second = self.call(**second_args)
            self.assertEqual(second['status'], 'read_required')
            saved = json.loads((parent / 'workflow-refresh' / 'refresh.json').read_text())
            self.assertIsNotNone(saved['tasks']['run-1']['acknowledged'])
            self.assertIsNone(saved['tasks']['run-2']['acknowledged'])
            with self.assertRaises(ValueError):
                self.call(**(args | {'consumer': 'another-job'}))

    def cli(self, *extra, action='check'):
        command = [sys.executable, wr.__file__, action]
        for name, value in self.kw.items():
            command += ['--' + name.replace('_', '-'), str(value)]
        return subprocess.run(command + list(extra), capture_output=True, text=True,
                              timeout=10, cwd=self.project)

    def test_prepare_cli_umask_read_ack_replay_and_legacy_bytes(self):
        self.state.rmdir()
        self.write('VERSION', '1.2.3\n')
        mask = os.umask(0o777)
        try:
            first = self.cli('--prepare-state', '--version-aware', '--summary')
        finally:
            os.umask(mask)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)
        result = json.loads(first.stdout)
        self.assertIsNone(result['release']['applied'])
        for name in result['read_required']:
            self.assertTrue((self.root / name).read_bytes())
        ack = self.cli('--version-aware', '--observation', result['observation'], action='ack')
        self.assertEqual(ack.returncode, 0, ack.stdout)
        before = (self.state / 'refresh.json').read_bytes()
        ordinary = self.cli()
        prepared = self.cli('--prepare-state')
        self.assertEqual(ordinary.stdout, prepared.stdout)
        self.assertEqual(before, (self.state / 'refresh.json').read_bytes())
        replay = self.cli('--version-aware', '--observation', result['observation'], action='ack')
        self.assertEqual(ack.stdout, replay.stdout)

    def test_prepare_validation_precedes_creation(self):
        self.state.rmdir()
        for extra in ({'consumer': 'bad/private'}, {'task': ''},
                      {'documents': ['../private.md']}):
            with self.assertRaises(wr.RefreshError):
                self.call(prepare_state=True, **extra)
            self.assertFalse(self.state.exists())
        with self.assertRaisesRegex(wr.RefreshError, 'invalid_action'):
            self.call('ack', prepare_state=True)
        self.assertFalse(self.state.exists())

    def test_state_diagnostics_and_preservation(self):
        self.ack()
        before = (self.state / 'refresh.json').read_bytes()
        cases = [('name', {'state_dir': self.base / 'wrong'}),
                 ('location', {'state_dir': self.root / 'workflow-refresh'}),
                 ('location', {'state_dir': self.project / 'workflow-refresh'}),
                 ('binding', {'consumer': 'foreign'})]
        for reason, extra in cases:
            with self.subTest(reason=reason), self.assertRaises(wr.RefreshError) as cm:
                self.call(prepare_state=True, **extra)
            self.assertEqual(cm.exception.reason, reason)
            self.assertEqual(before, (self.state / 'refresh.json').read_bytes())
        self.state.chmod(0o755)
        with self.assertRaises(wr.RefreshError) as cm:
            self.call(prepare_state=True)
        self.assertEqual(cm.exception.reason, 'mode')
        self.state.chmod(0o700)
        with patch.object(wr.os, 'getuid', return_value=os.getuid() + 1):
            with self.assertRaises(wr.RefreshError) as cm:
                self.call(prepare_state=True)
            self.assertEqual(cm.exception.reason, 'owner')
        sentinel = self.state / 'unrelated'
        sentinel.write_bytes(b'preserve')
        with self.assertRaises(wr.RefreshError) as cm:
            self.call(prepare_state=True)
        self.assertEqual(cm.exception.reason, 'dedicated')
        self.assertEqual(sentinel.read_bytes(), b'preserve')
        self.assertEqual(before, (self.state / 'refresh.json').read_bytes())

    def test_missing_parent_file_symlink_and_parent_mode(self):
        self.state.rmdir()
        with self.assertRaises(wr.RefreshError) as cm:
            self.call()
        self.assertEqual(cm.exception.reason, 'missing')
        self.base.chmod(0o755)
        with self.assertRaises(wr.RefreshError) as cm:
            self.call(prepare_state=True)
        self.assertEqual(cm.exception.reason, 'parent')
        self.base.chmod(0o700)
        self.state.write_bytes(b'preserve')
        with self.assertRaises(wr.RefreshError) as cm:
            self.call(prepare_state=True)
        self.assertEqual(cm.exception.reason, 'not_directory')
        self.assertEqual(self.state.read_bytes(), b'preserve')
        self.state.unlink()
        self.state.symlink_to(self.project, target_is_directory=True)
        with self.assertRaises(wr.RefreshError) as cm:
            self.call(prepare_state=True)
        self.assertEqual(cm.exception.reason, 'link')
        self.assertEqual(list(self.project.iterdir()), [])

    def test_bounded_parent_and_leaf_substitution(self):
        self.state.rmdir()
        original = os.mkdir
        moved = self.base.with_name(self.base.name + '-moved')
        def redirect(name, mode=0o777, *, dir_fd=None):
            original(name, mode, dir_fd=dir_fd)
            self.base.rename(moved)
            self.base.symlink_to(moved, target_is_directory=True)
        try:
            with patch.object(wr.os, 'mkdir', side_effect=redirect):
                with self.assertRaises(wr.RefreshError) as cm:
                    self.call(prepare_state=True)
            self.assertEqual(cm.exception.reason, 'redirected')
            self.assertEqual(list((moved / 'workflow-refresh').iterdir()), [])
        finally:
            if self.base.is_symlink():
                self.base.unlink()
                moved.rename(self.base)
        original_open = os.open
        sentinel = self.base / 'sentinel'
        sentinel.mkdir(mode=0o700)
        def leaf_redirect(path, flags, *args, **kwargs):
            if path == 'workflow-refresh' and kwargs.get('dir_fd') is not None:
                self.state.rename(self.base / 'saved-state')
                self.state.symlink_to(sentinel, target_is_directory=True)
            return original_open(path, flags, *args, **kwargs)
        with patch.object(wr.os, 'open', side_effect=leaf_redirect):
            with self.assertRaises(wr.RefreshError):
                self.call(prepare_state=True)
        self.assertEqual(list(sentinel.iterdir()), [])

    def test_failure_cli_privacy_version_current_only(self):
        self.state.rmdir()
        for content, status in [('2.3.4\n', 'readable'), ('PRIVATE-SECRET', 'malformed'),
                                (None, 'missing')]:
            if content is None:
                (self.root / 'VERSION').unlink()
            else:
                self.write('VERSION', content)
            result = self.cli('--version-aware', '--summary')
            self.assertEqual(result.returncode, 2)
            value = json.loads(result.stdout)
            self.assertEqual(value['reason'], 'missing')
            self.assertEqual(value['release']['current']['status'], status)
            self.assertIsNone(value['release']['applied'])
            self.assertNotIn('sha256', result.stdout)
            self.assertNotIn(str(self.base), result.stdout + result.stderr)
            self.assertFalse(self.state.exists())
        for extra in [('--private-secret=value',), ('--version-aware=PRIVATE-SECRET',),
                      ('--consumer',), ('--action=PRIVATE-SECRET',)]:
            result = self.cli(*extra)
            self.assertEqual(json.loads(result.stdout), {'error': 'invalid_arguments'})
            self.assertEqual(result.stderr, '')

    def test_real_cli_failure_matrix_and_exact_legacy_encoding(self):
        import hashlib
        result = self.cli()
        self.assertEqual(result.returncode, 0)
        state = json.loads((self.state / 'refresh.json').read_bytes())
        record = state['tasks']['task-1']
        expected_token = hashlib.sha256(json.dumps(
            {'binding': state['binding'], 'task': 'task-1', 'documents': record['detected']},
            sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        expected = {'status': 'read_required', 'first_use': True,
                    'documents': {p: 'new' for p in sorted(wr.CORE)},
                    'read_required': sorted(wr.CORE), 'observation': expected_token,
                    'current_observation': expected_token}
        self.assertEqual(result.stdout, json.dumps(expected, sort_keys=True) + '\n')
        before = (self.state / 'refresh.json').read_bytes()
        self.assertEqual(before, (json.dumps(state, ensure_ascii=False, indent=2,
                                            allow_nan=False) + '\n').encode())
        for options, reason in [(('--consumer', 'foreign'), 'binding'),
                                (('--state-dir', str(self.base / 'wrong')), 'name'),
                                (('--state-dir', str(self.root / 'workflow-refresh')), 'location')]:
            failure = self.cli('--prepare-state', *options)
            self.assertEqual(failure.returncode, 2)
            self.assertEqual(json.loads(failure.stdout)['reason'], reason)
            self.assertNotIn(str(self.base), failure.stdout + failure.stderr)
            self.assertEqual(before, (self.state / 'refresh.json').read_bytes())
        self.state.chmod(0o755)
        self.assertEqual(json.loads(self.cli('--prepare-state').stdout)['reason'], 'mode')
        self.state.chmod(0o700)
        for mode in (0o644, 0o600):
            path = self.state / 'refresh.json'
            path.chmod(mode)
            if mode == 0o600:
                path.write_bytes(b'INVALID-PRIVATE-STATE')
            failure = self.cli('--prepare-state')
            self.assertEqual(json.loads(failure.stdout)['reason'], 'state_file')
            self.assertNotIn('INVALID-PRIVATE-STATE', failure.stdout + failure.stderr)
        path.write_bytes(before)

    def test_restart_selection_freeze_defer_next_task(self):
        self.ack(documents=['roles/backend.md'])
        before = (self.state / 'refresh.json').read_bytes()
        self.write('roles/backend.md', 'uncommitted v2')
        changed = self.call()
        self.assertEqual(changed['status'], 'deferred')
        self.assertEqual(changed['read_required'], [])
        self.assertEqual((self.state / 'refresh.json').read_bytes(), before)
        next_task = self.call(task='task-2', documents=['roles/backend.md'])
        self.assertEqual(next_task['documents']['roles/backend.md'], 'changed')
        self.assertEqual(next_task['read_required'], ['roles/backend.md'])
        self.assertEqual(self.call(task='task-2')['observation'], next_task['observation'])

    def test_new_task_reuses_unchanged_reads_but_still_needs_own_ack(self):
        self.ack(documents=['roles/backend.md'])
        original = json.loads((self.state / 'refresh.json').read_text())['tasks']['task-1']
        current = self.call(task='task-2', documents=['roles/backend.md'])
        self.assertEqual(current['status'], 'read_required')
        self.assertEqual(current['read_required'], [])
        self.assertTrue(all(v == 'unchanged' for v in current['documents'].values()))
        state = json.loads((self.state / 'refresh.json').read_text())
        self.assertIsNone(state['tasks']['task-2']['acknowledged'])
        self.assertEqual(state['tasks']['task-1'], original)
        self.call('ack', task='task-2', observation=current['observation'])
        self.assertEqual(self.call(task='task-2')['status'], 'acknowledged')
        self.write('roles/backend.md', 'changed role')
        changed = self.call(task='task-3', documents=['roles/backend.md'])
        self.assertEqual(changed['read_required'], ['roles/backend.md'])

    def test_selection_conflict_preserves_history(self):
        self.call(documents=['roles/backend.md'])
        before = (self.state / 'refresh.json').read_bytes()
        with self.assertRaisesRegex(wr.RefreshError, 'selection_conflict'):
            self.call(documents=[])
        self.assertEqual((self.state / 'refresh.json').read_bytes(), before)

    def test_stale_ack_before_and_after_frozen(self):
        result = self.call()
        self.write('AGENTS.md', 'dirty')
        with self.assertRaisesRegex(wr.RefreshError, 'stale_observation'):
            self.call('ack', observation=result['observation'])
        self.ack()
        current = self.call()
        self.write('AGENTS.md', 'dirty again')
        with self.assertRaisesRegex(wr.RefreshError, 'stale_observation'):
            self.call('ack', observation=current['observation'])

    def test_new_deleted_missing_irrelevant(self):
        self.ack(documents=['roles/backend.md'])
        self.write('unselected.md', 'irrelevant')
        self.assertEqual(self.call()['status'], 'acknowledged')
        self.write('roles/new.md', 'explicit new file')
        (self.root / 'roles/backend.md').unlink()
        result = self.call(task='task-2', documents=['roles/backend.md', 'roles/new.md', 'missing.md'])
        self.assertEqual(result['documents']['roles/backend.md'], 'deleted')
        self.assertEqual(result['documents']['roles/new.md'], 'new')
        self.assertEqual(result['documents']['missing.md'], 'missing')
        with self.assertRaisesRegex(wr.RefreshError, 'unreadable_documents'):
            self.call('ack', task='task-2', observation=result['observation'])

    def test_binding_root_project_consumer(self):
        self.ack()
        before = (self.state / 'refresh.json').read_bytes()
        for field in ('root', 'project', 'consumer'):
            value = 'chat-B' if field == 'consumer' else self.base / ('other-' + field)
            if isinstance(value, Path):
                value.mkdir()
            with self.subTest(field=field), self.assertRaisesRegex(wr.RefreshError, 'foreign_state'):
                self.call(**{field: value})
        self.assertEqual((self.state / 'refresh.json').read_bytes(), before)

    def test_git_head_branch_and_dirty_contents(self):
        def git(*args):
            result = subprocess.run(['git', '-C', str(self.root), *args],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip()
        git('init', '-q')
        git('add', '.')
        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
            '-c', 'commit.gpgsign=false', 'commit', '-qm', 'fixture')
        head = git('rev-parse', 'HEAD')
        self.ack()
        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
            '-c', 'commit.gpgsign=false', 'commit', '--allow-empty', '-qm', 'irrelevant revision')
        git('checkout', '-qb', 'fixture-branch')
        self.assertNotEqual(git('rev-parse', 'HEAD'), head)
        self.assertEqual(self.call(task='task-2')['read_required'], [])
        self.write('AGENTS.md', 'dirty without commit')
        result = self.call(task='task-2')
        self.assertEqual(result['documents']['AGENTS.md'], 'changed')

    def test_missing_state_never_acknowledged_and_bad_schema(self):
        with self.assertRaisesRegex(wr.RefreshError, 'check_required'):
            self.call('ack', observation='0' * 64)
        self.call()
        path = self.state / 'refresh.json'
        value = json.loads(path.read_text())
        value['tasks']['task-1']['acknowledged'] = 'forged'
        path.write_text(json.dumps(value))
        before = path.read_bytes()
        with self.assertRaises(wr.RefreshError):
            self.call()
        self.assertEqual(path.read_bytes(), before)

    def test_unsafe_documents_and_sources(self):
        for name in ('../secret.md', '/secret.md', 'roles//x.md', './x.md', 'roles/../x.md', 'x.txt'):
            with self.subTest(name=name), self.assertRaises(wr.RefreshError):
                self.call(documents=[name])
        secret = self.base / 'secret.md'
        secret.write_text('DO NOT LEAK')
        (self.root / 'link.md').symlink_to(secret)
        os.link(secret, self.root / 'hard.md')
        os.mkfifo(self.root / 'pipe.md')
        result = self.call(documents=['link.md', 'hard.md', 'pipe.md'])
        for name in ('link.md', 'hard.md', 'pipe.md'):
            self.assertEqual(result['documents'][name], 'unreadable')
        self.assertNotIn('DO NOT LEAK', json.dumps(result))
        self.assertEqual(secret.read_text(), 'DO NOT LEAK')

    def test_size_and_file_count_bounds(self):
        self.write('big.md', 'x' * (wr.MAX_FILE + 1))
        result = self.call(documents=['big.md'])
        self.assertEqual(result['documents']['big.md'], 'unreadable')
        with self.assertRaisesRegex(wr.RefreshError, 'document_limit'):
            self.call(documents=[f'd{i}.md' for i in range(wr.MAX_DOCS)])
        for i in range(5):
            self.write(f'large{i}.md', 'x' * wr.MAX_FILE)
        result = self.call(task='task-2', documents=[f'large{i}.md' for i in range(5)])
        self.assertIn('unreadable', result['documents'].values())

    def test_invalid_oversized_deep_state_preserved(self):
        path = self.state / 'refresh.json'
        for raw in (b'{', b'{"schema":1,"schema":1}', b'[' * 20 + b']' * 20,
                    b' ' * (wr.MAX_JSON + 1), b'{"x":NaN}', b'{}', b'\xff'):
            path.write_bytes(raw)
            path.chmod(0o600)
            with self.subTest(length=len(raw)), self.assertRaises(wr.RefreshError):
                self.call()
            self.assertEqual(path.read_bytes(), raw)

    def test_namespace_alias_and_state_safety(self):
        self.call()
        path = self.state / 'refresh.json'
        before = path.read_bytes()
        protected = self.state / 'entry.json'
        protected.write_text('protected')
        with self.assertRaisesRegex(wr.RefreshError, 'not_dedicated'):
            self.call()
        self.assertEqual(protected.read_text(), 'protected')
        protected.unlink()
        path.chmod(0o644)
        with self.assertRaises(wr.RefreshError):
            self.call()
        self.assertEqual(path.read_bytes(), before)
        path.unlink()
        path.symlink_to(self.root / 'AGENTS.md')
        with self.assertRaises(wr.RefreshError):
            self.call()
        self.assertEqual((self.root / 'AGENTS.md').read_text(), 'core AGENTS.md')

    def test_lock_contention(self):
        from lifecycle_io import locked
        with locked(self.state / 'refresh.lock', self.project):
            with self.assertRaises(wr.RefreshError):
                self.call()
        self.assertFalse((self.state / 'refresh.json').exists())

    def test_real_cli_initial_ack_restart_and_generic_errors(self):
        command = [sys.executable, str(Path(wr.__file__)), 'check']
        for name, value in self.kw.items():
            command.extend(['--' + name.replace('_', '-'), str(value)])
        command += ['--document', 'roles/backend.md']
        first = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stdout)
        observed = json.loads(first.stdout)['observation']
        command[2] = 'ack'
        ack = subprocess.run(command + ['--observation', observed], capture_output=True, text=True)
        self.assertEqual(ack.returncode, 0, ack.stdout)
        command[2] = 'check'
        restarted = subprocess.run(command[:-2], capture_output=True, text=True)
        self.assertEqual(json.loads(restarted.stdout)['status'], 'acknowledged')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = wr.main(['secret-invalid-argument'])
        self.assertEqual(code, 2)
        self.assertNotIn('secret-invalid-argument', out.getvalue())

    def test_version_stale_ack_freeze_and_new_task(self):
        self.write('VERSION', '0.0.1\n')
        first = self.call(version_aware=True)
        self.assertIsNone(first['release']['applied'])
        self.write('VERSION', '0.0.2\n')
        with self.assertRaisesRegex(wr.RefreshError, 'stale_observation'):
            self.call('ack', observation=first['observation'])
        self.write('VERSION', '0.0.1\n')
        self.call('ack', observation=first['observation'])
        before = (self.state / 'refresh.json').read_bytes()
        self.write('VERSION', '0.0.2\n')
        result = self.call()
        self.assertEqual(result['status'], 'deferred')
        self.assertEqual(result['release']['applied']['version'], '0.0.1')
        self.assertEqual(result['release']['current']['version'], '0.0.2')
        self.assertEqual(result['read_required'], [])
        self.assertEqual(before, (self.state / 'refresh.json').read_bytes())
        next_task = self.call(task='task-2', version_aware=True)
        ack = self.call('ack', task='task-2', observation=next_task['observation'])
        self.assertEqual(ack['release']['applied']['version'], '0.0.2')

    def test_legacy_no_retrospective_release_or_token_changes(self):
        first = self.call()
        state = json.loads((self.state / 'refresh.json').read_text())
        from lifecycle_io import digest
        record = state['tasks']['task-1']
        expected = digest({'binding': state['binding'], 'task': 'task-1',
                           'documents': record['detected']})
        self.assertEqual(first['observation'], expected)
        self.call('ack', observation=expected)
        before = (self.state / 'refresh.json').read_bytes()
        self.write('VERSION', '0.0.1\n')
        result = self.call(version_aware=True)
        self.assertIsNone(result['release']['applied'])
        self.assertEqual(result['observation'], expected)
        self.assertEqual(before, (self.state / 'refresh.json').read_bytes())
        self.assertNotIn('release', self.call())
        self.assertEqual(self.call('ack', observation=expected)['observation'], expected)

    def test_unknown_release_and_unbumped_document_changes(self):
        first = self.call(version_aware=True)
        self.assertEqual(first['release']['current'], {'status': 'missing'})
        self.call('ack', observation=first['observation'])
        self.write('VERSION', 'SECRET malformed')
        self.assertEqual(self.call()['status'], 'deferred')
        next_task = self.call(task='task-2', version_aware=True)
        self.assertNotIn('SECRET', json.dumps(next_task))
        self.call('ack', task='task-2', observation=next_task['observation'])
        self.write('AGENTS.md', 'unbumped change')
        self.assertEqual(self.call(task='task-2')['status'], 'deferred')
        self.assertEqual(self.call(task='task-3', version_aware=True)['read_required'], ['AGENTS.md'])

    def test_real_version_cli_summary_projection_and_replay(self):
        self.write('VERSION', '0.0.1\n')
        command = [sys.executable, str(Path(wr.__file__)), 'check', '--version-aware']
        for name, value in self.kw.items():
            command.extend(['--' + name.replace('_', '-'), str(value)])
        def run(extra):
            result = subprocess.run(command + extra, cwd=self.project, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout)
            return json.loads(result.stdout)
        full = run([])
        summary = run(['--summary'])
        self.assertEqual(summary, wr.compact(full))
        command[2] = 'ack'
        ack = run(['--observation', summary['observation'], '--summary'])
        self.assertEqual(ack['release']['applied']['version'], '0.0.1')
        command[2] = 'check'
        full = run([])
        summary = run(['--summary'])
        self.assertLess(len(json.dumps(summary)), len(json.dumps(full)))
        self.assertNotIn('changed', summary)
        self.assertNotIn('documents', summary)

    def test_invalid_release_state_and_version_missing_before_ack(self):
        self.write('VERSION', '0.0.1\n')
        result = self.call(version_aware=True)
        (self.root / 'VERSION').unlink()
        with self.assertRaisesRegex(wr.RefreshError, 'stale_observation'):
            self.call('ack', observation=result['observation'])
        path = self.state / 'refresh.json'
        state = json.loads(path.read_text())
        state['tasks']['task-1']['release']['version'] = 'invented'
        path.write_text(json.dumps(state))
        before = path.read_bytes()
        with self.assertRaisesRegex(wr.RefreshError, 'invalid_state'):
            self.call()
        self.assertEqual(path.read_bytes(), before)


if __name__ == '__main__':
    unittest.main()
