import copy
from contextlib import redirect_stderr
import io
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import dispatch_guard as dg
import finish_worker as fw
import harness_policy as hp
import workspace_cleanup as wc
from test_lifecycle import snapshot


def plan(project,**changes):
    value=dict(action='start',project=str(project),worktree='current',agent='codex',model=None,effort=None,
               spec_digest='example',writes=[],depends_on=[],previous=None,subject='test')
    value.update(changes)
    return value


def receipt(number=1):
    return {'ok':True,'result':{'taskId':'task_'+str(number),'dispatchId':'ctx_'+str(number),'runId':'run_example','state':'ready'}}


def reserve_race(directory,project,number,gate,output):
    ledger=dg.Ledger(directory,project,'coordinator_example')
    gate.wait(5)
    try:
        ledger.reserve('request_example','op_'+str(number),plan(project),{'max_active_workers':1,'max_dispatches_per_request':4})
        output.put('reserved')
    except (ValueError,OSError):output.put('stopped')


def shared_admission_race(directory, project, number, access, limits, gate, output):
    """Separate OS processes, synthetic ledger and fake native invocation only."""
    calls = 0
    def fake_native(*args):
        nonlocal calls
        calls += 1
        return receipt(number), 0
    ledger = dg.Ledger(directory, project, 'coordinator_example')
    gate.wait(5)
    result = 'lock_contention'
    with patch.object(dg, 'invoke', side_effect=fake_native):
        for _ in range(40):
            try:
                dg.launch(ledger, 'request_example', 'race_' + str(number), plan(project, **access),
                          'Synthetic only', limits, '/never-executed')
                result = 'reserved'
                break
            except ValueError as error:
                result = str(error)
                if result != 'lifecycle_already_running': break
                # Same operation only; a failed capture replays without invoking.
                time.sleep(.01)
    output.put((result, calls))


class ForwardGuardTests(unittest.TestCase):
    def setUp(self):
        from test_completion_hook import CompletionHookTests
        self.f=CompletionHookTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.f.opt_forward()
        self.ledger=dg.Ledger(self.f.private,self.f.project,'coordinator_example')
        self.f.ledger['operations']={};self.f.write_ledger()
        self.plan=plan(self.f.project,usage_collection=self.f.plan['usage_collection'])
        import completion_hook as hook
        self.plan=hook.prepare_forward_collection(self.ledger,'sample-request','example',self.plan,str(self.f.config_path))
        self.limits=dict(max_active_workers=1,max_dispatches_per_request=4)

    def launch(self, **kw):
        return dg.launch(self.ledger,'sample-request','example',self.plan,'synthetic',self.limits,'/never-native',
                         completion_hook_config=str(self.f.config_path),**kw)

    def test_forward_success_replay_and_no_retrofit(self):
        import completion_hook as hook
        with patch.object(dg,'invoke',return_value=(receipt(),0)) as native:
            self.assertFalse(self.launch()['replay']);self.assertTrue(self.launch()['replay']);self.assertEqual(native.call_count,1)
        with self.assertRaisesRegex(ValueError,'usage_forward_new_operation_required'):
            hook.prepare_forward_collection(self.ledger,'sample-request','example',self.plan,str(self.f.config_path))

    def test_forward_callback_drift_zero_calls_retains_custody(self):
        def mutate():
            self.f.config['ignored_session_ids']=[];self.f.save(self.f.config_path,self.f.config)
        with patch.object(dg,'invoke') as native:
            with self.assertRaisesRegex(ValueError,'usage_forward_config_changed'):self.launch(before_invoke=mutate)
            native.assert_not_called()
        op=self.ledger.read()['operations']['example'];self.assertEqual(op['state'],'launching')

    def test_forward_preflight_owner_and_config_denial(self):
        for field,value in [('actor_id','missing'),('role','frontend')]:
            bad=copy.deepcopy(self.plan);bad['usage_collection'][field]=value
            with patch.object(dg,'invoke') as native,self.assertRaises(ValueError):
                dg.launch(self.ledger,'sample-request','example',bad,'synthetic',self.limits,'/never',
                          completion_hook_config=str(self.f.config_path))
            native.assert_not_called();self.assertEqual(self.ledger.read()['operations'],{})

    def test_forward_actual_cli_preflight_and_fake_native(self):
        fake=self.f.private/'fake-native';calls=self.f.private/'calls'
        fake.write_text('#!'+sys.executable+'\nfrom pathlib import Path\nimport json\nPath('+repr(str(calls))+').write_text("called")\nprint('+repr(json.dumps(receipt()))+')\n')
        fake.chmod(0o700);spec=self.f.private/'spec';spec.write_text('Synthetic only')
        args=[sys.executable,dg.__file__,'--project',str(self.f.project),'--directory',str(self.f.private),
              '--orca-cli',str(fake),'start','--request-id','sample-request','--operation-id','cli',
              '--spec-file',str(spec),'--max-active-workers','1','--max-dispatches-per-request','4',
              '--usage-role','backend','--usage-actor-id','sample-backend','--usage-task-title','Synthetic',
              '--usage-forward-scope','operation','--completion-hook-config',str(self.f.config_path)]
        env=dict(os.environ,ORCA_AGENT_SESSION_ID='coordinator_example')
        result=subprocess.run(args,capture_output=True,text=True,env=env,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr);self.assertTrue(calls.exists())
        calls.unlink();result=subprocess.run(args,capture_output=True,text=True,env=env,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr);self.assertFalse(calls.exists())


class AutomaticGuardTests(unittest.TestCase):
    def setUp(self):
        from test_completion_hook import WorkerResponseHookTests
        self.h=WorkerResponseHookTests();self.h.setUp();self.addCleanup(self.h.doCleanups)
        self.h.automatic_mode()
        self.ledger=dg.Ledger(self.h.f.private,self.h.f.project,'coordinator_example')
        self.plan=plan(self.h.f.project,**{k:v for k,v in self.h.f.operation['plan'].items() if k!='project'})
        self.h.ledger['operations']={};self.h.write_ledger()
        self.limits=dict(max_active_workers=1,max_dispatches_per_request=6)

    def launch(self,**extra):
        return dg.launch(self.ledger,'sample-request','example',self.plan,'Synthetic only',self.limits,self.h.native,
            completion_hook_config=str(self.h.config_path),**extra)

    def calls(self):return [json.loads(line) for line in self.h.native_calls.read_text().splitlines()] if self.h.native_calls.exists() else []

    def test_actual_native_acquisition_and_exact_replay_never_resubmits(self):
        import completion_hook as hook
        result=self.launch();self.assertEqual(result['usage_response_readiness'],'acquired')
        acquired=hook.acquired_response(self.h.config_now(),'example',self.ledger.read()['operations']['example'])
        self.assertEqual(Path(acquired['path']).read_bytes(),self.h.native_raw)
        self.assertEqual([call[:2] for call in self.calls()],[['orchestration','worker-start'],['orchestration','worker-show']])
        self.assertEqual(self.calls()[1][2:],['--dispatch','ctx_example','--full','--environment','local','--json'])
        before=self.ledger.path.read_bytes();self.assertTrue(self.launch()['replay']);self.assertEqual(self.ledger.path.read_bytes(),before)
        self.assertEqual(len(self.calls()),2)
        self.assertEqual(self.ledger.refresh('example',self.h.native)['state'],'released')

    def test_real_stop_before_binding_is_caught_up_once_after_capture(self):
        import completion_hook as hook
        def stop():
            result=hook.collect(self.h.config_now(),self.h.payload,attempts=1,delay=0)
            self.assertEqual((result['status'],result['issue']),('waiting','waiting_native_binding'))
        result=self.launch(before_invoke=stop)
        self.assertEqual(result['usage_response_readiness'],'acquired')
        self.assertEqual([e['detail']['usage']['version'] for e in self.h.usage()],[5])
        self.assertEqual(len(self.calls()),2)

    def test_capture_failure_preserves_bound_receipt_and_explicit_refresh_retry(self):
        import completion_hook as hook
        self.h.native_reply.write_text('{"ok":false}')
        result=self.launch()
        self.assertEqual((result['state'],result['returncode'],result['task_id']),('bound',0,'task_example'))
        self.assertEqual(result['usage_response_readiness'],'unavailable')
        original=self.ledger.read()['operations']['example'];self.assertEqual(original['receipt'],self.h.f.operation['receipt'])
        with self.assertRaises(FileNotFoundError):self.launch()
        self.assertEqual(len(self.calls()),2)
        self.h.native_reply.write_bytes(self.h.native_raw)
        refreshed=self.ledger.refresh('example',self.h.native)
        self.assertEqual(refreshed['state'],'released')
        self.assertEqual(sum(call[:2]==['orchestration','worker-start'] for call in self.calls()),1)
        acquired=hook.acquired_response(self.h.config_now(),'example',self.ledger.read()['operations']['example'])
        self.assertTrue(Path(acquired['path']).exists())

    def test_unknown_and_denied_outcome_make_no_snapshot_call(self):
        for native,code,state in [({'error':{'code':'unknown'}},None,'unknown'),
                ({'ok':False,'error':{'code':'runtime_access_denied'}},1,'not_started')]:
            with self.subTest(state=state):
                self.h.ledger['operations']={};self.h.write_ledger()
                with patch.object(dg,'invoke',return_value=(native,code)),patch.object(dg,'response_stdout') as raw:
                    result=self.launch();self.assertEqual(result['state'],state)
                    with self.assertRaises(ValueError):self.ledger.refresh('example',self.h.native)
                    raw.assert_not_called()
                self.assertFalse(self.calls())

    def test_orphan_raw_adoption_requires_prior_intent_and_attempt(self):
        import completion_hook as hook
        self.launch()
        op=self.ledger.read()['operations']['example'];base=hook.response_paths(self.h.config_now(),'example',op)
        acquired=Path(str(base)+'.acquired.json');acquired.unlink()
        calls=len(self.calls());row=dg.acquire_response(self.ledger,'example',self.h.native,retry=True)
        self.assertEqual(row['sha256'],hashlib.sha256(self.h.native_raw).hexdigest())
        self.assertEqual(len(self.calls()),calls)
        acquired.unlink();Path(str(base)+'.acquiring.json').unlink()
        with self.assertRaisesRegex(ValueError,'orphan_without_intent'):dg.acquire_response(self.ledger,'example',self.h.native,retry=True)
        self.assertEqual(len(self.calls()),calls)

    def test_interrupted_acquiring_intent_recovers_without_duplicate_submission(self):
        import completion_hook as hook
        original=hook.immutable_json
        def crash(path,value,project,maximum=8*1024*1024):
            result=original(path,value,project,maximum)
            if str(path).endswith('.acquiring.json'):raise RuntimeError('intent interruption')
            return result
        with patch.object(hook,'immutable_json',side_effect=crash):
            with self.assertRaises(RuntimeError):self.launch()
        self.assertEqual(self.ledger.read()['operations']['example']['state'],'bound')
        self.assertEqual(self.ledger.refresh('example',self.h.native)['state'],'released')
        self.assertEqual(sum(c[:2]==['orchestration','worker-start'] for c in self.calls()),1)

    def test_interrupted_partial_raw_is_preserved_and_never_repaired(self):
        import completion_hook as hook
        original=hook.immutable_bytes
        def crash(path,raw,project):
            if str(path).endswith('.raw.json'):
                original(path,raw[:10],project);raise RuntimeError('raw interruption')
            return original(path,raw,project)
        with patch.object(hook,'immutable_bytes',side_effect=crash):
            with self.assertRaises(RuntimeError):self.launch()
        op=self.ledger.read()['operations']['example'];base=hook.response_paths(self.h.config_now(),'example',op)
        raw=Path(str(base)+'.raw.json');before=(raw.read_bytes(),raw.stat().st_ino)
        calls=len(self.calls());result=self.ledger.refresh('example',self.h.native)
        self.assertEqual((result['state'],result['usage_response_readiness']),('released','unavailable'))
        self.assertEqual((raw.read_bytes(),raw.stat().st_ino),before);self.assertEqual(len(self.calls()),calls+1)
        self.assertFalse(Path(str(base)+'.acquired.json').exists())

    def test_attempt_budget_and_before_invoke_selection_change(self):
        self.h.native_reply.write_text('not-json')
        self.launch();dg.response_readiness(self.ledger,'example',self.h.native,retry=True)
        count=len(self.calls());dg.response_readiness(self.ledger,'example',self.h.native,retry=True);self.assertEqual(len(self.calls()),count)
        self.assertEqual(count,3) # One submission and exactly two acquisitions.
        self.h.ledger['operations']={};self.h.write_ledger()
        def mutate():
            data=self.ledger.read();data['operations']['example']['plan']['usage_response']['root_actor_id']='foreign';self.ledger.write(data)
        with patch.object(dg,'invoke') as invoke:
            with self.assertRaises(ValueError):self.launch(before_invoke=mutate)
            invoke.assert_not_called()

    def test_cli_selected_output_success_return_formula_and_private_errors(self):
        spec=self.h.f.private/'spec.txt';spec.write_text('Synthetic only')
        args=[sys.executable,dg.__file__,'--project',str(self.h.f.project),'--directory',str(self.h.f.private),
            '--orca-cli',str(self.h.native),'start','--request-id','sample-request','--operation-id','example',
            '--spec-file',str(spec),'--max-active-workers','1','--max-dispatches-per-request','6',
            '--usage-role','backend','--usage-actor-id','sample-worker','--usage-task-title','Synthetic usage',
            '--usage-forward-scope','operation','--completion-hook-config',str(self.h.config_path),
            '--usage-accounting-source','token_usage_record']
        self.h.native_reply.write_text('{}')
        result=subprocess.run(args,capture_output=True,text=True,env=dict(os.environ,ORCA_AGENT_SESSION_ID='coordinator_example'),timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
        lines=[json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual((lines[0]['state'],lines[0]['usage_response_readiness']),('bound','unavailable'))
        self.assertEqual(lines[1],self.h.f.operation['receipt'])
        for option in ('--usage-accounting-source','--usage-accounting','--usage-a','--usa'):
            for extra in ([option,'PRIVATE_VALUE'],[option+'=PRIVATE_VALUE']):
                result=subprocess.run([sys.executable,dg.__file__,'start',*extra],capture_output=True,text=True,timeout=10)
                code='usage_forward' if option=='--usa' else 'usage_response'
                self.assertEqual((result.returncode,result.stdout,result.stderr),(2,'','Delegation stopped: '+code+'_invalid_arguments\n'))

    def test_owned_acquisition_child_output_cap_and_deadline_are_reaped(self):
        script=self.h.f.private/'bounded-native'
        original=subprocess.Popen;children=[]
        def child(*args,**kwargs):
            result=original(*args,**kwargs);children.append(result);return result
        for body,reason in [('import sys\nsys.stderr.buffer.write(b"x"*(8*1024*1024+1))\n','capture_limit'),
                            ('import time\ntime.sleep(30)\n','capture_timeout')]:
            script.write_text('#!'+sys.executable+'\n'+body);script.chmod(0o700)
            with self.subTest(reason=reason),patch.object(dg.subprocess,'Popen',side_effect=child):
                with self.assertRaisesRegex(ValueError,reason):dg.response_stdout([str(script)],str(self.h.f.project))
            self.assertIsNotNone(children[-1].poll())

    def test_selected_technical_launch_uses_original_admission(self):
        import completion_hook as hook
        from test_development_design import TechnicalDesignTests
        from trace_store import Store,load_bundle
        technical=TechnicalDesignTests();technical.setUp();self.addCleanup(technical.doCleanups)
        view=technical.approved();_,ledger,n,selected,limits=technical.actual_plan(view)
        private=technical.root/'private';store=Store(private/'trace.sqlite3');self.addCleanup(store.close)
        bundle=load_bundle(Path(__file__).parent/'fixtures/traces/sample.json')
        bundle['requests'][0]['id']='request-example'
        for actor in bundle['actors']:actor['request_id']='request-example'
        bundle['actors'][1].update(id=n['usage_actor_id'],role='backend',provider='codex')
        bundle['events']=[];store.import_bundle(bundle)
        cfg=dict(version=1,project=str(technical.project),ledger=str(ledger.path),directory=str(private/'hooks'),
            trace_db=str(private/'trace.sqlite3'),coordinator='coordinator-example')
        config_path=private/'hook.json';config_path.write_text(json.dumps(cfg));config_path.chmod(0o600)
        selected=hook.prepare_forward_collection(ledger,'request-example',n['guard_operation_id'],selected,str(config_path))
        selected['usage_response']=dict(version=1,accounting_source='token_usage_record',root_actor_id='sample-coordinator')
        result=dg.launch(ledger,'request-example',n['guard_operation_id'],selected,'synthetic',limits,self.h.native,
            completion_hook_config=str(config_path))
        self.assertEqual((result['state'],result['usage_response_readiness']),('bound','acquired'))
        self.assertEqual(ledger.read()['operations'][n['guard_operation_id']]['plan']['technical_launch'],selected['technical_launch'])

    def test_selected_unsupported_combinations_refuse_before_reservation(self):
        import completion_hook as hook
        for extra in (dict(action='followup'),dict(action='retry'),dict(model='chosen'),dict(effort='high'),
                dict(worktree='other'),dict(development_profile={}),dict(dispatch_brief={}),
                dict(access_mode=dg.SHARED_READ,reads=[]),dict(routing_choice={})):
            with self.subTest(extra=extra),patch.object(dg,'invoke') as native:
                with self.assertRaises(ValueError):
                    dg.launch(self.ledger,'sample-request','example',dict(self.plan,**extra),'Synthetic only',
                        self.limits,self.h.native,completion_hook_config=str(self.h.config_path))
                native.assert_not_called();self.assertEqual(self.ledger.read()['operations'],{})
        with self.assertRaises(ValueError):
            dg.launch(self.ledger,'sample-request','example',self.plan,'Synthetic only',dict(self.limits,max_active_workers=2),
                self.h.native,completion_hook_config=str(self.h.config_path))


class BriefParserTests(unittest.TestCase):
    def test_forward_private_actual_cli_prefix_matrix(self):
        for flag in ('--usage-forward-scope','--completion-hook-config'):
            for size in range(3,len(flag)+1):
                for equals in (False,True):
                    option=flag[:size]
                    extra=[option+'=PRIVATE_SENTINEL'] if equals else [option,'PRIVATE_SENTINEL']
                    result=subprocess.run([sys.executable,dg.__file__,*self.base(),*extra,'--unknown','PRIVATE_SENTINEL'],
                                          capture_output=True,text=True,timeout=10)
                    self.assertEqual(result.returncode,2)
                    self.assertEqual(result.stderr,'Delegation stopped: usage_forward_invalid_arguments\n')
                    self.assertEqual(result.stdout,'')

    def base(self):
        return ['--project', '/PRIVATE_SENTINEL_PROJECT', '--directory', '/PRIVATE_SENTINEL_LEDGER',
                'start', '--request-id', 'synthetic', '--operation-id', 'synthetic',
                '--spec-file', '/PRIVATE_SENTINEL_TASK']

    def private_cases(self):
        # Every possible non-bare long-option prefix, both split and equals forms.
        for size in range(3, len('--dispatch-brief') + 1):
            option = '--dispatch-brief'[:size]
            for equals in (False, True):
                selected = [option + '=/PRIVATE_SENTINEL_MANIFEST'] if equals else [option, '/PRIVATE_SENTINEL_MANIFEST']
                yield self.base() + selected + ['--unknown-private', 'PRIVATE_SENTINEL_VALUE']
                yield self.base() + [option]  # missing value, or ambiguous option
                yield self.base() + selected + ['--max-active-workers', 'PRIVATE_SENTINEL_VALUE']
        yield self.base() + ['--dispatch-brief=/PRIVATE_SENTINEL_MANIFEST', '--dispatch-brief-extra', 'PRIVATE_SENTINEL_VALUE']
        yield ['--project', '/PRIVATE_SENTINEL_PROJECT', '--directory', '/PRIVATE_SENTINEL_LEDGER',
               'start', '--dispatch-brie=/PRIVATE_SENTINEL_MANIFEST']  # missing required arguments

    def test_private_parser_errors_precede_ledger_and_native(self):
        for argv in self.private_cases():
            with self.subTest(argv=argv), patch.object(dg, 'Ledger') as ledger, patch.object(dg, 'invoke') as native:
                stderr = io.StringIO()
                with redirect_stderr(stderr), self.assertRaises(SystemExit) as error:
                    dg.main(argv)
                self.assertEqual(error.exception.code, 2)
                self.assertEqual(stderr.getvalue(), 'Delegation stopped: brief_invalid_arguments\n')
                ledger.assert_not_called(); native.assert_not_called()

    def test_actual_cli_private_error_matrix(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory).resolve() / 'never-created-ledger'
            for argv in self.private_cases():
                argv = list(argv); argv[argv.index('--directory') + 1] = str(ledger)
                with self.subTest(argv=argv):
                    r = subprocess.run([sys.executable, '-B', str(Path(dg.__file__).resolve()), *argv],
                                       capture_output=True, text=True)
                    self.assertEqual(r.returncode, 2)
                    self.assertEqual(r.stdout, '')
                    self.assertEqual(r.stderr, 'Delegation stopped: brief_invalid_arguments\n')
                    self.assertFalse(ledger.exists())

    def test_legacy_no_brief_valid_abbreviation_and_errors_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve(); project = root / 'project'; project.mkdir()
            base = [sys.executable, '-B', str(Path(dg.__file__).resolve()), '--proj', str(project),
                    '--directory', str(root / 'ledger')]
            env = dict(os.environ, ORCA_AGENT_SESSION_ID='synthetic')
            r = subprocess.run(base + ['status'], capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)['operations'], {})
            self.assertEqual(r.stderr, '')
            r = subprocess.run(base + ['status', '--unknown-legacy', 'LEGACY_VALUE'],
                               capture_output=True, text=True, env=env)
            self.assertEqual(r.returncode, 2)
            self.assertIn('LEGACY_VALUE', r.stderr)
            self.assertNotIn('brief_invalid_arguments', r.stderr)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.project=Path(self.temp.name).resolve()

    def test_default_cleanup_y_and_unset_limits(self):
        p=hp.load(self.project)
        self.assertEqual(p['auto_cleanup'],'Y')
        self.assertEqual(p['limits'],{'max_active_workers':None,'max_dispatches_per_request':None})

    def test_project_then_explicit_then_cli_precedence(self):
        (self.project/'.ai-workflow-harness.json').write_text(json.dumps({'auto_cleanup':'N','limits':{'max_active_workers':3}}))
        local=self.project/'explicit.json';local.write_text(json.dumps({'auto_cleanup':'Y','limits':{'max_dispatches_per_request':8}}))
        p=hp.load(self.project,local,'N',{'max_active_workers':4})
        self.assertEqual(p['auto_cleanup'],'N')
        self.assertEqual(p['limits'],{'max_active_workers':4,'max_dispatches_per_request':8})

    def test_invalid_policy_cannot_silently_enable_cleanup_or_unlimit(self):
        for value in ({'auto_cleanup':True},{'auto_cleanup':'yes'},{'unknown':1},{'limits':{'max_active_workers':True}},
                      {'limits':{'max_active_workers':0}},{'limits':{'max_disptaches':3}},{'version':True}):
            with self.subTest(value=value),self.assertRaises(ValueError):hp.validate(value)

    def test_missing_explicit_file_and_symlink_fail(self):
        with self.assertRaises(ValueError):hp.load(self.project,self.project/'missing')
        (self.project/'.ai-workflow-harness.json').symlink_to(self.project/'missing')
        with self.assertRaises(ValueError):hp.load(self.project)

    def test_missing_or_file_policy_project_never_defaults_to_y(self):
        (self.project/'.ai-workflow-harness.json').write_text('{"auto_cleanup":"N"}')
        file=self.project/'not-a-directory';file.write_text('fixture')
        for target in (self.project/'projet',file):
            with self.subTest(target=target),patch.object(wc,'apply') as apply:
                self.assertEqual(wc.main(['apply','--plan','preauthorized.json','--policy-project',str(target),'--orca-cli','unused']),2)
                apply.assert_not_called()
            with self.assertRaisesRegex(ValueError,'project_not_directory'):hp.load(target,auto_cleanup='Y')

    def test_finish_n_records_but_never_reads_or_applies_plan(self):
        args=['--project',str(self.project),'--session-file','example','--session-id','session_example',
              '--task-id','task_example','--dispatch-id','ctx_example','--directory',str(self.project/'records'),
              '--auto-cleanup','N','--cleanup-plan','nonexistent','--orca-cli','example']
        with patch.object(fw,'finish',return_value={'replay':False,'verification':'pass'}) as finish,patch.object(wc,'apply') as apply:
            self.assertEqual(fw.main(args),0)
            finish.assert_called_once();apply.assert_not_called()

    def test_cleanup_apply_n_does_not_touch_missing_plan(self):
        with patch.object(wc,'apply') as apply:
            self.assertEqual(wc.main(['apply','--plan','missing','--policy-project',str(self.project),'--auto-cleanup','N']),0)
            apply.assert_not_called()


class GuardTests(unittest.TestCase):
    def test_brief_recheck_does_not_bypass_existing_before_invoke(self):
        with patch('dispatch_brief.revalidate') as check, patch.object(dg, 'invoke', return_value=(receipt(), 0)):
            callback = unittest.mock.Mock()
            brief = {'context': {'project': str(self.project), 'consumer': 'coordinator_example',
                                'request_id': 'request_example', 'operation_id': 'brief_op',
                                'role': 'backend', 'actor_id': 'backend-1'}}
            dg.launch(self.ledger, 'request_example', 'brief_op',
                      plan(self.project, dispatch_brief=brief, spec_digest=dg.digest('prepared'),
                           usage_collection={'role': 'backend', 'actor_id': 'backend-1', 'task_title': 'Fixture'}),
                      'prepared', self.limits, 'unused', before_invoke=callback)
            self.assertEqual(check.call_count, 2)
            callback.assert_called_once()

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.project=self.root/'project';self.project.mkdir()
        self.directory=self.root/'private'
        self.ledger=dg.Ledger(self.directory,self.project,'coordinator_example')
        self.limits={'max_active_workers':2,'max_dispatches_per_request':4}

    def launch(self,operation='op_1',request='request_example',**changes):
        return dg.launch(self.ledger,request,operation,plan(self.project,**changes),'task',self.limits,'example')

    def release(self,operation='op_1',outcome='succeeded'):
        op=self.ledger.read()['operations'][operation]
        s=snapshot();s['result']['dispatch'].update(id=op['dispatch_id'],taskId=op['task_id'])
        s['result']['worker'].update(dispatchId=op['dispatch_id'],state=outcome)
        with patch.object(dg,'orca',return_value=s):return self.ledger.refresh(operation,'example')

    def test_caps_1_2_3_before_any_extra_native_call(self):
        for cap in (1,2,3):
            self.ledger=dg.Ledger(self.root/('private'+str(cap)),self.project,'coordinator_example')
            self.limits['max_active_workers']=cap
            with patch.object(dg,'invoke',side_effect=[(receipt(i),0) for i in range(cap)]) as invoke:
                for i in range(cap):self.launch('op_'+str(i))
                with self.assertRaisesRegex(dg.LimitReached,'max_active'):self.launch('extra')
                self.assertEqual(invoke.call_count,cap)

    def test_total_cap_survives_release_and_restart(self):
        self.limits['max_dispatches_per_request']=1
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        self.release();self.ledger=dg.Ledger(self.directory,self.project,'coordinator_example')
        with patch.object(dg,'invoke') as invoke,self.assertRaisesRegex(dg.LimitReached,'max_dispatches'):
            self.launch('op_2')
        invoke.assert_not_called()

    def test_identical_operation_is_replay_binding_and_limits_changes_rejected(self):
        with patch.object(dg,'invoke',return_value=(receipt(),0)) as invoke:
            self.launch();self.assertTrue(self.launch()['replay']);self.assertEqual(invoke.call_count,1)
        with self.assertRaisesRegex(ValueError,'binding_conflict'):self.launch(spec_digest='changed')
        self.limits['max_active_workers']=3
        with self.assertRaisesRegex(ValueError,'limits_changed'):self.launch('op_2')

    def test_timeout_unknown_and_lost_receipt_do_not_retry_or_free(self):
        self.limits['max_active_workers']=1
        with patch.object(dg,'invoke',side_effect=subprocess.TimeoutExpired('example',1)) as invoke:
            self.assertEqual(self.launch()['state'],'unknown')
            self.assertTrue(self.launch()['replay']);self.assertEqual(invoke.call_count,1)
        with self.assertRaises(dg.LimitReached):self.launch('op_2')
        with self.assertRaisesRegex(ValueError,'receipt_inspection'):self.ledger.refresh('op_1','example')

    def test_crash_after_reservation_keeps_slot(self):
        self.ledger.reserve('request_example','op_1',plan(self.project),self.limits)
        with patch.object(dg,'invoke') as invoke:
            self.assertEqual(self.launch()['state'],'launching');invoke.assert_not_called()

    def test_exact_sandbox_denial_can_repeat_same_operation_without_double_count(self):
        with patch.object(dg,'invoke',side_effect=[({'ok':False,'error':{'code':'runtime_access_denied'}},1),(receipt(),0)]) as invoke:
            self.assertEqual(self.launch()['state'],'not_started')
            self.assertEqual(self.launch()['state'],'bound')
        self.assertEqual(invoke.call_count,2)
        self.assertEqual(len(self.ledger.read()['operations']),1)

    def test_conflicting_denial_receipts_never_allow_second_native_call(self):
        values=[(dict(receipt(),error={'code':'runtime_access_denied'}),0),
                ({'ok':False,'error':{'code':'runtime_access_denied'}},0),
                ({'ok':False,'result':receipt()['result'],'error':{'code':'runtime_access_denied'}},1),
                ({'ok':True,'error':{'code':'runtime_access_denied'}},1)]
        for i,(value,code) in enumerate(values):
            self.ledger=dg.Ledger(self.root/('case'+str(i)),self.project,'coordinator_example')
            with patch.object(dg,'invoke',return_value=(value,code)) as invoke:
                self.assertEqual(self.launch()['state'],'unknown')
                self.assertTrue(self.launch()['replay']);self.assertEqual(invoke.call_count,1)

    def test_legacy_inconsistent_not_started_is_not_retried(self):
        self.ledger.reserve('request_example','op_1',plan(self.project),self.limits)
        data=self.ledger.read();data['operations']['op_1'].update(state='not_started',receipt=receipt(),returncode=0)
        self.ledger.write(data)
        with patch.object(dg,'invoke') as invoke:
            self.assertEqual(self.launch()['state'],'unknown');invoke.assert_not_called()

    def test_waits_and_completed_live_remain_active(self):
        self.limits['max_active_workers']=1
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        for observation in ({'exactWorker':True,'status':'running','agentWait':{'kind':'approval'}},{'exactWorker':True,'status':'idle'},{}):
            s=snapshot();s['result']['dispatch'].update(id='ctx_1',taskId='task_1');s['result']['worker']['dispatchId']='ctx_1';s['result']['observation']=observation
            with patch.object(dg,'orca',return_value=s):self.assertEqual(self.ledger.refresh('op_1','example')['state'],'bound')
            with self.assertRaises(dg.LimitReached):self.launch('op_2')

    def test_foreign_worker_cannot_release_slot(self):
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        with patch.object(dg,'orca',return_value=snapshot()),self.assertRaisesRegex(ValueError,'identity_mismatch'):
            self.ledger.refresh('op_1','example')
        self.assertEqual(self.ledger.read()['operations']['op_1']['state'],'bound')

    def test_same_file_owner_then_dependency_release_allows_independent_work(self):
        path=str(self.project/'shared')
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch(writes=[path])
        with self.assertRaisesRegex(dg.LimitReached,'write_scope'):self.launch('op_2',writes=[path+'/child'])
        with self.assertRaisesRegex(dg.LimitReached,'dependency'):self.launch('op_2',depends_on=['op_1'])
        self.release()
        with patch.object(dg,'invoke',return_value=(receipt(2),0)):self.launch('op_2',depends_on=['op_1'],writes=[path])

    def test_failed_dependency_not_treated_as_ready(self):
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        self.release(outcome='failed')
        with self.assertRaisesRegex(dg.LimitReached,'dependency'):self.launch('op_2',depends_on=['op_1'])

    def test_followup_and_retry_consume_new_budget_after_exit(self):
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        self.release(outcome='failed')
        retried=receipt(2);retried['result']['taskId']='task_1'
        with patch.object(dg,'invoke',return_value=(retried,0)):
            self.launch('op_2',action='retry',previous='op_1',previous_dispatch='ctx_1',previous_task='task_1',previous_run='run_example')
        self.release('op_2')
        with patch.object(dg,'invoke',return_value=(receipt(3),0)):
            self.launch('op_3',action='followup',previous='op_2',previous_dispatch='ctx_2')
        self.assertEqual(len(self.ledger.read()['operations']),3)

    def test_cancelled_retry_requires_exact_exit_and_preserves_same_task(self):
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        retry=dict(action='retry',previous='op_1',previous_dispatch='ctx_1',previous_task='task_1',previous_run='run_example')
        with patch.object(dg,'invoke') as invoke,self.assertRaisesRegex(dg.LimitReached,'predecessor_exit'):
            self.launch('op_2',**retry)
        invoke.assert_not_called()
        self.release(outcome='cancelled')
        value=receipt(2);value['result']['taskId']='task_1'
        with patch.object(dg,'invoke',return_value=(value,0)):
            result=self.launch('op_2',**retry)
        self.assertEqual(result['task_id'],'task_1');self.assertEqual(result['dispatch_id'],'ctx_2')
        self.assertEqual(len(self.ledger.read()['operations']),2)

    def test_retry_wrong_task_or_run_receipt_stays_unknown_and_cannot_relaunch(self):
        for field,value in [('taskId','another_task'),('runId','another_run')]:
            with self.subTest(field=field):
                self.ledger=dg.Ledger(self.root/field,self.project,'coordinator_example')
                with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
                self.release(outcome='cancelled')
                wrong=receipt(2);wrong['result']['taskId']='task_1';wrong['result'][field]=value
                retry=dict(action='retry',previous='op_1',previous_dispatch='ctx_1',previous_task='task_1',previous_run='run_example')
                with patch.object(dg,'invoke',return_value=(wrong,0)),self.assertRaisesRegex(ValueError,'retry_native_binding_mismatch'):
                    self.launch('op_2',**retry)
                old=self.ledger.read()['operations']['op_2'];self.assertEqual(old['state'],'unknown');self.assertIsNone(old['task_id'])
                with patch.object(dg,'invoke') as invoke:
                    result=self.launch('op_2',**retry)
                self.assertTrue(result['replay']);invoke.assert_not_called()

    def test_native_stopped_retry_releases_only_after_exact_exit(self):
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        s=snapshot();s['result']['dispatch'].update(id='ctx_1',taskId='task_1',status='failed',lastFailure='stopped')
        s['result']['worker'].update(dispatchId='ctx_1',state='stopped',stage='process_stopped')
        pending=copy.deepcopy(s);pending['result']['observation']['status']='unverifiable'
        with patch.object(dg,'orca',return_value=pending):
            self.assertEqual(self.ledger.refresh('op_1','example')['state'],'bound')
        with patch.object(dg,'orca',return_value=s):
            released=self.ledger.refresh('op_1','example')
        self.assertEqual((released['state'],released['outcome']),('released','stopped'))
        value=receipt(2);value['result']['taskId']='task_1'
        with patch.object(dg,'invoke',return_value=(value,0)):
            retried=self.launch('op_2',action='retry',previous='op_1',previous_dispatch='ctx_1',previous_task='task_1',previous_run='run_example')
        self.assertEqual(retried['task_id'],'task_1')

    def test_successful_predecessor_cannot_use_retry(self):
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        self.release()
        with patch.object(dg,'invoke') as invoke,self.assertRaisesRegex(ValueError,'failed_or_cancelled'):
            self.launch('op_2',action='retry',previous='op_1',previous_dispatch='ctx_1',previous_task='task_1',previous_run='run_example')
        invoke.assert_not_called()

    def test_retry_invokes_original_native_task_without_sending_a_new_spec(self):
        p=plan(self.project,action='retry',previous_task='task_1',previous_dispatch='ctx_1',previous_run='run_example')
        value=receipt(2);value['result']['taskId']='task_1'
        with patch.object(dg.subprocess,'run',return_value=subprocess.CompletedProcess([],0,json.dumps(value),'')) as run:
            dg.invoke('official-orca',p,'unused spec')
        args=run.call_args.args[0]
        self.assertEqual(args[args.index('--task')+1],'task_1');self.assertEqual(args[args.index('--retry-of')+1],'ctx_1')
        self.assertEqual(args[args.index('--run')+1],'run_example');self.assertNotIn('--spec-file',args)
        self.assertIsNone(run.call_args.kwargs['input'])

    def test_active_predecessor_cannot_be_reassigned(self):
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        with self.assertRaisesRegex(dg.LimitReached,'predecessor_exit'):self.launch('op_2',action='followup',previous='op_1',previous_dispatch='ctx_1')

    def test_unknown_followup_owns_target_and_blocks_another_followup_or_retry(self):
        self.limits['max_active_workers']=3
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        self.release(outcome='failed')
        with patch.object(dg,'invoke',side_effect=subprocess.TimeoutExpired('example',1)):
            self.launch('op_2',action='followup',previous='op_1',previous_dispatch='ctx_1')
        for action in ('followup','retry'):
            with patch.object(dg,'invoke') as invoke,self.assertRaisesRegex(dg.LimitReached,'lineage_already_owned'):
                self.launch('op_3',action=action,previous='op_1',previous_dispatch='ctx_1')
            invoke.assert_not_called()

    def test_older_ancestor_cannot_bypass_active_descendant(self):
        self.limits['max_active_workers']=3
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        self.release()
        with patch.object(dg,'invoke',return_value=(receipt(2),0)):
            self.launch('op_2',action='followup',previous='op_1',previous_dispatch='ctx_1')
        self.release('op_2')
        with patch.object(dg,'invoke',return_value=(receipt(3),0)):
            self.launch('op_3',action='followup',previous='op_2',previous_dispatch='ctx_2')
        with self.assertRaisesRegex(dg.LimitReached,'lineage_already_owned'):
            self.launch('op_4',action='followup',previous='op_1',previous_dispatch='ctx_1')

    def test_new_request_cannot_raise_other_active_request_cap(self):
        self.limits['max_active_workers']=1
        with patch.object(dg,'invoke',return_value=(receipt(),0)):self.launch()
        self.limits['max_active_workers']=3
        with self.assertRaises(dg.LimitReached):self.launch('op_2',request='another_request')

    def test_coordinator_scope_change_rejected(self):
        self.ledger.reserve('request_example','op_1',plan(self.project),self.limits)
        with self.assertRaisesRegex(ValueError,'scope_mismatch'):
            dg.Ledger(self.directory,self.project,'other_coordinator').read()

    def test_missing_limits_never_launch(self):
        self.limits['max_active_workers']=None
        with patch.object(dg,'invoke') as invoke,self.assertRaisesRegex(ValueError,'explicit_positive'):
            self.launch()
        invoke.assert_not_called()

    def test_multiprocess_reservation_does_not_exceed_one_slot(self):
        ctx=multiprocessing.get_context('fork');gate=ctx.Event();output=ctx.Queue()
        procs=[ctx.Process(target=reserve_race,args=(str(self.directory),str(self.project),i,gate,output)) for i in range(4)]
        for p in procs:p.start()
        gate.set()
        for p in procs:p.join(10);self.assertEqual(p.exitcode,0)
        results=[output.get(timeout=2) for _ in procs]
        self.assertEqual(results.count('reserved'),1)
        self.assertEqual(len(self.ledger.read()['operations']),1)


class SharedReadGuardTests(unittest.TestCase):
    setUp = GuardTests.setUp
    release = GuardTests.release

    def access(self, reads=(), writes=()):
        return dict(access_mode=dg.SHARED_READ, reads=[str(self.project / p) for p in reads],
                    writes=[str(self.project / p) for p in writes])

    def test_same_file_prefix_matrix_and_legacy_interop(self):
        cases = [
            (self.access(['shared']), self.access(['shared/file']), False),
            (self.access(['shared/file']), self.access(['shared/file']), False),
            (self.access(['shared']), self.access(writes=['shared/file']), True),
            (self.access(writes=['shared/file']), self.access(['shared']), True),
            (self.access(writes=['shared']), self.access(writes=['shared/file']), True),
            ({'writes': [str(self.project / 'shared')]}, self.access(['shared/file']), True),
            (self.access(['shared/file']), {'writes': [str(self.project / 'shared')]}, True),
        ]
        for i, (left, right, conflict) in enumerate(cases):
            with self.subTest(case=i):
                ledger = dg.Ledger(self.root / ('matrix-' + str(i)), self.project, 'coordinator_example')
                ledger.reserve('first', 'a', plan(self.project, **left), self.limits)
                if conflict:
                    with self.assertRaisesRegex(dg.LimitReached, 'write_scope_owned'):
                        ledger.reserve('unrelated', 'b', plan(self.project, **right), self.limits)
                    self.assertEqual(len(ledger.read()['operations']), 1)
                else:
                    ledger.reserve('unrelated', 'b', plan(self.project, **right), self.limits)
                    self.assertEqual(len(ledger.read()['operations']), 2)

    def test_exact_replay_scope_mode_and_unknown_custody(self):
        p = plan(self.project, **self.access(['shared']))
        with patch.object(dg, 'invoke', side_effect=OSError('Synthetic unknown')) as invoke:
            first = dg.launch(self.ledger, 'r', 'a', p, 'task', self.limits, '/unused')
            before = self.ledger.path.read_bytes()
            replay = dg.launch(dg.Ledger(self.directory, self.project, 'coordinator_example'),
                               'r', 'a', p, 'task', self.limits, '/unused')
            self.assertEqual((first['state'], replay['replay']), ('unknown', True))
            self.assertEqual(self.ledger.path.read_bytes(), before)
            for changed in (plan(self.project, writes=p['reads']), plan(self.project, **self.access(['elsewhere'])),
                            plan(self.project, **self.access(writes=['shared']))):
                with self.assertRaisesRegex(ValueError, 'operation_binding_conflict'):
                    dg.launch(self.ledger, 'r', 'a', changed, 'task', self.limits, '/unused')
            invoke.assert_called_once()
        with self.assertRaisesRegex(dg.LimitReached, 'write_scope_owned'):
            self.ledger.reserve('other', 'b', plan(self.project, writes=p['reads']), self.limits)

    def test_shared_quota_dependencies_and_strictest_cap(self):
        p = plan(self.project, **self.access(['shared']))
        limits = dict(max_active_workers=1, max_dispatches_per_request=1)
        with patch.object(dg, 'invoke', return_value=(receipt(), 0)):
            dg.launch(self.ledger, 'r', 'op_1', p, 'task', limits, '/unused')
        with self.assertRaisesRegex(dg.LimitReached, 'max_active'):
            self.ledger.reserve('other', 'b', p, self.limits)
        self.release(outcome='failed')
        with self.assertRaisesRegex(dg.LimitReached, 'max_dispatches'):
            self.ledger.reserve('r', 'next', p, limits)
        with self.assertRaisesRegex(dg.LimitReached, 'dependency_not_successfully_released'):
            self.ledger.reserve('other', 'dep', dict(p, depends_on=['op_1']), self.limits)

    def test_drift_keeps_existing_custody_but_refuses_new_submission(self):
        target = self.project / 'shared'; target.mkdir()
        p = plan(self.project, **self.access(['shared/file']))
        with patch.object(dg, 'invoke', side_effect=OSError('Synthetic unknown')) as invoke:
            dg.launch(self.ledger, 'r', 'a', p, 'task', self.limits, '/unused')
            original = self.ledger.path.read_bytes()
            target.rmdir(); target.symlink_to(self.root)
            self.assertTrue(dg.launch(self.ledger, 'r', 'a', p, 'task', self.limits, '/unused')['replay'])
            self.assertEqual(self.ledger.path.read_bytes(), original)
            with self.assertRaisesRegex(ValueError, 'invalid_access_scope'):
                dg.launch(self.ledger, 'r', 'b', p, 'task', self.limits, '/unused')
            invoke.assert_called_once()
        # A loop is refused with a generic error, without the private path.
        loop = self.project / 'loop'; loop.symlink_to(loop)
        with self.assertRaisesRegex(ValueError, '^invalid_access_scope$'):
            dg.normalize_access(self.project, self.access(['loop']))

    def test_shared_read_does_not_skip_brief_or_before_invoke_checks(self):
        brief = {'context': dict(project=str(self.project), consumer='coordinator_example',
                                 request_id='r', operation_id='a', role='backend', actor_id='actor')}
        p = plan(self.project, **self.access(['shared']), dispatch_brief=brief, spec_digest=dg.digest('prepared'),
                 usage_collection=dict(role='backend', actor_id='actor', task_title='Synthetic'))
        before = unittest.mock.Mock()
        with patch('dispatch_brief.revalidate') as check, patch.object(dg, 'invoke', return_value=(receipt(), 0)) as invoke:
            dg.launch(self.ledger, 'r', 'a', p, 'prepared', self.limits, '/unused', before_invoke=before)
            self.assertEqual(check.call_count, 2); before.assert_called_once(); invoke.assert_called_once()

    def test_api_malformed_contract_never_reserves(self):
        bad = [dict(reads=[]), dict(access_mode=None, reads=[]), dict(access_mode='shared-read-v2', reads=[]),
               dict(access_mode=dg.SHARED_READ), self.access(['../outside']),
               dict(access_mode=dg.SHARED_READ, reads='shared'), dict(access_mode=dg.SHARED_READ, reads=[None]),
               dict(access_mode=dg.SHARED_READ, reads=['x'] * 129),
               dict(access_mode=dg.SHARED_READ, reads=['']), dict(access_mode=dg.SHARED_READ, reads=['bad\0scope']),
               dict(access_mode=dg.SHARED_READ, reads=['relative']),
               dict(self.access(['shared']), action='followup'),
               dict(self.access(['shared']), development_profile={})]
        with patch.object(dg, 'invoke') as invoke:
            for value in bad:
                with self.subTest(value=value), self.assertRaises(ValueError):
                    dg.launch(self.ledger, 'r', 'a', plan(self.project, **value), 'task', self.limits, '/unused')
            invoke.assert_not_called()
        self.assertFalse(self.ledger.path.exists())

    def test_finite_separate_process_admission_and_all_children_reaped(self):
        cases = [([self.access(['shared/file']), self.access(['shared/file'])], 2, 4, 2),
                 ([self.access(['shared']), self.access(['shared/file'])], 2, 4, 2),
                 ([self.access(['shared']), self.access(writes=['shared/file'])], 2, 4, 1),
                 ([self.access(writes=['shared']), self.access(writes=['shared/file'])], 2, 4, 1),
                 ([self.access(['shared'])] * 3, 2, 4, 2),
                 ([self.access(['shared'])] * 3, 3, 2, 2)]
        ctx = multiprocessing.get_context('fork')
        for number, (accesses, cap, budget, expected) in enumerate(cases):
            with self.subTest(case=number):
                ledger = dg.Ledger(self.root / ('race-' + str(number)), self.project, 'coordinator_example')
                # Provision the synthetic namespace before concurrent first use.
                with ledger.lock(): ledger.write(ledger.read())
                gate, output = ctx.Event(), ctx.Queue()
                processes = [ctx.Process(target=shared_admission_race, args=(str(ledger.path.parent),
                    str(self.project), i, access, dict(max_active_workers=cap, max_dispatches_per_request=budget),
                    gate, output)) for i, access in enumerate(accesses)]
                try:
                    for child in processes: child.start()
                    gate.set()
                    for child in processes:
                        child.join(10)
                        self.assertEqual(child.exitcode, 0)
                    results = [output.get(timeout=2) for _ in processes]
                    self.assertEqual(sum(r == 'reserved' for r, _ in results), expected, results)
                    self.assertEqual(sum(calls for _, calls in results), expected, results)
                    self.assertEqual(len(ledger.read()['operations']), expected)
                finally:
                    for child in processes:
                        if child.is_alive(): child.terminate()
                        if child.pid is not None: child.join(5)
                    output.close(); output.join_thread()
                self.assertTrue(all(not child.is_alive() for child in processes))

    def test_cli_normalization_and_private_malformed_arguments(self):
        spec = self.root / 'spec.txt'; spec.write_text('Synthetic only')
        base = ['--project', str(self.project), '--directory', str(self.directory), 'start',
                '--request-id', 'r', '--operation-id', 'a', '--spec-file', str(spec),
                '--max-active-workers', '2', '--max-dispatches-per-request', '4']
        with patch.dict(os.environ, ORCA_AGENT_SESSION_ID='coordinator_example'):
            with patch.object(dg, 'invoke', return_value=(receipt(), 0)):
                with redirect_stderr(io.StringIO()), unittest.mock.patch('sys.stdout', new=io.StringIO()):
                    code = dg.main(base + ['--access-mode', dg.SHARED_READ, '--reads', 'shared/./file', '--reads', 'shared/file'])
            self.assertEqual(code, 0)
            self.assertEqual(self.ledger.read()['operations']['a']['plan']['reads'], [str(self.project / 'shared/file')])
        for suffix in (['--reads', '/PRIVATE_SENTINEL', '--unknown', 'PRIVATE_SENTINEL'],
                       ['--access-mode', 'PRIVATE_SENTINEL'], ['--reads'],
                       ['--access-mode', dg.SHARED_READ, '--max-active-workers', 'PRIVATE_SENTINEL']):
            run = subprocess.run([sys.executable, '-B', dg.__file__, *base, *suffix], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 2)
            self.assertEqual(run.stderr, 'Delegation stopped: access_invalid_arguments\n')
            self.assertNotIn('PRIVATE_SENTINEL', run.stdout + run.stderr)
        for suffix in (['--reads', 'shared'], ['--access-mode', dg.SHARED_READ, '--access-mode', dg.SHARED_READ],
                       ['--access-mode', dg.SHARED_READ, '--reads', '/PRIVATE_SENTINEL'],
                       ['--access-mode', dg.SHARED_READ, '--reads', 'bad\nPRIVATE_SENTINEL']):
            with patch.dict(os.environ, ORCA_AGENT_SESSION_ID='coordinator_example'), patch.object(dg, 'invoke') as invoke:
                stderr = io.StringIO()
                with redirect_stderr(stderr): code = dg.main(base + suffix)
                self.assertEqual(code, 2); self.assertNotIn('PRIVATE_SENTINEL', stderr.getvalue()); invoke.assert_not_called()


class FilesystemAliasGuardTests(unittest.TestCase):
    setUp = GuardTests.setUp
    access = SharedReadGuardTests.access

    def aliases(self):
        (self.project / 'Contract.md').write_text('synthetic')
        (self.project / 'Café.md').write_text('synthetic')
        os.link(self.project / 'Contract.md', self.project / 'linked.md')
        return [('case', 'Contract.md', 'contract.md'), ('unicode', 'Café.md', 'Cafe\u0301.md'),
                ('hardlink', 'Contract.md', 'linked.md')]

    def test_alias_write_matrix_and_mixed_orders_preserve_original_bytes(self):
        for kind, left, right in self.aliases():
            for order in ('read-write', 'write-read', 'write-write', 'legacy-first', 'legacy-second'):
                with self.subTest(kind=kind, order=order):
                    ledger = dg.Ledger(self.root / (kind + order), self.project, 'coordinator_example')
                    a = self.access([left]) if order in ('read-write', 'legacy-second') else self.access(writes=[left])
                    b = self.access([right]) if order in ('write-read', 'legacy-first') else self.access(writes=[right])
                    if order == 'legacy-first': a = {'writes': a['writes']}
                    if order == 'legacy-second': b = {'writes': b['writes']}
                    with patch.object(dg, 'invoke', return_value=(receipt(), 0)) as invoke:
                        dg.launch(ledger, 'first', 'one', plan(self.project, **a), 'Synthetic', self.limits, '/unused')
                        before = ledger.path.read_bytes()
                        with self.assertRaisesRegex(dg.LimitReached, 'write_scope_owned'):
                            dg.launch(ledger, 'unrelated', 'two', plan(self.project, **b), 'Synthetic', self.limits, '/unused')
                        self.assertEqual(ledger.path.read_bytes(), before)
                        invoke.assert_called_once()
                    self.assertEqual(ledger.read()['operations']['one']['plan'], plan(self.project, **a))

    def test_alias_readers_disjoint_writes_and_exact_replay_remain_supported(self):
        self.aliases(); (self.project / 'disjoint.txt').write_text('independent')
        self.limits['max_active_workers'] = 3
        first = plan(self.project, **self.access(['Contract.md']))
        with patch.object(dg, 'invoke', side_effect=[(receipt(i), 0) for i in range(3)]) as invoke:
            dg.launch(self.ledger, 'r', 'one', first, 'Synthetic', self.limits, '/unused')
            dg.launch(self.ledger, 'r', 'two', plan(self.project, **self.access(['linked.md'])), 'Synthetic', self.limits, '/unused')
            dg.launch(self.ledger, 'r', 'three', plan(self.project, **self.access(writes=['disjoint.txt'])), 'Synthetic', self.limits, '/unused')
            before = self.ledger.path.read_bytes()
            self.assertTrue(dg.launch(self.ledger, 'r', 'one', first, 'Synthetic', self.limits, '/unused')['replay'])
            with self.assertRaisesRegex(ValueError, 'operation_binding_conflict'):
                dg.launch(self.ledger, 'r', 'one', plan(self.project, **self.access(['linked.md'])), 'Synthetic', self.limits, '/unused')
            self.assertEqual(invoke.call_count, 3); self.assertEqual(self.ledger.path.read_bytes(), before)

    def test_parent_prefix_missing_leaf_and_conservative_tree_aliases(self):
        (self.project / 'Shared').mkdir(); (self.project / 'Café').mkdir()
        (self.project / 'Shared' / 'inside').write_text('synthetic')
        (self.project / 'Other').mkdir()
        os.link(self.project / 'Shared' / 'inside', self.project / 'Other' / 'outside')
        for left, right in [('Shared', 'shared/new/leaf'), ('Café', 'Cafe\u0301/missing'),
                            ('Shared/New/Leaf', 'shared/new/leaf'), ('Shared', 'Other'),
                            ('Shared', 'Other/outside')]:
            with self.subTest(left=left, right=right):
                self.assertTrue(dg.access_conflict(self.access([left]), self.access(writes=[right])))
                self.assertTrue(dg.access_conflict(self.access(writes=[left]), self.access([right])))
                self.assertFalse(dg.access_conflict(self.access([left]), self.access([right])))
        # Distinct missing leaves and stable single-link files remain disjoint.
        self.assertFalse(dg.access_conflict(self.access(['Shared/new/one']), self.access(writes=['Shared/new/two'])))
        (self.project / 'ordinary').write_text('unlinked')
        with patch.object(os, 'scandir', side_effect=AssertionError('recursive scan forbidden')):
            self.assertTrue(dg.access_conflict(self.access(['Shared']), self.access(writes=['ordinary'])))
            self.assertFalse(dg.access_conflict(self.access(['Shared/inside']), self.access(writes=['ordinary'])))
        with patch.object(Path, 'lstat') as observe:
            with self.assertRaisesRegex(ValueError, 'unsupported_access_scope_depth'):
                dg.scope_identity('/' + '/'.join(['x'] * dg.MAX_ACCESS_DEPTH))
            observe.assert_not_called()

    def test_actual_cli_aliases_in_both_mixed_mode_orders(self):
        spec = self.root / 'spec.txt'; spec.write_text('Synthetic CLI only')
        (self.project / 'Shared').mkdir(); (self.project / 'CaféFolder').mkdir()
        cases = self.aliases() + [('parent-prefix', 'Shared', 'shared/new/leaf'),
                                 ('missing-case', 'Shared/New/Leaf', 'shared/new/leaf'),
                                 ('unicode-parent', 'CaféFolder', 'Cafe\u0301Folder/new/leaf')]
        for kind, left, right in cases:
            for legacy_first in (False, True):
                with self.subTest(kind=kind, legacy_first=legacy_first):
                    directory = self.root / ('cli-' + kind + str(legacy_first))
                    calls = [(left, legacy_first), (right, not legacy_first)]
                    for index, (name, legacy) in enumerate(calls):
                        argv = [sys.executable, '-B', dg.__file__, '--project', str(self.project), '--directory', str(directory),
                                '--orca-cli', '/usr/bin/false', 'start', '--request-id', 'r' + str(index),
                                '--operation-id', 'op' + str(index), '--max-active-workers', '2',
                                '--max-dispatches-per-request', '4', '--spec-file', str(spec)]
                        argv += ['--writes' if legacy else '--reads', name]
                        if not legacy: argv += ['--access-mode', dg.SHARED_READ]
                        run = subprocess.run(argv, capture_output=True, text=True, timeout=10,
                                             env=dict(os.environ, ORCA_AGENT_SESSION_ID='coordinator_example'))
                        ledger = dg.Ledger(directory, self.project, 'coordinator_example')
                        if index == 0:
                            self.assertEqual(run.returncode, 2, run.stderr)
                            self.assertEqual(ledger.read()['operations']['op0']['state'], 'unknown')
                            before = ledger.path.read_bytes()
                        else:
                            self.assertEqual(run.returncode, 3, run.stderr + run.stdout)
                            self.assertIn('write_scope_owned', run.stderr)
                            self.assertEqual(ledger.path.read_bytes(), before)

    def test_legacy_only_alias_behavior_and_replay_do_not_observe_or_rewrite(self):
        self.aliases()
        p = plan(self.project, writes=[str(self.project / 'Contract.md')])
        q = plan(self.project, writes=[str(self.project / 'contract.md')])
        with patch.object(Path, 'lstat', side_effect=AssertionError('legacy access must stay lexical')):
            self.assertFalse(dg.access_conflict(p, q))
        self.ledger.reserve('r', 'one', p, self.limits)
        self.ledger.reserve('r', 'two', q, self.limits)
        before = self.ledger.path.read_bytes()
        self.assertFalse(self.ledger.reserve('r', 'one', p, self.limits)[1])
        self.assertEqual(self.ledger.path.read_bytes(), before)

    def test_unverifiable_and_special_scopes_fail_privately(self):
        with patch.object(Path, 'lstat', side_effect=PermissionError('PRIVATE_SENTINEL')):
            with self.assertRaisesRegex(ValueError, '^unverifiable_access_filesystem$'):
                dg.scope_identity(str(self.project / 'file'))
        os.mkfifo(self.project / 'pipe', 0o600)
        with patch.object(dg, 'invoke') as invoke:
            with self.assertRaisesRegex(ValueError, 'unsupported_access_filesystem'):
                dg.launch(self.ledger, 'r', 'one', plan(self.project, **self.access(['pipe'])),
                          'Synthetic', self.limits, '/unused')
            invoke.assert_not_called()
        self.assertFalse(self.ledger.path.exists())

    def test_not_started_retry_rechecks_aliases_without_losing_custody(self):
        for name in ('first', 'second'): (self.project / name).write_text('synthetic')
        reader = plan(self.project, **self.access(['first']))
        writer = plan(self.project, **self.access(writes=['second']))
        denial = {'ok': False, 'error': {'code': 'runtime_access_denied'}}
        with patch.object(dg, 'invoke', side_effect=[(denial, 1), (receipt(), 0)]) as invoke:
            self.assertEqual(dg.launch(self.ledger, 'r', 'one', reader, 'Synthetic', self.limits, '/unused')['state'], 'not_started')
            dg.launch(self.ledger, 'r', 'two', writer, 'Synthetic', self.limits, '/unused')
            (self.project / 'second').unlink(); os.link(self.project / 'first', self.project / 'second')
            before = self.ledger.path.read_bytes()
            with self.assertRaisesRegex(dg.LimitReached, 'write_scope_owned'):
                dg.launch(self.ledger, 'r', 'one', reader, 'Synthetic', self.limits, '/unused')
            self.assertEqual(self.ledger.path.read_bytes(), before); self.assertEqual(invoke.call_count, 2)

    def test_finite_alias_process_race_with_fake_native_and_reaped_children(self):
        self.aliases(); ctx = multiprocessing.get_context('fork')
        for writes, expected in ((True, 1), (False, 2)):
            ledger = dg.Ledger(self.root / ('race-' + str(writes)), self.project, 'coordinator_example')
            with ledger.lock(): ledger.write(ledger.read())
            gate, output = ctx.Event(), ctx.Queue()
            accesses = [self.access(['Contract.md']), self.access(writes=['linked.md']) if writes else self.access(['linked.md'])]
            children = [ctx.Process(target=shared_admission_race, args=(str(ledger.path.parent), str(self.project),
                        i, access, self.limits, gate, output)) for i, access in enumerate(accesses)]
            try:
                for child in children: child.start()
                gate.set()
                for child in children:
                    child.join(10); self.assertEqual(child.exitcode, 0)
                results = [output.get(timeout=2) for _ in children]
                self.assertEqual(sum(r == 'reserved' for r, _ in results), expected, results)
                self.assertEqual(sum(c for _, c in results), expected, results)
                self.assertEqual(len(ledger.read()['operations']), expected)
            finally:
                for child in children:
                    if child.is_alive(): child.terminate()
                    if child.pid is not None: child.join(5)
                output.close(); output.join_thread()
            self.assertTrue(all(not child.is_alive() for child in children))


class DevelopmentControlParserTests(unittest.TestCase):
    def test_development_declarations_are_private_before_ledger_creation(self):
        import io
        from contextlib import redirect_stderr
        with tempfile.TemporaryDirectory() as tmp:
            directory=Path(tmp)/'must-not-be-created'
            command=['--project','/PRIVATE_PROJECT','--directory',str(directory),'start',
                     '--request-id','fixture','--operation-id','fixture','--spec-file','/PRIVATE_SPEC',
                     '--development-state','/PRIVATE_CONTROL']
            stderr=io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(dg.main(command),2)
            self.assertNotIn('PRIVATE',stderr.getvalue());self.assertFalse(directory.exists())

if __name__=='__main__':unittest.main()
