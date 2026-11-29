"""Synthetic contracts only: no actual native profile execution or token claim."""
import copy
import hashlib
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import development_profiles as profiles
import development_workflow as dw
import development_entry as de
import dispatch_guard as dg
import test_development_workflow as fixture
import test_development_plan as plans


def selection(binding, roles=('backend', 'verifier')):
    pair = dict(model='example-model', effort='medium')
    return dict(version=1, binding=copy.deepcopy(binding),
        roles={r: dict(pair, reason='Bounded synthetic role and risk choice') for r in roles},
        authority=dict(mode='explicit', source_ref='explicit-user-selection', binding=copy.deepcopy(binding),
            allowed={r: [pair.copy()] for r in roles},
            native_acceptance={r: dict(pair, source_ref='specific-user-native-profile-acceptance') for r in roles}),
        capability=dict(client='orca', status='available', observer=binding['coordinator'],
            source_ref='synthetic-supported-tool-observation', actions=['start', 'followup'], pairs=[pair.copy()]))


class ProfileTests(unittest.TestCase):
    setUp = fixture.DevelopmentWorkflowTests.setUp
    write_policy = fixture.DevelopmentWorkflowTests.write_policy
    receipt = fixture.DevelopmentWorkflowTests.receipt
    frontend_receipt = plans.PlanTests.frontend_receipt
    strict_receipt = plans.PlanTests.strict_receipt
    visual_receipt = plans.PlanTests.visual_receipt
    current_capture = plans.PlanTests.current_capture

    def begin(self, plan=None):
        self.selection = selection(self.c.binding, profiles.required_roles(plan))
        self.e = de.Entry(self.c, self.root / 'entry' / 'entry.json')
        self.entry_args = dict(kind='development', acceptance=self.ac, files=['app.py'], plan=plan,
            choice=dict(mode='workflow', reason='Explicit delegation', instruction_ref='user-request'),
            native=dict(status='available', source_ref='official-tool-observation', observer=self.c.binding['coordinator']),
            policy_acceptance=dict(ref='delegation-consent', project=str(self.project),
                sha256=dw.policy_snapshot(self.project)['sha256'], limits=self.p.copy()), execution_profiles=self.selection)
        return self.e.enter(**self.entry_args)

    def native(self, view, session=None):
        n = fixture.execution(session or view['stage_id'])
        n.update(provider='codex', task_id='task-' + view['stage_id'], dispatch_id='dispatch-' + view['stage_id'],
                 guard_directory=str(self.root / 'guard'), guard_operation_id='op-' + view['stage_id'])
        return n

    def prepare(self, v, *, launch=None, session=None):
        n = self.native(v, session)
        granted = self.c.reserve(v['stage_id'], dw.intent_for(n), profile_launch=launch)
        ledger = dg.Ledger(n['guard_directory'], self.project, self.c.binding['coordinator'])
        r = granted['profile_reservation']
        pair = r['selected'] if r['launch']['action'] == 'start' else dict(model=None, effort=None)
        plan = dict(action=r['launch']['action'], project=str(self.project), worktree='current', agent='codex',
                    **pair, spec_digest=dw.digest('synthetic'), writes=[], depends_on=[], previous=r['launch']['previous'],
                    subject='Synthetic test', usage_collection=dict(actor_id=n['usage_actor_id'], role=r['role'], task_title='Synthetic test'),
                    development_profile=r)
        if r['predecessor']:
            prev = ledger.read()['operations'][r['launch']['previous']]
            plan.update(previous_dispatch=prev['dispatch_id'], previous_task=prev['task_id'], previous_run=prev['run_id'])
        return granted, n, ledger, plan

    def launch(self, v, *, launch=None, session=None):
        granted, n, ledger, plan = self.prepare(v, launch=launch, session=session)
        op, fresh = ledger.reserve(self.c.binding['request_id'], n['guard_operation_id'], plan,
            dict(max_active_workers=1, max_dispatches_per_request=self.p['max_dispatches']))
        self.assertTrue(fresh)
        ledger.capture(n['guard_operation_id'], dict(ok=True, result=dict(taskId=n['task_id'], dispatchId=n['dispatch_id'], runId='run-example')), 0)
        return self.c.attach(v['stage_id'], n)

    def finish(self, v, outcome='pass', receipt=None):
        supplied = receipt is not None
        receipt = receipt or self.receipt(v, outcome)
        if not supplied and v['role'] in ('backend', 'frontend'):
            receipt['result'].update(self_test='pass', artifact=None, visual_evidence=[])
        next_view = self.c.complete(receipt)
        n = v['native']; ledger = dg.Ledger(n['guard_directory'], self.project, self.c.binding['coordinator'])
        data = ledger.read(); data['operations'][n['guard_operation_id']].update(state='released', outcome='succeeded',
            exit_evidence=dict(exact_worker=True, dispatch_id=n['dispatch_id']))
        ledger.write(data)
        return next_view

    def metadata(self, v, *, missing=False, mismatch=False):
        record = json.loads((Path(__file__).parent / 'fixtures/traces/native-usage.json').read_text())
        n = v['native']; u = record['dispatch_usage']
        u.update(request_id=self.c.binding['request_id'], role=profiles.ROLE[v['role']], task_id=n['task_id'],
                 dispatch_id=n['dispatch_id'], actor_id=n['dispatch_id'], session_id=n['provider_session_id'],
                 measurement_key='codex.session:' + n['provider_session_id'] + ':turn:turn_example')
        record.update(project=str(self.project), provider='codex',
            request_context=dict(request_id=u['request_id'], role=u['role'], source='explicit_coordinator_input'),
            session=dict(id=u['session_id'], source='vscode', originator='orca_desktop'),
            binding=dict(task_id=u['task_id'], dispatch_id=u['dispatch_id']), observed_contexts=[] if missing else
            [dict(line=3, time=None, values=dict(model='different-model' if mismatch else 'example-model', effort='medium'))])
        for key, name in (('requested', 'requested'), ('launch_effective', 'effective')):
            record[key] = dict(status='observed', model='example-model', effort='medium',
                source=dict(kind='orca.worker-show.launch.' + name, path='/private/synthetic/worker.json', sha256='0'*64))
        return record

    def observe(self, v, record=None):
        record = record or self.metadata(v)
        path = self.root / 'metadata' / (v['stage_id'] + '.json')
        dw.save(path, record, self.project)
        return self.c.record_profile(stage_id=v['stage_id'], metadata_path=str(path), source_snapshot=dw.snapshot(self.project, ['app.py']))

    def test_selection_authority_scope_and_pair_are_separate(self):
        original = selection(self.c.binding)
        bad = []
        for key in ('source_ref', 'binding', 'allowed', 'native_acceptance'):
            item = copy.deepcopy(original); del item['authority'][key]; bad.append(item)
        item = copy.deepcopy(original); item['authority']['binding']['request_id'] = 'other'; bad.append(item)
        item = copy.deepcopy(original); item['authority']['mode'] = 'delegation_decision_maker'; bad.append(item)
        item = copy.deepcopy(original); item['roles']['backend']['effort'] = 'high'; bad.append(item)
        item = copy.deepcopy(original); item['authority']['native_acceptance']['backend']['effort'] = 'high'; bad.append(item)
        item = copy.deepcopy(original); item['capability']['pairs'][0]['effort'] = 'high'; bad.append(item)
        item = copy.deepcopy(original); item['capability']['observer'] = 'another'; bad.append(item)
        item = copy.deepcopy(original); item['roles']['backend']['reason'] = 'x' * 513; bad.append(item)
        for value in bad:
            with self.subTest(value=value), self.assertRaises(ValueError): profiles.validate(value, self.c.binding)
        self.assertFalse(self.state.exists())

    def test_bounded_coordinator_choice_requires_specific_native_acceptance(self):
        s = selection(self.c.binding); s['authority']['mode'] = 'bounded_coordinator'
        s['authority']['allowed']['backend'].append(dict(model='example-model', effort='high'))
        self.assertEqual(profiles.validate(s, self.c.binding), s)
        del s['authority']['native_acceptance']['backend']
        with self.assertRaises(ValueError): profiles.validate(s, self.c.binding)

    def test_unknown_and_unavailable_create_no_controller(self):
        for status, decision in (('unknown', 'native_check_required'), ('unavailable', 'unavailable')):
            s = selection(self.c.binding); s['capability'].update(status=status, actions=[], pairs=[])
            if status == 'unknown': s['capability'].update(observer=None, source_ref=None)
            self.assertEqual(self.c.begin(**self.args, execution_profiles=s)['decision'], decision)
            self.assertFalse(self.state.exists())

    def test_legacy_and_small_direct_requests_stay_unchanged(self):
        direct = self.c.begin(**dict(self.args, kind='small_change'), execution_profiles={'bad': True})
        self.assertEqual(direct, {'decision': 'direct'}); self.assertFalse(self.state.exists())
        self.c.begin(**self.args)
        self.assertNotIn('execution_profiles', self.c._read())
        before = self.state.read_bytes()
        with self.assertRaisesRegex(ValueError, 'mid_request'): self.c.begin(**self.args, execution_profiles=selection(self.c.binding))
        self.assertEqual(self.state.read_bytes(), before)

    def test_entry_restart_reuse_and_selection_or_policy_change_rejected(self):
        v = self.begin(); state = self.state.read_bytes()
        c = dw.Controller(self.project, self.c.binding['request_id'], self.c.binding['coordinator'], self.state, self.c.binding['coordinator_actor'])
        self.assertEqual(de.Entry(c, self.e.path).enter(**self.entry_args)['stage_id'], v['stage_id'])
        self.assertEqual(self.state.read_bytes(), state)
        changed = copy.deepcopy(self.entry_args); changed['execution_profiles']['roles']['backend']['reason'] = 'changed'
        with self.assertRaisesRegex(ValueError, 'scope_choice_conflict'): self.e.enter(**changed)
        self.p['max_dispatches'] = 8; self.write_policy()
        with self.assertRaisesRegex(ValueError, 'scope_changed'): self.e.enter(**self.entry_args)

    def test_reservation_frozen_before_permission_and_replay_never_reissues(self):
        v = self.begin(); granted, n, ledger, plan = self.prepare(v)
        self.assertEqual(granted['launch_permission'], 'submit_once')
        self.assertEqual(self.c._read()['execution_profiles']['reservations'][v['stage_id']], plan['development_profile'])
        self.assertEqual(self.c.reserve(v['stage_id'], dw.intent_for(n))['launch_permission'], 'none')
        with self.assertRaisesRegex(ValueError, 'frozen_profile_launch_conflict'):
            self.c.reserve(v['stage_id'], dw.intent_for(n), profile_launch=dict(action='followup', previous='other'))
        with self.assertRaisesRegex(ValueError, 'mid_request'):
            self.c.begin(**self.args)

    def test_guard_rejects_pair_role_actor_and_binding_before_mutable_operation(self):
        v = self.begin(); granted, n, ledger, original = self.prepare(v)
        for field in ('model', 'effort', 'actor', 'role', 'snapshot', 'digest', 'action'):
            p = copy.deepcopy(original)
            if field in ('model', 'effort'): p[field] = 'other'
            elif field in ('actor', 'role'): p['usage_collection']['actor_id' if field == 'actor' else 'role'] = 'other'
            elif field == 'action': p['action'] = 'retry'
            else: p['development_profile']['source_snapshot' if field == 'snapshot' else 'digest'] = '0'*64
            with self.subTest(field=field), self.assertRaises(ValueError):
                ledger.reserve(self.c.binding['request_id'], n['guard_operation_id'], p,
                    dict(max_active_workers=1, max_dispatches_per_request=self.p['max_dispatches']))
            self.assertFalse(ledger.path.exists())

    def test_source_changed_after_reservation_blocks_guard(self):
        v = self.begin(); granted, n, ledger, plan = self.prepare(v)
        (self.project / 'app.py').write_text('value = 2\n')
        with self.assertRaisesRegex(ValueError, 'source_changed'):
            ledger.reserve(self.c.binding['request_id'], n['guard_operation_id'], plan,
                dict(max_active_workers=1, max_dispatches_per_request=self.p['max_dispatches']))

    def test_attach_rejects_guard_with_dropped_or_mismatched_profile(self):
        v = self.begin(); granted, n, ledger, plan = self.prepare(v)
        ledger.reserve(self.c.binding['request_id'], n['guard_operation_id'], plan,
            dict(max_active_workers=1, max_dispatches_per_request=self.p['max_dispatches']))
        ledger.capture(n['guard_operation_id'], dict(ok=True, result=dict(taskId=n['task_id'], dispatchId=n['dispatch_id'], runId='run-example')), 0)
        original = ledger.read()
        for mode in ('missing', 'pair'):
            data = copy.deepcopy(original); p = data['operations'][n['guard_operation_id']]['plan']
            if mode == 'missing': del p['development_profile']
            else: p['model'] = 'other'
            ledger.write(data)
            with self.assertRaises(ValueError): self.c.attach(v['stage_id'], n)
        ledger.write(original)
        self.assertEqual(self.c.attach(v['stage_id'], n)['phase'], 'running')

    def test_code_quality_and_profile_and_usage_are_distinct(self):
        dev = self.launch(self.begin()); reviewer = self.launch(self.finish(dev)); self.finish(reviewer)
        report = self.e.report()
        self.assertTrue(report['code_quality_complete']); self.assertFalse(report['workflow_complete'])
        self.assertEqual(report['profile_verification'], 'unverified')
        self.assertFalse(report['usage_complete'])
        self.observe(dev); self.observe(reviewer)
        report = self.e.report()
        self.assertTrue(report['workflow_complete']); self.assertEqual(report['profile_verification'], 'pass')
        self.assertFalse(report['usage_complete'])

    def test_missing_provider_observation_never_filled_from_requested(self):
        dev = self.launch(self.begin()); self.finish(dev)
        r = self.observe(dev, self.metadata(dev, missing=True))
        self.assertEqual(r['profile_verification'], 'unverified')
        self.assertEqual(r['evidence']['event']['detail']['contexts'], [])
        self.assertEqual(r['evidence']['event']['detail']['requested']['model'], 'example-model')

    def test_profile_mismatch_remains_visible_after_supplement(self):
        dev = self.launch(self.begin()); self.finish(dev)
        self.assertEqual(self.observe(dev, self.metadata(dev, mismatch=True))['profile_verification'], 'fail')
        self.assertEqual(self.observe(dev)['profile_verification'], 'fail')
        self.assertEqual(len(self.c._read()['execution_profiles']['evidence'][dev['stage_id']]), 2)

    def test_profile_verification_does_not_require_token_measurement(self):
        dev = self.launch(self.begin()); self.finish(dev)
        record = self.metadata(dev); record['dispatch_usage'].update(status='unavailable', measurements={}, increments=[], issues=['missing_dispatch_usage'])
        r = self.observe(dev, record)
        self.assertEqual(r['profile_verification'], 'pass'); self.assertFalse(r['usage_complete'])

    def test_evidence_exact_native_scope_and_interval(self):
        dev = self.launch(self.begin()); self.finish(dev)
        original = self.metadata(dev)
        for field in ('session', 'task', 'dispatch', 'request', 'role', 'interval'):
            r = copy.deepcopy(original)
            if field == 'session': r['session']['id'] = 'other'
            elif field == 'interval': r['dispatch_usage']['interval']['assignment_line'] = 99
            else: r['dispatch_usage'][field + '_id' if field in ('task', 'dispatch', 'request') else field] = 'other'
            with self.subTest(field=field), self.assertRaises(ValueError): self.observe(dev, r)
        path = self.root / 'metadata' / (dev['stage_id'] + '.json')
        with self.assertRaisesRegex(ValueError, 'snapshot_mismatch'):
            self.c.record_profile(stage_id=dev['stage_id'], metadata_path=str(path), source_snapshot='0'*64)

    def test_profile_evidence_replay_preserves_bytes(self):
        dev = self.launch(self.begin()); self.finish(dev); self.observe(dev)
        before = self.state.read_bytes(); self.observe(dev)
        self.assertEqual(self.state.read_bytes(), before)

    def correction(self, observed=True):
        dev = self.launch(self.begin(), session='same-developer'); next_view = self.finish(dev)
        if observed: self.observe(dev)
        review = self.launch(next_view, session='independent-reviewer'); correction = self.finish(review, 'changes_requested')
        return dev, correction

    def test_followup_retains_original_actual_profile_and_budget(self):
        dev, correction = self.correction()
        follow = self.launch(correction, session='same-developer',
            launch=dict(action='followup', previous=dev['native']['guard_operation_id']))
        r = follow['profile_reservation']
        self.assertEqual(r['predecessor']['origin'], dev['stage_id'])
        self.assertEqual(follow['attempt'], 3)
        self.assertEqual(len(dg.Ledger(dev['native']['guard_directory'], self.project, self.c.binding['coordinator']).read()['operations']), 3)
        before = self.state.read_bytes(); self.observe(dev)
        self.assertEqual(self.state.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, 'evidence_frozen'): self.observe(dev, self.metadata(dev, missing=True))

    def test_followup_without_actual_profile_requires_fresh_admitted_start(self):
        dev, correction = self.correction(observed=False)
        with self.assertRaisesRegex(ValueError, 'original_actual_profile'):
            self.prepare(correction, launch=dict(action='followup', previous=dev['native']['guard_operation_id']))
        fresh = self.launch(correction)
        self.assertEqual(fresh['attempt'], 3)

    def test_followup_cannot_switch_physical_session(self):
        dev, correction = self.correction()
        with self.assertRaisesRegex(ValueError, 'native_session_changed'):
            self.launch(correction, session='new-session', launch=dict(action='followup', previous=dev['native']['guard_operation_id']))

    def test_followup_cannot_use_foreign_or_tampered_predecessor(self):
        dev, correction = self.correction()
        ledger = dg.Ledger(dev['native']['guard_directory'], self.project, self.c.binding['coordinator'])
        data = ledger.read(); data['operations'][dev['native']['guard_operation_id']]['plan']['development_profile']['selected']['effort'] = 'high'
        ledger.write(data)
        with self.assertRaisesRegex(ValueError, 'original_actual_profile'):
            self.prepare(correction, launch=dict(action='followup', previous=dev['native']['guard_operation_id']))

    def test_followup_checks_original_registered_model_not_just_selection(self):
        dev, correction = self.correction()
        ledger = dg.Ledger(dev['native']['guard_directory'], self.project, self.c.binding['coordinator'])
        data = ledger.read(); data['operations'][dev['native']['guard_operation_id']]['plan']['model'] = 'other-model'
        ledger.write(data)
        with self.assertRaisesRegex(ValueError, 'registered_native_lineage'):
            self.prepare(correction, launch=dict(action='followup', previous=dev['native']['guard_operation_id']))

    def test_role_profile_switch_requires_fresh_start_in_same_budget(self):
        self.selection = selection(self.c.binding)
        self.selection['roles']['verifier']['effort'] = 'high'
        self.selection['authority']['allowed']['verifier'][0]['effort'] = 'high'
        self.selection['authority']['native_acceptance']['verifier']['effort'] = 'high'
        self.selection['capability']['pairs'].append(dict(model='example-model', effort='high'))
        dev = self.launch(self.c.begin(**self.args, execution_profiles=self.selection))
        review = self.finish(dev); self.observe(dev)
        with self.assertRaisesRegex(ValueError, 'original_actual_profile'):
            self.prepare(review, launch=dict(action='followup', previous=dev['native']['guard_operation_id']))
        fresh = self.launch(review)
        self.assertEqual(fresh['attempt'], 2)
        self.assertEqual(fresh['profile_reservation']['selected']['effort'], 'high')

    def test_missing_effective_and_outside_interval_are_unverified(self):
        dev = self.launch(self.begin()); self.finish(dev)
        record = self.metadata(dev)
        record['launch_effective'] = dict(status='unavailable', model=None, effort=None, source=None)
        record['observed_contexts'][0]['line'] = 1
        result = self.observe(dev, record)
        self.assertEqual(result['profile_verification'], 'unverified')
        self.assertIsNone(result['evidence']['event']['detail']['effective']['model'])
        self.assertEqual(result['evidence']['event']['detail']['contexts'], [])

    def test_explicit_ui_profile_preserves_evidence_correction_and_independent_review(self):
        self.p.update(max_dispatches=7, max_fix_rounds=0); self.write_policy()
        frontend = self.launch(self.begin(plans.strict_plan()))
        visual = self.launch(self.finish(frontend, receipt=self.frontend_receipt(frontend)))
        original = self.strict_receipt(visual)
        original['result']['visual_quality']['observations']['hierarchy']['implementation_ref'] = 'detail-image'
        self.assertEqual(self.finish(visual, receipt=original)['phase'], 'exhausted')
        before = self.state.read_bytes(); frozen = copy.deepcopy(self.c._read()['execution_profiles'])
        corrected = copy.deepcopy(original); corrected['id'] += '-corrected'
        corrected['source_tool'] += '; explicit reference correction'
        corrected['result']['visual_evidence'].append(dict(self.current_capture(), source_ref='detail-image'))
        view = self.c.correct_evidence(correction_id='correction-example', instruction_ref='explicit-repair',
            expected_state_sha256=hashlib.sha256(before).hexdigest(), prior_receipt_id=original['id'], receipt=corrected)
        self.assertEqual(self.c._read()['execution_profiles'], frozen)
        self.assertEqual(self.c._read()['evidence_correction']['prior_state_json'].encode(), before)
        self.assertFalse(self.e.report()['workflow_complete'])
        review = self.launch(view); self.finish(review, receipt=self.visual_receipt(review, []))
        self.assertTrue(self.e.report()['code_quality_complete'])
        self.assertFalse(self.e.report()['workflow_complete'])
        for stage in (frontend, visual, review): self.observe(stage)
        self.assertTrue(self.e.report()['workflow_complete'])

    def test_v3_backend_and_ui_profiles_match_exact_required_roles(self):
        for plan in (plans.plan(['backend']), plans.strict_plan(), plans.plan(['frontend', 'backend'], pre='fresh', visual=True)):
            s = selection(self.c.binding, profiles.required_roles(plan))
            self.assertEqual(profiles.validate(s, self.c.binding, plan), s)
            s['roles'].pop('verifier')
            with self.assertRaisesRegex(ValueError, 'roles_must_match'): profiles.validate(s, self.c.binding, plan)
        v = self.begin(plans.plan(['backend'])); self.assertEqual(v['usage_role'], 'backend')
        backend = self.launch(v); self.assertEqual(self.finish(backend)['usage_role'], 'verifier')

    def test_ui_frontend_baseline_gate_not_bypassed(self):
        plan = plans.strict_plan(); plan['frontend_baseline']['reference_ref'] = 'unknown'
        v = self.begin(plan)
        with self.assertRaises(ValueError): self.prepare(v)
        self.assertEqual(self.c._read()['execution_profiles']['reservations'], {})

    def test_batch_explicit_profile_rejected_before_state(self):
        from development_parallel import Batch
        batch = Batch(self.project, self.c.binding['request_id'], self.c.binding['coordinator'], self.root / 'batch' / 'state.json', self.c.binding['coordinator_actor'])
        with self.assertRaisesRegex(ValueError, 'batch_unsupported'):
            batch.propose(plan={}, native={}, max_active_workers=1, reason='bounded', execution_profiles=selection(self.c.binding))
        self.assertFalse(batch.path.exists())

    def test_cli_entry_next_reserve_and_guard_profile_arguments(self):
        v = self.begin(); n = self.native(v)
        payload = self.root / 'input.json'; payload.write_text(json.dumps(dict(stage_id=v['stage_id'], intent=dw.intent_for(n))))
        cli = [sys.executable, str(dw.ROOT / 'scripts/development_workflow.py'), 'reserve', '--project', str(self.project),
               '--request-id', self.c.binding['request_id'], '--coordinator', self.c.binding['coordinator'],
               '--coordinator-actor', self.c.binding['coordinator_actor'], '--state', str(self.state), '--input', str(payload)]
        result = subprocess.run(cli, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(json.loads(result.stdout)['launch_permission'], 'submit_once')
        self.assertEqual(json.loads(subprocess.run(cli, capture_output=True, text=True).stdout)['launch_permission'], 'none')
        spec = self.root / 'spec.md'; spec.write_text('Synthetic test only')
        args = ['--project', str(self.project), '--directory', n['guard_directory'], 'start', '--request-id', self.c.binding['request_id'],
                '--operation-id', n['guard_operation_id'], '--max-active-workers', '1', '--max-dispatches-per-request', str(self.p['max_dispatches']),
                '--model', 'example-model', '--effort', 'medium', '--spec-file', str(spec), '--usage-role', 'backend',
                '--usage-actor-id', n['usage_actor_id'], '--usage-task-title', 'Synthetic CLI',
                '--development-state', str(self.state), '--development-stage-id', v['stage_id']]
        with patch.dict(os.environ, ORCA_AGENT_SESSION_ID=self.c.binding['coordinator']), patch('dispatch_guard.invoke') as invoke, redirect_stdout(io.StringIO()):
            invoke.return_value = (dict(ok=True, result=dict(taskId=n['task_id'], dispatchId=n['dispatch_id'], runId='run-example')), 0)
            self.assertEqual(dg.main(args), 0); self.assertEqual(dg.main(args), 0)
            self.assertEqual(invoke.call_count, 1)
        self.assertEqual(self.c.attach(v['stage_id'], n)['phase'], 'running')

    def test_cancel_restart_preserves_frozen_profiles(self):
        self.begin(); selected = copy.deepcopy(self.c._read()['execution_profiles'])
        self.assertEqual(self.c.cancel()['phase'], 'cancel_pending')
        self.assertEqual(self.c._read()['execution_profiles'], selected)
        self.assertEqual(self.e.enter(**self.entry_args)['phase'], 'cancel_pending')

    def test_unknown_capability_cannot_replace_admitted_selection(self):
        self.begin(); before = self.state.read_bytes()
        args = copy.deepcopy(self.entry_args)
        args['execution_profiles']['capability'].update(status='unknown', observer=None, source_ref=None, actions=[], pairs=[])
        with self.assertRaisesRegex(ValueError, 'scope_choice_conflict'): self.e.enter(**args)
        self.assertEqual(self.state.read_bytes(), before)

    def high_selection(self, selected):
        high = copy.deepcopy(selected)
        for role in high['roles']:
            high['roles'][role]['effort'] = 'high'
            high['authority']['allowed'][role][0]['effort'] = 'high'
            high['authority']['native_acceptance'][role]['effort'] = 'high'
        high['capability']['pairs'][0]['effort'] = 'high'
        return high

    def competing_admission(self, plan=None):
        requested = selection(self.c.binding, profiles.required_roles(plan))
        competing = self.high_selection(requested)
        other = dw.Controller(self.project, self.c.binding['request_id'], self.c.binding['coordinator'],
                              self.state, self.c.binding['coordinator_actor'])
        read_policy = dw.policy_snapshot
        injected = False

        def admit_before_lock(project):
            nonlocal injected
            if not injected:
                injected = True
                other.begin(**self.args, plan=plan, execution_profiles=competing)
            return read_policy(project)

        with patch('development_workflow.policy_snapshot', side_effect=admit_before_lock):
            with self.assertRaisesRegex(ValueError, 'frozen_execution_profiles_conflict'):
                self.c.begin(**self.args, plan=plan, execution_profiles=requested)
        frozen = self.state.read_bytes()
        expected = dict(sha256=read_policy(self.project)['sha256'], limits=self.p.copy())
        reused = self.c.begin(**self.args, plan=plan, execution_profiles=competing, expected_policy=expected)
        self.assertEqual(reused['selected_profile']['effort'], 'high')
        self.assertEqual(self.state.read_bytes(), frozen)
        with self.assertRaisesRegex(ValueError, 'accepted_policy_changed'):
            self.c.begin(**self.args, plan=plan, execution_profiles=competing,
                         expected_policy=dict(expected, sha256='0'*64))
        self.assertEqual(self.state.read_bytes(), frozen)

    def test_f1_competing_legacy_admission_checks_selection_under_lock(self):
        self.competing_admission()

    def test_f1_competing_plan_admission_checks_selection_under_lock(self):
        self.competing_admission(plans.plan(['backend']))

    def test_f1_entry_competing_validation_cannot_reach_guard(self):
        high = self.high_selection(selection(self.c.binding))
        other = dw.Controller(self.project, self.c.binding['request_id'], self.c.binding['coordinator'],
                              self.state, self.c.binding['coordinator_actor'])
        validate = profiles.validate
        calls = 0

        def validate_then_compete(*args, **kwargs):
            nonlocal calls
            result = validate(*args, **kwargs); calls += 1
            if calls == 2:
                other.begin(**self.args, execution_profiles=high)
            return result

        with patch('development_profiles.validate', side_effect=validate_then_compete), patch('dispatch_guard.invoke') as invoke:
            with self.assertRaises(ValueError): self.begin()
            invoke.assert_not_called()
        self.assertFalse(self.state.exists())
        self.assertFalse((self.root / 'guard' / 'dispatches.json').exists())
        self.assertEqual(self.e._read()['request']['execution_profiles']['roles']['backend']['effort'], 'medium')
        # The exact original Entry can resume the interrupted admission.
        self.assertEqual(self.e.enter(**self.entry_args)['selected_profile']['effort'], 'medium')

    def test_f1_entry_owner_rechecked_before_reserve_and_guard(self):
        v = self.begin(); journal = self.e._read()
        changed = copy.deepcopy(journal)
        changed['request']['execution_profiles'] = self.high_selection(self.selection)
        before = self.state.read_bytes()
        self.e._save(changed)
        with self.assertRaisesRegex(ValueError, 'entry.*profile|profile.*entry'):
            self.prepare(v)
        self.assertEqual(self.state.read_bytes(), before)
        self.assertFalse((self.root / 'guard' / 'dispatches.json').exists())
        self.e._save(journal)
        granted, n, ledger, plan = self.prepare(v)
        before = self.state.read_bytes(); self.e._save(changed)
        with patch('dispatch_guard.invoke') as invoke:
            with self.assertRaisesRegex(ValueError, 'entry.*profile|profile.*entry'):
                dg.launch(ledger, self.c.binding['request_id'], n['guard_operation_id'], plan, 'synthetic',
                    dict(max_active_workers=1, max_dispatches_per_request=self.p['max_dispatches']), 'never-execute')
            invoke.assert_not_called()
        self.assertEqual(self.state.read_bytes(), before)
        self.assertFalse(ledger.path.exists())

    def later_turn_metadata(self, view):
        record = self.metadata(view); u = record['dispatch_usage']
        u.update(status='unavailable', task_attributed=False, measurements={}, increments=[], issues=['missing_dispatch_usage'])
        u.pop('request_binding')
        u['interval'].update(native_turn_id='turn_later', start_line=12, assignment_line=14, end_line=17,
                             started_at='2026-01-01T00:02:00Z', finished_at='2026-01-01T00:03:00Z')
        u['measurement_key'] = 'codex.session:' + view['native']['provider_session_id'] + ':turn:turn_later'
        record['observed_contexts'][0]['line'] = 13
        return record

    def finished_followup(self):
        dev, correction = self.correction()
        follow = self.launch(correction, session='same-developer',
            launch=dict(action='followup', previous=dev['native']['guard_operation_id']))
        final = self.finish(follow)
        return dev, follow, final

    def test_f2_cross_stage_physical_turn_and_overlap_rejected_without_mutation(self):
        dev, follow, final = self.finished_followup()
        state_before, entry_before = self.state.read_bytes(), self.e.path.read_bytes()
        ledger_path = Path(follow['native']['guard_directory']) / 'dispatches.json'
        guard_before = ledger_path.read_bytes()
        for variant in ('same_turn', 'renamed_turn', 'same_key_later_span', 'touching_span'):
            record = self.metadata(follow); u = record['dispatch_usage']
            if variant in ('renamed_turn', 'touching_span'):
                u['interval']['native_turn_id'] = 'renamed_turn'
                u['measurement_key'] = 'codex.session:same-developer:turn:renamed_turn'
            if variant == 'same_key_later_span':
                u['interval'].update(start_line=12, assignment_line=14, end_line=17)
                record['observed_contexts'][0]['line'] = 13
            if variant == 'touching_span':
                u['interval'].update(start_line=7, assignment_line=9, end_line=11)
                record['observed_contexts'][0]['line'] = 8
            with self.subTest(variant=variant), self.assertRaisesRegex(ValueError, 'Physical|overlap'):
                self.observe(follow, record)
            self.assertEqual(self.state.read_bytes(), state_before)
            self.assertEqual(self.e.path.read_bytes(), entry_before)
            self.assertEqual(ledger_path.read_bytes(), guard_before)
        self.assertFalse(self.e.report()['workflow_complete'])

    def test_f2_later_profile_only_turn_and_same_stage_supplement_replay(self):
        dev, follow, final = self.finished_followup()
        missing = self.later_turn_metadata(follow); missing['observed_contexts'] = []
        self.assertEqual(self.observe(follow, missing)['profile_verification'], 'unverified')
        good = self.later_turn_metadata(follow)
        self.assertEqual(self.observe(follow, good)['profile_verification'], 'pass')
        before = self.state.read_bytes(); self.observe(follow, good)
        self.assertEqual(self.state.read_bytes(), before)
        # Add the independent reviewers' own distinct-session evidence.
        for stage in self.c._read()['stages']:
            if stage['role'] == 'reviewer' and stage['result']:
                self.observe(dict(stage_id=stage['id'], native=stage['native'], role='reviewer'))
        review = self.launch(final); self.finish(review); self.observe(review)
        report = self.e.report()
        self.assertTrue(report['workflow_complete']); self.assertEqual(report['profile_verification'], 'pass')
        self.assertFalse(report['usage_complete'])

    def test_f2_persisted_cross_stage_interval_conflict_rejected(self):
        from trace_profiles import profile_id
        from trace_usage import event_id
        dev, follow, final = self.finished_followup()
        self.observe(follow, self.later_turn_metadata(follow))
        s = self.c._read(); evidence = s['execution_profiles']['evidence']
        original = evidence[dev['stage_id']][0]['event']['detail']
        event = evidence[follow['stage_id']][0]['event']
        for key in ('interval', 'measurement_key', 'contexts'):
            event['detail'][key] = copy.deepcopy(original[key])
        event['detail']['usage_event_id'] = event_id(event['detail']['measurement_key'])
        event['source_id'] = event['detail']['measurement_key']; event['id'] = profile_id(event['detail'])
        self.c._save(s); before = self.state.read_bytes()
        for read in (self.c.next, self.e.report):
            with self.assertRaisesRegex(ValueError, 'Physical|overlap'): read()
            self.assertEqual(self.state.read_bytes(), before)

    def test_f3_original_metadata_attribution_envelope_rejected(self):
        dev = self.launch(self.begin()); self.finish(dev)
        before = self.state.read_bytes()
        cases = [('actor_id', 'foreign-dispatch'), ('actor_id', dev['native']['usage_actor_id']),
                 ('version', 99), ('version', True), ('source', 'foreign.collector'),
                 ('request_binding', 'unbound'), ('request_binding', None)]
        for key, value in cases:
            record = self.metadata(dev); record['dispatch_usage'][key] = value
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ValueError, 'attribution'):
                self.observe(dev, record)
            self.assertEqual(self.state.read_bytes(), before)

    def test_f3_legitimate_missing_token_envelope_preserves_actor_mapping(self):
        dev = self.launch(self.begin()); self.finish(dev)
        record = self.metadata(dev); u = record['dispatch_usage']
        u.update(status='unavailable', task_attributed=False, measurements={}, increments=[], issues=['missing_dispatch_usage'])
        del u['request_binding']
        result = self.observe(dev, record)
        self.assertEqual(result['profile_verification'], 'pass')
        self.assertEqual(u['actor_id'], dev['native']['dispatch_id'])
        self.assertNotEqual(u['actor_id'], dev['native']['usage_actor_id'])
        self.assertEqual(result['evidence']['event']['actor_id'], dev['native']['usage_actor_id'])
        self.assertFalse(result['usage_complete'])

    def test_f4_cli_nonobject_metadata_returns_json_exit2_and_preserves_state(self):
        dev = self.launch(self.begin()); self.finish(dev)
        metadata = self.root / 'metadata' / 'invalid-root.json'
        payload = self.root / 'invalid-root-input.json'
        payload.write_text(json.dumps(dict(stage_id=dev['stage_id'], metadata_path=str(metadata),
            source_snapshot=dw.snapshot(self.project, ['app.py']))))
        command = [sys.executable, '-B', str(dw.ROOT / 'scripts/development_workflow.py'), 'record_profile',
            '--project', str(self.project), '--request-id', self.c.binding['request_id'],
            '--coordinator', self.c.binding['coordinator'], '--coordinator-actor', self.c.binding['coordinator_actor'],
            '--state', str(self.state), '--input', str(payload)]
        protected = (self.state, self.e.path, Path(dev['native']['guard_directory']) / 'dispatches.json')
        before = [p.read_bytes() for p in protected]
        for root in (None, [], ['item'], 'text', 1, 1.5, True):
            dw.save(metadata, root, self.project)
            result = subprocess.run(command, capture_output=True, text=True)
            with self.subTest(root=root):
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(set(json.loads(result.stdout)), {'error'})
                self.assertEqual(json.loads(result.stdout)['error'], 'native_profile_metadata_object_required')
                self.assertEqual(result.stderr, '')
                self.assertEqual([p.read_bytes() for p in protected], before)


if __name__ == '__main__':
    unittest.main()
