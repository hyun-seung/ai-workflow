import argparse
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
import dispatch_brief as db
import dispatch_guard as dg
import workflow_refresh as wr


class BriefTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / 'common'; self.root.mkdir()
        self.project = self.base / 'project'; self.project.mkdir()
        self.state = self.base / 'workflow-refresh'; self.state.mkdir(mode=0o700)
        self.docs = sorted([*wr.CORE, 'roles/backend.md'])
        for d in self.docs:
            p = self.root / d; p.parent.mkdir(parents=True, exist_ok=True); p.write_text('required guidance')
        self.spec = self.project / 'task.txt'; self.spec.write_text('Review the finite fixture. Preserve all requirements.')
        self.artifact = self.base / 'evidence.json'
        self.artifact.write_text(json.dumps({'status': 'ready', 'rows': list(range(100)), 'secret': 'not selected'}))
        self.artifact.chmod(0o600)
        self.kw = dict(project=str(self.project), consumer='coordinator', request_id='req', operation_id='op',
                       role='backend', actor_id='backend-1', spec_file=str(self.spec))
        self.rkw = dict(root=self.root, project=self.project, consumer='coordinator', task='task-1',
                        state_dir=self.state, documents=self.docs)
        r = wr.refresh('check', **self.rkw)
        wr.refresh('ack', **self.rkw, observation=r['observation'])
        self.m = dict(schema=1, root=str(self.root), project=str(self.project), consumer='coordinator',
                      task='task-1', request_id='req', operation_id='op', role='backend', actor_id='backend-1',
                      state_dir=str(self.state), documents=self.docs, observation=r['observation'],
                      artifacts=[dict(path=str(self.artifact), sha256=db.sha(self.artifact.read_bytes()),
                                      pointers=['/status', '/rows'], values=True)])
        self.manifest = self.base / 'brief.json'; self.write()
        self.ledger = dg.Ledger(self.base / 'ledger', self.project, 'coordinator')
        self.args = argparse.Namespace(project=self.project, command='start', worktree='current', agent='codex',
            model=None, effort=None, writes=[], depends_on=[], subject='finite', spec_file=str(self.spec),
            usage_role='backend', usage_actor_id='backend-1', usage_task_title='Finite fixture',
            dispatch_brief=self.manifest, request_id='req', operation_id='op')
        self.limits = dict(max_active_workers=1, max_dispatches_per_request=1)

    def write(self):
        self.manifest.write_text(json.dumps(self.m)); self.manifest.chmod(0o600)

    def prep(self):
        return db.prepare(str(self.manifest), **self.kw)

    def test_deterministic_complete_task_references_and_omissions(self):
        p = self.prep(); self.assertEqual(p, self.prep())
        self.assertIn(self.spec.read_text(), p['text'])
        self.assertIn('omitted_child_values', p['text']); self.assertNotIn('not selected', p['text'])
        self.assertEqual(len(p['binding']['documents']), len(self.docs))
        self.assertEqual(p['binding']['rendered_sha256'], db.sha(p['text'].encode()))

    def test_missing_and_stale_ack(self):
        self.m['task'] = 'unread'; self.write()
        with self.assertRaisesRegex(db.BriefError, 'ack_required'): self.prep()
        self.m['task'] = 'task-1'; self.write()
        (self.root / self.docs[0]).write_text('changed')
        with self.assertRaisesRegex(db.BriefError, 'ack_required'): self.prep()

    def test_wrong_selection_binding_observation(self):
        original = copy.deepcopy(self.m)
        for k, v in [('consumer', 'foreign'), ('operation_id', 'other'), ('project', '/foreign'),
                     ('observation', '0'*64), ('documents', sorted(wr.CORE))]:
            with self.subTest(k=k):
                self.m = dict(original, **{k: v}); self.write()
                with self.assertRaises(db.BriefError): self.prep()

    def test_hash_pointer_shape_and_privacy_fail_closed(self):
        original = copy.deepcopy(self.m)
        for change in ('hash', 'pointer', 'shape', 'mode', 'link', 'oversize'):
            with self.subTest(change=change):
                self.m = copy.deepcopy(original); self.write()
                if change == 'hash': self.m['artifacts'][0]['sha256'] = '0'*64
                if change == 'pointer': self.m['artifacts'][0]['pointers'] = ['/missing']
                if change == 'shape': self.m['extra'] = True
                if change == 'mode': self.artifact.chmod(0o644)
                if change == 'link':
                    link = self.base / 'link.json'; link.symlink_to(self.artifact)
                    self.m['artifacts'][0]['path'] = str(link)
                if change == 'oversize': self.m['artifacts'] = original['artifacts'] * 5
                self.write()
                with self.assertRaises(db.BriefError): self.prep()
                self.artifact.chmod(0o600)

    def test_input_and_output_limits_no_task_truncation(self):
        self.spec.write_text('x' * (db.MAX_TASK + 1))
        with self.assertRaises(db.BriefError): self.prep()
        self.spec.write_text('finite')
        with patch.object(db, 'MAX_OUTPUT', 32):
            with self.assertRaisesRegex(db.BriefError, 'output_limit'): self.prep()
        self.manifest.write_bytes(b' ' * (db.MAX_MANIFEST + 1))
        with self.assertRaises(db.BriefError): self.prep()

    def test_guard_exact_delivery_replay_and_native_stdin(self):
        plan, text = dg.make_plan(self.args, self.ledger)
        receipt = {'ok': True, 'result': {'taskId': 'task_native', 'dispatchId': 'ctx_native', 'runId': 'run_native'}}
        result = subprocess.CompletedProcess([], 0, json.dumps(receipt), '')
        with patch.object(dg.subprocess, 'run', return_value=result) as native:
            first = dg.launch(self.ledger, 'req', 'op', plan, text, self.limits, 'fake-cli')
            self.assertEqual(first['state'], 'bound')
            self.assertTrue(dg.launch(self.ledger, 'req', 'op', plan, text, self.limits, 'fake-cli')['replay'])
            native.assert_called_once()
            self.assertEqual(native.call_args.kwargs['input'], text)
            self.assertIn('--spec-file', native.call_args.args[0])

    def test_change_before_reservation_and_after_callback_keeps_custody(self):
        plan, text = dg.make_plan(self.args, self.ledger)
        self.spec.write_text('changed')
        with patch.object(dg, 'invoke') as native, self.assertRaises(db.BriefError):
            dg.launch(self.ledger, 'req', 'op', plan, text, self.limits, 'unused')
        native.assert_not_called(); self.assertEqual(self.ledger.read()['operations'], {})
        self.spec.write_text('Review the finite fixture. Preserve all requirements.')
        with patch.object(dg, 'invoke') as native, self.assertRaises(db.BriefError):
            dg.launch(self.ledger, 'req', 'op', plan, text, self.limits, 'unused',
                      before_invoke=lambda: self.spec.write_text('changed again'))
        native.assert_not_called(); self.assertEqual(self.ledger.read()['operations']['op']['state'], 'launching')

    def test_default_and_unsupported(self):
        self.args.dispatch_brief = None
        p, t = dg.make_plan(self.args, self.ledger)
        self.assertNotIn('dispatch_brief', p); self.assertEqual(t, self.spec.read_text())
        self.args.dispatch_brief = self.manifest
        for k, v in [('command', 'retry'), ('command', 'followup'), ('worktree', 'new-child'), ('agent', 'claude')]:
            old = getattr(self.args, k); setattr(self.args, k, v)
            with self.assertRaisesRegex(ValueError, 'unsupported'): dg.make_plan(self.args, self.ledger)
            setattr(self.args, k, old)
        self.args.usage_role = self.args.usage_actor_id = self.args.usage_task_title = None
        with self.assertRaisesRegex(ValueError, 'explicit_usage'): dg.make_plan(self.args, self.ledger)

    def test_programmatic_context_cannot_move_to_another_operation(self):
        plan, text = dg.make_plan(self.args, self.ledger)
        with patch.object(dg, 'invoke') as native, self.assertRaisesRegex(db.BriefError, 'binding_mismatch'):
            dg.launch(self.ledger, 'req', 'other-op', plan, text, self.limits, 'unused')
        native.assert_not_called(); self.assertFalse(self.ledger.read()['operations'])

    def test_actual_guard_cli_invalid_does_not_reserve_or_leak(self):
        argv = [sys.executable, '-B', str(Path(dg.__file__).resolve()), '--project', str(self.project),
                '--directory', str(self.base / 'cli-ledger'), 'start', '--request-id', 'req',
                '--operation-id', 'op', '--spec-file', str(self.spec), '--dispatch-brief', str(self.manifest),
                '--max-active-workers', '1', '--max-dispatches-per-request', '1', '--agent', 'claude']
        env = dict(os.environ, ORCA_AGENT_SESSION_ID='coordinator')
        r = subprocess.run(argv, capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2); self.assertIn('brief_unsupported_combination', r.stderr)
        self.assertFalse((self.base / 'cli-ledger' / 'dispatches.json').exists())
        r = subprocess.run(argv + ['--private-unknown', '/private/path/secret'], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2); self.assertIn('brief_invalid_arguments', r.stderr)
        self.assertNotIn('/private/path/secret', r.stderr)

    def test_actual_guard_cli_brief_prefixes_and_equals_reach_same_validation(self):
        base = [sys.executable, '-B', str(Path(dg.__file__).resolve()), '--project', str(self.project),
                '--directory', str(self.base / 'prefix-ledger'), 'start', '--request-id', 'req',
                '--operation-id', 'op', '--spec-file', str(self.spec), '--agent', 'claude']
        env = dict(os.environ, ORCA_AGENT_SESSION_ID='coordinator')
        for option in ('--di', '--dispatch-brie', '--dispatch-brief'):
            for equals in (False, True):
                with self.subTest(option=option, equals=equals):
                    args = [option + '=' + str(self.manifest)] if equals else [option, str(self.manifest)]
                    r = subprocess.run(base + args, capture_output=True, text=True, env=env)
                    self.assertEqual(r.returncode, 2)
                    self.assertEqual(r.stderr, 'Delegation stopped: brief_unsupported_combination\n')
                    self.assertNotIn(str(self.manifest), r.stdout + r.stderr)
                    self.assertFalse((self.base / 'prefix-ledger' / 'dispatches.json').exists())

    def test_actual_helper_cli_success_and_private_error(self):
        script = Path(db.__file__).resolve()
        argv = [sys.executable, '-B', str(script), '--manifest', str(self.manifest)]
        for k, v in self.kw.items(): argv += ['--' + k.replace('_', '-'), v]
        r = subprocess.run(argv, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), self.prep())
        self.manifest.write_text('{"private raw invalid path":')
        r = subprocess.run(argv, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2); self.assertEqual(json.loads(r.stdout), {'error': 'brief_invalid_input'})
        self.assertNotIn(str(self.base), r.stdout + r.stderr)


if __name__ == '__main__': unittest.main()
