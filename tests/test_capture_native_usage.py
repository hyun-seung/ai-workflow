import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import capture_native_usage as capture
from test_native_record import event, context, assigned, usage
from trace_store import Store, load_bundle
from trace_usage import import_usage


class CaptureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / 'project'; self.project.mkdir()
        self.home = self.root / 'home'; self.home.mkdir(mode=0o700)
        self.private = self.root / 'private'; self.private.mkdir(mode=0o700)
        self.source = self.home / 'session.jsonl'
        counter = usage(); counter['payload']['info']['last_token_usage'] = copy.deepcopy(counter['payload']['info']['total_token_usage'])
        rows = [event('session_meta', dict(id='session_example', cwd=str(self.project), source='vscode', originator='orca_desktop')),
                event('event_msg', dict(type='task_started', turn_id='turn_example')), context(), assigned(), counter,
                event('event_msg', dict(type='task_complete', turn_id='turn_example'))]
        self.source.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        self.snapshot = dict(ok=True, result=dict(dispatch=dict(id='ctx_example', taskId='task_example',
            processIncarnation='structured:example', status='completed', hostScope=dict(kind='local')),
            worker=dict(dispatchId='ctx_example', state='succeeded', startOptions=dict(launch=dict(requested=dict(
                agent='codex', model=None, effort=None)))), observation=dict(exactWorker=True, status='exited')))
        self.thread = dict(id='session_example', cwd=str(self.project), path=str(self.source), source='vscode', originator='orca_desktop')
        self.orca = self.root / 'orca'; self.codex = self.root / 'codex'
        self.args = dict(project=str(self.project), request_id='request_example', role='backend', task_id='task_example',
            dispatch_id='ctx_example', provider_session='session_example', codex_binary=str(self.codex),
            codex_home=str(self.home), orca_cli=str(self.orca), output=str(self.private / 'record.json'), timeout=3)
        self.configure()

    def executable(self, path, body):
        path.write_text('#!' + sys.executable + '\n' + body); path.chmod(0o700)

    def configure(self, mode='ok'):
        self.executable(self.orca, 'import json\nprint(' + repr(json.dumps(self.snapshot)) + ')\n')
        self.executable(self.codex, '''import json,sys,time,os
mode = MODE
for line in sys.stdin:
 row=json.loads(line)
 if row['method']=='initialize':
  assert row['id']==0
  assert row['params']['capabilities'] is None
  assert row['params']['clientInfo']['title'] is None
  print(json.dumps(dict(id=0,result=dict(codexHome=os.environ['CODEX_HOME']))),flush=True)
 elif row['method']=='initialized': pass
 elif row['method']=='thread/read':
  assert row['params']==dict(threadId='session_example',includeTurns=False)
  if mode=='timeout': time.sleep(10)
  elif mode=='flood': print('x'*9000000,flush=True)
  elif mode=='error': print(json.dumps(dict(id=1,error=dict(message='PRIVATE_ERROR'))),flush=True)
  else: print(json.dumps(dict(id=1,result=dict(thread=THREAD))),flush=True)
 else: raise AssertionError('unexpected method')
'''.replace('MODE', repr(mode)).replace('THREAD', repr(self.thread)))

    def cli(self, *extra):
        argv = [sys.executable, capture.__file__]
        for key, value in self.args.items(): argv.extend(['--' + key.replace('_', '-'), str(value)])
        return subprocess.run(argv + list(extra), capture_output=True, text=True, timeout=8)

    def test_actual_cli_parse_failures_are_generic_before_any_capture(self):
        before = self.source.read_bytes()
        marker = self.root / 'cli-was-called'
        self.executable(self.orca, 'from pathlib import Path\nPath(' + repr(str(marker)) + ').touch()\n')
        for extra in (('--timeout', '/fictional/private/SECRET_CANARY'),
                      ('--fictional-option', '/fictional/private/SECRET_CANARY'),
                      ('--time', '/fictional/private/SECRET_CANARY'), ('--timeout',)):
            with self.subTest(extra=extra):
                result = self.cli(*extra)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stderr, 'Invalid command arguments.\n')
                self.assertEqual(result.stdout, '')
                self.assertFalse(marker.exists())
                self.assertFalse(Path(self.args['output']).exists())
        result = subprocess.run([sys.executable, capture.__file__, '--project', '/fictional/private/SECRET_CANARY'],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr, 'Invalid command arguments.\n')
        result = self.cli('--help')
        self.assertEqual(result.returncode, 0)
        self.assertIn('--timeout', result.stdout)
        self.assertEqual(result.stderr, '')
        self.assertFalse(marker.exists())
        self.assertEqual(self.source.read_bytes(), before)

    def test_actual_cli_closed_native_counters_private_additive_output(self):
        before = self.source.read_bytes(); result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        record = json.loads(Path(self.args['output']).read_text())
        self.assertEqual(record['dispatch_usage']['status'], 'measured')
        self.assertEqual(record['dispatch_usage']['measurements']['total_tokens'], 120)
        self.assertEqual(Path(self.args['output']).stat().st_mode & 0o777, 0o600)
        self.assertNotIn('PRIVATE_TASK_BODY', json.dumps(record))
        self.assertEqual(self.source.read_bytes(), before)
        old = Path(self.args['output']).read_bytes()
        self.assertEqual(self.cli().returncode, 2)
        self.assertEqual(Path(self.args['output']).read_bytes(), old)

    def test_actual_cli_capture_import_profiles_and_replay_preserve_registered_actor(self):
        self.capture_import_profiles_and_replay('alias')

    def test_actual_cli_canonical_capture_import_profiles_and_replay_preserve_registered_actor(self):
        self.capture_import_profiles_and_replay('canonical')

    def capture_import_profiles_and_replay(self, name):
        root = self.alias_fixture(); self.args['sessions_root'] = str(root)
        if name == 'canonical': self.thread['path'] = str(self.source)
        source_before = self.source.read_bytes(), self.source.stat().st_mode
        launch = self.snapshot['result']['worker']['startOptions']['launch']
        launch['effective'] = dict(agent='codex', model='example-model', effort='low')
        self.snapshot['PRIVATE_PREVIEW'] = 'PRIVATE_RECEIPT_CANARY'
        self.configure()
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        output = Path(self.args['output']); record = json.loads(output.read_text())
        fixture = load_bundle(Path(__file__).parent / 'fixtures/traces/sample.json')
        fixture['requests'][0]['id'] = 'request_example'
        for item in fixture['actors'] + fixture['events']: item['request_id'] = 'request_example'
        store = Store(self.private / 'synthetic.sqlite3'); self.addCleanup(store.close)
        store.import_bundle(fixture); before = store.request('request_example')
        first = import_usage(store, output, actor_id='sample-worker')
        after = store.request('request_example')
        receipt = Path(str(output) + '.worker.json')
        for key, stage in (('requested', 'requested'), ('launch_effective', 'effective')):
            profile = record[key]
            self.assertEqual(profile['status'], 'observed')
            self.assertEqual(profile['source'], dict(kind='orca.worker-show.launch.' + stage,
                path=str(receipt), sha256=hashlib.sha256(receipt.read_bytes()).hexdigest()))
        self.assertIsNone(record['requested']['model'])
        self.assertEqual(record['launch_effective']['model'], 'example-model')
        self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
        self.assertEqual(receipt.stat().st_uid, os.getuid())
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(record['source']['path'], str(self.source))
        self.assertEqual(record['source']['sha256'], hashlib.sha256(source_before[0]).hexdigest())
        self.assertEqual(record['capture']['source_mapping']['sessions_root'], str(root))
        self.assertEqual(record['capture']['source_mapping']['alias'], str(self.home / 'sessions'))
        minimal = json.loads(receipt.read_text())
        self.assertEqual(minimal, dict(ok=True, result=dict(
            dispatch={k: self.snapshot['result']['dispatch'][k] for k in ('id', 'taskId', 'processIncarnation')},
            worker=dict(dispatchId='ctx_example', startOptions=dict(launch=launch)))))
        self.assertNotIn('PRIVATE_RECEIPT_CANARY', receipt.read_text() + output.read_text())
        self.assertEqual(after['actors'], before['actors'])
        for item in before['events']: self.assertIn(item, after['events'])
        profiles = [e for e in after['events'] if e['kind'] == 'profile']
        usage_events = [e for e in after['events'] if e['kind'] == 'usage']
        self.assertEqual(len(profiles), 1); self.assertEqual(len(usage_events), 1)
        self.assertEqual(usage_events[0]['detail']['usage']['measurements']['total_tokens'], 120)
        detail = profiles[0]['detail']
        self.assertEqual(detail['requested'], record['requested'])
        self.assertEqual(detail['effective'], record['launch_effective'])
        self.assertEqual(detail['contexts'][0]['model'], 'example-model')
        saved = [(p.read_bytes(), p.stat().st_mode) for p in (output, receipt)]
        self.assertEqual(import_usage(store, output, actor_id='sample-worker'), first)
        self.assertEqual(store.request('request_example'), after)
        self.assertEqual(self.cli().returncode, 2)
        self.assertEqual([(p.read_bytes(), p.stat().st_mode) for p in (output, receipt)], saved)
        self.assertEqual((self.source.read_bytes(), self.source.stat().st_mode), source_before)

    def test_actual_cli_receipt_destinations_preflight_before_processes(self):
        receipt = Path(self.args['output'] + '.worker.json')
        marker = self.root / 'called'
        self.executable(self.orca, 'from pathlib import Path\nPath(' + repr(str(marker)) + ').touch()\n')
        before = self.source.read_bytes(), self.source.stat().st_mode
        for shape in ('file', 'directory', 'symlink'):
            if shape == 'file': receipt.write_bytes(b'PRIVATE_EXISTING_RECEIPT'); receipt.chmod(0o600)
            elif shape == 'directory': receipt.mkdir(mode=0o700)
            else: receipt.symlink_to(self.source)
            saved = receipt.lstat()
            result = self.cli()
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, '')
            self.assertEqual(result.stderr, 'capture_native_usage: capture unavailable or invalid input\n')
            self.assertEqual(receipt.lstat(), saved)
            if shape == 'file': self.assertEqual(receipt.read_bytes(), b'PRIVATE_EXISTING_RECEIPT')
            self.assertFalse(marker.exists()); self.assertFalse(Path(self.args['output']).exists())
            if shape == 'directory': receipt.rmdir()
            else: receipt.unlink()
        self.assertEqual((self.source.read_bytes(), self.source.stat().st_mode), before)

    def test_receipt_cleanup_on_parse_and_output_failure_and_exclusive_collision(self):
        output = Path(self.args['output']); receipt = Path(str(output) + '.worker.json')
        before = self.source.read_bytes(), self.source.stat().st_mode
        with patch.object(capture, 'inspect_session', side_effect=ValueError('PRIVATE_FAILURE')):
            with self.assertRaises(ValueError): capture.capture(**self.args)
        self.assertFalse(output.exists()); self.assertFalse(receipt.exists())
        original = capture.write_record
        def output_failure(record, path, project):
            if Path(path) == output: raise OSError('PRIVATE_WRITE_FAILURE')
            return original(record, path, project)
        with patch.object(capture, 'write_record', output_failure):
            with self.assertRaises(OSError): capture.capture(**self.args)
        self.assertFalse(output.exists()); self.assertFalse(receipt.exists())
        original_exited = capture.exited
        def collision(*args):
            original_exited(*args)
            receipt.write_bytes(b'OTHER_OWNER_INVOCATION'); receipt.chmod(0o600)
        with patch.object(capture, 'exited', collision):
            with self.assertRaises(FileExistsError): capture.capture(**self.args)
        self.assertEqual(receipt.read_bytes(), b'OTHER_OWNER_INVOCATION')
        self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
        self.assertFalse(output.exists())
        self.assertEqual((self.source.read_bytes(), self.source.stat().st_mode), before)

    def test_receipt_observed_change_is_preserved_and_published_pair_survives_interrupt(self):
        output = Path(self.args['output']); receipt = Path(str(output) + '.worker.json')
        changed = False; original_identity = capture.identity; original_inspect = capture.inspect_session
        def inspect(*args, **kwargs):
            nonlocal changed
            result = original_inspect(*args, **kwargs); changed = True
            return result
        def changed_identity(path, **kwargs):
            result = original_identity(path, **kwargs)
            if changed and path == receipt: result['ino'] += 1
            return result
        with patch.object(capture, 'identity', changed_identity), patch.object(capture, 'inspect_session', inspect):
            with self.assertRaisesRegex(ValueError, 'launch_receipt_changed'): capture.capture(**self.args)
        self.assertFalse(output.exists()); self.assertTrue(receipt.is_file())
        self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
        receipt.unlink()  # Explicit cleanup of this controlled fixture's orphan.
        original_write = capture.write_record
        def interrupted(record, path, project):
            result = original_write(record, path, project)
            if Path(path) == output: raise KeyboardInterrupt()
            return result
        with patch.object(capture, 'write_record', interrupted):
            with self.assertRaises(KeyboardInterrupt): capture.capture(**self.args)
        self.assertTrue(output.is_file()); self.assertTrue(receipt.is_file())
        source = json.loads(output.read_text())['requested']['source']
        self.assertEqual(source['path'], str(receipt))
        self.assertEqual(source['sha256'], hashlib.sha256(receipt.read_bytes()).hexdigest())

    def test_actual_cli_parser_failure_cleans_receipt_and_keeps_error_private(self):
        self.source.write_text('PRIVATE_INVALID_SOURCE_CANARY')
        before = self.source.read_bytes(), self.source.stat().st_mode
        self.assert_private_rejection()
        self.assertFalse(Path(self.args['output'] + '.worker.json').exists())
        self.assertEqual((self.source.read_bytes(), self.source.stat().st_mode), before)

    def test_bad_thread_identity_missing_null_and_wrong_source(self):
        for key, value in [('id', 'wrong'), ('cwd', '/fictional'), ('path', None), ('source', 'cli'), ('originator', None)]:
            old = self.thread[key]; self.thread[key] = value; self.configure()
            self.assertEqual(self.cli().returncode, 2)
            self.assertFalse(Path(self.args['output']).exists())
            self.thread[key] = old

    def test_active_unknown_exit_and_wrong_incarnation(self):
        for key, value in [('status', 'active'), ('status', 'unknown'), ('exactWorker', False)]:
            old = self.snapshot['result']['observation'][key]
            self.snapshot['result']['observation'][key] = value; self.configure()
            self.assertEqual(self.cli().returncode, 2)
            self.snapshot['result']['observation'][key] = old
        self.snapshot['result']['dispatch']['processIncarnation'] = 'structured:wrong'; self.configure()
        self.assertEqual(self.cli().returncode, 2)

    def test_failed_rpc_timeout_output_bounds_and_reaped_owned_process(self):
        original = capture.subprocess.Popen
        for mode in ('error', 'timeout', 'flood'):
            self.configure(mode); processes = []
            def start(*args, **kwargs):
                process = original(*args, **kwargs); processes.append(process); return process
            with patch.object(capture.subprocess, 'Popen', start), self.assertRaises((ValueError, TimeoutError)):
                capture.capture(**dict(self.args, timeout=.2 if mode == 'timeout' else 3))
            self.assertTrue(all(p.poll() is not None for p in processes))
            self.assertFalse(Path(self.args['output']).exists())

    def test_generic_cli_error_and_json_depth(self):
        self.configure('error'); result = self.cli()
        self.assertEqual(result.returncode, 2)
        self.assertNotIn('PRIVATE_ERROR', result.stderr)
        self.assertNotIn(str(self.root), result.stderr)
        with self.assertRaises(ValueError): capture.decode(b'[' * 65 + b']' * 65)

    def alias_fixture(self):
        root = self.root / 'sessions-root'; root.mkdir()
        nested = root / 'day'; nested.mkdir()
        target = nested / self.source.name
        self.source.rename(target)
        (self.home / 'sessions').symlink_to(root, target_is_directory=True)
        self.source = target
        self.thread['path'] = str(self.home / 'sessions' / 'day' / target.name)
        self.configure()
        return root

    def assert_private_rejection(self):
        before = self.source.read_bytes(), self.source.stat().st_mode
        result = self.cli()
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, '')
        self.assertEqual(result.stderr, 'capture_native_usage: capture unavailable or invalid input\n')
        self.assertFalse(Path(self.args['output']).exists())
        self.assertEqual((self.source.read_bytes(), self.source.stat().st_mode), before)

    def test_actual_cli_explicit_alias_success_default_rejection_and_exclusive_output(self):
        root = self.alias_fixture()
        self.assert_private_rejection()
        self.args['sessions_root'] = str(root)
        before = self.source.read_bytes(), self.source.stat().st_mode
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        output = Path(self.args['output'])
        record = json.loads(output.read_text())
        self.assertEqual(record['dispatch_usage']['status'], 'measured')
        mapping = record['capture']['source_mapping']
        self.assertTrue(mapping['explicit_sessions_root'])
        self.assertEqual(mapping['alias'], str(self.home / 'sessions'))
        self.assertEqual(mapping['sessions_root'], str(root))
        self.assertEqual(mapping['root_identity']['ino'], root.stat().st_ino)
        self.assertEqual(record['source']['path'], str(self.source))
        self.assertNotIn('PRIVATE_TASK_BODY', output.read_text())
        saved = output.read_bytes(), output.stat().st_mode
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.cli().returncode, 2)
        self.assertEqual((output.read_bytes(), output.stat().st_mode), saved)
        self.assertEqual((self.source.read_bytes(), self.source.stat().st_mode), before)

    def test_actual_cli_mapping_paths_and_wrong_root_rejected(self):
        root = self.alias_fixture(); self.args['sessions_root'] = str(root)
        original = self.thread['path']
        other = self.home / 'other'; other.symlink_to(root, target_is_directory=True)
        paths = [str(other / 'day' / self.source.name),
                 str(self.home / 'sessions-sibling' / self.source.name),
                 str(self.home / 'sessions') + '/../sessions/day/' + self.source.name,
                 str(self.home / 'sessions') + '/day/./' + self.source.name,
                 original.replace('/day/', '//day/'), 'relative/session.jsonl',
                 str(self.home / 'sessions'), original + '/child', original + '\x00',
                 str(root), str(root) + '/day/../day/' + self.source.name,
                 str(root) + '/day/./' + self.source.name,
                 str(self.source).replace('/day/', '//day/'),
                 str(root) + '-sibling/day/' + self.source.name,
                 str(self.root / 'unrelated' / self.source.name)]
        for path in paths:
            with self.subTest(path=path):
                self.thread['path'] = path; self.configure(); self.assert_private_rejection()
        self.thread['path'] = original; self.configure()
        wrong = self.root / 'wrong'; wrong.mkdir()
        root_link = self.root / 'root-link'; root_link.symlink_to(root)
        for declared in (str(wrong), str(root_link), str(root) + '/.',
                         str(root) + '/../sessions-root', 'sessions-root', str(self.source)):
            for path in (original, str(self.source)):
                with self.subTest(root=declared, path=path):
                    self.thread['path'] = path; self.configure()
                    self.args['sessions_root'] = declared; self.assert_private_rejection()

    def test_actual_cli_canonical_default_and_missing_or_mismatched_alias_rejected(self):
        root = self.alias_fixture()
        self.thread['path'] = str(self.source); self.configure()
        self.assert_private_rejection()  # No option still rejects outside selected home.
        self.args['sessions_root'] = str(root)
        alias = self.home / 'sessions'; alias.unlink()
        self.assert_private_rejection()
        alias.mkdir(); self.assert_private_rejection(); alias.rmdir()
        wrong = self.root / 'wrong'; wrong.mkdir()
        for target in (wrong, Path('../sessions-root')):
            alias.symlink_to(target); self.assert_private_rejection(); alias.unlink()

    def test_actual_cli_nested_final_and_relative_alias_rejected(self):
        root = self.alias_fixture(); self.args['sessions_root'] = str(root)
        (root / 'nested-link').symlink_to(root / 'day')
        (root / 'final-link').symlink_to(self.source)
        for base in (self.home / 'sessions', root):
            for suffix in ('nested-link/' + self.source.name, 'final-link', 'day'):
                self.thread['path'] = str(base / suffix)
                self.configure(); self.assert_private_rejection()
        alias = self.home / 'sessions'; alias.unlink(); alias.symlink_to('../sessions-root')
        self.thread['path'] = str(self.home / 'sessions' / 'day' / self.source.name)
        self.configure()
        self.assert_private_rejection()

    def test_both_names_share_source_identity_and_still_check_binding(self):
        root = self.alias_fixture()
        binding = capture.SessionsBinding(self.home, str(root))
        alias_name = self.thread['path']
        self.assertEqual(binding.check(alias_name), binding.check(str(self.source)))
        original = capture.identity
        for name in (alias_name, str(self.source)):
            for changed_path in (self.home, root, self.home / 'sessions'):
                def changed_identity(path, **kwargs):
                    result = original(path, **kwargs)
                    if path == changed_path: result['ino'] += 1
                    return result
                with self.subTest(name=name, path=changed_path), \
                        patch.object(capture, 'identity', changed_identity), self.assertRaises(ValueError):
                    binding.check(name)

    def test_mapping_owner_and_private_home_checks(self):
        root = self.alias_fixture()
        original = capture.identity
        for changed_path in (self.home, root, self.home / 'sessions'):
            def wrong_owner(path, **kwargs):
                result = original(path, **kwargs)
                if path == changed_path: result['uid'] = os.getuid() + 1
                return result
            with self.subTest(path=changed_path), patch.object(capture, 'identity', wrong_owner):
                with self.assertRaises(ValueError): capture.SessionsBinding(self.home, root)
        self.home.chmod(0o755)
        with self.assertRaises(ValueError): capture.capture(**dict(self.args, sessions_root=str(root)))

    def test_actual_cli_alias_shape_root_ancestor_and_nonregular_source_rejected(self):
        root = self.alias_fixture(); self.args['sessions_root'] = str(root)
        alias = self.home / 'sessions'
        alias.unlink(); self.assert_private_rejection()
        alias.mkdir(); self.assert_private_rejection(); alias.rmdir()
        ancestor = self.root / 'ancestor-link'; ancestor.symlink_to(self.root)
        alias.symlink_to(ancestor / root.name)
        self.args['sessions_root'] = str(ancestor / root.name)
        self.assert_private_rejection()
        alias.unlink(); alias.symlink_to(root)
        self.args['sessions_root'] = str(root)
        self.thread['path'] = str(alias / 'day'); self.configure()
        self.assert_private_rejection()

    def test_observed_alias_root_home_and_source_changes_reject_before_publication(self):
        self.observed_changes_reject('alias')

    def test_observed_canonical_alias_root_home_and_source_changes_reject_before_publication(self):
        self.observed_changes_reject('canonical')

    def observed_changes_reject(self, name):
        root = self.alias_fixture(); self.args['sessions_root'] = str(root)
        if name == 'canonical':
            self.thread['path'] = str(self.source); self.configure()
        original_inspect = capture.inspect_session
        original_identity = capture.identity
        for changed_path in (self.home / 'sessions', root, self.home, self.source, self.source.parent):
            changed = False
            def inspect(*args, **kwargs):
                nonlocal changed
                result = original_inspect(*args, **kwargs); changed = True
                return result
            def observed_change(path, **kwargs):
                result = original_identity(path, **kwargs)
                if changed and path == changed_path: result['ino'] += 1
                return result
            before = self.source.read_bytes(), self.source.stat().st_mode
            with self.subTest(path=changed_path), patch.object(capture, 'identity', observed_change), \
                    patch.object(capture, 'inspect_session', inspect), self.assertRaises(ValueError):
                capture.capture(**self.args)
            self.assertFalse(Path(self.args['output']).exists())
            self.assertEqual((self.source.read_bytes(), self.source.stat().st_mode), before)


if __name__ == '__main__': unittest.main()
