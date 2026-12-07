import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import collect_request_usage as collector
from trace_store import Store, load_bundle
from test_native_record import event, context, assigned
from test_dispatch_usage import boundary, count
from test_lifecycle import snapshot as exit_snapshot


def snapshot():
    value = exit_snapshot()
    value['result']['dispatch']['runId'] = 'run_example'
    return value


class CollectionTests(unittest.TestCase):
    def setUp(self):
        base = os.environ.get('AI_WORKFLOW_TEST_TMP')
        if base is not None:
            base = Path(base).resolve(strict=True)
            if not base.is_dir() or base.stat().st_uid != os.getuid() or base.stat().st_mode & 0o077:
                raise ValueError('test_fixture_parent_must_be_private')
        self.tmp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve(); self.project = self.root/'project'; self.project.mkdir()
        self.inputs = self.root/'inputs'; self.inputs.mkdir(mode=0o700)
        self.out = self.root/'output'
        self.db = self.inputs/'trace.sqlite3'
        self.store = Store(self.db); self.addCleanup(self.store.close)
        self.store.import_bundle(load_bundle(Path(__file__).parent/'fixtures/traces/sample.json'))
        self.config = dict(version=1, project=str(self.project), ledger=str(self.inputs/'ledger.json'),
            directory=str(self.root/'hooks'), trace_db=str(self.db), coordinator='native-coordinator')
        self.save('config.json', self.config)
        self.ledger = dict(version=1, coordinator='native-coordinator', operations={})
        self.save('ledger.json', self.ledger)
        self.manifest = dict(schema_version=1, id='batch', hook_config=str(self.inputs/'config.json'),
            request_id='sample-request', coordinator_id='sample-coordinator', coordinator_turns=[], worker_sources=[])
        self.rows = [event('session_meta',dict(id='session_example',cwd=str(self.project),source='vscode',originator='orca_desktop'))]
        for n in range(2):
            turn = 'turn_' + str(n)
            content = [dict(type='input_text',text='SYNTHETIC_PRIVATE_TEXT')]
            self.rows += [boundary('task_started', turn), context(), event('response_item',dict(type='message',role='user',content=content,
                internal_chat_message_metadata_passthrough=dict(turn_id=turn))), count((100*(n+1),20*(n+1),70*(n+1),5*(n+1)),(100,20,70,5)), boundary('task_complete',turn)]
            binding = dict(schema_version=1,request_id='sample-request',actor_id='sample-coordinator',task_id='task_'+str(n),role='coordinator',native_turn_id=turn,message_line=4+5*n,
                message_sha256=hashlib.sha256(json.dumps(content,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest())
            self.save('binding'+str(n)+'.json',binding)
            self.manifest['coordinator_turns'].append(dict(session_file=str(self.inputs/'source.jsonl'),session_id='session_example',binding_file=str(self.inputs/('binding'+str(n)+'.json')),task_title='Synthetic turn'))
        self.write_source(); self.save_manifest()
        self.env = patch.dict(os.environ, ORCA_AGENT_SESSION_ID='native-coordinator'); self.env.start(); self.addCleanup(self.env.stop)
        self.native_patch = patch.object(collector, 'orca', return_value=snapshot())
        self.native = self.native_patch.start()
        self.addCleanup(self.native_patch.stop)

    def save(self,name,obj):
        p=self.inputs/name;p.write_text(json.dumps(obj));p.chmod(0o600);return p
    def write_source(self): (self.inputs/'source.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in self.rows))
    def save_manifest(self):self.save('manifest.json',self.manifest)
    def run_collect(self):return collector.collect(self.inputs/'manifest.json',self.out,'mock-orca')
    def data(self):return self.store.request('sample-request')
    def test_two_turns_replay_no_duplicate_or_stop_forgery(self):
        before=self.data()['actors'];self.run_collect();first=self.data();self.run_collect()
        self.assertEqual(first,self.data());self.assertEqual(before,first['actors'])
        self.assertEqual(len([e for e in first['events'] if e['kind']=='usage']),2)
        e=next(e for e in first['events'] if e['source']=='trace.manual-source-recovery')
        self.assertFalse(e['detail']['stop_delivery_inferred']);self.assertFalse(e['detail']['full_usage_complete'])
        self.assertEqual(list((self.root/'hooks').glob('*.receipt.json')),[])
        self.assertNotIn('SYNTHETIC_PRIVATE_TEXT',''.join(p.read_text() for p in self.out.glob('*.json')))
    def test_unavailable_is_atomic(self):
        before=self.data();self.rows.pop();self.write_source()
        with self.assertRaises(ValueError):self.run_collect()
        self.assertEqual(before,self.data())
    def test_fresh_counter_change_rejected(self):
        self.run_collect();before=self.data();self.rows[5]=count((101,20,70,5));self.write_source()
        with self.assertRaises(ValueError):self.run_collect()
        self.assertEqual(before,self.data())
    def test_fresh_context_change_rejected(self):
        self.run_collect();self.rows[2]=context(model='changed');self.write_source()
        with self.assertRaises(ValueError):self.run_collect()
    def test_missing_source_rejected_after_restore(self):
        self.run_collect();self.store.db.execute("DELETE FROM records WHERE kind='event' AND json_extract(body, '$.kind') IN ('usage','profile')");self.store.db.commit()
        (self.inputs/'source.jsonl').unlink()
        with self.assertRaises(OSError):self.run_collect()
    def test_restore_missing_events(self):
        self.run_collect();before=self.data()
        self.store.db.execute("DELETE FROM records WHERE kind='event' AND json_extract(body, '$.kind') IN ('usage','profile')");self.store.db.commit()
        self.run_collect();self.assertEqual(before,self.data())
    def test_valid_appended_turn_allowed(self):
        self.run_collect();before=self.data()
        self.rows += [boundary('task_started','extra'),context(),boundary('task_complete','extra')];self.write_source()
        self.run_collect();self.assertEqual(before,self.data())
    def test_manifest_rebind_refused(self):
        self.run_collect();self.manifest['coordinator_turns'][0]['task_title']='changed';self.save_manifest()
        with self.assertRaises(ValueError):self.run_collect()
    def test_binding_rebind_refused(self):
        self.run_collect();p=self.inputs/'binding0.json';b=json.loads(p.read_text());b['task_id']='changed';self.save(p.name,b)
        with self.assertRaises(ValueError):self.run_collect()
    def test_duplicate_physical_turn_refused(self):
        t=copy.deepcopy(self.manifest['coordinator_turns'][0]);self.save('duplicate.json',json.loads((self.inputs/'binding0.json').read_text()));t['binding_file']=str(self.inputs/'duplicate.json');self.manifest['coordinator_turns'].append(t);self.save_manifest()
        with self.assertRaises(ValueError):self.run_collect()
    def test_wrong_request_or_root_refused(self):
        for k in ('request_id','coordinator_id'):
            with self.subTest(k=k):
                m=copy.deepcopy(self.manifest);self.manifest[k]='wrong';self.save_manifest()
                with self.assertRaises(ValueError):self.run_collect()
                self.manifest=m
    def test_malformed_json_config_binding_sqlite_short_errors(self):
        for filename in ('manifest.json','config.json','binding0.json','trace.sqlite3'):
            with self.subTest(filename=filename):
                p=self.inputs/filename;old=p.read_bytes();p.write_bytes(b'{broken')
                from contextlib import redirect_stderr
                import io
                out=io.StringIO()
                with redirect_stderr(out):self.assertEqual(collector.main(['--manifest',str(self.inputs/'manifest.json'),'--directory',str(self.out),'--orca-cli','mock']),2)
                self.assertEqual(json.loads(out.getvalue())['status'],'error');p.write_bytes(old)
    def test_nonfinite_duplicate_keys_and_bounds(self):
        p=self.inputs/'manifest.json'
        for raw in ('{"id":1,"id":2}', '{"x":NaN}', '{"x":1e999}'):
            p.write_text(raw)
            with self.assertRaises(ValueError):collector.load_manifest(p)
        self.manifest['coordinator_turns']*=51;self.save_manifest()
        with self.assertRaises(ValueError):self.run_collect()
    def test_late_conflict_rolls_back_entire_batch(self):
        original = collector.Store.import_bundle
        injected = False
        def concurrent(store, bundle):
            nonlocal injected
            if store.path == self.db and not injected:
                injected = True
                conflict = copy.deepcopy(bundle['events'][-1])
                conflict['detail'] = dict(concurrent=True)
                original(store,dict(schema_version=1,requests=[],actors=[],events=[conflict],collections=[]))
            return original(store,bundle)
        with patch.object(collector.Store,'import_bundle',concurrent):
            with self.assertRaises(ValueError):self.run_collect()
        self.assertEqual(len([e for e in self.data()['events'] if e['kind']=='usage']),0)
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM collections').fetchone()[0],0)

    def test_existing_physical_measurement_other_role_rejected(self):
        self.run_collect()
        self.manifest['id']='second_batch'
        binding=json.loads((self.inputs/'binding0.json').read_text());binding['task_id']='another_task'
        self.save('binding0.json',binding);self.save_manifest();before=self.data()
        with self.assertRaises(ValueError):self.run_collect()
        self.assertEqual(before,self.data())

    def test_missing_source_before_commit_and_replay(self):
        before=self.data();(self.inputs/'source.jsonl').unlink()
        with self.assertRaises(OSError):self.run_collect()
        self.assertEqual(before,self.data())

    def test_cross_request_physical_overlap_refused(self):
        self.run_collect();sample=load_bundle(Path(__file__).parent/'fixtures/traces/sample.json')
        sample['requests'][0]['id']='another-request'
        root=sample['actors'][0];root['id']='another-root';root['request_id']='another-request'
        self.store.import_bundle(dict(schema_version=1,requests=sample['requests'],actors=[root],events=[],collections=[]))
        self.manifest.update(id='other_batch',request_id='another-request',coordinator_id='another-root')
        for n in range(2):
            b=json.loads((self.inputs/('binding'+str(n)+'.json')).read_text())
            b.update(request_id='another-request',actor_id='another-root');self.save('binding'+str(n)+'.json',b)
        self.save_manifest()
        with self.assertRaises(ValueError):self.run_collect()
        self.assertEqual(len([e for e in self.store.request('another-request')['events'] if e['kind']=='usage']),0)

    def test_wrong_or_missing_native_run_precedes_finish(self):
        self.worker_fixture();before=self.data()
        for run in (None, 'wrong_run'):
            native=snapshot()
            if run is None:del native['result']['dispatch']['runId']
            else:native['result']['dispatch']['runId']=run
            self.native.return_value=native
            with patch.object(collector,'finish') as finish:
                with self.assertRaises(ValueError):self.run_collect()
                finish.assert_not_called()
            self.assertEqual(before,self.data())

    def test_optional_worker_run_and_fresh_finish_snapshot_validation(self):
        self.worker_fixture()
        for bad in (None, [], 'wrong_run'):
            native=snapshot();native['result']['worker']['runId']=bad;self.native.return_value=native
            with self.assertRaises(ValueError):self.run_collect()
        self.native.return_value=snapshot()
        wrong=snapshot();wrong['result']['dispatch']['runId']='wrong_run'
        with patch('finish_worker.orca',return_value=wrong):
            with self.assertRaises(ValueError):self.run_collect()
        self.assertEqual(len([e for e in self.data()['events'] if e['kind']=='usage']),0)

    def test_replay_and_restore_require_current_exact_exit_and_mapping(self):
        self.worker_fixture()
        with patch('finish_worker.orca',return_value=snapshot()):self.run_collect()
        originals={p:p.read_bytes() for p in self.out.rglob('*.json') if not p.name.startswith('native-check-')}
        bad_values=[]
        running=snapshot();running['result']['observation']['status']='running';bad_values.append(running)
        uncertain=snapshot();uncertain['result']['observation']['exactWorker']=False;bad_values.append(uncertain)
        for field in ('runId','taskId','id'):
            wrong=snapshot();wrong['result']['dispatch'][field]='wrong';bad_values.append(wrong)
        missing=snapshot();del missing['result']['dispatch']['runId'];bad_values.append(missing)
        remote=snapshot();remote['result']['dispatch']['hostScope']['kind']='remote';bad_values.append(remote)
        for restore in (False,True):
            if restore:
                self.store.db.execute("DELETE FROM records WHERE kind='event' AND json_extract(body,'$.kind') IN ('usage','profile')")
                self.store.db.execute('DELETE FROM collections');self.store.db.commit()
            before=self.data()
            for native in bad_values:
                self.native.return_value=native;self.native.reset_mock()
                with self.assertRaises(ValueError):self.run_collect()
                self.native.assert_called_once();self.assertEqual(before,self.data())
            self.assertEqual(originals,{p:p.read_bytes() for p in originals})
        self.native.side_effect=ValueError('native_unavailable')
        with self.assertRaises(ValueError):self.run_collect()
        self.assertEqual(before,self.data())

    def test_malformed_ledger_and_plan_cli_errors(self):
        self.worker_fixture()
        valid=copy.deepcopy(self.ledger)
        import subprocess
        for value in ([],None,1,dict(valid,version=True),dict(valid,operations=[]),dict(valid,operations=None)):
            self.save('ledger.json',value)
            result=subprocess.run([sys.executable,str(Path(collector.__file__)), '--manifest',str(self.inputs/'manifest.json'),
                '--directory',str(self.out),'--orca-cli','unused'],capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,2);self.assertEqual(json.loads(result.stderr)['status'],'error')
            self.assertNotIn('Traceback',result.stderr)
        for value in ([],None,1):
            ledger=copy.deepcopy(valid);ledger['operations']['operation']['plan']=value;self.save('ledger.json',ledger)
            result=subprocess.run([sys.executable,str(Path(collector.__file__)), '--manifest',str(self.inputs/'manifest.json'),
                '--directory',str(self.out),'--orca-cli','unused'],capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,2);self.assertEqual(json.loads(result.stderr)['status'],'error')
        self.assertEqual(len([e for e in self.data()['events'] if e['kind']=='usage']),0)

    def test_default_fixture_uses_generic_tempfile(self):
        with patch.dict(os.environ):
            os.environ.pop('AI_WORKFLOW_TEST_TMP',None)
            nested=CollectionTests('test_unavailable_is_atomic')
            try:
                nested.setUp()
                self.assertEqual(nested.root.parent,Path(tempfile.gettempdir()).resolve())
            finally:nested.doCleanups()

    def worker_fixture(self):
        worker=self.inputs/'worker.jsonl';worker.write_text(''.join(json.dumps(r)+'\n' for r in [self.rows[0],boundary('task_started'),context(),assigned(),count(),boundary('task_complete')]))
        self.ledger['operations']['operation']=dict(request_id='sample-request',task_id='task_example',dispatch_id='ctx_example',run_id='run_example',state='bound',plan=dict(project=str(self.project),agent='codex',usage_collection=dict(role='backend',actor_id='sample-worker',task_title='Synthetic worker')))
        self.save('ledger.json',self.ledger)
        self.manifest['worker_sources']=[dict(operation_id='operation',session_file=str(worker),session_id='session_example',expected=dict(model='example-model',effort='low',reviewer='auto_review'))]
        # Distinct physical session identity is mandatory.
        rows=worker.read_text().replace('session_example','worker_session');worker.write_text(rows);self.manifest['worker_sources'][0]['session_id']='worker_session';self.save_manifest()
        return worker

    def test_mixed_worker_no_receipt(self):
        worker=self.worker_fixture()
        with patch('finish_worker.orca',return_value=snapshot()):self.run_collect();self.run_collect()
        self.assertEqual(len([e for e in self.data()['events'] if e['kind']=='usage']),3)
        self.assertEqual(list((self.root/'hooks').glob('*.receipt.json')),[])
        self.manifest['id']='overlap_batch'
        self.manifest['worker_sources'][0]['session_id']='session_example'
        worker.write_text(worker.read_text().replace('worker_session','session_example').replace('turn_one','turn_0'))
        self.save_manifest();before=self.data()
        with patch('finish_worker.orca',return_value=snapshot()):
            with self.assertRaises(ValueError):self.run_collect()
        self.assertEqual(before,self.data())

    def followup_fixture(self):
        worker = self.worker_fixture()
        self.manifest['coordinator_turns'] = []
        self.store.import_bundle(dict(schema_version=1,requests=[],events=[],collections=[],actors=[dict(id='followup-worker',request_id='sample-request',role='backend',parent_id='sample-coordinator',environment='orca',provider='example',source='manual',source_id='followup-worker',completeness='partial')]))
        self.ledger['operations']['operation']['plan']['usage_collection']['actor_id']='followup-worker'
        self.save('ledger.json',self.ledger)
        original = dict(schema_version=1, kind='original_interval', interval=dict(native_turn_id='turn_one', start_line=2, assignment_line=4, end_line=6))
        self.save('original.json', original)
        entry = self.manifest['worker_sources'][0]
        entry['expected'] = dict(model='example-model',effort='low',reviewer='auto_review')
        entry['selection_file'] = str(self.inputs/'original.json')
        rows = [json.loads(line) for line in worker.read_text().splitlines()]
        for turn, total, last in [('later', (160,30,100,7), (60,10,30,2)), ('second', (190,40,120,9), (30,10,20,2)), ('unrelated', (200,45,125,10), (10,5,5,1))]:
            content = [dict(type='input_text', text='FOLLOWUP_RAW_SENTINEL')]
            rows += [boundary('task_started',turn), context(), event('response_item', dict(type='message',role='user',content=content)), count(total,last), boundary('task_complete',turn)]
            if turn != 'unrelated':
                binding = dict(schema_version=1,kind='worker_followup',scope='single_work',request_id='sample-request',operation_id='operation',
                    task_id='task_example',dispatch_id='ctx_example',run_id='run_example',actor_id='followup-worker',role='backend',project=str(self.project),
                    source_path=str(worker),session_id='worker_session',native_turn_id=turn,
                    assignment=dict(line=4,sha256=hashlib.sha256(json.dumps(rows[3]['payload']['content'],ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()),
                    messages=[dict(line=len(rows)-2,sha256=hashlib.sha256(json.dumps(content,sort_keys=True,separators=(',',':')).encode()).hexdigest())])
                self.save(turn+'.json',binding)
                self.manifest['worker_sources'].append(dict(entry,selection_file=str(self.inputs/(turn+'.json'))))
        worker.write_text(''.join(json.dumps(r)+'\n' for r in rows)); self.save_manifest()
        native = snapshot()
        launch = native['result']['worker']['startOptions']['launch']
        launch['requested'].update(model='example-model',effort='low')
        launch['effective'] = dict(launch['requested'])
        self.native.return_value = native
        return worker

    def test_selected_original_two_followups_gaps_replay_restore(self):
        worker = self.followup_fixture()
        result = self.run_collect()
        self.assertEqual(len(result['measurement_keys']),3)
        self.assertEqual(result['unmeasured_turns'], [dict(source_index=0,native_turn_id='unrelated',start_line=17,end_line=21,reason='unselected_closed_turn',task_attributed=False)])
        usage = [e['detail']['usage'] for e in self.data()['events'] if e['kind']=='usage']
        self.assertEqual(sum(u['measurements']['total_tokens'] for u in usage),230)
        before = self.data(); files = {p:p.read_bytes() for p in self.out.glob('batch.worker.*.json')}
        self.assertEqual(result,self.run_collect()); self.assertEqual(before,self.data())
        self.assertTrue(all(p.read_bytes()==b for p,b in files.items()))
        self.assertNotIn('FOLLOWUP_RAW_SENTINEL',''.join(p.read_text() for p in self.out.glob('*.json')))
        self.store.db.execute("DELETE FROM collections");self.store.db.execute("DELETE FROM records WHERE kind='event' AND json_extract(body,'$.source') LIKE 'trace.%'");self.store.db.commit()
        self.assertEqual(result,self.run_collect())
        self.assertEqual(len([e for e in self.data()['events'] if e['kind']=='usage']),3)

    def test_followup_native_default_requested_replay(self):
        self.followup_fixture()
        launch = self.native.return_value['result']['worker']['startOptions']['launch']
        launch['requested'].update(model=None, effort=None)
        result = self.run_collect()
        before = self.data()
        evidence = {p:p.read_bytes() for p in self.out.glob('*.json')}
        for p in self.out.glob('batch.worker.*.json'):
            record = json.loads(p.read_text())
            self.assertEqual(record['requested']['status'], 'observed')
            self.assertIsNone(record['requested']['model'])
            self.assertIsNone(record['requested']['effort'])
            self.assertEqual(record['requested']['source']['kind'], 'orca.worker-show.launch.requested')
            self.assertEqual(record['launch_effective']['model'], 'example-model')
            self.assertEqual(record['verification']['status'], 'pass')
        self.assertEqual(result, self.run_collect())
        self.assertEqual(before, self.data())
        self.assertTrue(all(p.read_bytes() == raw for p,raw in evidence.items()))

    def test_followup_mixed_requested_defaults(self):
        self.followup_fixture()
        launch = self.native.return_value['result']['worker']['startOptions']['launch']
        self.manifest['worker_sources'] = self.manifest['worker_sources'][1:2]
        for field in ('model', 'effort'):
            with self.subTest(field=field):
                self.manifest['id'] = 'mixed_' + field
                self.save_manifest()
                launch['requested'] = dict(launch['effective'], **{field:None})
                result = self.run_collect()
                self.assertEqual(len(result['measurement_keys']), 1)
                record = json.loads((self.out/(self.manifest['id']+'.worker.0.json')).read_text())
                self.assertIsNone(record['requested'][field])

    def test_followup_invalid_launch_proof_before_import(self):
        self.followup_fixture()
        self.manifest['worker_sources'] = self.manifest['worker_sources'][1:2]
        self.save_manifest()
        original = copy.deepcopy(self.native.return_value)
        before = self.data()
        cases = []
        for stage in ('requested', 'effective'):
            for value in (None, [], 'bad', {}):
                cases.append((stage, 'block', value))
            cases.append((stage, 'missing', None))
            for field in ('agent', 'model', 'effort'):
                cases += [(stage, field, 'wrong'), (stage, field, 7), (stage, 'missing_'+field, None)]
            if stage == 'effective':
                cases += [(stage, 'model', None), (stage, 'effort', None)]
        for stage, field, value in cases:
            with self.subTest(stage=stage, field=field, value=value):
                native = copy.deepcopy(original)
                launch = native['result']['worker']['startOptions']['launch']
                if field == 'block': launch[stage] = value
                elif field == 'missing': del launch[stage]
                elif field.startswith('missing_'): del launch[stage][field[8:]]
                else: launch[stage][field] = value
                self.native.return_value = native
                with patch.object(collector, 'import_usage') as imported:
                    with self.assertRaises((ValueError, TypeError, AttributeError)):
                        self.run_collect()
                    imported.assert_not_called()
                self.assertEqual(before, self.data())

    def test_followup_default_requires_context_and_native_identity(self):
        worker = self.followup_fixture()
        self.manifest['worker_sources'] = self.manifest['worker_sources'][1:2]
        self.save_manifest()
        original = copy.deepcopy(self.native.return_value)
        original['result']['worker']['startOptions']['launch']['requested'].update(model=None, effort=None)
        rows = worker.read_bytes()
        before = self.data()
        cases = [('context', k, v) for k in ('model', 'effort') for v in (None, 'wrong')]
        cases += [('dispatch', k, 'wrong') for k in ('id','taskId','runId','processIncarnation')]
        cases += [('worker', k, 'wrong') for k in ('dispatchId','runId')]
        cases += [('dispatch','hostScope',dict(kind='remote'))]
        for stage, field, value in cases:
            with self.subTest(stage=stage, field=field, value=value):
                worker.write_bytes(rows)
                native = copy.deepcopy(original)
                if stage == 'context':
                    data = [json.loads(line) for line in rows.splitlines()]
                    payload = data[7]['payload']
                    if field == 'model': payload['model'] = value
                    else: payload['effort'] = value
                    worker.write_text(''.join(json.dumps(r)+'\n' for r in data))
                else: native['result'][stage][field] = value
                self.native.return_value = native
                with patch.object(collector, 'import_usage') as imported:
                    with self.assertRaises(ValueError): self.run_collect()
                    imported.assert_not_called()
                self.assertEqual(before, self.data())

    def test_selected_binding_mutation_and_late_native_fail_atomically(self):
        self.followup_fixture(); before = self.data()
        binding = json.loads((self.inputs/'later.json').read_text()); binding['messages'][0]['sha256']='0'*64
        self.save('later.json',binding)
        with self.assertRaises(ValueError): self.run_collect()
        self.assertEqual(before,self.data())

    def test_followup_legacy_union_both_orders_recovery_and_conflicts(self):
        self.followup_fixture()
        self.ledger['operations']['operation']['plan']['usage_collection']['actor_id']='followup-worker'
        self.save('ledger.json',self.ledger)
        self.run_collect()
        from completion_recovery import coordinator_coverage
        operations = {'operation':dict(operation=self.ledger['operations']['operation'],ready=True)}
        self.assertEqual(coordinator_coverage(self.store,{'sample-request'},operations),(0,[]))
        records = [json.loads(p.read_text()) for p in sorted(self.out.glob('batch.worker.*.json'))]
        original = records[0]['dispatch_usage']
        from trace_usage import validate_owner_legacy, validate_usage
        for record in records[1:]: validate_owner_legacy(original,record['dispatch_usage'])
        for change in ('role','operation_binding'):
            bad = copy.deepcopy(records[1]['dispatch_usage'])
            if change == 'role': bad['role']='coordinator'
            else: bad['assignment_provenance']['operation_binding']['run_id']='wrong'
            if change == 'role':
                with self.assertRaises(ValueError):validate_usage(bad)
        actor = next(a for a in self.data()['actors'] if a['id']=='followup-worker')
        actor['usage']=original
        for original_event in (False, True):
            for reverse in (False,True):
                for turns in (1,2):
                    label=str(original_event)+str(reverse)+str(turns)
                    db = Store(self.inputs/('legacy'+label+'.sqlite3'))
                    try:
                        base=load_bundle(Path(__file__).parent/'fixtures/traces/sample.json')
                        base['actors'].append(actor)
                        selected=sorted(self.out.glob('batch.worker.*.json'))[:turns+1]
                        if not original_event:selected=selected[1:]
                        events=[];collections=[]
                        for filename in selected:
                            key=json.loads(filename.read_text())['dispatch_usage']['measurement_key']
                            events += [e for e in self.data()['events'] if e.get('source')=='trace.native-usage' and e['source_id']==key]
                        base['events'] += list(reversed(events)) if reverse else events
                        db.import_bundle(base);db.import_bundle(base)
                        measured=sum(e['detail']['usage']['measurements']['total_tokens'] for e in db.request('sample-request')['events'] if e['kind']=='usage')
                        self.assertEqual(measured+(0 if original_event else 120),190 if turns==1 else 230)
                        restored=Store(self.inputs/('restored'+label+'.sqlite3'))
                        try:
                            data=db.request('sample-request');bundle=dict(schema_version=1,**{k:data[k] for k in ('requests','actors','events','collections')})
                            restored.import_bundle(bundle);restored.import_bundle(bundle)
                            self.assertEqual(restored.request('sample-request')['actors'],data['actors'])
                        finally:restored.close()
                    finally:db.close()

    def test_selected_cli_fake_native_and_safe_error(self):
        worker = self.followup_fixture()
        from lifecycle_io import digest
        import draft_coordinator_binding as draft
        import subprocess
        Path(self.config["directory"]).mkdir(mode=0o700)
        worker.chmod(0o600); self.db.chmod(0o600)
        recipe = self.save("draft-recipe.json", dict(schema_version=1, hook_config=str(self.inputs/"config.json"),
            operation_id="operation", session_file=str(worker), session_id="worker_session", native_turn_id="later",
            scope="single_work", source_sha256=hashlib.sha256(worker.read_bytes()).hexdigest(),
            config_sha256=hashlib.sha256((self.inputs/"config.json").read_bytes()).hexdigest(),
            registration_sha256=digest(self.ledger["operations"]["operation"])))
        generated=self.root/"generated.json"
        child=subprocess.run([sys.executable,draft.__file__,"--worker","--input",str(recipe),"--output",str(generated)],capture_output=True,text=True,timeout=30)
        self.assertEqual(child.returncode,0,child.stdout)
        self.assertEqual(json.loads(generated.read_bytes()),json.loads((self.inputs/"later.json").read_bytes()))
        self.manifest["worker_sources"][1]["selection_file"]=str(generated)
        self.save_manifest()
        self.native.return_value['result']['worker']['startOptions']['launch']['requested'].update(model=None, effort=None)
        import subprocess
        fake=self.root/'fake-native'
        fake.write_text('#!'+sys.executable+'\nimport json\nprint('+repr(json.dumps(self.native.return_value))+')\n')
        fake.chmod(0o700)
        args=[sys.executable,str(Path(collector.__file__)), '--manifest',str(self.inputs/'manifest.json'),'--directory',str(self.out),'--orca-cli',str(fake)]
        result=subprocess.run(args,capture_output=True,text=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(len(json.loads(result.stdout)['measurement_keys']),3)
        fake.write_text('#!'+sys.executable+'\nprint("RAW_NATIVE_SENTINEL")\n');fake.chmod(0o700)
        bad=subprocess.run(args,capture_output=True,text=True,timeout=30)
        self.assertEqual(bad.returncode,2);self.assertNotIn('RAW_NATIVE_SENTINEL',bad.stdout+bad.stderr)

    def test_append_gaps_are_current_separate_immutable_records(self):
        worker=self.followup_fixture(); first=self.run_collect()
        before=self.data(); evidence={p:p.read_bytes() for p in self.out.glob('batch.worker.*.json')}
        gap=Path(first['gap_observation']['path']);old=gap.read_bytes()
        with worker.open('a') as stream:
            for row in [boundary('task_started','unbound_open'),context()]:stream.write(json.dumps(row)+'\n')
        current=self.run_collect()
        self.assertEqual(len(current['unmeasured_turns']),2)
        self.assertEqual(current['unmeasured_turns'][-1]['reason'],'unselected_open_turn')
        self.assertNotEqual(current['gap_observation'],first['gap_observation'])
        self.assertEqual(gap.read_bytes(),old);self.assertEqual(before,self.data())
        self.assertTrue(all(p.read_bytes()==b for p,b in evidence.items()))

    def test_gap_limit_and_native_recheck_rollback(self):
        worker=self.followup_fixture();before=self.data()
        with worker.open('a') as stream:
            for n in range(1001):stream.write(json.dumps(boundary('task_started','gap_'+str(n)))+'\n')
        with self.assertRaisesRegex(ValueError,'gap_observation_limit_exceeded'):self.run_collect()
        self.assertEqual(before,self.data())

    def test_selected_late_input_and_native_mutations_rollback(self):
        self.followup_fixture();before=self.data();calls=0
        original=collector.Store.import_bundle
        def mutate(store,bundle):
            if store.path==self.db:
                p=self.inputs/'later.json';p.write_text(p.read_text()+' ')
            return original(store,bundle)
        with patch.object(collector.Store,'import_bundle',mutate):
            with self.assertRaises(Exception):self.run_collect()
        self.assertEqual(before,self.data())

    def test_followup_all_messages_before_measurement_and_routing(self):
        worker=self.followup_fixture()
        self.manifest['worker_sources']=self.manifest['worker_sources'][:2]
        binding=json.loads((self.inputs/'later.json').read_text())
        rows=[json.loads(v) for v in worker.read_text().splitlines()]
        message=copy.deepcopy(rows[8]);message['payload']['internal_chat_message_metadata_passthrough']=dict(turn_id='later')
        rows.insert(9,message)
        binding['messages'].append(dict(line=10,sha256=binding['messages'][0]['sha256']))
        self.save('later.json',binding);self.save_manifest()
        worker.write_text(''.join(json.dumps(v)+'\n' for v in rows))
        self.assertEqual(len(self.run_collect()['measurement_keys']),2)
        old=self.data()
        binding['messages'].pop();self.save('later.json',binding)
        with self.assertRaises(ValueError):self.run_collect()
        self.assertEqual(old,self.data())

    def test_gap_size_bound_and_boundary_reasons(self):
        from native_record import read_session
        worker=self.followup_fixture()
        data=read_session(self.project,worker,'worker_session')
        oversized={}
        for n in range(20):
            d=dict(data,path=Path('/'+str(n)+'/'+'a'*4000))
            oversized[(str(d['path']),'worker_session')]=d
        self.out.mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError,'gap_observation_size_exceeded'):
            collector.gap_observation(self.manifest,dict(manifest_sha256='a'*64),oversized,[],self.out,self.project)
        data=dict(data,boundaries=[dict(kind='task_started',turn_id='gap',line=2,time=None),dict(kind='turn_aborted',turn_id='gap',line=4,time=None)])
        result=collector.gap_observation(self.manifest,dict(manifest_sha256='a'*64),{('source','worker_session'):data},[],self.out,self.project)
        self.assertEqual(result['unmeasured_turns'][0]['reason'],'unselected_aborted_turn')
        data['boundaries'].append(dict(kind='task_complete',turn_id='gap',line=5,time=None))
        result=collector.gap_observation(self.manifest,dict(manifest_sha256='a'*64),{('source','worker_session'):data},[],self.out,self.project)
        self.assertEqual(result['unmeasured_turns'][0]['reason'],'ambiguous_turn_boundaries')

    def test_abbreviated_v1_legacy_keeps_no_followup_compatibility(self):
        self.followup_fixture();self.run_collect()
        from trace_usage import validate_owner_legacy
        original=json.loads((self.out/'batch.worker.0.json').read_text())['dispatch_usage']
        abbreviated=copy.deepcopy(original)
        for field in ('increments','request_binding','baseline','final'):abbreviated.pop(field)
        validate_owner_legacy(abbreviated,original)
        with self.assertRaises(ValueError):validate_owner_legacy(abbreviated,original,strict_original=True)

    def test_v4_requires_equal_original_in_all_legacy_import_orders(self):
        self.followup_fixture();self.run_collect()
        from trace_usage import validate_usage
        original=json.loads((self.out/'batch.worker.0.json').read_text())['dispatch_usage']
        different=copy.deepcopy(original)
        different['baseline'].update(line=1,method='prior_turn_counter')
        different['baseline']['values'].update(input_tokens=10,output_tokens=4,total_tokens=14)
        different['final']['values'].update(input_tokens=110,output_tokens=24,total_tokens=134)
        validate_usage(different)
        actor=next(a for a in self.data()['actors'] if a['id']=='followup-worker')
        actor['usage']=different
        usage_events=[e for e in self.data()['events'] if e['kind']=='usage']
        first=next(e for e in usage_events if e['detail']['usage']['version']==1)
        later=next(e for e in usage_events if e['detail']['usage']['version']==4)
        for order in ('legacy-original-followup','legacy-followup-original','events-legacy'):
            db=Store(self.inputs/(order+'.sqlite3'))
            try:
                base=load_bundle(Path(__file__).parent/'fixtures/traces/sample.json')
                bare=copy.deepcopy(actor);bare.pop('usage')
                base['actors'].append(actor if order!='events-legacy' else bare);db.import_bundle(base)
                event_bundle=lambda items:dict(schema_version=1,requests=[],actors=[],events=items,collections=[])
                if order=='legacy-original-followup':
                    db.import_bundle(event_bundle([first]));next_bundle=event_bundle([later])
                elif order=='legacy-followup-original':
                    db.import_bundle(event_bundle([later]));next_bundle=event_bundle([first])
                else:
                    db.import_bundle(event_bundle([first,later]));next_bundle=dict(schema_version=1,requests=[],actors=[actor],events=[],collections=[])
                before=db.request('sample-request')
                with self.assertRaises(ValueError):db.import_bundle(next_bundle)
                self.assertEqual(before,db.request('sample-request'))
            finally:db.close()

    def test_saved_worker_recovery_rejects_changed_registered_run(self):
        self.followup_fixture();self.run_collect()
        from completion_recovery import coordinator_coverage
        op=copy.deepcopy(self.ledger['operations']['operation']);op['run_id']='changed'
        count,errors=coordinator_coverage(self.store,{'sample-request'},{'operation':dict(operation=op,ready=True)})
        self.assertEqual(count,0);self.assertEqual(len(errors),2)


if __name__=='__main__':unittest.main()
