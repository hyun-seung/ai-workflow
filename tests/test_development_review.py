"""Synthetic prior author + verifier through real custody; never starts a real worker."""
import copy
import contextlib
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_development_workflow as f
import test_development_plan as pf
import development_workflow as dw
import development_entry as de
import development_review as review
import dispatch_guard as guard
import lifecycle_io as io


class ReviewTests(unittest.TestCase):
    setUp = f.DevelopmentWorkflowTests.setUp
    write_policy = f.DevelopmentWorkflowTests.write_policy
    receipt = f.DevelopmentWorkflowTests.receipt

    def entry(self, plan=None):
        self.e = de.Entry(self.c, self.root / 'private' / 'entry.json')
        self.choice = dict(mode='workflow', reason='Synthetic independent review', instruction_ref='user-choice')
        self.available = dict(status='available', source_ref='synthetic-official-tools', observer='coordinator-example')
        self.accepted = dict(ref='user-policy', project=str(self.project),
                             sha256=dw.policy_snapshot(self.project)['sha256'], limits=self.p.copy())
        self.entry_args = dict(kind='development', choice=self.choice, native=self.available,
                               acceptance=self.ac, files=['app.py'], policy_acceptance=self.accepted)
        return self.e.enter(**self.entry_args, **({'plan':plan} if plan else {}))

    def launch(self, v, session, *, reserved=False, attach=True):
        n = f.execution(session)
        n.update(guard_directory=str(self.root / 'guard'), guard_operation_id='op-' + v['stage_id'])
        if not reserved:
            granted = self.c.reserve(v['stage_id'], dw.intent_for(n))
            self.assertEqual(granted['launch_permission'], 'submit_once')
        ledger = guard.Ledger(n['guard_directory'], self.project, 'coordinator-example')
        role = {'developer':'backend', 'reviewer':'verifier', 'frontend':'frontend',
                'backend':'backend', 'visual_review':'designer', 'pre_design':'designer'}[v['role']]
        plan = dict(project=str(self.project), action='start', writes=[], depends_on=[], model=None, effort=None,
                    usage_collection=dict(actor_id=n['usage_actor_id'], role=role, task_title='Synthetic test'))
        receipt = dict(ok=True, result=dict(taskId=n['task_id'], dispatchId=n['dispatch_id'], runId='run-example'))
        with patch.object(guard, 'invoke', return_value=(receipt, 0)) as invoke:
            op = guard.launch(ledger, 'request-example', n['guard_operation_id'], plan, 'synthetic task',
                dict(max_active_workers=1, max_dispatches_per_request=self.p['max_dispatches']), 'unused')
            invoke.assert_called_once()
        self.assertEqual(op['state'], 'bound')
        self.latest_plan = plan
        return self.c.attach(v['stage_id'], n) if attach else n

    def release(self, v, outcome='succeeded'):
        n = v['native']; ledger = guard.Ledger(n['guard_directory'], self.project, 'coordinator-example')
        observed = dict(ok=True, result=dict(
            dispatch=dict(id=n['dispatch_id'], taskId=n['task_id'], hostScope=dict(kind='local'), status='completed'),
            worker=dict(dispatchId=n['dispatch_id'], state=outcome),
            observation=dict(exactWorker=True, status='exited')))
        with patch.object(guard, 'orca', return_value=observed):
            self.assertEqual(ledger.refresh(n['guard_operation_id'], 'unused')['state'], 'released')

    def prior(self):
        v = self.launch(self.entry(), 'author')
        self.release(v)
        return self.c.complete(self.receipt(v))

    def missing_evidence(self, **changes):
        v = self.launch(self.prior(), 'prior-reviewer')
        self.release(v)
        self.missing = dict(ac_id='AC2', required=True, resolved=False, detail='Empty-state observation missing')
        result = dict(acceptance={'AC1': 'pass', 'AC2': 'unverified'}, findings=[self.missing])
        result.update(changes)
        return self.c.complete(self.receipt(v, 'changes_requested', **result))

    def test_unreserved_retry_after_missing_evidence_can_receive_only_review(self):
        pending = self.missing_evidence()
        self.assertEqual((pending['phase'], pending['role']), ('ready', 'developer'))
        v = self.continuation()
        self.assertEqual(v['role'], 'reviewer')
        self.assertEqual(len(self.c._read()['stages']), 1)
        v = self.launch(v, 'evidence-reviewer')
        self.release(v)
        self.c.complete(self.receipt(v, findings=[dict(self.missing, resolved=True)]))
        report = self.e.report()
        self.assertTrue(report['verification_scope_complete'])
        self.assertFalse(report['workflow_complete'])
        self.assertEqual([x['role'] for x in report['executions']], ['reviewer'])
        self.preserved()

    def test_missing_evidence_retry_cannot_hide_a_real_failed_criterion(self):
        self.missing_evidence(acceptance={'AC1': 'fail', 'AC2': 'unverified'})
        with self.assertRaisesRegex(ValueError, 'review_boundary'):
            self.continuation()
        self.assertFalse(self.c.path.exists())
        self.preserved()

    def test_missing_evidence_retry_cannot_hide_an_out_of_scope_required_finding(self):
        finding = dict(ac_id='AC1', required=True, resolved=False, detail='Actual behavior defect')
        self.missing_evidence(findings=[finding])
        with self.assertRaisesRegex(ValueError, 'review_boundary'):
            self.continuation()
        self.preserved()

    def test_reserved_retry_is_not_a_quiescent_evidence_boundary(self):
        pending = self.missing_evidence()
        n = f.execution('retry')
        n.update(guard_directory=str(self.root / 'guard'), guard_operation_id='retry-op')
        self.c.reserve(pending['stage_id'], dw.intent_for(n))
        with self.assertRaisesRegex(ValueError, 'review_boundary'):
            self.continuation()
        self.preserved()

    def test_missing_evidence_retry_still_requires_unchanged_source(self):
        self.missing_evidence()
        (self.project / 'app.py').write_text('value = 2\n')
        with self.assertRaisesRegex(ValueError, 'snapshot_changed'):
            self.continuation()
        self.preserved()

    def test_missing_evidence_retry_does_not_add_budget(self):
        self.p['max_dispatches'] = 2
        self.write_policy()
        self.missing_evidence()
        with self.assertRaisesRegex(ValueError, 'budget_exhausted'):
            self.continuation()
        self.preserved()

    def test_failed_review_self_test_is_not_only_missing_evidence(self):
        self.missing_evidence(self_test='fail')
        with self.assertRaisesRegex(ValueError, 'review_boundary'):
            self.continuation()
        self.preserved()

    def test_strict_ui_missing_evidence_does_not_repeat_frontend_or_visual_stage(self):
        v = self.launch(self.entry(pf.strict_plan()), 'frontend-author')
        receipt = self.receipt(v, self_test='pass')
        receipt['result'].update(artifact=None, visual_evidence=[])
        pf.frontend_result(v, receipt['result'])
        self.release(v)
        v = self.launch(self.c.complete(receipt), 'visual-review')
        stage = self.c._read()['stages'][0]
        capture = dict(kind='image', subject='implementation', provenance='implementation_capture',
            implementation_stage_id=stage['id'], source_ref='synthetic-current-image',
            snapshot=v['reviewed_snapshot'], observer='coordinator-example')
        reference = dict(capture, subject='design_reference', provenance='design_reference',
            implementation_stage_id=None, source_ref='synthetic-reference-image')
        receipt = self.receipt(v)
        receipt['result'].update(artifact=None, visual_evidence=[capture, reference],
            visual_quality=pf.quality_result(capture, reference))
        self.release(v)
        v = self.launch(self.c.complete(receipt), 'prior-reviewer')
        self.release(v)
        finding = dict(ac_id='AC2', required=True, resolved=False, detail='Empty screen not observed')
        pending = self.c.complete(self.receipt(v, 'changes_requested',
            acceptance={'AC1': 'pass', 'AC2': 'unverified'}, findings=[finding],
            artifact=None, visual_evidence=[]))
        self.assertEqual(pending['role'], 'frontend')
        v = self.continuation()
        self.assertEqual(v['role'], 'reviewer')
        v = self.launch(v, 'evidence-reviewer')
        self.release(v)
        self.c.complete(self.receipt(v, findings=[dict(finding, resolved=True)]))
        report = self.e.report()
        self.assertTrue(report['verification_scope_complete'])
        self.assertEqual(report['visual_quality'], 'pass')
        self.assertEqual(report['frontend_prerequisite'], 'pass')
        self.assertEqual(report['reused_gates']['frontend'], 'pass')
        self.assertFalse(report['historical_workflow_complete'])
        self.preserved()

    def continuation(self, *, enter=True):
        self.old_c, self.old_e = self.c, self.e
        self.original_bytes = self.old_c.path.read_bytes(), self.old_e.path.read_bytes()
        self.link = dict(version=1, controller=str(self.c.path), entry=str(self.e.path),
                         controller_sha256=hashlib.sha256(self.original_bytes[0]).hexdigest(),
                         entry_sha256=hashlib.sha256(self.original_bytes[1]).hexdigest())
        state, entry = review.locations(self.link)
        self.c = dw.Controller(self.project, 'request-example', 'coordinator-example', state, 'example/coordinator')
        self.e = de.Entry(self.c, entry)
        self.review_args = dict(self.entry_args, verification_only=self.link)
        return self.e.enter(**self.review_args) if enter else None

    def preserved(self):
        self.assertEqual(self.original_bytes, (self.old_c.path.read_bytes(), self.old_e.path.read_bytes()))

    def test_one_real_review_and_scoped_report_preserve_history(self):
        self.prior(); v = self.continuation()
        self.assertEqual((v['role'], v['version']), ('reviewer', 4))
        self.assertEqual(len(self.c._read()['stages']), 1)
        v = self.launch(v, 'verifier'); receipt = self.receipt(v)
        with self.assertRaisesRegex(ValueError, 'exact_release'):
            self.c.complete(receipt)
        self.release(v)
        self.assertEqual(self.c.complete(receipt)['phase'], 'completed')
        result = self.e.report(self_tests='pass')
        self.assertTrue(result['verification_scope_complete'])
        self.assertFalse(result['workflow_complete'])
        self.assertFalse(result['historical_workflow_complete'])
        self.assertEqual(result['historical_phase'], 'ready')
        self.assertEqual(result['self_tests'], 'not_performed')
        self.assertEqual(result['reused_implementation']['attribution'], 'reused')
        self.assertEqual([x['role'] for x in result['executions']], ['reviewer'])
        self.assertEqual(result['acceptance'], {k:'pass' for k in self.ac})
        self.preserved()

    def test_restart_replay_does_not_issue_second_launch_or_allocation(self):
        self.prior(); v = self.continuation(); v = self.launch(v, 'verifier')
        n = v['native']; ledger = guard.Ledger(n['guard_directory'], self.project, 'coordinator-example')
        before = ledger.path.read_bytes()
        fresh = dw.Controller(self.project, 'request-example', 'coordinator-example', self.c.path, 'example/coordinator')
        self.assertEqual(fresh.reserve(v['stage_id'], dw.intent_for(n))['launch_permission'], 'none')
        with patch.object(guard, 'invoke', side_effect=AssertionError('must not invoke')):
            op = guard.launch(ledger, 'request-example', n['guard_operation_id'], self.latest_plan, 'synthetic task',
                dict(max_active_workers=1, max_dispatches_per_request=self.p['max_dispatches']), 'unused')
        self.assertTrue(op['replay']); self.assertEqual(before, ledger.path.read_bytes())
        self.release(v); receipt = self.receipt(v); self.c.complete(receipt)
        before = self.c.path.read_bytes(); self.c.complete(receipt)
        self.assertEqual(before, self.c.path.read_bytes())
        self.assertEqual(self.e.enter(**self.review_args)['phase'], 'completed')
        self.assertEqual(len(ledger.read()['operations']), 2)
        self.preserved()

    def test_self_and_coordinator_collisions(self):
        self.prior(); v = self.continuation()
        for session in ('author', 'coordinator'):
            n = f.execution(session); n.update(guard_directory=str(self.root/'guard'), guard_operation_id='op-'+v['stage_id'], usage_actor_id='actor-verifier')
            self.c.reserve(v['stage_id'], dw.intent_for(n))
            with self.assertRaisesRegex(ValueError, 'independent_provider_session'):
                self.c.attach(v['stage_id'], n)
        self.preserved()

    def test_scope_identity_and_source_hash_rejected_before_admission(self):
        self.prior(); self.continuation()
        self.c.path.unlink(); self.e.path.unlink()
        for change in (dict(acceptance={'AC1':'changed'}), dict(files=['other.py']),
                       dict(verification_only=dict(self.link, controller_sha256='0'*64)),
                       dict(plan=pf.strict_plan()), dict(review_required=False),
                       dict(native=dict(self.available, source_ref='new-source'))):
            with self.subTest(change=change), self.assertRaises((ValueError,OSError)):
                self.e.enter(**dict(self.review_args, **change))
            self.assertFalse(self.e.path.exists()); self.assertFalse(self.c.path.exists())
        wrong = dw.Controller(self.project, 'reset-budget', 'coordinator-example', self.c.path, 'example/coordinator')
        with self.assertRaises(ValueError): de.Entry(wrong, self.e.path).enter(**self.review_args)
        self.preserved()

    def test_incomplete_and_missing_release_source_rejected(self):
        v = self.entry()
        with self.assertRaisesRegex(ValueError, 'review_boundary'): self.continuation()
        self.assertFalse(self.c.path.exists())
        self.c, self.e = self.old_c, self.old_e
        v = self.launch(v, 'author'); self.c.complete(self.receipt(v))
        with self.assertRaisesRegex(ValueError, 'release'): self.continuation()
        self.assertFalse(self.c.path.exists())

    def test_drift_rejected_at_reserve_complete_and_report(self):
        self.prior(); v = self.continuation()
        product = self.project/'app.py'; before = product.read_bytes(); state = self.c.path.read_bytes()
        product.write_text('changed')
        with self.assertRaisesRegex(ValueError, 'snapshot_changed'):
            self.c.reserve(v['stage_id'], dw.intent_for(f.execution()))
        self.assertEqual(state, self.c.path.read_bytes())
        product.write_bytes(before); v = self.launch(v, 'verifier'); self.release(v)
        receipt = self.receipt(v)
        product.write_text('changed')
        with self.assertRaisesRegex(ValueError, 'snapshot_changed'): self.c.complete(receipt)
        product.write_bytes(before); self.c.complete(receipt)
        self.old_e.path.write_bytes(self.original_bytes[1]+b' ')
        with self.assertRaisesRegex(ValueError, 'source_hash'): self.e.report()
        self.old_e.path.write_bytes(self.original_bytes[1]); self.preserved()

    def test_source_missing_and_malformed_are_not_pass(self):
        self.prior(); v = self.continuation()
        for raw in (b'{}', b'['*2000, b'x'*(review.MAX_INPUT+1)):
            self.old_c.path.write_bytes(raw)
            with self.assertRaises((ValueError,RecursionError)): self.c.next()
        self.old_c.path.unlink()
        with self.assertRaises(OSError): self.e.report()

    def test_original_request_budget_exhaustion_and_other_guard(self):
        self.p['max_dispatches']=2; self.write_policy()
        v = self.prior(); v = self.launch(v, 'original-review'); self.release(v)
        self.c.complete(self.receipt(v))
        with self.assertRaisesRegex(ValueError, 'budget_exhausted'): self.continuation()
        self.assertFalse(self.c.path.exists()); self.assertFalse(self.e.path.exists())

    def test_budget_consumed_after_admission_and_prior_operation_reuse(self):
        self.prior(); v = self.continuation()
        n = f.execution('verifier'); n.update(guard_directory=str(self.root/'guard'), guard_operation_id='new-op')
        original = self.old_c._read()['stages'][0]['intent']
        with self.assertRaisesRegex(ValueError, 'preexisting_operation'):
            self.c.reserve(v['stage_id'], original)
        with self.assertRaisesRegex(ValueError, 'original_guard'):
            self.c.reserve(v['stage_id'], dict(dw.intent_for(n), guard_directory=str(self.root/'other-guard')))
        ledger = guard.Ledger(str(self.root/'guard'), self.project, 'coordinator-example')
        data = ledger.read(); op = copy.deepcopy(next(iter(data['operations'].values())))
        data['operations']['outside-allocation'] = op; ledger.write(data)
        with self.assertRaisesRegex(ValueError, 'allocations_changed'):
            self.c.reserve(v['stage_id'], dw.intent_for(n))

    def test_native_tristate_and_fixed_single_continuation_destination(self):
        self.prior(); self.continuation(); self.c.path.unlink(); self.e.path.unlink()
        for native, expected in ((dict(status='unknown',source_ref=None,observer=None),'native_check_required'),
                                 (dict(self.available,status='unavailable'),'unavailable')):
            self.assertEqual(self.e.enter(**dict(self.review_args,native=native))['decision'],expected)
            self.assertFalse(self.c.path.exists()); self.assertFalse(self.e.path.exists())
        c = dw.Controller(self.project,'request-example','coordinator-example',self.root/'another.json','example/coordinator')
        with self.assertRaisesRegex(ValueError,'fixed_continuation_paths'):
            de.Entry(c,self.root/'another-entry.json').enter(**self.review_args)

    def test_failed_prior_and_unresolved_finding_never_retroactively_pass(self):
        self.p['max_fix_rounds']=0; self.write_policy()
        v=self.prior(); v=self.launch(v,'old-review'); self.release(v)
        finding=dict(ac_id='AC1', required=True, resolved=False, detail='Missing boundary observation')
        self.c.complete(self.receipt(v,'changes_requested',findings=[finding],acceptance={'AC1':'unverified','AC2':'pass'}))
        v=self.continuation(); self.assertEqual(self.old_c._read()['phase'],'exhausted')
        v=self.launch(v,'verifier'); self.release(v); self.c.complete(self.receipt(v))
        result=self.e.report()
        self.assertFalse(result['verification_scope_complete']); self.assertEqual(result['historical_phase'],'exhausted')
        self.assertFalse(result['workflow_complete']); self.assertEqual(len(self.c._read()['stages']),1)
        self.preserved()

    def test_explicit_recheck_of_prior_finding_can_pass_only_new_scope(self):
        self.p['max_fix_rounds']=0; self.write_policy()
        v=self.prior(); v=self.launch(v,'old-review'); self.release(v)
        finding=dict(ac_id='AC1',required=True,resolved=False,detail='Missing evidence')
        self.c.complete(self.receipt(v,'changes_requested',findings=[finding]))
        v=self.continuation(); v=self.launch(v,'verifier'); self.release(v)
        self.c.complete(self.receipt(v,findings=[dict(finding,resolved=True)]))
        result=self.e.report(); self.assertTrue(result['verification_scope_complete'])
        self.assertFalse(result['historical_workflow_complete']); self.preserved()

    def test_fail_unverified_and_missing_ac_do_not_allocate_correction(self):
        self.prior(); v=self.continuation(); v=self.launch(v,'verifier'); self.release(v)
        receipt=self.receipt(v,acceptance={'AC1':'pass'})
        with self.assertRaisesRegex(ValueError,'original_ac'): self.c.complete(receipt)
        receipt=self.receipt(v,'unverified',self_test='unverified')
        self.assertEqual(self.c.complete(receipt)['phase'],'failed')
        self.assertFalse(self.e.report()['verification_scope_complete'])
        self.assertEqual(len(self.c._read()['stages']),1)

    def test_cli_roundtrip_and_private_malformed_errors(self):
        self.prior(); self.continuation(); self.c.path.unlink(); self.e.path.unlink()
        payload=self.root/'input.json'; io.save(payload,self.review_args,self.project)
        base=[sys.executable,'-B',str(dw.ROOT/'scripts/development_workflow.py')]
        args=['--project',str(self.project),'--request-id','request-example','--coordinator','coordinator-example',
              '--coordinator-actor','example/coordinator','--state',str(self.c.path),'--entry-state',str(self.e.path)]
        result=subprocess.run(base+['entry']+args+['--input',str(payload)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        v=json.loads(result.stdout); self.assertEqual(v['role'],'reviewer')
        result=subprocess.run(base+['report']+args,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertFalse(json.loads(result.stdout)['verification_scope_complete'])
        def call(command, value):
            io.save(payload,value,self.project)
            result=subprocess.run(base+[command]+args+['--input',str(payload)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            return json.loads(result.stdout)
        n=f.execution('cli-verifier')
        n.update(guard_directory=str(self.root/'guard'),guard_operation_id='op-'+v['stage_id'])
        self.assertEqual(call('reserve',dict(stage_id=v['stage_id'],intent=dw.intent_for(n)))['launch_permission'],'submit_once')
        self.assertEqual(call('reserve',dict(stage_id=v['stage_id'],intent=dw.intent_for(n)))['launch_permission'],'none')
        actual=self.launch(v,'cli-verifier',reserved=True,attach=False)
        v=call('attach',dict(stage_id=v['stage_id'],execution=actual)); self.release(v)
        self.assertEqual(call('complete',self.receipt(v))['phase'],'completed')
        r=call('report',{}); self.assertTrue(r['verification_scope_complete'])
        self.assertEqual([x['native']['provider_session_id'] for x in r['executions']],['cli-verifier'])
        self.preserved()
        for raw in ('{"private-value":', '['*2000, '{"secret":"private-value","secret":1}'):
            payload.write_text(raw)
            result=subprocess.run(base+['entry']+args+['--input',str(payload)],capture_output=True,text=True)
            self.assertEqual(result.returncode,2)
            self.assertNotIn('private-value',result.stdout+result.stderr)
            self.assertNotIn(str(payload),result.stdout+result.stderr)
            self.assertNotIn('Traceback',result.stdout+result.stderr)
        result=subprocess.run(base+['entry','--private-value'],capture_output=True,text=True)
        self.assertEqual(result.returncode,2); self.assertNotIn('private-value',result.stderr)

    def test_strict_prior_visual_and_frontend_gates_reused_without_downgrade(self):
        v=self.launch(self.entry(pf.strict_plan()),'frontend-author')
        r=self.receipt(v,self_test='pass'); r['result'].update(artifact=None,visual_evidence=[])
        pf.frontend_result(v,r['result']); self.release(v); v=self.c.complete(r)
        # Missing visual execution cannot be replaced by the functional reviewer.
        with self.assertRaisesRegex(ValueError,'review_boundary'): self.continuation()
        self.c,self.e=self.old_c,self.old_e
        v=self.launch(v,'visual-review')
        stage=self.c._read()['stages'][0]
        capture=dict(kind='image',subject='implementation',provenance='implementation_capture',
            implementation_stage_id=stage['id'],source_ref='synthetic-current-image',
            snapshot=v['reviewed_snapshot'],observer='coordinator-example')
        reference=dict(capture,subject='design_reference',provenance='design_reference',
            implementation_stage_id=None,source_ref='synthetic-reference-image')
        r=self.receipt(v); r['result'].update(artifact=None,visual_evidence=[capture,reference],
                                             visual_quality=pf.quality_result(capture,reference))
        self.release(v); self.c.complete(r)
        v=self.continuation(); v=self.launch(v,'verifier'); self.release(v); self.c.complete(self.receipt(v))
        result=self.e.report(); self.assertTrue(result['verification_scope_complete'])
        self.assertTrue(result['strict_visual_quality_active']); self.assertTrue(result['frontend_quality_active'])
        self.assertEqual(result['visual_quality'],'pass'); self.assertEqual(result['real_device']['status'],'unverified')
        self.assertEqual(len(result['executions']),1); self.preserved()

    def test_profiles_batch_and_noncanonical_authors_are_explicitly_unsupported(self):
        self.prior(); self.continuation(); self.c.path.unlink(); self.e.path.unlink()
        with self.assertRaisesRegex(ValueError,'unsupported_combination'):
            self.e.enter(**dict(self.review_args,execution_profiles={}))
        state=self.old_c._read(); state['execution_profiles']={}; self.old_c._save(state)
        changed=dict(self.link,controller_sha256=hashlib.sha256(self.old_c.path.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ValueError,'unsupported_source_form'):
            self.e.enter(**dict(self.review_args,verification_only=changed))
        self.assertFalse(self.c.path.exists()); self.assertFalse(self.e.path.exists())
        self.old_c.path.write_bytes(self.original_bytes[0])
        state=self.old_c._read(); state['stages'][0]['native']['provider']='EXAMPLE'
        state['receipts'][next(iter(state['receipts']))]['native']['provider']='EXAMPLE'
        self.old_c._save(state)
        changed=dict(self.link,controller_sha256=hashlib.sha256(self.old_c.path.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ValueError,'canonical_provider'):
            self.e.enter(**dict(self.review_args,verification_only=changed))
        batch=dict(self.link,controller=str(self.root/('unit-'+'a'*24+'.json')))
        with self.assertRaisesRegex(ValueError,'batch_source_unsupported'):
            review.source(self.c,batch,self.ac,['app.py'])

    def test_private_link_hardlink_and_policy_drift_rejected(self):
        import os
        self.prior(); self.continuation(); self.c.path.unlink(); self.e.path.unlink()
        alias=self.root/'alias.json'; os.link(self.old_c.path,alias)
        with self.assertRaisesRegex(ValueError,'private_regular'):
            self.e.enter(**self.review_args)
        alias.unlink(); self.p['max_dispatches']=8; self.write_policy()
        with self.assertRaisesRegex(ValueError,'policy_acceptance_scope_changed'):
            self.e.enter(**self.review_args)
        self.assertFalse(self.c.path.exists()); self.assertFalse(self.e.path.exists()); self.preserved()

    def test_policy_changes_inside_new_admission_lock_cannot_grant_launch(self):
        self.prior(); self.continuation(enter=False)
        policy_path = self.project / dw.POLICY
        original = policy_path.read_bytes()
        ledger = guard.Ledger(str(self.root / 'guard'), self.project, 'coordinator-example')
        ledger_bytes = ledger.path.read_bytes()
        real_locked = review.locked
        for change in ('revoke', 'raise_limit', 'lower_limit', 'fix_rounds', 'reformat', 'replace', 'delete'):
            with self.subTest(change=change):
                # Isolate cases even when the unfixed code incorrectly admits one.
                self.c.path.unlink(missing_ok=True)
                policy_path.write_bytes(original)
                mutations = []
                @contextlib.contextmanager
                def change_at_admission(path, project):
                    with real_locked(path, project):
                        if Path(path) == self.c.path.with_suffix('.lock') and not mutations:
                            value = json.loads(original)
                            if change == 'revoke': value['enabled'] = False
                            elif change == 'raise_limit': value['max_dispatches'] = 8
                            elif change == 'lower_limit': value['max_dispatches'] = 4
                            elif change == 'fix_rounds': value['max_fix_rounds'] = 1
                            if change == 'replace':
                                replacement = self.project / 'replacement.json'
                                replacement.write_bytes(original)
                                replacement.replace(policy_path)
                            elif change == 'delete': policy_path.unlink()
                            else: policy_path.write_text(json.dumps(value, indent=2 if change == 'reformat' else None))
                            mutations.append(change)
                        yield
                with patch.object(review, 'locked', change_at_admission):
                    with self.assertRaisesRegex(ValueError, 'policy_changed_during_admission'):
                        self.e.enter(**self.review_args)
                self.assertEqual(mutations, [change])
                self.assertFalse(self.c.path.exists())
                self.assertEqual(self.e._read()['policy_acceptance'], self.accepted)
                n = f.execution('race-verifier')
                n.update(guard_directory=str(self.root/'guard'), guard_operation_id='never-launched')
                with self.assertRaises(FileNotFoundError):
                    self.c.reserve('0'*32, dw.intent_for(n))
                self.assertEqual(ledger.path.read_bytes(), ledger_bytes)
                self.preserved()
        policy_path.write_bytes(original)

    def test_valid_admission_and_frozen_resume_preserve_policy_and_custody(self):
        self.prior(); v = self.continuation()
        self.assertEqual(self.e.enter(**self.review_args)['stage_id'], v['stage_id'])
        n = f.execution('reserved-verifier')
        n.update(guard_directory=str(self.root/'guard'), guard_operation_id='resume-operation')
        self.assertEqual(self.c.reserve(v['stage_id'], dw.intent_for(n))['launch_permission'], 'submit_once')
        before = self.c.path.read_bytes()
        ledger = guard.Ledger(n['guard_directory'], self.project, 'coordinator-example')
        ledger_bytes = ledger.path.read_bytes()
        # This request is already admitted: a live policy edit must not rewrite
        # its frozen limits, lose its reservation, or reissue native permission.
        self.p.update(enabled=False, max_dispatches=8); self.write_policy()
        restarted = dw.Controller(self.project, 'request-example', 'coordinator-example',
                                  self.c.path, 'example/coordinator')
        resumed = restarted.begin(**self.args, verification_only=self.link,
            review_entry=str(self.e.path), expected_policy=dict(
                sha256=self.accepted['sha256'], limits=self.accepted['limits']))
        self.assertEqual(resumed['stage_id'], v['stage_id'])
        self.assertEqual(resumed['launch_intent'], dw.intent_for(n))
        self.assertEqual(resumed['launch_permission'], 'none')
        self.assertEqual(restarted.reserve(v['stage_id'], dw.intent_for(n))['launch_permission'], 'none')
        self.assertEqual(self.c.path.read_bytes(), before)
        self.assertEqual(ledger.path.read_bytes(), ledger_bytes)
        self.assertEqual(restarted._read()['policy'], self.accepted['limits'])
        self.preserved()


if __name__ == '__main__':
    unittest.main()
