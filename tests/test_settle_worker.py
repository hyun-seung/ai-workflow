import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import settle_worker as sw
from lifecycle_io import digest, locked
import test_completion_hook as fixtures
from test_lifecycle import snapshot


class SettleTests(unittest.TestCase):
    # Reuse the real bounded source/Stop/SQLite fixture, not its inherited tests.
    save = fixtures.CompletionHookTests.save
    write_source = fixtures.CompletionHookTests.write_source
    write_ledger = fixtures.CompletionHookTests.write_ledger
    run_hook = fixtures.CompletionHookTests.run_hook
    data = fixtures.CompletionHookTests.data

    def setUp(self):
        fixtures.CompletionHookTests.setUp(self)
        self.operation['plan'].update(previous=None)
        self.write_ledger()
        self.stop = self.run_hook()
        self.key = digest(dict(session='session_example', turn='turn_one'))
        self.output = self.private / 'settled'
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, ORCA_AGENT_SESSION_ID='coordinator_example').start()

    def native(self, live=False, **changes):
        value = snapshot()
        value['result']['dispatch']['runId'] = 'run_example'
        value['result']['worker']['stage'] = 'settled'
        value['result']['observation'].update(agentWait=None)
        if live: value['result']['observation']['status'] = 'alive'
        for section, fields in changes.items(): value['result'][section].update(fields)
        return value

    def settle(self, release=False):
        return sw.settle(self.config, 'example', self.key, self.output, 'unused', release)

    def state(self):
        return json.loads((self.output / 'example.settle.json').read_text())

    def ledger_state(self):
        return json.loads(Path(self.config['ledger']).read_text())['operations']['example']['state']

    def test_exact_exit_uses_one_query_releases_slot_without_accepting_or_db_write(self):
        before = self.data()
        with patch.object(sw, 'orca', return_value=self.native()) as call:
            result = self.settle()
        self.assertEqual(call.call_count, 1)
        self.assertEqual(result['status'], 'exited')
        self.assertFalse(result['task_acceptance_evaluated'])
        self.assertNotIn('expected_incarnation', self.state()['binding'])
        self.assertEqual(self.ledger_state(), 'released')
        self.assertEqual(self.data(), before)
        self.assertEqual([p['name'] for p in result['attempt']['phases']], ['verify_saved_stop', 'observe_worker', 'record_exact_exit'])

    def test_live_without_explicit_release_preserves_slot(self):
        with patch.object(sw, 'orca', return_value=self.native(live=True)) as call:
            self.assertEqual(self.settle()['status'], 'awaiting_exit')
        self.assertEqual(call.call_count, 1)
        self.assertEqual(self.ledger_state(), 'bound')

    def test_release_then_fresh_exact_exit_uses_only_two_shows_and_one_release(self):
        before = self.data()
        # A short explicit sequence also proves even release_pending isn't exit evidence.
        with patch.object(sw, 'orca', side_effect=[self.native(live=True),
                          {'ok': True, 'result': {'status': 'release_pending'}}, self.native()]) as call:
            result = self.settle(True)
        self.assertEqual([c.args[2] for c in call.call_args_list], ['worker-show', 'worker-release', 'worker-show'])
        self.assertIsNotNone(self.state()['release_intent'])
        self.assertEqual(result['status'], 'exited')
        self.assertEqual(self.data(), before)

    def test_pending_and_retained_never_prove_exit_or_repeat_release(self):
        for outcome in ('release_pending', 'retained', 'unknown_new_shape'):
            with self.subTest(outcome=outcome):
                self.output = self.private / outcome
                with patch.object(sw, 'orca', side_effect=[self.native(live=True),
                       {'ok': True, 'result': {'status': outcome}}, self.native(live=True)]):
                    self.assertEqual(self.settle(True)['status'], 'awaiting_exit_after_release')
                with patch.object(sw, 'orca', return_value=self.native(live=True)) as call:
                    self.assertEqual(self.settle(True)['status'], 'release_already_requested')
                self.assertEqual(call.call_count, 1)
                self.assertEqual(self.ledger_state(), 'bound')

    def test_timeout_after_intent_never_resends_and_later_observed_exit_can_release(self):
        with patch.object(sw, 'orca', side_effect=[self.native(live=True), subprocess.TimeoutExpired('orca', 30)]):
            with self.assertRaises(subprocess.TimeoutExpired): self.settle(True)
        self.assertIsNotNone(self.state()['release_intent'])
        with patch.object(sw, 'orca', return_value=self.native(live=True)) as call:
            self.assertEqual(self.settle(True)['status'], 'release_already_requested')
        self.assertEqual(call.call_count, 1)
        with patch.object(sw, 'orca', return_value=self.native()) as call:
            self.assertEqual(self.settle(True)['status'], 'exited')
        self.assertEqual(call.call_count, 1)

    def test_wrong_task_run_remote_or_unproven_live_cannot_release(self):
        for changes in (dict(dispatch=dict(taskId='wrong')), dict(dispatch=dict(runId='wrong')),
                        dict(dispatch=dict(hostScope=dict(kind='remote'))),
                        dict(observation=dict(exactWorker=False)), dict(observation=dict(agentWait=dict(reason='prompt'))),
                        dict(worker=dict(state='working')), dict(worker=dict(stage='running'))):
            with self.subTest(changes=changes), patch.object(sw, 'orca', return_value=self.native(live=True, **changes)) as call:
                try: self.settle(True)
                except ValueError: pass
                self.assertEqual(call.call_count, 1)
                self.assertEqual(self.ledger_state(), 'bound')

    def test_absent_wait_stays_unknown_and_official_retention_never_frees_slot(self):
        value = self.native(live=True); value['result']['observation'].pop('agentWait')
        with patch.object(sw, 'orca', side_effect=[value, {'ok': True, 'result': {'status': 'retained'}}, value]) as call:
            result = self.settle(True)
        self.assertEqual(result['status'], 'awaiting_exit_after_release')
        self.assertEqual(result['attempt']['agent_wait_observation'], 'unavailable')
        self.assertEqual(call.call_count, 3)
        self.assertEqual(self.ledger_state(), 'bound')

    def test_changed_source_counters_or_missing_source_blocks_mutation(self):
        original = self.source.read_bytes()
        self.rows[4]['payload']['info']['total_token_usage']['input_tokens'] += 1
        self.write_source()
        with patch.object(sw, 'orca', return_value=self.native(live=True)) as call:
            with self.assertRaises(ValueError): self.settle(True)
        self.assertEqual(call.call_count, 1)
        self.source.write_bytes(original); self.source.unlink()
        with patch.object(sw, 'orca', return_value=self.native(live=True)) as call:
            with self.assertRaises(OSError): self.settle(True)
        self.assertEqual(call.call_count, 1)

    def test_pending_stop_or_db_missing_observation_blocks_before_native(self):
        receipt_path = Path(self.config['directory']) / (self.key + '.receipt.json')
        row = json.loads(receipt_path.read_text()); row['status'] = 'pending'; self.save(receipt_path, row)
        with patch.object(sw, 'orca') as call:
            with self.assertRaisesRegex(ValueError, 'not_collected'): self.settle(True)
        call.assert_not_called()
        row['status'] = 'collected'; self.save(receipt_path, row)
        self.store.db.execute("DELETE FROM records WHERE id=?", (row['event_id'],))
        self.store.db.commit()
        with patch.object(sw, 'orca') as call:
            with self.assertRaisesRegex(ValueError, 'usage_missing'): self.settle(True)
        call.assert_not_called()

    def test_success_replay_is_historical_no_native_or_source_access(self):
        with patch.object(sw, 'orca', return_value=self.native()): self.settle()
        before = (self.output / 'example.settle.json').read_bytes()
        self.source.unlink()
        with patch.object(sw, 'orca') as call:
            result = self.settle(True)
        call.assert_not_called()
        self.assertTrue(result['replay']); self.assertFalse(result['fresh_observation'])
        self.assertEqual((self.output / 'example.settle.json').read_bytes(), before)

    def test_saved_input_cannot_rebind_or_forge_completed_shape(self):
        with patch.object(sw, 'orca', return_value=self.native(live=True)): self.settle()
        p = self.output / 'example.settle.json'; original = json.loads(p.read_text())
        for mutate in (lambda d: d['binding'].update(receipt_key='f' * 64),
                       lambda d: d.update(release_intent=True), lambda d: d.update(completed=[]),
                       lambda d: d.update(attempts={})):
            d = copy.deepcopy(original); mutate(d); self.save(p, d)
            with patch.object(sw, 'orca') as call:
                with self.assertRaises(ValueError): self.settle(True)
            call.assert_not_called()

    def test_active_followup_prevents_old_dispatch_release(self):
        follow = copy.deepcopy(self.operation); follow['plan']['previous'] = 'example'
        follow.update(dispatch_id='ctx_follow', state='bound')
        self.operation['state'] = 'released'; self.ledger['operations']['follow'] = follow; self.write_ledger()
        with patch.object(sw, 'orca') as call:
            self.assertEqual(self.settle(True)['status'], 'lineage_active')
        call.assert_not_called()

    def test_failed_worker_exit_keeps_failed_outcome(self):
        with patch.object(sw, 'orca', return_value=self.native(dispatch=dict(status='failed'), worker=dict(state='failed'))):
            self.assertEqual(self.settle()['status'], 'exited')
        self.assertEqual(json.loads(Path(self.config['ledger']).read_text())['operations']['example']['outcome'], 'failed')

    def test_coordinator_and_shared_lock_fail_without_native_mutation(self):
        with patch.dict(os.environ, ORCA_AGENT_SESSION_ID='someone_else'), patch.object(sw, 'orca') as call:
            with self.assertRaisesRegex(ValueError, 'coordinator_mismatch'): self.settle(True)
        call.assert_not_called()
        with locked(Path(self.config['ledger']).with_suffix('.lock'), self.project), patch.object(sw, 'orca') as call:
            with self.assertRaisesRegex(ValueError, 'already_running'): self.settle(True)
        call.assert_not_called()

    def test_malformed_cli_is_short_json_error(self):
        self.config_path.write_text('[]')
        with patch('sys.stdout') as stdout:
            self.assertEqual(sw.main(['--config', str(self.config_path), '--operation-id', 'example',
                                     '--receipt-key', self.key, '--directory', str(self.output)]), 2)
        self.assertNotIn('Traceback', str(stdout.write.call_args_list))


class CloseoutTests(unittest.TestCase):
    setUp_stop = SettleTests.setUp
    save = SettleTests.save
    write_source = SettleTests.write_source
    write_ledger = SettleTests.write_ledger
    run_hook = SettleTests.run_hook
    data = SettleTests.data
    native = SettleTests.native

    def setUp(self, technical_stage=None, ordinary_reviewer=False, forwarded=False, shared=False, response=None):
        import development_workflow as dw
        from development_entry import Entry
        from test_development_result import report_for
        from trace_store import load_bundle
        if response is None:
            fixtures.CompletionHookTests.setUp(self)
        else:
            self.project, self.private, self.operation = response.f.project, response.f.private, response.f.operation
            self.ledger, self.store = response.ledger, response.store
            self.config, self.config_path, self.payload = response.config, response.config_path, response.payload
        self.operation['plan'].update(previous=None)
        self.key=digest(dict(session='session_example',turn='turn_one'))
        self.output=self.private/'settled'
        self.addCleanup(patch.stopall)
        patch.dict(os.environ,ORCA_AGENT_SESSION_ID='coordinator_example').start()
        if forwarded:fixtures.CompletionHookTests.opt_forward(self)
        self.dw = dw
        # Register the role used by the reserved stage before collecting its Stop.
        actor = next(a for a in self.data()['actors'] if a['id'] == 'sample-worker')
        actor['role'] = 'backend'
        with self.store.db:
            self.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id=?", (json.dumps(actor), actor['id']))
        (self.project / 'app.py').write_text('value = 1\n')
        policy = dict(version=1, enabled=True, max_dispatches=6, max_fix_rounds=1)
        (self.project / dw.POLICY).write_text(json.dumps(policy))
        self.c = dw.Controller(self.project, 'sample-request', 'coordinator_example', self.private/'controller.json', 'codex/coordinator')
        self.e = Entry(self.c, self.private/'entry.json')
        selection=dict(version=1,mode='required',reason='New recovery contract',triggers=['failure_recovery'],user_control='explicit',artifact='design.json',
                       readiness={'AC1':dict(method='synthetic',role='verifier',prepared_input='fixture')})
        view = self.e.enter(kind='development', choice=dict(mode='workflow', reason='Synthetic closeout', instruction_ref='explicit'),
            native=dict(status='available', source_ref='synthetic', observer='coordinator_example'), acceptance={'AC1':'Behavior'}, files=['app.py'],
            policy_acceptance=dict(ref='explicit',project=str(self.project),sha256=dw.policy_snapshot(self.project)['sha256'],limits=policy),
            **(dict(result_requirement='required') if technical_stage is None else dict(technical_design=selection)))
        if technical_stage is not None:
            self.save(self.project/'design.json',dict(version=1,requirements={'AC1':'Behavior'},source=dw.snapshot(self.project,['app.py']),implementation='Existing guards',
                verification=selection['readiness'],decisions=[dict(dimension='recovery',decision='Keep custody',alternative='Reject retries',evidence='existing journal')],questions=[]))
            roles={'design_author':'architect','design_reviewer':'verifier','developer':'backend','reviewer':'verifier'}
        if technical_stage is not None or ordinary_reviewer:
            roles={'design_author':'architect','design_reviewer':'verifier','developer':'backend','reviewer':'verifier'}
            for i in range(technical_stage if technical_stage is not None else 1):
                prior=dict(client='orca',handle='prior'+str(i),provider='codex',provider_session_id='prior'+str(i),task_id='task'+str(i),dispatch_id='dispatch'+str(i),
                           guard_directory=str(self.private),guard_operation_id='prior'+str(i),usage_actor_id='prior'+str(i))
                granted=self.c.reserve(view['stage_id'],dw.intent_for(prior),**(dict(design_entry=str(self.e.path)) if technical_stage is not None else {}))
                self.ledger['requests']['sample-request']=dict(max_active_workers=1,max_dispatches_per_request=6)
                self.ledger['operations']['prior'+str(i)]=dict(request_id='sample-request',state='released',run_id='run'+str(i),task_id=prior['task_id'],dispatch_id=prior['dispatch_id'],
                    plan=dict(project=str(self.project),agent='codex',usage_collection=dict(actor_id=prior['usage_actor_id'],role=roles[view['role']],task_title='prior'),
                              **(dict(technical_launch=granted['technical_launch']) if technical_stage is not None else {})))
                self.write_ledger();view=self.c.attach(view['stage_id'],prior)
                r=dict(id='prior'+str(i),binding=self.c.binding,stage_id=view['stage_id'],native=prior,observer='coordinator_example',source_tool='synthetic',terminal='succeeded',
                    result=dict(outcome='pass',self_test='pass',snapshot=dw.snapshot(self.project,['app.py']),acceptance={'AC1':'pass'},findings=[],
                                **(dict(design=self.c._td_artifact(self.c._read())[0]) if technical_stage is not None else {})))
                if technical_stage is not None:view=self.c.complete(r)
                else:
                    prior_report=self.private/'prior-report.json';self.save(prior_report,report_for(r,'developer'))
                    view=self.c.complete_report(r,result_report=prior_report)
            self.operation['plan']['usage_collection']['role']=roles[view['role']]
            actor['role']=roles[view['role']]
            with self.store.db:self.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id=?",(json.dumps(actor),actor['id']))
        self.n = dict(client='orca', handle='example', provider='codex', provider_session_id='session_example',
            task_id='task_example', dispatch_id='ctx_example', guard_directory=str(self.private), guard_operation_id='example', usage_actor_id=self.operation['plan']['usage_collection']['actor_id'])
        # Existing synthetic ledger is completed only with original reservation metadata.
        self.ledger['operations'].pop('example',None); self.write_ledger()
        granted=self.c.reserve(view['stage_id'], dw.intent_for(self.n),**(dict(design_entry=str(self.e.path)) if technical_stage is not None else {}))
        if technical_stage is not None:self.operation['plan'].update(technical_launch=granted['technical_launch'],action='start',worktree='current')
        self.ledger['operations']['example'] = self.operation
        self.ledger['requests']['sample-request'] = dict(max_active_workers=1,max_dispatches_per_request=6)
        self.write_ledger()
        if shared:
            self.operation["plan"].update(access_mode="shared-read-v1", reads=[str(self.project/"app.py")],
                                          writes=[str(self.project/"output.py")] if shared=="mixed" else [])
            self.write_ledger()
        if response is not None:
            response.acquire()
        self.stop=self.run_hook()
        self.r = dict(id='adopted', binding=self.c.binding, stage_id=view['stage_id'], native=self.n, observer='coordinator_example',
            source_tool='orca.orchestration.worker-show', terminal='succeeded', result=dict(outcome='pass',self_test='pass',
            snapshot=dw.snapshot(self.project,['app.py']),acceptance={'AC1':'pass'},findings=[]))
        self.rpath = self.private/'adopted.json'; self.report_path=self.private/'typed.json'
        if technical_stage is not None:self.r['result']['design']=self.c._td_artifact(self.c._read())[0]
        self.save(self.rpath,self.r); self.save(self.report_path,report_for(self.r,view['role']))
        self.inp=dict(version=1,binding=self.c.binding,controller=str(self.c.path),entry=str(self.e.path),stage_id=view['stage_id'],
            mode='ordinary_required',source=self.r['result']['snapshot'],stop_keys=[self.key],receipt=self.ref(self.rpath),result_report=self.ref(self.report_path))
        if technical_stage is not None:self.inp.update(mode='technical',result_report=None)

    def test_shared_closeout_success_and_exact_historical_replay(self):
        f=CloseoutTests();f.setUp(shared="mixed")
        try:
            before=f.data()
            with patch.object(sw, "orca", side_effect=[f.official_snap(live=True),
                              dict(ok=True,result=dict(status="release_pending")),f.official_snap()]) as native:
                result=f.close(True)
            self.assertEqual(result["status"], "completed")
            self.assertEqual([c.args[2] for c in native.call_args_list], ["worker-show","worker-release","worker-show"])
            saved={p:p.read_bytes() for p in f.output.glob("*.json")}
            f.source.unlink()
            with patch.object(sw, "orca") as native:
                for _ in range(2):
                    replay=f.close()
                    self.assertEqual(replay["status"], "historical")
                    self.assertFalse(replay["fresh_observation"])
            native.assert_not_called()
            self.assertEqual(saved,{p:p.read_bytes() for p in saved})
            self.assertEqual(before,f.data())
        finally:f.doCleanups()

    def test_shared_access_refusals_fresh_and_historical_before_mutation(self):
        cases = [dict(access_mode=None), dict(access_mode='other'), dict(access_mode=[]),
                 dict(reads=None), dict(reads='app.py'), dict(reads=[1]), dict(reads=['']),
                 dict(reads=['../escape']), dict(reads=['app.py']), dict(reads=['./app.py']),
                 dict(reads=['app.py']*129), dict(writes=None), dict(writes=['../escape']),
                 dict(reads=['app.py/child']), dict(reads=['pipe']), dict(reads=['link']),
                 dict(reads=['missing/../app.py']), dict(reads=['x/ '*129])]
        for historical in (False, True):
            for change in cases + ['missing_access_mode', 'missing_reads', 'missing_writes', 'sorted', 'duplicate']:
                with self.subTest(historical=historical, change=change):
                    f=CloseoutTests();f.setUp(shared=True)
                    try:
                        if historical:
                            with patch.object(sw,'orca',return_value=f.snap()):f.close()
                        os.mkfifo(f.project/'pipe')
                        (f.project/'link').symlink_to(f.project/'app.py')
                        plan=f.operation['plan']
                        if isinstance(change,dict):
                            plan.update(change)
                            for field in ('reads','writes'):
                                if isinstance(plan.get(field),list):
                                    plan[field]=[str(f.project/x) if isinstance(x,str) and x in ('pipe','link','app.py/child') else x for x in plan[field]]
                        elif change.startswith('missing_'):plan.pop(change.removeprefix('missing_'))
                        elif change=='duplicate':plan['reads']*=2
                        else:plan['reads']=[str(f.project/'z'),str(f.project/'app.py')]
                        f.write_ledger()
                        paths=[f.c.path,f.e.path,Path(f.config['ledger']),*f.output.glob('*.json')]
                        before={p:p.read_bytes() for p in paths};db=f.data()
                        with patch.object(sw,'orca') as native,patch.object(f.c.__class__,'attach') as attach:
                            with self.assertRaises(ValueError):f.close(True)
                        native.assert_not_called();attach.assert_not_called()
                        self.assertEqual(before,{p:p.read_bytes() for p in paths});self.assertEqual(db,f.data())
                        if not historical:self.assertFalse((f.output/'example.closeout.json').exists())
                    finally:f.doCleanups()

    def test_shared_valid_plan_drift_and_result_conflicts_refuse(self):
        for drift in ('plan','report','source'):
            with self.subTest(drift=drift):
                f=CloseoutTests();f.setUp(shared=True)
                try:
                    if drift=='plan':
                        f.operation['plan']['reads']=[str(f.project/'other')];f.write_ledger()
                    elif drift=='report':
                        report=json.loads(f.report_path.read_text());report['result']['self_test']='fail'
                        f.save(f.report_path,report);f.inp['result_report']=f.ref(f.report_path)
                    else:(f.project/'app.py').write_text('changed')
                    before=f.c.path.read_bytes(),f.data()
                    with patch.object(sw,'orca') as native:
                        with self.assertRaises(ValueError):f.close()
                    native.assert_not_called();self.assertFalse((f.output/'example.closeout.json').exists())
                    self.assertEqual(before,(f.c.path.read_bytes(),f.data()))
                finally:f.doCleanups()

    def test_shared_unsupported_technical_and_plan_combinations(self):
        for field in ('technical','profile','access','routing','development_profile','routing_choice','dispatch_brief','previous','worktree','action','model','effort'):
            with self.subTest(field=field):
                f=CloseoutTests();f.setUp(shared=True,technical_stage=0 if field=='technical' else None)
                try:
                    if field!='technical':f.operation['plan'][field]='unsupported';f.write_ledger()
                    before=f.c.path.read_bytes(),f.data()
                    with patch.object(sw,'orca') as native:
                        with self.assertRaisesRegex(ValueError,'closeout_unsupported_plan'):f.close()
                    native.assert_not_called();self.assertFalse((f.output/'example.closeout.json').exists())
                    self.assertEqual(before,(f.c.path.read_bytes(),f.data()))
                finally:f.doCleanups()

    def test_shared_actual_cli_success_replay_and_private_failure(self):
        f=CloseoutTests();f.setUp(shared=True)
        try:
            cli=f.private/'fake-orca';calls=f.private/'native-calls'
            cli.write_text('#!'+sys.executable+'\nfrom pathlib import Path\nimport json\np=Path('+repr(str(calls))+')\np.write_text(p.read_text()+"show\\n" if p.exists() else "show\\n")\nprint('+repr(json.dumps(f.official_snap()))+')\n')
            cli.chmod(0o700)
            inp=f.private/'closeout-input.json';f.save(inp,f.inp)
            args=[sys.executable,sw.__file__,'--config',str(f.config_path),'--operation-id','example','--receipt-key',f.key,
                  '--directory',str(f.output),'--orca-cli',str(cli),'--closeout-input',str(inp)]
            before=f.data()
            for status in ('completed','historical','historical'):
                child=subprocess.run(args,capture_output=True,text=True,timeout=10)
                self.assertEqual(child.returncode,0,child.stdout+child.stderr);self.assertEqual(child.stderr,'')
                self.assertEqual(json.loads(child.stdout)['status'],status)
            self.assertEqual(calls.read_text(),'show\n');self.assertEqual(before,f.data())
            saved=(f.output/'example.closeout.json').read_bytes()
            f.operation['plan']['reads']=['PRIVATE_SENTINEL'];f.write_ledger()
            child=subprocess.run(args,capture_output=True,text=True,timeout=10)
            self.assertEqual(child.returncode,2);self.assertEqual(child.stderr,'')
            self.assertEqual(json.loads(child.stdout),dict(status='error',issue='closeout_failed'))
            self.assertEqual(calls.read_text(),'show\n');self.assertEqual(saved,(f.output/'example.closeout.json').read_bytes())
        finally:f.doCleanups()

    def ref(self,path):
        import hashlib
        return dict(path=str(path),sha256=hashlib.sha256(path.read_bytes()).hexdigest())

    def close(self,release=False):
        return sw.closeout(self.config,'example',self.key,self.output,'unused',release,closeout_input=self.inp)

    def snap(self):
        return self.native(dispatch=dict(processIncarnation='structured:example',launch=dict(requested=dict(agent='codex',model=None,effort=None))))

    def official_snap(self, live=False):
        value = self.native(live=live, dispatch=dict(processIncarnation='structured:example'))
        value['result']['worker']['startOptions'] = dict(launch=dict(
            requested=dict(agent='codex', model=None, effort=None),
            effective=dict(agent='codex', model='effective_example', effort='high')))
        return value

    def test_official_requested_location_and_coherent_legacy_fallback(self):
        for location in ('official', 'legacy', 'both'):
            with self.subTest(location=location):
                value = self.snap() if location == 'legacy' else self.official_snap()
                if location == 'both':
                    value['result']['dispatch']['launch'] = dict(requested=dict(agent='codex', model=None, effort=None))
                sw.identity(value, self.operation, 'structured:example')
        # The optional guard does not change legacy APIs with no incarnation.
        sw.identity(self.native(), self.operation)

    def test_official_missing_malformed_conflicting_settings_and_foreign_identity(self):
        invalid = []
        for container in (None, [], 'invalid'):
            value = self.official_snap()
            value['result']['worker']['startOptions'] = container
            invalid.append(value)
        for launch in (None, [], {}, dict(requested=None), dict(requested=[]),
                       dict(requested=dict(agent='codex', model=None)),
                       dict(requested=dict(agent='other', model=None, effort=None)),
                       dict(requested=dict(agent='codex', model='override', effort=None)),
                       dict(requested=dict(agent='codex', model=None, effort='high'))):
            value = self.official_snap()
            value['result']['worker']['startOptions']['launch'] = launch
            invalid.append(value)
            value = self.official_snap()
            value['result']['dispatch']['launch'] = launch
            invalid.append(value)
        value = self.official_snap()
        value['result']['worker']['startOptions'].pop('launch')
        invalid.append(value)
        for section, field, replacement in (
                ('dispatch', 'id', 'ctx_foreign'), ('dispatch', 'taskId', 'task_foreign'),
                ('dispatch', 'runId', 'run_foreign'), ('dispatch', 'hostScope', dict(kind='remote')),
                ('dispatch', 'processIncarnation', 'structured:foreign'),
                ('worker', 'dispatchId', 'ctx_foreign')):
            value = self.official_snap()
            value['result'][section][field] = replacement
            invalid.append(value)
        for index, value in enumerate(invalid):
            with self.subTest(case=index):
                with self.assertRaisesRegex(ValueError, 'settle_native_(incarnation|binding)_mismatch'):
                    sw.identity(value, self.operation, 'structured:example')

    def test_official_closeout_release_and_historical_replay(self):
        before = self.data()
        with patch.object(sw, 'orca', side_effect=[self.official_snap(live=True),
                          dict(ok=True, result=dict(status='release_pending')), self.official_snap()]) as native:
            result = self.close(True)
        self.assertEqual([c.args[2] for c in native.call_args_list], ['worker-show', 'worker-release', 'worker-show'])
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['result_outcome'], 'pass')
        self.assertEqual(self.c._read()['stages'][0]['result']['outcome'], 'pass')
        self.assertEqual(before, self.data())
        with patch.object(sw, 'orca') as native:
            replay = self.close(True)
        native.assert_not_called()
        self.assertEqual(replay['status'], 'historical')
        self.assertFalse(replay['fresh_observation'])

    def test_official_conflict_refuses_before_release_or_control_mutation(self):
        value = self.official_snap(live=True)
        value['result']['dispatch']['launch'] = dict(requested=dict(agent='codex', model='override', effort=None))
        before = self.c.path.read_bytes(), self.data()
        with patch.object(sw, 'orca', return_value=value) as native:
            with self.assertRaisesRegex(ValueError, 'settle_native_incarnation_mismatch'):
                self.close(True)
        self.assertEqual(native.call_count, 1)
        self.assertEqual(before, (self.c.path.read_bytes(), self.data()))
        state = json.loads((self.output/'example.settle.json').read_text())
        self.assertIsNone(state['release_intent'])

    def test_checked_success_historical_and_original_owner_drift(self):
        before=self.data()
        with patch.object(sw,'orca',return_value=self.snap()) as native:
            result=self.close()
        self.assertEqual(native.call_count,1)
        self.assertEqual(result['status'],'completed');self.assertFalse(result['workflow_complete'])
        self.assertEqual(self.c._read()['stages'][-1]['role'],'reviewer')
        self.assertEqual(self.data(),before)
        self.source.unlink()
        with patch.object(sw,'orca') as native:
            replay=self.close()
        native.assert_not_called();self.assertEqual(replay['status'],'historical');self.assertFalse(replay['fresh_observation'])
        saved={p:p.read_bytes() for p in self.output.glob('*.json')}
        original=self.store.db.execute("SELECT kind,id,body FROM records WHERE kind='actor'").fetchall()
        for drift in ('missing_actor','actor_role','root_role'):
            with self.subTest(drift=drift):
                with self.store.db:
                    for kind,aid,body in original:self.store.db.execute("INSERT OR REPLACE INTO records(kind,id,body) VALUES(?,?,?)",(kind,aid,body))
                    actor=next(json.loads(row[2]) for row in original if row[1]=='sample-worker')
                    if drift=='missing_actor':self.store.db.execute("DELETE FROM records WHERE kind='actor' AND id='sample-worker'")
                    else:
                        target=actor if drift=='actor_role' else next(json.loads(row[2]) for row in original if row[1]==actor['parent_id'])
                        target['role']='foreign';self.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id=?",(json.dumps(target),target['id']))
                with patch.object(sw,'orca') as native,patch.object(self.e.__class__,'report') as report:
                    with self.assertRaises(ValueError):self.close()
                native.assert_not_called();report.assert_not_called()
                self.assertEqual(saved,{p:p.read_bytes() for p in saved})

    def test_original_r1_fresh_role_root_and_missing_actor_no_usage_or_saved_event_change(self):
        saved={p:p.read_bytes() for p in Path(self.config['directory']).glob('*.json')}
        usage=copy.deepcopy(self.data()['events'])
        original=self.store.db.execute("SELECT kind,id,body FROM records WHERE kind='actor'").fetchall()
        for drift in ('missing_actor','role','parent','root_role','root_request','root_parent'):
            with self.subTest(drift=drift):
                with self.store.db:
                    for kind,aid,body in original:
                        self.store.db.execute("INSERT OR REPLACE INTO records(kind,id,body) VALUES(?,?,?)",(kind,aid,body))
                    actor=next(json.loads(row[2]) for row in original if row[1]=='sample-worker')
                    if drift=='missing_actor':self.store.db.execute("DELETE FROM records WHERE kind='actor' AND id='sample-worker'")
                    else:
                        target=actor
                        if drift.startswith('root_'):target=next(json.loads(row[2]) for row in original if row[1]==actor['parent_id'])
                        target[{'role':'role','parent':'parent_id','root_role':'role','root_request':'request_id','root_parent':'parent_id'}[drift]]='foreign'
                        self.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id=?",(json.dumps(target),target['id']))
                with patch.object(sw,'orca') as native:
                    with self.assertRaises(ValueError):self.close()
                native.assert_not_called();self.assertFalse((self.output/'example.closeout.json').exists())
                self.assertEqual(usage,self.data()['events']);self.assertEqual(saved,{p:p.read_bytes() for p in saved})

    def test_foreign_hash_source_native_and_mode_before_native(self):
        original=copy.deepcopy(self.inp)
        for change in (dict(source='f'*64),dict(mode='unknown'),dict(binding=dict(self.c.binding,request_id='foreign')),
                       dict(receipt=dict(self.inp['receipt'],sha256='0'*64))):
            with self.subTest(change=change),patch.object(sw,'orca') as native:
                self.inp=dict(original,**change)
                with self.assertRaises(ValueError):self.close()
                native.assert_not_called()

    def test_report_failure_resumes_without_old_attach_or_native(self):
        with patch.object(sw,'orca',return_value=self.snap()),patch.object(self.e.__class__,'report',side_effect=ValueError('synthetic_report_failure')):
            with self.assertRaisesRegex(ValueError,'synthetic_report_failure'):self.close()
        with patch.object(sw,'orca') as native,patch.object(self.c.__class__,'attach',side_effect=AssertionError('old attach')):
            replay=self.close();self.assertTrue(replay['replay']);self.assertEqual(replay['status'],'historical')
        native.assert_not_called()

    def test_timing_distinguishes_current_call_from_saved_replay_without_writes(self):
        with patch.object(sw, 'orca', return_value=self.snap()):
            first = self.close()
        self.assertEqual(first['timing']['record_scope'], 'current_call')
        self.assertGreaterEqual(first['timing']['current_call_seconds'], first['timing']['helper_seconds'])
        saved = {p: p.read_bytes() for p in self.output.glob('*.json')}
        controls = self.c.path.read_bytes(), self.e.path.read_bytes(), self.data()
        with patch.object(sw, 'orca') as native:
            replay = self.close()
        native.assert_not_called()
        self.assertEqual(replay['timing']['record_scope'], 'saved_call')
        self.assertGreaterEqual(replay['timing']['current_call_seconds'], 0)
        for key in ('helper_seconds', 'phases', 'basis', 'unmeasured'):
            self.assertEqual(replay['timing'][key], first['timing'][key])
        self.assertEqual(saved, {p: p.read_bytes() for p in saved})
        self.assertEqual(controls, (self.c.path.read_bytes(), self.e.path.read_bytes(), self.data()))
        journal = json.loads((self.output/'example.closeout.json').read_text())
        # Existing persisted summaries remain usable without response-only timing fields.
        self.assertNotIn('record_scope', journal['summary']['timing'])
        self.assertNotIn('current_call_seconds', journal['summary']['timing'])

    def test_report_only_resume_measures_current_call_despite_historical_status(self):
        with patch.object(sw, 'orca', return_value=self.snap()), patch.object(
                self.e.__class__, 'report', side_effect=ValueError('synthetic_report_failure')):
            with self.assertRaisesRegex(ValueError, 'synthetic_report_failure'):
                self.close()
        with patch.object(sw, 'orca') as native:
            resumed = self.close()
        native.assert_not_called()
        self.assertTrue(resumed['replay'])
        self.assertEqual(resumed['status'], 'historical')
        self.assertEqual(resumed['timing']['record_scope'], 'current_call')
        self.assertIn('entry_report', [p['name'] for p in resumed['timing']['phases']])
        self.assertGreaterEqual(resumed['timing']['current_call_seconds'], resumed['timing']['helper_seconds'])

    def test_pending_closeout_timing_is_current_call(self):
        with patch.object(sw, 'orca', return_value=self.official_snap(live=True)):
            result = self.close()
        self.assertEqual(result['status'], 'pending')
        self.assertEqual(result['timing']['record_scope'], 'current_call')
        self.assertGreaterEqual(result['timing']['current_call_seconds'], result['timing']['helper_seconds'])

    def test_new_cli_private_errors_actual_children_reaped(self):
        for flag in ('--closeout-input','--closeout-input=PRIVATE_SENTINEL','--closeout-in','--closeout-inputPRIVATE_SENTINEL'):
            result=subprocess.run([sys.executable,sw.__file__,flag,'PRIVATE_SENTINEL'],capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,2);self.assertEqual(result.stderr,'')
            self.assertEqual(json.loads(result.stdout),dict(status='error',issue='closeout_invalid_arguments'))

    def test_required_technical_four_roles_use_existing_gates(self):
        for index in range(4):
            with self.subTest(role=index):
                f=CloseoutTests();f.setUp(technical_stage=index)
                try:
                    with patch.object(sw,'orca',return_value=f.snap()) as native:
                        result=f.close()
                    self.assertEqual(native.call_count,1);self.assertEqual(result['status'],'completed')
                    self.assertEqual(result['workflow_complete'],index==3)
                finally:f.doCleanups()

    def test_ordinary_reviewer_and_truthful_nonpass(self):
        from test_development_result import report_for
        for outcome in ('pass','changes_requested','fail'):
            with self.subTest(outcome=outcome):
                f=CloseoutTests();f.setUp(ordinary_reviewer=True)
                try:
                    f.r['result']['outcome']=outcome
                    f.save(f.rpath,f.r);f.save(f.report_path,report_for(f.r,'reviewer','pass' if outcome=='pass' else 'fail'))
                    f.inp.update(receipt=f.ref(f.rpath),result_report=f.ref(f.report_path))
                    with patch.object(sw,'orca',return_value=f.snap()):result=f.close()
                    self.assertEqual(result['status'],'completed' if outcome=='pass' else 'nonpass')
                    self.assertEqual(result['workflow_complete'],outcome=='pass')
                finally:f.doCleanups()

    def test_checkpoints_crash_resume_and_changed_input_custody(self):
        for target in ('settled','attached','completed'):
            with self.subTest(target=target):
                f=CloseoutTests();f.setUp(shared=True)
                try:
                    real=sw.save
                    def crash(path,value,project):
                        real(path,value,project)
                        if str(path).endswith('.closeout.json') and value['phase']==target:raise RuntimeError('synthetic crash')
                    with patch.object(sw,'save',side_effect=crash),patch.object(sw,'orca',return_value=f.snap()):
                        with self.assertRaisesRegex(RuntimeError,'synthetic crash'):f.close()
                    with patch.object(sw,'orca') as native:result=f.close()
                    native.assert_not_called();self.assertTrue(result['replay'])
                    saved=(f.output/'example.closeout.json').read_bytes();f.inp['source']='f'*64
                    with patch.object(sw,'orca') as native:
                        with self.assertRaisesRegex(ValueError,'input_changed'):f.close()
                    native.assert_not_called();self.assertEqual(saved,(f.output/'example.closeout.json').read_bytes())
                finally:f.doCleanups()

    def test_input_reader_malformed_depth_size_path_and_raw_hash(self):
        path=self.private/'input.json'
        args=[sys.executable,sw.__file__,'--config',str(self.config_path),'--operation-id','example','--receipt-key',self.key,'--directory',str(self.output)]
        for raw in ('{','[]','{"x":1,"x":2}','{"x":NaN}',' '*65537,'{"x":'+'['*25+'0'+']'*25+'}'):
            path.write_text(raw);path.chmod(0o600)
            with self.assertRaises(ValueError):sw.closeout_read(path,self.project)
            child=subprocess.run(args+['--closeout-input='+str(path)],capture_output=True,text=True,timeout=10)
            self.assertEqual(child.returncode,2);self.assertEqual(child.stderr,'')
            self.assertEqual(json.loads(child.stdout),dict(status='error',issue='closeout_failed'))
        path.unlink();path.symlink_to(self.rpath)
        with self.assertRaises(ValueError):sw.closeout_read(path,self.project)
        for file in (path,self.private/'missing.json'):
            child=subprocess.run(args+['--closeout-input',str(file)],capture_output=True,text=True,timeout=10)
            self.assertEqual(child.returncode,2);self.assertEqual(child.stderr,'')
            self.assertEqual(json.loads(child.stdout),dict(status='error',issue='closeout_failed'))

    def test_incarnation_refusal_does_not_release_or_attach(self):
        snap=self.snap();snap['result']['dispatch']['processIncarnation']='structured:foreign'
        before=self.c.path.read_bytes()
        with patch.object(sw,'orca',return_value=snap) as native:
            with self.assertRaisesRegex(ValueError,'incarnation'):self.close()
        self.assertEqual(native.call_count,1);self.assertEqual(before,self.c.path.read_bytes())

    def test_selected_multiple_intervals_remain_subset_without_usage_writes(self):
        f=CloseoutTests();f.setUp(forwarded=True)
        try:
            keys=[f.key]
            for turn in ('turn_two','turn_three'):
                rows=fixtures.CompletionHookTests.later_rows(f)
                for row in rows:
                    if row.get('payload',{}).get('turn_id')=='turn_two':row['payload']['turn_id']=turn
                f.rows+=rows;f.write_source();f.payload['turn_id']=turn
                # The third interval's cumulative delta must also be nonnegative.
                if turn=='turn_three':
                    from test_dispatch_usage import count
                    f.rows[-2]=count((200,40,110,9),(50,10,20,2))
                    f.write_source()
                f.run_hook();keys.append(digest(dict(session='session_example',turn=turn)))
            f.inp['stop_keys']=keys;before=f.data()
            with patch.object(sw,'orca',return_value=f.snap()):result=f.close()
            self.assertEqual(result['collection'],dict(selected_count=3,scope='selected_saved_stops',full_usage_complete=False))
            self.assertEqual(before,f.data())
        finally:f.doCleanups()

    def test_owner_rechecks_before_each_mutation(self):
        for target in (1,2,3,4):
            with self.subTest(target=target):
                f=CloseoutTests();f.setUp(shared=True);calls=[];real=sw.hook.forward_owner
                try:
                    before=f.data()['events']
                    def drift(*args):
                        calls.append(1)
                        if len(calls)==target:
                            with f.store.db:f.store.db.execute("DELETE FROM records WHERE kind='actor' AND id='sample-worker'")
                        return real(*args)
                    with patch.object(sw.hook,'forward_owner',side_effect=drift),patch.object(sw,'orca',return_value=f.snap()) as native:
                        with self.assertRaisesRegex(ValueError,'registration_missing'):f.close()
                    self.assertEqual(native.call_count,0 if target<=2 else 1)
                    self.assertFalse(f.c._read()['receipts']);self.assertEqual(before,f.data()['events'])
                finally:f.doCleanups()

    def test_technical_unverified_does_not_become_pass(self):
        f=CloseoutTests();f.setUp(technical_stage=0)
        try:
            f.r['result'].update(outcome='unverified',self_test='unverified',acceptance={'AC1':'unverified'})
            f.save(f.rpath,f.r);f.inp['receipt']=f.ref(f.rpath)
            with patch.object(sw,'orca',return_value=f.snap()):result=f.close()
            self.assertEqual(result['status'],'nonpass');self.assertEqual(result['result_outcome'],'unverified')
        finally:f.doCleanups()

    def test_unknown_release_does_not_reissue_and_replays_exact_saved_exit(self):
        live=self.snap();live['result']['observation']['status']='alive'
        with patch.object(sw,'orca',side_effect=[live,subprocess.TimeoutExpired('synthetic',30)]):
            with self.assertRaises(subprocess.TimeoutExpired):self.close(True)
        with patch.object(sw,'orca',return_value=live) as native:
            self.assertEqual(self.close(True)['settlement_status'],'release_already_requested')
        self.assertEqual(native.call_count,1)
        with patch.object(sw,'orca',return_value=self.snap()):self.assertEqual(self.close(True)['status'],'completed')
        with patch.object(sw,'orca') as native:self.close()
        native.assert_not_called()

    def test_legacy_cli_success_bytes_and_closeout_lock(self):
        import io
        result=dict(operation_id='example',status='exited',replay=False,fresh_observation=True)
        args=['--config',str(self.config_path),'--operation-id','example','--receipt-key',self.key,'--directory',str(self.output)]
        stream=io.StringIO()
        with patch.object(sw,'settle',return_value=result) as call,patch('sys.stdout',stream):self.assertEqual(sw.main(args),0)
        self.assertEqual(stream.getvalue(),json.dumps(result,ensure_ascii=False,allow_nan=False)+'\n')
        self.assertEqual(call.call_args.kwargs,{})
        with locked(self.output/'example.closeout.lock',self.project),patch.object(sw,'orca') as native:
            with self.assertRaisesRegex(ValueError,'already_running'):self.close()
        native.assert_not_called()


class ResponseCloseoutTests(unittest.TestCase):
    def setUp(self):
        self.h = fixtures.WorkerResponseHookTests()
        self.addCleanup(self.h.doCleanups)
        self.h.setUp()
        self.h.automatic_mode()
        source = self.h.f
        self.later = source.rows[7:]
        source.rows = source.rows[:7]
        source.save()
        self.f = CloseoutTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp(ordinary_reviewer=True, response=self.h)
        self.assertEqual(self.f.stop['status'], 'collected')
        self.assertEqual(self.h.usage()[0]['detail']['usage']['version'], 5)

    def select_followup(self):
        with self.h.f.source.open('a') as stream:
            stream.writelines(json.dumps(row) + '\n' for row in self.later)
        self.h.payload['turn_id'] = 'turn_two'
        self.assertEqual(self.f.run_hook()['status'], 'collected')
        self.assertCountEqual([e['detail']['usage']['version'] for e in self.h.usage()], [5, 6])
        self.f.inp['stop_keys'].append(digest(dict(session='session_example', turn='turn_two')))

    def state(self):
        return self.h.rows(), {p: p.read_bytes() for p in self.f.private.rglob('*.json')}

    def assert_refused(self, issue):
        before = self.state()
        with patch.object(sw, 'orca') as native:
            with self.assertRaisesRegex(ValueError, issue):
                self.f.close(True)
        native.assert_not_called()
        self.assertEqual(before, self.state())

    def assert_standalone_cli_refused(self, issue, calls):
        f, h = self.f, self.h
        args = [sys.executable, sw.__file__, '--config', str(f.config_path), '--operation-id', 'example',
                '--receipt-key', f.key, '--directory', str(f.output), '--orca-cli', str(h.native),
                '--release-settled']
        ledger = Path(f.config['ledger'])
        before = ledger.read_bytes(), h.saved_state()
        start = len(h.native_calls.read_text().splitlines())
        child = subprocess.run(args, capture_output=True, text=True, timeout=15)
        self.assertEqual((child.returncode, child.stderr), (2, ''), child.stdout)
        self.assertEqual(json.loads(child.stdout), dict(status='error', issue=issue))
        self.assertEqual([json.loads(x)[1] for x in h.native_calls.read_text().splitlines()[start:]], calls)
        self.assertEqual((ledger.read_bytes(), h.saved_state()), before)

    def test_v5_closeout_release_and_historical_replay(self):
        f = self.f
        before = self.h.saved_state()
        release = dict(ok=True, result=dict(status='released'))
        with patch.object(sw, 'orca', side_effect=[f.official_snap(True), release, f.official_snap()]) as native:
            result = f.close(True)
            completed = self.state()
            replay = f.close(True)
        self.assertEqual([call.args[2] for call in native.call_args_list],
                         ['worker-show', 'worker-release', 'worker-show'])
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(result['workflow_complete'])
        self.assertEqual(replay['status'], 'historical')
        self.assertFalse(replay['fresh_observation'])
        self.assertEqual(self.h.saved_state(), before)
        self.assertEqual(self.state(), completed)

    def test_v5_v6_cli_one_call_replay_and_changed_source(self):
        self.select_followup()
        f, h = self.f, self.h
        path = f.private / 'closeout-input.json'
        f.save(path, f.inp)
        args = [sys.executable, sw.__file__, '--config', str(f.config_path), '--operation-id', 'example',
                '--receipt-key', f.key, '--directory', str(f.output), '--orca-cli', str(h.native),
                '--closeout-input', str(path)]
        before = h.saved_state()
        for status in ('completed', 'historical'):
            child = subprocess.run(args, capture_output=True, text=True, timeout=15)
            self.assertEqual((child.returncode, child.stderr), (0, ''), child.stdout)
            result = json.loads(child.stdout)
            self.assertEqual(result['status'], status)
            self.assertTrue(result['workflow_complete'])
            self.assertEqual(result['collection'], dict(selected_count=2, scope='selected_saved_stops',
                                                        full_usage_complete=False))
            self.assertEqual(h.saved_state(), before)
            if status == 'completed':
                completed = self.state()
            else:
                self.assertEqual(self.state(), completed)
        h.f.source.write_bytes(h.f.source.read_bytes().replace(b'Synthetic later work', b'Synthetic other work'))
        child = subprocess.run(args, capture_output=True, text=True, timeout=15)
        self.assertEqual((child.returncode, child.stderr), (2, ''))
        self.assertEqual(json.loads(child.stdout), dict(status='error', issue='closeout_failed'))
        self.assertEqual(self.state(), completed)
        # One acquisition and one settlement observation. Replay never calls native.
        calls = [json.loads(line)[1] for line in h.native_calls.read_text().splitlines()]
        self.assertEqual(calls, ['worker-show', 'worker-show'])

    def test_v6_is_not_an_original_and_selection_is_bounded(self):
        self.select_followup()
        original, followup = self.f.inp['stop_keys']
        for keys in ([followup], [followup, original]):
            self.f.key = followup
            self.f.inp['stop_keys'] = keys
            self.assert_refused('closeout_original_required')
        self.f.key = original
        for keys in ([original, followup, followup], [original] + [digest(i) for i in range(16)]):
            self.f.inp['stop_keys'] = keys
            self.assert_refused('closeout_invalid_stop_keys')
        self.f.inp['stop_keys'] = [original, followup]
        path, row = self.h.receipt()
        row['operation_id'] = row['worker_snapshot_evidence']['operation_id'] = 'foreign'
        self.h.write(path, row)
        self.assert_refused('hook_operation_binding_changed')

    def test_v6_missing_forged_and_downgraded_pin_or_waiting_only(self):
        self.select_followup()
        path, row = self.h.receipt()
        bad = copy.deepcopy(row)
        bad['worker_snapshot_evidence']['sha256'] = '0' * 64
        self.h.write(path, bad)
        self.assert_refused('worker_snapshot_custody_mismatch')
        bad.pop('worker_snapshot_evidence')
        self.h.write(path, bad)
        self.assert_refused('invalid_worker_snapshot_pin')
        bad.pop('accounting_source')
        self.h.write(path, dict(bad, version=1))
        self.assert_refused('worker_receipt_downgrade')
        path.unlink()
        self.assertTrue(sw.hook.waiting_path(self.f.config, self.h.payload).exists())
        before = self.state()
        with patch.object(sw, 'orca') as native, self.assertRaises(FileNotFoundError):
            self.f.close(True)
        native.assert_not_called()
        self.assertEqual(before, self.state())

    def test_v5_rehashed_foreign_assignment_cannot_rebind_handle(self):
        path, row = self.h.receipt()
        self.select_followup()
        record = sw.read_json(row['record_path'])
        record['binding']['orca_session_id'] = 'orca_session_id:foreign'
        self.h.write(Path(row['record_path']), record)
        self.h.write(path, dict(row, record_sha256=digest(record)))
        self.assert_refused('closeout_native_mismatch')
        before = self.state()
        self.assert_standalone_cli_refused('closeout_native_mismatch', [])
        with patch.object(sw, 'orca') as native:
            for key in self.f.inp['stop_keys']:
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'closeout_native_mismatch'):
                    sw.settle(self.f.config, 'example', key, self.f.output, 'unused', True)
        native.assert_not_called()
        self.assertEqual(before, self.state())

    def test_v6_injected_original_binding_refused_before_native(self):
        self.select_followup()
        path, row = self.h.receipt()
        record = sw.read_json(row['record_path'])
        record['binding'] = dict(record['assignment_provenance']['assignment'], orca_session_id='foreign')
        self.h.write(Path(row['record_path']), record)
        self.h.write(path, dict(row, record_sha256=digest(record)))
        self.assert_refused('closeout_native_mismatch')

    def test_v6_standalone_checks_original_again_before_release(self):
        f, h = self.f, self.h
        path, row = h.receipt()
        self.select_followup()
        ledger = Path(f.config['ledger'])
        before = ledger.read_bytes()

        def change_original(*args):
            record = sw.read_json(row['record_path'])
            record['binding']['orca_session_id'] = 'orca_session_id:foreign'
            h.write(Path(row['record_path']), record)
            h.write(path, dict(row, record_sha256=digest(record)))
            return f.official_snap(True)

        with patch.object(sw, 'orca', side_effect=change_original) as native:
            with self.assertRaisesRegex(ValueError, 'closeout_native_mismatch'):
                sw.settle(f.config, 'example', f.inp['stop_keys'][1], f.output, 'unused', True)
        self.assertEqual([c.args[2] for c in native.call_args_list], ['worker-show'])
        self.assertIsNone(sw.read_json(f.output / 'example.settle.json')['release_intent'])
        self.assertEqual(ledger.read_bytes(), before)

    def test_v5_standalone_cli_refuses_foreign_identity_and_model(self):
        f, h = self.f, self.h
        foreign, override = f.official_snap(True), f.official_snap(True)
        foreign['result']['dispatch']['processIncarnation'] = 'structured:foreign'
        override['result']['worker']['startOptions']['launch']['requested']['model'] = 'override'
        for case, live in (('incarnation', foreign), ('model', override)):
            with self.subTest(case=case):
                f.output = f.private / case
                h.write(h.native_reply, live)
                self.assert_standalone_cli_refused('settle_native_incarnation_mismatch', ['worker-show'])
                self.assertIsNone(sw.read_json(f.output / 'example.settle.json')['release_intent'])

    def test_v5_standalone_caller_cannot_override_assignment_or_defaults(self):
        f = self.f
        args = f.config, 'example', f.key, f.output, 'unused', True
        before = self.state()
        with patch.object(sw, 'orca') as native:
            with self.assertRaisesRegex(ValueError, 'settle_native_incarnation_mismatch'):
                sw.settle(*args, expected_incarnation='structured:foreign')
        native.assert_not_called()
        self.assertEqual(before, self.state())
        ledger = Path(f.config['ledger'])
        original = ledger.read_bytes()
        for field, value in (('processIncarnation', 'structured:foreign'), ('effort', 'high'), ('agent', 'other')):
            live = f.official_snap(True)
            if field == 'processIncarnation':
                live['result']['dispatch'][field] = value
            else:
                live['result']['worker']['startOptions']['launch']['requested'][field] = value
            with self.subTest(field=field), patch.object(sw, 'orca', return_value=live) as native:
                with self.assertRaisesRegex(ValueError, 'settle_native_incarnation_mismatch'):
                    sw.settle(*args)
                self.assertEqual([c.args[2] for c in native.call_args_list], ['worker-show'])
                self.assertIsNone(sw.read_json(f.output / 'example.settle.json')['release_intent'])
                self.assertEqual(ledger.read_bytes(), original)

    def test_v6_standalone_post_release_drift_keeps_intent_until_exact_exit(self):
        self.select_followup()
        f = self.f
        args = f.config, 'example', f.inp['stop_keys'][1], f.output, 'unused', True
        live, foreign = f.official_snap(True), f.official_snap()
        foreign['result']['dispatch']['processIncarnation'] = 'structured:foreign'
        ledger = Path(f.config['ledger'])
        original = ledger.read_bytes()
        release = dict(ok=True, result=dict(status='released'))
        with patch.object(sw, 'orca', side_effect=[live, release, foreign, live, f.official_snap()]) as native:
            with self.assertRaisesRegex(ValueError, 'settle_native_incarnation_mismatch'):
                sw.settle(*args)
            state = sw.read_json(f.output / 'example.settle.json')
            self.assertIsNotNone(state['release_intent'])
            self.assertIsNone(state['completed'])
            self.assertEqual(sw.settle(*args)['status'], 'release_already_requested')
            self.assertEqual(ledger.read_bytes(), original)
            self.assertEqual(sw.settle(*args)['status'], 'exited')
            self.assertTrue(sw.settle(*args)['replay'])
            self.h.write(f.output / 'example.before.json', foreign)
            with self.assertRaisesRegex(ValueError, 'settle_native_incarnation_mismatch'):
                sw.settle(*args)
        self.assertEqual([c.args[2] for c in native.call_args_list],
                         ['worker-show', 'worker-release', 'worker-show', 'worker-show', 'worker-show'])
        self.assertEqual(sw.read_json(ledger)['operations']['example']['state'], 'released')

    def test_v5_standalone_saved_exit_requires_exact_custody(self):
        f = self.f
        args = f.config, 'example', f.key, f.output, 'unused', True
        exit_show = f.official_snap()
        release = dict(ok=True, result=dict(status='released'))
        with patch.object(sw, 'orca', side_effect=[f.official_snap(True), release, exit_show]) as native:
            self.assertEqual(sw.settle(*args)['status'], 'exited')
            self.assertTrue(sw.settle(*args, expected_incarnation='structured:example')['replay'])
            self.assertFalse(sw.settle(*args)['fresh_observation'])
        self.assertEqual([c.args[2] for c in native.call_args_list], ['worker-show', 'worker-release', 'worker-show'])
        journal = f.output / 'example.settle.json'
        after = f.output / 'example.after.json'
        state = sw.read_json(journal)
        self.assertEqual(state['binding']['expected_incarnation'], 'structured:example')
        foreign = copy.deepcopy(exit_show)
        foreign['result']['dispatch']['processIncarnation'] = 'structured:foreign'
        override = copy.deepcopy(exit_show)
        override['result']['worker']['startOptions']['launch']['requested']['effort'] = 'high'
        with patch.object(sw, 'orca') as native:
            for snapshot in (foreign, override):
                self.h.write(after, snapshot)
                before = self.state()
                with self.assertRaisesRegex(ValueError, 'settle_native_incarnation_mismatch'):
                    sw.settle(*args)
                self.assertEqual(self.state(), before)
            self.assert_standalone_cli_refused('settle_native_incarnation_mismatch', [])
            self.h.write(after, exit_show)
            del state['binding']['expected_incarnation']
            self.h.write(journal, state)
            before = self.state()
            with self.assertRaisesRegex(ValueError, 'settle_journal_binding_or_shape'):
                sw.settle(*args)
            self.assertEqual(self.state(), before)
        native.assert_not_called()

    def test_v6_owner_root_config_quota_and_usage_drift(self):
        self.select_followup()
        h = self.h
        for actor_id, field, issue in (('sample-worker', 'provider', 'worker_response_owner_mismatch'),
                                       ('sample-coordinator', 'role', 'usage_forward_owner_mismatch')):
            actor = next(a for a in self.f.data()['actors'] if a['id'] == actor_id)
            with h.store.db:
                h.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id=?",
                                   (json.dumps(dict(actor, **{field: 'foreign'})), actor_id))
            self.assert_refused(issue)
            with h.store.db:
                h.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id=?", (json.dumps(actor), actor_id))
        raw = h.config_path.read_bytes()
        h.config_path.write_bytes(raw + b' ')
        self.assert_refused('usage_forward_config_changed')
        h.config_path.write_bytes(raw)
        limits = h.ledger['requests']['sample-request']
        limits['max_active_workers'] = 2
        h.write_ledger()
        self.assert_refused('usage_response_concurrency_one_required')
        limits['max_active_workers'] = 1
        h.write_ledger()
        with h.store.db:
            h.store.db.execute("DELETE FROM records WHERE kind='event' AND id=?", (h.receipt()[1]['event_id'],))
        self.assert_refused('usage_missing_from_database')

    def test_v5_mixed_family_and_overlapping_physical_usage_refused(self):
        legacy = fixtures.CompletionHookTests()
        self.addCleanup(legacy.doCleanups)
        legacy.setUp()
        legacy.payload['turn_id'] = 'other_turn'
        legacy.rows[1]['payload']['turn_id'] = legacy.rows[-1]['payload']['turn_id'] = 'other_turn'
        legacy.write_source()
        row = legacy.run_hook()
        event = next(e for e in legacy.data()['events'] if e['id'] == row['event_id'])
        usage = event['detail']['usage']
        self.assertEqual(usage['version'], 1)
        # Simulate a conflicting restored DB row for this dispatch, then another
        # dispatch claiming the same physical span in this provider session.
        for dispatch, issue in (('ctx_example', 'Dispatch already'), ('ctx_other', 'Usage intervals overlap')):
            usage.update(actor_id=dispatch, dispatch_id=dispatch)
            with self.h.store.db:
                self.h.store.db.execute("INSERT OR REPLACE INTO records(kind,id,request_id,body) VALUES('event',?,?,?)",
                                        (event['id'], event['request_id'], json.dumps(event)))
            self.assert_refused(issue)

    def test_v5_does_not_enable_profile_or_batch(self):
        self.f.inp['mode'] = 'batch'
        self.assert_refused('closeout_unsupported_mode')
        self.f.inp['mode'] = 'ordinary_required'
        self.f.operation['plan']['model'] = 'foreign'
        self.f.write_ledger()
        self.assert_refused('closeout_unsupported_plan')

    def test_v5_snapshot_drift_after_show_blocks_release_intent(self):
        f = self.f
        snapshot_path = Path(self.h.receipt()[1]['worker_snapshot_evidence']['path'])
        def change_snapshot(*args):
            snapshot_path.write_bytes(snapshot_path.read_bytes() + b' ')
            return f.official_snap(True)
        with patch.object(sw, 'orca', side_effect=change_snapshot) as native:
            with self.assertRaisesRegex(ValueError, 'usage_response_acquisition_changed'):
                sw.settle(f.config, 'example', f.key, f.output, 'unused', True)
        self.assertEqual([c.args[2] for c in native.call_args_list], ['worker-show'])
        self.assertIsNone(sw.read_json(f.output / 'example.settle.json')['release_intent'])
        self.assertEqual(sw.read_json(f.config['ledger'])['operations']['example']['state'], 'bound')

    def test_v6_unknown_release_keeps_pending_until_exact_exit(self):
        self.select_followup()
        f = self.f
        live = f.official_snap(True)
        before = self.h.saved_state()
        with patch.object(sw, 'orca', side_effect=[live, subprocess.TimeoutExpired('synthetic', 1),
                                                   live, f.official_snap()]) as native:
            with self.assertRaises(subprocess.TimeoutExpired):
                f.close(True)
            pending = f.close(True)
            self.assertEqual((pending['status'], pending['settlement_status']), ('pending', 'release_already_requested'))
            self.assertFalse(pending['workflow_complete'])
            self.assertNotIn(f.r['id'], f.c._read()['receipts'])
            self.assertEqual(f.close(True)['status'], 'completed')
            self.assertEqual(f.close(True)['status'], 'historical')
        self.assertEqual([call.args[2] for call in native.call_args_list],
                         ['worker-show', 'worker-release', 'worker-show', 'worker-show'])
        self.assertEqual(self.h.saved_state(), before)


if __name__ == '__main__': unittest.main()
