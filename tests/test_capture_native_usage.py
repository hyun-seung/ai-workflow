import copy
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


if __name__ == '__main__': unittest.main()
