"""Finite synthetic guard/native fixtures, never a live native design chain."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_development_workflow as base
from test_development_workflow import execution, dw
from development_design import ROLES, validate_selection
from development_entry import Entry


class TechnicalDesignTests(unittest.TestCase):
    setUp = base.DevelopmentWorkflowTests.setUp
    write_policy = base.DevelopmentWorkflowTests.write_policy
    unchanged_failure = base.DevelopmentWorkflowTests.unchanged_failure

    def selection(self, mode='required'):
        return dict(version=1, mode=mode, reason='New authorization contract',
                    triggers=['authorization'] if mode == 'required' else [], user_control='explicit request',
                    artifact='design.json' if mode == 'required' else None,
                    readiness={k: dict(method='unit observation', role='verifier', prepared_input='owned fixture') for k in self.ac})

    def begin(self, **kwargs):
        args=dict(self.args, technical_design=self.selection());args.update(kwargs)
        if any(args.get(k) is not None for k in ('plan','execution_profiles','verification_only')):
            return self.c.begin(**args)
        native=args.pop('native_available');args.pop('direct')
        candidate=dw.policy_snapshot(self.project)
        if candidate is None:return dw.decision(self.project,'development')
        return Entry(self.c,self.root/'private'/'entry.json').enter(**args,
            choice=dict(mode='workflow',reason='explicit fixture',instruction_ref='owned request'),
            native=dict(status='available' if native is True else 'unavailable' if native is False else 'unknown',
                        observer='coordinator-example' if native is not None else None,source_ref='official fixture' if native is not None else None),
            policy_acceptance=None if candidate is None else dict(ref='accepted fixture',project=str(self.project),sha256=candidate['sha256'],limits=candidate['value']))

    def artifact(self, **changes):
        a = dict(version=1, requirements=self.ac, source=dw.snapshot(self.project, ['app.py']),
                 implementation='Keep API errors bounded and guards serial', verification=self.selection()['readiness'],
                 decisions=[dict(dimension='authorization', decision='explicit contract', alternative='implicit flag rejected', evidence='existing guard')], questions=[])
        a.update(changes)
        (self.project / 'design.json').write_text(json.dumps(a))
        return self.c._td_artifact(self.c._read())[0]

    def prepare(self, view, session=None):
        from dispatch_guard import Ledger
        n = execution(session or view['stage_id'])
        n.update(guard_directory=str(self.root / 'guard'), guard_operation_id='op-' + view['stage_id'])
        granted = self.c.reserve(view['stage_id'], dw.intent_for(n),design_entry=str(self.root/'private'/'entry.json'))
        self.assertEqual(granted['launch_permission'], 'submit_once')
        ledger = Ledger(n['guard_directory'], self.project, 'coordinator-example')
        data = ledger.read()
        data['requests']['request-example'] = dict(max_active_workers=1, max_dispatches_per_request=self.p['max_dispatches'])
        data['operations'][n['guard_operation_id']] = dict(request_id='request-example', state='bound',
            task_id=n['task_id'], dispatch_id=n['dispatch_id'], plan=dict(project=str(self.project), model=None,
            effort=None,technical_launch=granted['technical_launch'], usage_collection=dict(actor_id=n['usage_actor_id'], role=ROLES[view['role']], task_title='Synthetic fixture')))
        ledger.write(data)
        return n

    def run_stage(self, view, **changes):
        current = self.c.next()
        view = current if current['stage_id'] == view['stage_id'] and current['native'] else self.c.attach(view['stage_id'], self.prepare(view))
        r = dict(outcome='pass', self_test='pass' if view['role'] == 'developer' else 'not_applicable',
                 snapshot=dw.snapshot(self.project, ['app.py']), acceptance={k:'pass' for k in self.ac}, findings=[],
                 design=self.c._td_artifact(self.c._read())[0] if self.c._read()['technical_design']['mode'] == 'required' else None)
        r.update(changes)
        receipt = dict(id='receipt-' + view['stage_id'], binding=view['binding'], stage_id=view['stage_id'],
                       native=view['native'], observer='coordinator-example', source_tool='synthetic-official', terminal='succeeded', result=r)
        return self.c.complete(receipt)

    def approved(self):
        v = self.begin(); self.artifact()
        v = self.run_stage(v)
        return self.run_stage(v)

    def test_required_chain_and_distinct_report(self):
        v = self.approved(); self.assertEqual(v['role'], 'developer')
        v = self.run_stage(v); self.assertEqual(v['role'], 'reviewer')
        v = self.run_stage(v); self.assertEqual(v['phase'], 'completed')
        s = self.c._read(); out = dict(omissions=[], executions=[])
        out = self.c.technical_report(out, s, {'choice': {'mode':'workflow'}})
        self.assertTrue(out['workflow_complete']); self.assertEqual(len(out['design_executions']), 2)

    def test_low_risk_and_direct(self):
        v = self.begin(technical_design=self.selection('low_risk'))
        self.assertEqual(v['role'], 'developer')
        self.assertEqual(self.run_stage(self.run_stage(v))['phase'], 'completed')

    def test_direct_required_conflict_retains_choice(self):
        e = Entry(self.c, self.root / 'private' / 'entry.json')
        out = e.enter(kind='development', choice=dict(mode='direct', reason='user request', instruction_ref='request'),
                      native=dict(status='unknown', observer=None, source_ref=None),
                      acceptance=self.ac, files=['app.py'], technical_design=self.selection())
        self.assertEqual(out['decision'], 'direct'); self.assertTrue(out['review_conflict'])

    def test_policy_and_native_admission(self):
        for available, expected in ((None,'native_check_required'),(False,'unavailable')):
            self.assertEqual(self.begin(native_available=available)['decision'], expected)
        (self.project / dw.POLICY).unlink()
        self.assertEqual(self.begin()['decision'], 'opt_in_required')

    def test_budget_and_unsupported(self):
        self.p['max_dispatches'] = 3; self.write_policy()
        with self.assertRaisesRegex(ValueError, 'budget'): self.begin()
        for k in ('plan', 'execution_profiles', 'verification_only'):
            with self.assertRaisesRegex(ValueError, 'unsupported'): self.begin(**{k:{}})

    def test_readiness_and_triggers(self):
        for change in ({'readiness':{}}, {'mode':'low_risk'}, {'readiness':{k:dict(method='test',role='verifier',prepared_input='unknown') for k in self.ac}}):
            s = self.selection(); s.update(change)
            with self.assertRaises(ValueError): validate_selection(s, self.ac)

    def test_artifact_requirements_and_questions(self):
        v = self.begin()
        with self.assertRaises(ValueError): self.artifact(requirements={'other':'wrong'})
        self.artifact(questions=[dict(owner='user', blocking=True, resolved=False, detail='business decision')])
        with self.assertRaisesRegex(ValueError, 'unresolved_question'): self.run_stage(v)

    def test_forged_native_and_collision(self):
        v = self.begin(); self.artifact(); n = self.prepare(v)
        bad = copy.deepcopy(n); bad['dispatch_id'] = 'forged'
        with self.assertRaises(ValueError): self.c.attach(v['stage_id'], bad)
        n['provider_session_id'] = 'coordinator'
        with self.assertRaisesRegex(ValueError, 'independent'): self.c.attach(v['stage_id'], n)

    def test_reviewer_author_collision(self):
        v = self.begin(); self.artifact(); author = v['stage_id']; v = self.run_stage(v)
        with self.assertRaisesRegex(ValueError, 'independent'):
            self.c.attach(v['stage_id'], self.prepare(v, author))

    def test_design_drift_blocks_reserve(self):
        v = self.approved(); self.artifact(version=2)
        self.unchanged_failure(lambda:self.prepare(v))

    def test_source_drift_blocks_first_implementation(self):
        v = self.approved(); (self.project/'app.py').write_text('changed')
        self.unchanged_failure(lambda:self.prepare(v))

    def test_admission_recheck_under_guard_lock(self):
        v = self.approved(); original = self.c._reserve_guard
        def drift(*args):
            self.artifact(version=2); return original(*args)
        with patch.object(self.c, '_reserve_guard', side_effect=drift):
            self.unchanged_failure(lambda:self.prepare(v))

    def test_reserved_unknown_custody_after_drift(self):
        v = self.approved(); n = self.prepare(v); self.artifact(version=2)
        before = self.state.read_bytes()
        out = self.c.reserve(v['stage_id'], dw.intent_for(n))
        self.assertEqual(out['launch_permission'], 'none'); self.assertEqual(before,self.state.read_bytes())
        self.assertTrue(self.c.attach(v['stage_id'], n)['technical_design_omissions'])

    def test_replay_bytes_and_stale_report(self):
        v = self.approved(); v = self.run_stage(v); self.run_stage(v)
        s = self.c._read(); receipt = list(s['receipts'].values())[-1]; before = self.state.read_bytes()
        self.c.complete(receipt); self.assertEqual(before,self.state.read_bytes())
        self.artifact(version=2)
        out = self.c.technical_report(dict(omissions=[],executions=[]),s,{})
        self.assertFalse(out['workflow_complete'])

    def test_bounded_correction(self):
        self.p['max_dispatches']=4; self.write_policy(); v=self.begin(); self.artifact()
        v=self.run_stage(v,outcome='unverified')
        self.assertEqual(v['phase'],'exhausted')

    def test_cli_sanitizes_errors(self):
        result=subprocess.run([sys.executable,str(dw.ROOT/'scripts/development_workflow.py'),'begin','--project',str(self.project),'--input','/sensitive/missing'],capture_output=True,text=True)
        self.assertEqual(result.returncode,2); self.assertNotIn('sensitive',result.stdout+result.stderr)

    def test_entry_acceptance_native_and_binding(self):
        e = Entry(self.c, self.root/'private'/'entry.json')
        args = dict(kind='development', choice=dict(mode='workflow',reason='explicit',instruction_ref='request'),
                    native=dict(status='unknown',observer=None,source_ref=None), acceptance=self.ac, files=['app.py'],
                    technical_design=self.selection())
        self.assertEqual(e.enter(**args)['decision'],'opt_in_required')
        candidate=dw.policy_snapshot(self.project)
        args['policy_acceptance']=dict(ref='explicit choice',project=str(self.project),sha256=candidate['sha256'],limits=candidate['value'])
        self.assertEqual(e.enter(**args)['decision'],'native_check_required')
        args['native']=dict(status='available',observer='coordinator-example',source_ref='official tools observed')
        v=e.enter(**args); self.assertEqual(v['role'],'design_author')
        self.assertFalse(e.report()['workflow_complete'])
        before=self.state.read_bytes(); e.enter(**args); self.assertEqual(before,self.state.read_bytes())

    def test_blocker_inheritance_and_correction(self):
        self.p['max_dispatches']=6; self.write_policy()
        v=self.begin(); self.artifact()
        f=dict(ac_id='AC1',required=True,resolved=False,detail='Missing permission boundary; evidence original AC1')
        v=self.run_stage(v,outcome='changes_requested',findings=[f])
        self.assertEqual(v['role'],'design_author')
        with self.assertRaisesRegex(ValueError,'prior_blockers'):self.run_stage(v)
        f['resolved']=True
        v=self.run_stage(v,findings=[f]); v=self.run_stage(v,findings=[f])
        v=self.run_stage(v,findings=[f]); v=self.run_stage(v,findings=[f])
        self.assertEqual(v['phase'],'completed')

    def test_cli_required_begin_and_unknown_resume(self):
        p=self.root/'input.json'; p.write_text(json.dumps(dict(self.args,technical_design=self.selection())))
        command=[sys.executable,str(dw.ROOT/'scripts/development_workflow.py'),'begin','--project',str(self.project),
                 '--request-id','request-example','--coordinator','coordinator-example','--coordinator-actor','example/coordinator',
                 '--state',str(self.state),'--input',str(p)]
        result=subprocess.run(command,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stdout); self.assertEqual(json.loads(result.stdout)['role'],'design_author')
        before=self.state.read_bytes();self.c.next(native_available=None);self.assertEqual(before,self.state.read_bytes())
        invalid=self.selection();invalid['reason']='/sensitive/private-context';invalid['triggers']=['unsupported']
        p.write_text(json.dumps(dict(self.args,technical_design=invalid)))
        result=subprocess.run(command,capture_output=True,text=True)
        self.assertEqual(result.returncode,2)
        self.assertEqual(json.loads(result.stdout),{'error':'technical_design_invalid_triggers'})
        self.assertNotIn('sensitive',result.stdout+result.stderr)

    def actual_plan(self, v):
        import dispatch_guard as dg
        n=execution(v['stage_id']);n.update(guard_directory=str(self.root/'guard'),guard_operation_id='op-'+v['stage_id'])
        reserved=self.c.reserve(v['stage_id'],dw.intent_for(n),design_entry=str(self.root/'private'/'entry.json'))
        ledger=dg.Ledger(n['guard_directory'],self.project,'coordinator-example');data=ledger.read()
        for op in data['operations'].values():op.update(state='released',outcome='succeeded')
        ledger.write(data)
        plan=dict(action='start',project=str(self.project),worktree='current',agent='codex',model=None,effort=None,
            spec_digest=dg.digest('synthetic'),writes=[str(self.project/'app.py')],depends_on=[],previous=None,subject=None,
            usage_collection=dict(role=ROLES[v['role']],actor_id=n['usage_actor_id'],task_title='Finite guard fixture'),
            technical_launch=reserved['technical_launch'])
        return dg,ledger,n,plan,dict(max_active_workers=1,max_dispatches_per_request=self.p['max_dispatches'])

    def test_actual_invoke_design_drift_and_custody(self):
        v=self.approved();dg,ledger,n,plan,limits=self.actual_plan(v)
        with patch.object(dg,'invoke') as invoke:
            with self.assertRaises(ValueError):
                dg.launch(ledger,'request-example',n['guard_operation_id'],plan,'synthetic',limits,Path('/fake'),before_invoke=lambda:self.artifact(version=2))
            invoke.assert_not_called()
            before=ledger.path.read_bytes()
            self.assertTrue(dg.launch(ledger,'request-example',n['guard_operation_id'],plan,'synthetic',limits,Path('/fake'))['replay'])
            self.assertEqual(before,ledger.path.read_bytes());invoke.assert_not_called()

    def test_actual_invoke_source_drift_and_wrong_binding(self):
        v=self.approved();dg,ledger,n,plan,limits=self.actual_plan(v)
        bad=copy.deepcopy(plan);bad['technical_launch']['stage_id']='forged'
        with patch.object(dg,'invoke') as invoke:
            with self.assertRaises(ValueError):dg.launch(ledger,'request-example',n['guard_operation_id'],bad,'synthetic',limits,Path('/fake'))
            with self.assertRaises(ValueError):dg.launch(ledger,'request-example',n['guard_operation_id'],plan,'synthetic',limits,Path('/fake'),before_invoke=lambda:(self.project/'app.py').write_text('drift'))
            invoke.assert_not_called()

    def test_actual_denied_retry_rechecks_and_retains_binding(self):
        v=self.approved();dg,ledger,n,plan,limits=self.actual_plan(v)
        receipt=dict(ok=False,error=dict(code='runtime_access_denied'))
        with patch.object(dg,'invoke',return_value=(receipt,2)) as invoke:
            first=dg.launch(ledger,'request-example',n['guard_operation_id'],plan,'synthetic',limits,Path('/fake'))
            self.assertEqual(first['state'],'not_started');self.artifact(version=2)
            before=ledger.path.read_bytes()
            with self.assertRaises(ValueError):dg.launch(ledger,'request-example',n['guard_operation_id'],plan,'synthetic',limits,Path('/fake'))
            self.assertEqual(invoke.call_count,1);self.assertEqual(before,ledger.path.read_bytes())

    def test_actual_bound_and_unknown_replays_never_invoke_again(self):
        v=self.approved();dg,ledger,n,plan,limits=self.actual_plan(v)
        with patch.object(dg,'invoke',return_value=(dict(ok=True,result=dict(taskId=n['task_id'],dispatchId=n['dispatch_id'],runId='finite-run')),0)) as invoke:
            self.assertEqual(dg.launch(ledger,'request-example',n['guard_operation_id'],plan,'synthetic',limits,Path('/fake'))['state'],'bound')
            self.artifact(version=2);before=ledger.path.read_bytes()
            self.assertTrue(dg.launch(ledger,'request-example',n['guard_operation_id'],plan,'synthetic',limits,Path('/fake'))['replay'])
            self.assertEqual(before,ledger.path.read_bytes());self.assertEqual(invoke.call_count,1)

    def test_actual_dependency_changed_before_invoke(self):
        v=self.approved();dg,ledger,n,plan,limits=self.actual_plan(v)
        dependency=next(iter(ledger.read()['operations']));plan['depends_on']=[dependency]
        def drift_dependency():
            data=ledger.read();data['operations'][dependency]['outcome']='failed';ledger.write(data)
        with patch.object(dg,'invoke') as invoke:
            with self.assertRaisesRegex(ValueError,'dependency_release_changed'):
                dg.launch(ledger,'request-example',n['guard_operation_id'],plan,'synthetic',limits,Path('/fake'),before_invoke=drift_dependency)
            invoke.assert_not_called()

    def test_unverified_author_reviewer_and_final_remain_unresolved(self):
        v=self.begin();self.artifact();v=self.run_stage(v,self_test='unverified')
        self.assertNotEqual(v['role'],'design_reviewer')
        self.assertFalse(self.c.technical_report(dict(omissions=[],executions=[]),self.c._read(),{})['workflow_complete'])
        self.doCleanups();self.setUp()
        v=self.begin();self.artifact();v=self.run_stage(v);v=self.run_stage(v,self_test='unverified')
        self.assertNotEqual(v['role'],'developer')
        self.doCleanups();self.setUp()
        v=self.approved();v=self.run_stage(v);v=self.run_stage(v,self_test='unverified')
        r=self.c.technical_report(dict(omissions=[],executions=[]),self.c._read(),{})
        self.assertNotEqual(v['phase'],'completed');self.assertNotEqual(r['independent_review'],'pass');self.assertFalse(r['workflow_complete'])

    def test_actual_guard_cli_carries_binding_and_sanitizes(self):
        import os
        v=self.approved();dg,ledger,n,plan,limits=self.actual_plan(v)
        spec=self.root/'spec.txt';spec.write_text('synthetic')
        fake=self.root/'fake-native';fake.write_text('#!/bin/sh\nprintf \'{"error":{"code":"finite_fake_unknown"}}\\n\'\n');fake.chmod(0o700)
        command=[sys.executable,str(dw.ROOT/'scripts/dispatch_guard.py'),'--project',str(self.project),'--directory',str(ledger.path.parent),
            '--orca-cli',str(fake),'start','--request-id','request-example','--operation-id',n['guard_operation_id'],
            '--spec-file',str(spec),'--usage-role','backend','--usage-actor-id',n['usage_actor_id'],'--usage-task-title','Fixture',
            '--max-active-workers','1','--max-dispatches-per-request',str(self.p['max_dispatches']),*v['guard_arguments']]
        env=dict(os.environ,ORCA_AGENT_SESSION_ID='coordinator-example')
        result=subprocess.run(command,capture_output=True,text=True,env=env,timeout=10)
        self.assertEqual(result.returncode,2,result.stderr)
        op=ledger.read()['operations'][n['guard_operation_id']]
        self.assertEqual(op['state'],'unknown');self.assertEqual(op['plan']['technical_launch'],plan['technical_launch'])
        bad=command[:];bad[bad.index('--development-state')+1]='/sensitive/missing-control'
        result=subprocess.run(bad,capture_output=True,text=True,env=env,timeout=10)
        self.assertEqual(result.returncode,2);self.assertNotIn('sensitive',result.stdout+result.stderr)

    def test_actual_implementation_change_then_final_review_source(self):
        v=self.approved();dg,ledger,n,plan,limits=self.actual_plan(v)
        def implemented(*args):
            (self.project/'app.py').write_text('legitimate implementation')
            return dict(ok=True,result=dict(taskId=n['task_id'],dispatchId=n['dispatch_id'],runId='finite-run')),0
        with patch.object(dg,'invoke',side_effect=implemented):
            op=dg.launch(ledger,'request-example',n['guard_operation_id'],plan,'synthetic',limits,Path('/fake'))
        self.assertEqual(op['state'],'bound');v=self.c.attach(v['stage_id'],n);v=self.run_stage(v)
        dg,ledger,n,plan,limits=self.actual_plan(v)
        self.assertEqual(plan['technical_launch']['source'],dw.snapshot(self.project,['app.py']))
        self.assertNotEqual(plan['technical_launch']['source'],plan['technical_launch']['design']['source'])
        with patch.object(dg,'invoke') as invoke:
            with self.assertRaises(ValueError):dg.launch(ledger,'request-example',n['guard_operation_id'],plan,'synthetic',limits,Path('/fake'),before_invoke=lambda:(self.project/'app.py').write_text('late unreviewed change'))
            invoke.assert_not_called()

    def test_actual_guard_omission_and_entry_mutation_rejected(self):
        v=self.approved();dg,ledger,n,plan,limits=self.actual_plan(v)
        bad=copy.deepcopy(plan);del bad['technical_launch']
        with patch.object(dg,'invoke') as invoke:
            with self.assertRaisesRegex(ValueError,'binding_required'):dg.launch(ledger,'request-example',n['guard_operation_id'],bad,'synthetic',limits,Path('/fake'))
            def drift_entry():
                import lifecycle_io
                p=self.root/'private'/'entry.json';j=Entry(self.c,p)._read();j['choice']['reason']='changed control'
                j['integrity']=lifecycle_io.digest({k:v for k,v in j.items() if k!='integrity'});lifecycle_io.save(p,j,self.project)
            with self.assertRaises(ValueError):dg.launch(ledger,'request-example',n['guard_operation_id'],plan,'synthetic',limits,Path('/fake'),before_invoke=drift_entry)
            invoke.assert_not_called()
