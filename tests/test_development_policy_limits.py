"""Explicit policy range extension; all native receipts are synthetic, never launched."""
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import development_workflow as dw
from dispatch_guard import Ledger


class DevelopmentPolicyLimitTests(unittest.TestCase):
    def new_case(self, limit):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve(); project = root / 'product'; project.mkdir()
        (project / 'app.py').write_text('value = 1\n')
        policy = dict(version=1, enabled=True, max_dispatches=limit, max_fix_rounds=0)
        (project / dw.POLICY).write_text(json.dumps(policy))
        controller = dw.Controller(project, 'request-example', 'coordinator-example', root/'private/state.json', 'example/coordinator')
        args = dict(kind='development', direct=False, native_available=True, acceptance={'AC1':'Synthetic exact-limit admission'}, files=['app.py'])
        return root, project, controller, args

    def reserve(self, root, c, view):
        native = dict(client='orca', handle='synthetic-worker', provider='example', provider_session_id='synthetic-dev',
                      task_id='task-example', dispatch_id='dispatch-example', guard_directory=str(root/'guard'),
                      guard_operation_id='op-example', usage_actor_id='actor-example')
        reservation = c.reserve(view['stage_id'], dw.intent_for(native))
        self.assertEqual(reservation['launch_permission'], 'submit_once')
        return native

    def install_synthetic_guard(self, project, native, limit):
        ledger = Ledger(native['guard_directory'], project, 'coordinator-example')
        data = ledger.read()
        data['requests']['request-example'] = dict(max_active_workers=1, max_dispatches_per_request=limit)
        data['operations'][native['guard_operation_id']] = dict(request_id='request-example', state='bound',
            task_id=native['task_id'], dispatch_id=native['dispatch_id'], plan=dict(project=str(project), model=None,
            effort=None, usage_collection=dict(actor_id=native['usage_actor_id'], role='backend', task_title='Synthetic limit check')))
        ledger.write(data)
        return ledger

    def test_supported_ten_through_fourteen_admit_reserve_and_bind_exact_guard(self):
        for limit in (10, 11, 12, 13, 14):
            with self.subTest(limit=limit):
                root, project, c, args = self.new_case(limit)
                view = c.begin(**args)
                self.assertEqual((view['phase'], view['role']), ('ready', 'developer'))
                native = self.reserve(root, c, view)
                self.install_synthetic_guard(project, native, limit)
                self.assertEqual(c.attach(view['stage_id'], native)['phase'], 'running')
                self.assertEqual(json.loads(c.path.read_text())['policy']['max_dispatches'], limit)

    def test_fifteen_and_non_integer_limits_fail_before_state_creation(self):
        for value in (15, 1, 0, -1, True, False, 14.0, '14', None):
            with self.subTest(value=value):
                _, _, c, args = self.new_case(value)
                with self.assertRaises(ValueError): c.begin(**args)
                self.assertFalse(c.path.exists())

    def test_new_supported_value_does_not_change_existing_eight_or_eleven_admission(self):
        for accepted in (8, 11):
            with self.subTest(accepted=accepted):
                root, project, c, args = self.new_case(accepted)
                view = c.begin(**args); before = c.path.read_bytes()
                policy = json.loads((project/dw.POLICY).read_text()); policy['max_dispatches'] = 14
                (project/dw.POLICY).write_text(json.dumps(policy))
                self.assertEqual(c.begin(**args)['stage_id'], view['stage_id'])
                self.assertEqual(c.path.read_bytes(), before)
                native = self.reserve(root, c, view)
                self.install_synthetic_guard(project, native, accepted)
                self.assertEqual(c.attach(view['stage_id'], native)['phase'], 'running')
                self.assertEqual(json.loads(c.path.read_text())['policy']['max_dispatches'], accepted)

    def test_supported_limit_does_not_waive_exact_guard_total_or_concurrency(self):
        for limit in (11, 14):
            with self.subTest(limit=limit):
                root, project, c, args = self.new_case(limit)
                view = c.begin(**args); native = self.reserve(root, c, view)
                ledger = self.install_synthetic_guard(project, native, limit - 1)
                before = c.path.read_bytes()
                with self.assertRaisesRegex(ValueError, 'orca_registered_guard_usage_binding_required'):
                    c.attach(view['stage_id'], native)
                self.assertEqual(c.path.read_bytes(), before)
                data = ledger.read(); data['requests']['request-example'] = dict(max_active_workers=2, max_dispatches_per_request=limit); ledger.write(data)
                with self.assertRaisesRegex(ValueError, 'orca_registered_guard_usage_binding_required'):
                    c.attach(view['stage_id'], native)
                self.assertEqual(c.path.read_bytes(), before)
                data['requests']['request-example']['max_active_workers'] = 1; ledger.write(data)
                self.assertEqual(c.attach(view['stage_id'], native)['phase'], 'running')

    def test_fix_round_and_other_policy_fields_remain_strict(self):
        original = dict(version=1, enabled=True, max_dispatches=14, max_fix_rounds=0)
        self.assertEqual(dw.policy(copy.deepcopy(original)), original)
        for delta in ({'max_fix_rounds':4}, {'max_fix_rounds':True}, {'enabled':1}, {'version':True}, {'extra':1}):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                dw.policy(dict(original, **delta))


if __name__ == '__main__': unittest.main()
