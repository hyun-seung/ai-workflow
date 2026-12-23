import copy
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]/'scripts'))
import completion_hook as hook
import dispatch_guard as guard
from trace_store import Store, load_bundle
from test_native_record import event, context, assigned
from test_dispatch_usage import count, boundary


class WorkerResponseHookTests(unittest.TestCase):
    def setUp(self):
        from test_native_record import WorkerResponseFixture
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.f=WorkerResponseFixture(self.tmp.name)
        self.store=Store(self.f.private/'trace.sqlite3');self.addCleanup(self.store.close)
        bundle=load_bundle(Path(__file__).parent/'fixtures/traces/sample.json')
        bundle['actors'][1].update(role='backend',provider='codex');self.store.import_bundle(bundle)
        self.config=dict(version=1,project=str(self.f.project),ledger=str(self.f.private/'dispatches.json'),
            directory=str(self.f.private/'hooks'),trace_db=str(self.store.path) if hasattr(self.store,'path') else str(self.f.private/'trace.sqlite3'),coordinator='coordinator_example')
        self.config_path=self.f.private/'config.json';self.write(self.config_path,self.config)
        self.ledger=dict(version=1,coordinator='coordinator_example',requests={},operations=dict(example=self.f.operation))
        self.write_ledger()
        self.payload=dict(hook_event_name='Stop',session_id='session_example',turn_id='turn_one',cwd=str(self.f.project),
            transcript_path=str(self.f.source),stop_hook_active=False)

    def write(self,path,value):path.write_text(json.dumps(value));path.chmod(0o600)
    def write_ledger(self):self.write(Path(self.config['ledger']),self.ledger)
    def config_now(self):return hook.load_config(self.config_path)
    def run_collect(self,**extra):
        args=dict(accounting_source='token_usage_record',worker_snapshot=str(self.f.snapshot));args.update(extra)
        return hook.collect(self.config_now(),self.payload,attempts=1,delay=0,**args)
    def rows(self):return self.store.db.execute('SELECT * FROM records ORDER BY kind,id').fetchall()
    def usage(self):return [e for e in self.store.request('sample-request')['events'] if e['kind']=='usage']
    def receipt(self):
        from lifecycle_io import digest
        key=digest(dict(session=self.payload['session_id'],turn=self.payload['turn_id']))
        path=Path(self.config['directory'])/(key+'.receipt.json')
        return path,json.loads(path.read_text())
    def opt_forward(self):
        ledger=guard.Ledger(self.f.private,self.f.project,'coordinator_example')
        self.ledger['operations']={};self.write_ledger()
        plan=dict(self.f.operation['plan'],action='start',worktree='current')
        self.f.operation['plan']=hook.prepare_forward_collection(ledger,'sample-request','example',plan,str(self.config_path))
        self.ledger['operations']['example']=self.f.operation;self.write_ledger()

    def automatic_mode(self):
        """Shared fictional registration and finite native CLI for selected tests."""
        self.opt_forward()
        self.f.operation['plan']['usage_response']=dict(version=1,accounting_source='token_usage_record',
            root_actor_id='sample-coordinator')
        self.f.operation.update(returncode=0,receipt=dict(ok=True,result=dict(
            taskId='task_example',dispatchId='ctx_example',runId='run_example')))
        self.ledger['requests']['sample-request']=dict(max_active_workers=1,max_dispatches_per_request=6)
        self.write_ledger()
        snapshot=json.loads(self.f.snapshot.read_text())
        snapshot['result']['dispatch'].update(hostScope=dict(kind='local'),runId='run_example',status='completed')
        snapshot['result']['worker'].update(state='succeeded')
        snapshot['result']['observation']=dict(exactWorker=True,status='exited')
        self.native_raw=(json.dumps(snapshot,indent=3)+'\n').encode()
        self.native_reply=self.f.private/'native-reply.json';self.native_reply.write_bytes(self.native_raw)
        self.native_calls=self.f.private/'native-calls.jsonl'
        self.native=self.f.private/'native-mock'
        self.native.write_text('#!'+sys.executable+'\nimport json,sys\nfrom pathlib import Path\n'+
            'with Path('+repr(str(self.native_calls))+').open("a") as stream: stream.write(json.dumps(sys.argv[1:])+"\\n")\n'+
            'if sys.argv[1:3]==["orchestration","worker-show"]: sys.stdout.buffer.write(Path('+repr(str(self.native_reply))+').read_bytes())\n'+
            'elif sys.argv[1:3]==["orchestration","worker-start"]: print('+repr(json.dumps(self.f.operation['receipt']))+')\n'+
            'else: sys.exit(3)\n')
        self.native.chmod(0o700)
        return self.native

    def acquire(self):
        ledger=guard.Ledger(self.f.private,self.f.project,'coordinator_example')
        return guard.acquire_response(ledger,'example',self.native)

    def test_first_durable_pin_and_programmatic_replay(self):
        original=hook.bounded_save;seen=[];before=self.rows()
        def check(path,value,project):
            if not seen:
                self.assertEqual(value['version'],2);self.assertEqual(value['status'],'pending')
                self.assertIn('worker_snapshot_evidence',value);self.assertNotIn('snapshot',value)
                self.assertEqual(before,self.rows());self.assertFalse(list(Path(self.config['directory']).glob('*.metadata.json')))
            seen.append(str(path));return original(path,value,project)
        with patch.object(hook,'bounded_save',side_effect=check):row=self.run_collect()
        self.assertEqual(row['status'],'collected');self.assertEqual(row['version'],2)
        self.assertEqual(self.usage()[0]['detail']['usage']['version'],5)
        before=self.rows();self.assertTrue(self.run_collect(worker_snapshot=None)['replay']);self.assertEqual(before,self.rows())
        with self.assertRaises(ValueError):hook.collect(self.config_now(),self.payload,attempts=1,delay=0)

    def test_manual_saved_original_and_followup_verify_without_stop_receipts(self):
        for later in (False,True):
            record=self.f.record(later);event=hook.event_input(dict(self.payload,turn_id='turn_two' if later else 'turn_one'))
            pin=record['worker_snapshot_evidence']
            hook.saved_record(self.config_now(),event,'example',self.f.operation,record,worker_snapshot_evidence=pin)
            hook.verify_saved_measurement(self.config_now(),event,self.f.operation,record,worker_snapshot_evidence=pin)
        self.assertFalse(list(Path(self.config['directory']).glob('*.receipt.json')));self.assertFalse(self.usage())

    def test_pending_before_measurement_retains_pin_and_refuses_legacy_upgrade(self):
        original=copy.deepcopy(self.f.rows);self.f.rows=self.f.rows[:6];self.f.save()
        row=self.run_collect();self.assertEqual(row['status'],'pending');self.assertNotIn('snapshot',row)
        self.assertIn('worker_snapshot_evidence',row);self.assertFalse(self.usage())
        self.f.rows=original;self.f.save()
        self.assertEqual(self.run_collect(worker_snapshot=None)['status'],'collected')

    def test_followup_requires_original_v5_stop_anchor(self):
        self.opt_forward();self.payload['turn_id']='turn_two'
        row=self.run_collect();self.assertEqual(row['status'],'pending');self.assertFalse(self.usage())
        self.payload['turn_id']='turn_one';self.assertEqual(self.run_collect()['status'],'collected')
        self.payload['turn_id']='turn_two';self.assertEqual(self.run_collect(worker_snapshot=None)['status'],'collected')
        self.assertEqual({e['detail']['usage']['version'] for e in self.usage()},{5,6})
        self.assertTrue(self.run_collect()['replay'])
        import completion_recovery
        status=completion_recovery.inspect(self.config_now(),'sample-request')
        self.assertEqual(status['coverage_summary']['verified_worker_receipts'],2)
        self.assertEqual(status['operations'][0]['original_stop_status'],'verified')
        self.payload['turn_id']='turn_one';path,_=self.receipt();path.unlink()
        self.payload['turn_id']='turn_two'
        with self.assertRaises(ValueError):self.run_collect()

    def test_receipt_marker_removal_and_version_downgrade_refuse(self):
        self.run_collect();path,row=self.receipt();before=self.rows()
        for kind in ('family','pin','version','operation','partial'):
            bad=copy.deepcopy(row)
            if kind=='family':bad.pop('accounting_source')
            elif kind=='pin':bad.pop('worker_snapshot_evidence')
            elif kind=='version':bad['version']=1
            elif kind=='operation':bad['operation_binding']['run_id']='other'
            else:bad['snapshot']={}
            self.write(path,bad)
            with self.subTest(kind=kind),self.assertRaises(ValueError):self.run_collect()
            self.assertEqual(before,self.rows())
        self.write(path,row)

    def saved_state(self):
        paths=[self.f.source,self.f.snapshot,*Path(self.config['directory']).glob('*.json')]
        return (self.rows(),self.store.db.execute('SELECT * FROM collections ORDER BY id').fetchall(),
                {str(p):(p.read_bytes(),p.stat().st_ino,p.stat().st_mode) for p in paths})

    def test_collected_replay_refuses_forged_event_ids_before_append(self):
        self.run_collect();path,row=self.receipt()
        for event_id in ('usage:forged','usage:'+'0'*64):
            with self.subTest(event_id=event_id):
                self.write(path,dict(row,event_id=event_id));before=self.saved_state()
                with patch.object(hook,'append_usage',side_effect=AssertionError('append before verification')):
                    with self.assertRaisesRegex(ValueError,'recovery_usage_binding_mismatch'):self.run_collect()
                self.assertEqual(before,self.saved_state())
        self.write(path,row)
        before=self.saved_state();replay=self.run_collect(worker_snapshot=None)
        self.assertTrue(replay['replay']);self.assertEqual(replay['event_id'],row['event_id'])
        self.assertEqual(before,self.saved_state())

    def test_collected_replay_refuses_missing_or_conflicting_database_before_append(self):
        row=self.run_collect();eid=row['event_id']
        original=self.store.db.execute("SELECT body FROM records WHERE kind='event' AND id=?",(eid,)).fetchone()[0]
        for drift in ('missing','body','request','owner','usage'):
            with self.subTest(drift=drift):
                event=json.loads(original)
                if drift=='body':event['source_id']='wrong-source'
                elif drift=='request':event['request_id']='other-request'
                elif drift=='owner':event['actor_id']='sample-coordinator'
                elif drift=='usage':event['detail']['usage']['measurements']['total_tokens']+=1
                with self.store.db:
                    if drift=='missing':self.store.db.execute("DELETE FROM records WHERE kind='event' AND id=?",(eid,))
                    else:self.store.db.execute("UPDATE records SET body=? WHERE kind='event' AND id=?",(json.dumps(event),eid))
                before=self.saved_state()
                reason='usage_missing_from_database' if drift=='missing' else 'usage_database_binding_or_value_mismatch'
                with patch.object(hook,'append_usage',side_effect=AssertionError('append before verification')):
                    with self.assertRaisesRegex(ValueError,reason):self.run_collect()
                self.assertEqual(before,self.saved_state())
                with self.store.db:
                    if drift=='missing':self.store.db.execute("INSERT INTO records(kind,id,request_id,body) VALUES('event',?,'sample-request',?)",(eid,original))
                    else:self.store.db.execute("UPDATE records SET body=? WHERE kind='event' AND id=?",(original,eid))

    def test_collected_rechecks_snapshot_native_owner_config_and_operation(self):
        self.run_collect();before=self.rows();raw=self.f.snapshot.read_bytes();source=self.f.source.read_bytes()
        self.f.snapshot.unlink()
        with self.assertRaises((ValueError,OSError)):self.run_collect(worker_snapshot=None)
        self.f.snapshot.write_bytes(raw);self.f.snapshot.chmod(0o600)
        with self.assertRaises(ValueError):self.run_collect(worker_snapshot=None) # Equal bytes, replaced inode.
        self.assertEqual(before,self.rows())


class AutomaticResponseTests(unittest.TestCase):
    def setUp(self):
        self.h=WorkerResponseHookTests();self.h.setUp();self.addCleanup(self.h.doCleanups)
        self.h.automatic_mode()

    def collect(self):return hook.collect(self.h.config_now(),self.h.payload,attempts=1,delay=0)

    def cli(self):
        return subprocess.run([sys.executable,hook.__file__,'--config',str(self.h.config_path)],
            input=json.dumps(self.h.payload),capture_output=True,text=True,timeout=15)

    def test_partial_prefix_first_stop_is_saved_before_retry(self):
        h=self.h;h.f.rows=h.f.rows[:3];h.f.save()
        h.f.operation.update(state='launching',task_id=None,dispatch_id=None,run_id=None);h.write_ledger()
        result=hook.collect(h.config_now(),h.payload,attempts=1,delay=0)
        self.assertEqual(result['status'],'waiting')
        paths=list(Path(h.config['directory']).glob('*.waiting.json'))
        self.assertEqual(len(paths),1)
        self.assertEqual(json.loads(paths[0].read_text())['binding']['event'],hook.event_input(h.payload))
        self.assertFalse(h.usage())

    def test_assignment_flush_before_native_binding_is_unresolved(self):
        h=self.h;h.f.operation.update(state='launching',task_id=None,dispatch_id=None,run_id=None);h.write_ledger()
        result=self.collect();self.assertEqual((result['status'],result['issue']),('waiting','waiting_native_binding'))
        wait=hook.waiting_path(h.config,h.payload);raw=wait.read_bytes()
        h.f.operation.update(state='bound',task_id='task_example',dispatch_id='ctx_example',run_id='run_example');h.write_ledger()
        h.acquire();self.assertEqual(self.collect()['status'],'collected');self.assertEqual(wait.read_bytes(),raw)

    def test_private_selected_option_error(self):
        result=subprocess.run([sys.executable,str(Path(guard.__file__)), 'start',
            '--usage-accounting-source','private invalid choice'],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,2)
        self.assertEqual(result.stderr,'Delegation stopped: usage_response_invalid_arguments\n')

    def test_saved_prefix_restart_flush_original_then_actual_followup(self):
        import completion_recovery as recovery
        h=self.h;full=copy.deepcopy(h.f.rows);h.f.rows=full[:3];h.f.save()
        h.f.operation.update(state='launching',task_id=None,dispatch_id=None,run_id=None);h.write_ledger()
        self.assertEqual(self.cli().stdout,'{"systemMessage": "Usage collection pending: source turn is unregistered or not closed."}\n')
        wait=hook.waiting_path(h.config,h.payload);raw=wait.read_bytes();inode=wait.stat().st_ino
        for _ in range(2):self.assertEqual(self.collect()['status'],'waiting')
        status=recovery.inspect(h.config_now(),'sample-request')
        self.assertEqual(status['counts']['waiting'],1);self.assertEqual(status['coverage_summary']['verified_worker_receipts'],0)
        h.f.operation.update(state='bound',task_id='task_example',dispatch_id='ctx_example',run_id='run_example');h.write_ledger()
        h.acquire();h.f.rows=full[:7]
        with h.f.source.open('a') as stream:stream.write(''.join(json.dumps(row)+'\n' for row in full[3:7]))
        result=subprocess.run([sys.executable,recovery.__file__,'--config',str(h.config_path),'retry',
            '--operation-id','example','--receipt-key',wait.name.removesuffix('.waiting.json')],capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,(result.stdout,result.stderr));self.assertEqual(len(h.usage()),1)
        self.assertEqual((wait.read_bytes(),wait.stat().st_ino),(raw,inode))
        h.f.rows=full
        with h.f.source.open('a') as stream:stream.write(''.join(json.dumps(row)+'\n' for row in full[7:]))
        h.payload['turn_id']='turn_two'
        self.assertEqual(self.cli().stdout,'{}\n')
        self.assertEqual([e['detail']['usage']['version'] for e in h.usage()],[5,6])
        self.assertEqual([e['detail']['usage']['measurements']['total_tokens'] for e in h.usage()],[120,60])
        before=h.rows();self.assertEqual(self.cli().stdout,'{}\n');self.assertEqual(before,h.rows())
        status=recovery.inspect(h.config_now(),'sample-request')
        self.assertEqual(status['counts']['collected'],1);self.assertEqual(status['coverage_summary']['verified_worker_receipts'],2)
        self.assertEqual(status['coverage_summary']['recorded_coordinator_turns'],0)

    def test_acquired_original_followup_and_selected_explicit_pin_refusal(self):
        h=self.h;acquired=h.acquire()
        self.assertEqual(Path(acquired['path']).read_bytes(),h.native_raw)
        before=h.rows()
        with self.assertRaisesRegex(ValueError,'worker_snapshot_changed'):
            h.run_collect() # Manual path cannot replace the acquired snapshot.
        self.assertEqual(before,h.rows());self.assertEqual(self.collect()['status'],'collected')
        h.payload['turn_id']='turn_two';self.assertEqual(self.collect()['status'],'collected')
        self.assertEqual(len(h.usage()),2)

    def test_closed_unmatched_conflict_and_mixed_candidates_preserve_wait(self):
        h=self.h;full=copy.deepcopy(h.f.rows);h.f.rows=full[:3];h.f.save();self.collect()
        wait=hook.waiting_path(h.config,h.payload);raw=wait.read_bytes();before=h.rows()
        h.f.rows.append(boundary('task_complete'));h.f.save()
        with self.assertRaisesRegex(ValueError,'closed_unmatched'):self.collect()
        h.f.rows=full;h.f.rows[3]=assigned(task='task_other',dispatch='ctx_other');h.f.save()
        with self.assertRaises(ValueError):self.collect()
        h.f.rows=full[:3];h.f.save()
        other=copy.deepcopy(h.f.operation);other['plan'].pop('usage_response');other.update(state='unknown',task_id=None,dispatch_id=None,run_id=None)
        h.ledger['operations']['other']=other;h.write_ledger()
        with self.assertRaisesRegex(ValueError,'ambiguous_hook_operation'):self.collect()
        self.assertEqual(wait.read_bytes(),raw);self.assertEqual(before,h.rows());self.assertFalse(h.usage())

    def test_positive_source_and_ignored_exclusions_make_no_capsule(self):
        h=self.h
        h.f.rows[0]['payload']['id']='other-session';h.f.save()
        self.assertEqual(self.collect()['status'],'ignored')
        h.f.rows[0]['payload']['id']='session_example';h.f.rows[0]['payload']['cwd']=str(h.f.root);h.f.save()
        self.assertEqual(self.collect()['status'],'ignored')
        h.f.rows[0]['payload']['cwd']=str(h.f.project);h.f.rows[3]=assigned(task='task_other',dispatch='ctx_other');h.f.save()
        self.assertEqual(self.collect()['status'],'ignored')
        h.config['ignored_session_ids']=['session_example'];h.write(h.config_path,h.config)
        h.f.source.unlink();self.assertEqual(self.collect()['reason'],'explicit_session_exclusion')
        self.assertFalse(list(Path(h.config['directory']).glob('*.waiting.json')));self.assertFalse(h.usage())

    def test_root_exclusion_requires_real_provider_session_evidence(self):
        from test_native_turn_record import NativeTurnTests
        from trace_usage import import_usage
        h=self.h;n=NativeTurnTests();n.setUp();self.addCleanup(n.doCleanups)
        n.root=h.f.project;n.rows[0]['payload']['cwd']=str(n.root)
        record=n.inspect();record_path=h.f.private/'coordinator.json';h.write(record_path,record)
        import_usage(h.store,record_path)
        before=h.rows();h.f.rows=h.f.rows[:3];h.f.save()
        self.assertEqual(self.collect()['reason'],'positively_excluded_source')
        self.assertEqual(before,h.rows());self.assertFalse(list(Path(h.config['directory']).glob('*.waiting.json')))
        # Orca session text alone is not a provider-session registration.
        h.payload['session_id']='coordinator_example';h.f.rows[0]['payload']['id']='coordinator_example';h.f.save()
        self.assertEqual(self.collect()['status'],'waiting')

    def test_saved_unknown_denied_and_unanchored_closed_followup_stay_blocked(self):
        import completion_recovery as recovery
        h=self.h;full=copy.deepcopy(h.f.rows);h.f.rows=full[:3];h.f.save();self.collect()
        wait=hook.waiting_path(h.config,h.payload);raw=wait.read_bytes();before=h.rows()
        for state in ('unknown','not_started'):
            h.f.operation['state']=state;h.write_ledger()
            with self.assertRaisesRegex(ValueError,'native_binding_unresolved'):self.collect()
            self.assertEqual(wait.read_bytes(),raw);self.assertEqual(before,h.rows())
        h.f.operation['state']='bound';h.write_ledger();h.acquire();h.f.rows=full;h.f.save()
        h.payload['turn_id']='turn_two'
        with self.assertRaisesRegex(ValueError,'closed_unmatched'):self.collect()
        status=recovery.inspect(h.config_now(),'sample-request')
        self.assertEqual(status['counts']['needs_attention'],1)
        self.assertTrue(any(row['reason']=='usage_response_closed_unmatched' for row in status['receipts']))
        self.assertFalse(list(Path(h.config['directory']).glob('*.receipt.json')));self.assertFalse(h.usage())

    def test_full_combined_inventory_refuses_without_eviction_or_usage(self):
        h=self.h;h.f.rows=h.f.rows[:3];h.f.save()
        directory=Path(h.config['directory']);directory.mkdir(mode=0o700)
        for n in range(1000):
            path=directory/(format(n,'064x')+'.waiting.json');h.write(path,{})
        before=h.rows()
        with self.assertRaisesRegex(ValueError,'inventory_limit'):self.collect()
        self.assertEqual(len(list(directory.iterdir())),1000);self.assertEqual(before,h.rows())

    def test_fresh_selected_replay_tamper_refuses_without_database_repair(self):
        import completion_recovery as recovery
        h=self.h;acquired=h.acquire();self.collect();before=h.rows()
        receipt_path,row=h.receipt();wait=hook.waiting_path(h.config,h.payload);wait_raw=wait.read_bytes()
        for field in ('plan','config','selection','event'):
            bad=json.loads(wait_raw)
            if field=='plan':bad['binding']['plan_sha256']='0'*64
            elif field=='config':bad['binding']['config_sha256']='0'*64
            elif field=='selection':bad['binding']['selection']['root_actor_id']='other'
            else:bad['binding']['event']['transcript_path']=str(h.f.root/'other.jsonl')
            h.write(wait,bad)
            with self.subTest(field=field),self.assertRaises(ValueError):self.collect()
            self.assertEqual(recovery.inspect(h.config_now(),'sample-request')['counts']['needs_attention'],1)
            self.assertEqual(before,h.rows())
        wait.write_bytes(wait_raw)
        with h.store.db:h.store.db.execute("DELETE FROM records WHERE kind='event' AND id=?",(row['event_id'],))
        missing=h.rows()
        with patch.object(hook,'append_usage',side_effect=AssertionError('repair forbidden')):
            with self.assertRaisesRegex(ValueError,'usage_missing_from_database'):self.collect()
        self.assertEqual(missing,h.rows())


class CompletionHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve();self.project=self.root/'project';self.project.mkdir()
        self.private=self.root/'private';self.private.mkdir(mode=0o700)
        self.db=self.private/'trace.sqlite3';self.store=Store(self.db);self.addCleanup(self.store.close)
        self.store.import_bundle(load_bundle(Path(__file__).parent/'fixtures/traces/sample.json'))
        self.source=self.root/'session.jsonl'
        self.rows=[event('session_meta',dict(id='session_example',cwd=str(self.project),source='vscode',originator='orca_desktop')),
                   boundary('task_started'),context(),assigned(),count(),boundary('task_complete')]
        self.write_source()
        self.plan=dict(project=str(self.project),agent='codex',usage_collection=dict(role='backend',actor_id='sample-worker',task_title='가상 hook 검증'))
        self.operation=dict(plan=self.plan,task_id='task_example',dispatch_id='ctx_example',run_id='run_example',request_id='sample-request',state='bound')
        self.ledger=dict(version=1,coordinator='coordinator_example',requests={},operations=dict(example=self.operation))
        self.config=dict(version=1,project=str(self.project),ledger=str(self.private/'dispatches.json'),
                         directory=str(self.private/'hooks'),trace_db=str(self.db),coordinator='coordinator_example')
        self.config_path=self.private/'config.json';self.save(self.config_path,self.config);self.write_ledger()
        self.payload=dict(hook_event_name='Stop',session_id='session_example',turn_id='turn_one',cwd=str(self.project),
                          transcript_path=str(self.source),stop_hook_active=False,last_assistant_message='PRIVATE_NOT_TO_STORE')

    def save(self,path,value):path.write_text(json.dumps(value));path.chmod(0o600)
    def write_source(self):self.source.write_text(''.join(json.dumps(r)+'\n' for r in self.rows))
    def write_ledger(self):self.save(Path(self.config['ledger']),self.ledger)
    def run_hook(self,**args):return hook.collect(hook.load_config(self.config_path),self.payload,attempts=2,delay=0,**args)
    def data(self):return self.store.request('sample-request')

    def cli(self, payload=None, *extra):
        return subprocess.run([sys.executable, hook.__file__, '--config', str(self.config_path), *extra],
                              input=json.dumps(self.payload if payload is None else payload),
                              capture_output=True, text=True, timeout=10)

    def test_explicit_ignore_precedes_source_retry_and_session_artifacts(self):
        self.config['ignored_session_ids']=['session_example'];self.save(self.config_path,self.config)
        self.source.unlink();before=self.data()
        with patch.object(hook,'read_session',side_effect=AssertionError('source read')), patch.object(hook.time,'sleep') as sleep:
            self.assertEqual(self.run_hook(),dict(status='ignored',reason='explicit_session_exclusion'))
            sleep.assert_not_called()
        self.assertFalse(Path(self.config['directory']).exists());self.assertEqual(before,self.data())
        result=self.cli();self.assertEqual(result.returncode,0);self.assertEqual(result.stdout,'{}\n')
        self.assertEqual(list(Path(self.config['directory']).glob('*.json')),[])
        self.assertEqual(before,self.data())
        with self.assertRaises(ValueError):self.run_hook_payload(dict(self.payload,hook_event_name='Other'))
        self.payload['cwd']=str(self.root)
        self.assertEqual(self.run_hook()['reason'],'different_project')

    def opt_forward(self):
        bundle=load_bundle(Path(__file__).parent/'fixtures/traces/sample.json')
        actor=copy.deepcopy(bundle['actors'][1]);actor.update(id='sample-backend',role='backend')
        bundle['actors']=[bundle['actors'][0],actor];bundle['events']=[]
        self.store.import_bundle(bundle)
        self.plan['usage_collection']['actor_id']='sample-backend'
        ledger = guard.Ledger(self.private, self.project, 'coordinator_example')
        self.ledger['operations'] = {}; self.write_ledger()
        self.plan.update(action='start', worktree='current')
        self.plan = hook.prepare_forward_collection(ledger, 'sample-request', 'example', self.plan, str(self.config_path))
        self.operation['plan'] = self.plan
        self.ledger['operations']['example'] = self.operation; self.write_ledger()

    def later_rows(self):
        return [boundary('task_started', 'turn_two'), context(),
                event('response_item', dict(role='user', content=[dict(type='input_text', text='Synthetic reply')])),
                count((150,30,90,7), (50,10,20,2)), boundary('task_complete','turn_two')]

    def account_alias(self):
        account = self.root/'account-home'
        account.symlink_to(self.root, target_is_directory=True)
        self.payload['transcript_path'] = str(account/self.source.name)
        return account

    def test_forward_account_alias_original_anchor_later_and_manual_replay(self):
        import completion_recovery as recovery
        self.opt_forward(); self.account_alias()
        original = self.run_hook()
        record = json.loads(Path(original['record_path']).read_text())
        self.assertEqual(record['source']['path'], str(self.source))
        self.assertEqual(record['source_binding']['declared_path'], self.payload['transcript_path'])
        removed = self.source.with_suffix('.removed'); self.source.rename(removed)
        with patch.object(hook, 'read_session', side_effect=AssertionError('raw read')):
            self.assertEqual(hook.original_anchor(self.config, 'example', self.operation)[1], record)
        removed.rename(self.source)
        self.rows += self.later_rows(); self.write_source(); self.payload['turn_id'] = 'turn_two'
        data = hook.read_session(self.project, self.payload['transcript_path'], 'session_example')
        manual = hook.forward_record(self.config, hook.event_input(self.payload), 'example', self.operation, data)
        self.assertEqual(manual['assignment_provenance']['source_path'], str(self.source))
        manual_path = self.private/'manual.json'; self.save(manual_path, manual)
        hook.append_usage(self.config, manual_path, self.plan['usage_collection'])
        before = self.data(); self.assertEqual(self.run_hook()['status'], 'collected')
        after = self.data()
        self.assertEqual([e for e in before['events'] if e['kind'] == 'usage'],
                         [e for e in after['events'] if e['kind'] == 'usage'])
        self.assertEqual(before['actors'], after['actors'])
        self.assertTrue(self.run_hook()['replay']); self.assertEqual(after, self.data())
        self.source.unlink()
        with patch.object(hook, 'read_session', side_effect=AssertionError('raw read')):
            self.assertEqual(recovery.inspect(self.config)['status'], 'observed_receipts_verified')

    def test_forward_alias_target_and_foreign_declared_source_refuse(self):
        self.opt_forward(); alias = self.account_alias(); self.run_hook(); before = self.data()
        other = self.root/'other'; other.mkdir()
        (other/self.source.name).write_bytes(self.source.read_bytes())
        alias.unlink(); alias.symlink_to(other, target_is_directory=True)
        with self.assertRaises(ValueError): self.run_hook()
        self.payload['turn_id'] = 'turn_two'; self.rows += self.later_rows(); self.write_source()
        (other/self.source.name).write_bytes(self.source.read_bytes())
        with self.assertRaisesRegex(ValueError, 'usage_forward_receipt_mismatch'): self.run_hook()
        self.payload['transcript_path'] = str(self.source)
        with self.assertRaisesRegex(ValueError, 'hook_event_binding_conflict'): self.run_hook()
        self.assertEqual(before, self.data())

    def test_forward_saved_pair_tampering_refuses_source_free(self):
        self.opt_forward(); self.account_alias(); receipt = self.run_hook()
        record = json.loads(Path(receipt['record_path']).read_text()); event_input = hook.event_input(self.payload)
        for key in ('declared_path', 'observed_path', 'session_id', 'measurement_key', 'version'):
            bad = copy.deepcopy(record); bad['source_binding'][key] = 'foreign'
            with self.subTest(key=key), patch.object(hook, 'read_session', side_effect=AssertionError('raw read')):
                with self.assertRaisesRegex(ValueError, 'usage_forward_receipt_mismatch'):
                    hook.saved_record(self.config, event_input, 'example', self.operation, bad)

    def test_forward_original_later_replay_and_source_free_recovery(self):
        import completion_recovery as recovery
        self.opt_forward(); before=self.data()['actors']; self.run_hook()
        self.rows += self.later_rows(); self.write_source(); self.payload['turn_id']='turn_two'
        result=self.run_hook(); self.assertEqual(result['status'],'collected')
        usage=[e for e in self.data()['events'] if e['kind']=='usage']
        self.assertEqual([e['detail']['usage']['version'] for e in usage], [1,4])
        self.assertEqual(usage[1]['detail']['usage']['measurements']['total_tokens'],60)
        self.assertEqual(before,self.data()['actors']); after=self.data()
        self.assertTrue(self.run_hook()['replay']); self.assertEqual(after,self.data())
        with patch.object(hook,'read_session',side_effect=AssertionError('source read')):
            status=recovery.inspect(self.config)
        self.assertEqual(status['status'],'observed_receipts_verified')
        self.assertEqual(status['operations'][0]['original_stop_status'],'verified')
        self.assertFalse(status['full_usage_complete'])

    def test_forward_missing_anchor_and_changed_config(self):
        self.opt_forward(); self.rows+=self.later_rows();self.write_source();self.payload['turn_id']='turn_two'
        result=self.run_hook();self.assertEqual(result['status'],'pending')
        self.assertEqual(result['issue'],'usage_forward_anchor_missing')
        self.config['ignored_session_ids']=[];self.save(self.config_path,self.config)
        with self.assertRaisesRegex(ValueError,'usage_forward_config_changed'): self.run_hook()

    def test_forward_rejects_new_assignment_routing_and_counter_changes(self):
        self.opt_forward();self.run_hook();base=copy.deepcopy(self.rows)
        for variant in ('assignment','routing','counter','duplicate','aborted','open'):
            self.rows=copy.deepcopy(base)+self.later_rows();self.payload['turn_id']='turn_two'
            if variant=='assignment':self.rows[-3]=assigned('foreign_task','foreign_dispatch')
            elif variant=='routing':self.rows[-3]['payload']['internal_chat_message_metadata_passthrough']={'turn_id':'foreign'}
            elif variant=='counter':self.rows[-2]=count((90,30,70,7),(0,10,0,2))
            elif variant=='duplicate':self.rows.append(boundary('task_complete','turn_two'))
            elif variant=='aborted':self.rows[-1]=boundary('turn_aborted','turn_two')
            else:self.rows.pop()
            self.write_source()
            try:result=self.run_hook();self.assertEqual(result['status'],'pending')
            except ValueError:pass
            self.assertEqual(len([e for e in self.data()['events'] if e['kind']=='usage']),1)

    def test_private_hook_parser_actual_cli(self):
        for flag in ('--config','--conf','--c'):
            for equals in (False,True):
                extra=[flag+'=/PRIVATE_SENTINEL'] if equals else [flag,'/PRIVATE_SENTINEL']
                result=subprocess.run([sys.executable,hook.__file__,*extra,'--unknown','PRIVATE_SENTINEL'],
                                      capture_output=True,text=True,timeout=10)
                self.assertEqual(result.returncode,2)
                self.assertEqual(result.stderr,'Usage collection failed: invalid_arguments\n')

    def test_forward_pending_v4_retry_and_counter_drift(self):
        import completion_recovery as recovery
        self.opt_forward();self.run_hook();self.rows+=self.later_rows();self.write_source();self.payload['turn_id']='turn_two'
        with patch.object(hook,'append_usage',side_effect=ValueError('synthetic_db_failure')):
            with self.assertRaisesRegex(ValueError,'synthetic_db_failure'): self.run_hook()
        key=hook.digest(dict(session='session_example',turn='turn_two'))
        self.assertEqual(recovery.inspect(self.config)['counts']['pending'],1)
        result=recovery.retry(self.config,'example',key);self.assertEqual(result['outcome'],'collected')
        self.rows[-2]=count((160,30,90,7),(60,10,20,2));self.write_source()
        with self.assertRaisesRegex(ValueError,'hook_measurement_changed'): self.run_hook()

    def test_forward_manual_v4_coexists_and_foreign_session_refuses(self):
        self.opt_forward();self.run_hook();self.rows+=self.later_rows();self.write_source();self.payload['turn_id']='turn_two'
        data=hook.read_session(self.project,self.source,'session_example')
        record=hook.forward_record(self.config,hook.event_input(self.payload),'example',self.operation,data)
        manual=self.private/'manual.json';self.save(manual,record)
        hook.append_usage(self.config,manual,self.plan['usage_collection']);before=self.data()
        self.run_hook()
        self.assertEqual(before['actors'],self.data()['actors'])
        self.assertEqual([e for e in before['events'] if e['kind']=='usage'],
                         [e for e in self.data()['events'] if e['kind']=='usage'])
        self.rows[0]['payload']['id']='other_session';self.write_source();self.payload['session_id']='other_session'
        with self.assertRaisesRegex(ValueError,'usage_forward_receipt_mismatch'):self.run_hook()

    def run_hook_payload(self,payload):
        return hook.collect(hook.load_config(self.config_path),payload,attempts=1,delay=0)

    def test_ignore_exact_boundary_and_invalid_lists(self):
        for ignored in [['session_exampl'],['session_example_extra'],[]]:
            self.config['ignored_session_ids']=ignored;self.save(self.config_path,self.config)
            self.rows[0]['payload']['id']='wrong';self.write_source()
            with self.subTest(ignored=ignored),self.assertRaisesRegex(ValueError,'session_identity_or_project_mismatch'):
                self.run_hook()
        for ignored in [None,'session_example',{},[1],[' session_example'],['session_example '],['*'],['bad\x00id'],
                        ['session_example','session_example'],['s'+str(i) for i in range(65)]]:
            self.config['ignored_session_ids']=ignored;self.save(self.config_path,self.config)
            with self.subTest(ignored=ignored),self.assertRaises(ValueError):hook.load_config(self.config_path)
            result=self.cli();self.assertEqual(result.returncode,0)
            self.assertEqual(json.loads(result.stdout),{'systemMessage':'Usage collection failed: invalid_ignored_session_ids'})
        self.assertFalse(Path(self.config['directory']).exists())

    def test_old_collected_binding_replays_with_routing_only_change(self):
        result=self.run_hook();files={p:p.read_bytes() for p in Path(self.config['directory']).glob('*.json')}
        self.assertEqual(result['binding']['config'],self.config)
        self.config['ignored_session_ids']=['other_session'];self.save(self.config_path,self.config)
        self.assertTrue(self.run_hook()['replay'])
        self.assertEqual(files,{p:p.read_bytes() for p in files})
        for key in ('coordinator','ledger','trace_db','directory','project','version'):
            config=hook.load_config(self.config_path);config[key]=str(config[key])+'_changed'
            self.assertNotEqual(hook.measurement_config(config),result['binding']['config'])
        config=hook.load_config(self.config_path);config['trace_db']=str(self.private/'other.sqlite3')
        with self.assertRaisesRegex(ValueError,'hook_event_binding_conflict'):
            hook.collect(config,self.payload,attempts=1,delay=0)

    def test_safe_error_output_without_diagnostics(self):
        import sqlite3
        for error,reason in [(FileNotFoundError('/PRIVATE'),'source_unavailable'),
                             (ValueError('unsupported_assignment_header'),'source_assignment_rejected'),
                             (ValueError('PRIVATE secret path'),'unknown')]:
            output=io.StringIO()
            with io.TextIOWrapper(io.BytesIO(json.dumps(self.payload).encode())) as stdin:
                with patch.object(hook,'Observation',side_effect=OSError('PRIVATE')), patch.object(hook,'read_session',side_effect=error), patch.object(sys,'stdin',stdin),patch.object(sys,'stdout',output):
                    self.assertEqual(hook.main(['--config',str(self.config_path)]),0)
            self.assertEqual(json.loads(output.getvalue()),{'systemMessage':'Usage collection failed: '+reason})
        output=io.StringIO()
        with io.TextIOWrapper(io.BytesIO(json.dumps(self.payload).encode())) as stdin:
            with patch.object(hook,'append_usage',side_effect=sqlite3.OperationalError('PRIVATE')),patch.object(sys,'stdin',stdin),patch.object(sys,'stdout',output):
                self.assertEqual(hook.main(['--config',str(self.config_path)]),0)
        self.assertIn('collection_database_error',output.getvalue());self.assertNotIn('PRIVATE',output.getvalue())

    def test_subprocess_safe_source_errors_and_print_hook_failure(self):
        for mutation,reason in [('missing','source_unavailable'),('identity','session_identity_or_project_mismatch'),
                                ('assignment','source_assignment_rejected')]:
            self.write_source()
            if mutation=='missing':self.source.unlink()
            elif mutation=='identity':
                rows=copy.deepcopy(self.rows);rows[0]['payload']['id']='wrong'
                self.source.write_text(''.join(json.dumps(r)+'\n' for r in rows))
            else:
                self.source.write_text(self.source.read_text().replace('task_example','bad task'))
            result=self.cli();self.assertEqual(result.returncode,0)
            self.assertEqual(json.loads(result.stdout),{'systemMessage':'Usage collection failed: '+reason})
            self.assertNotIn('Traceback',result.stderr)
        self.config['ignored_session_ids']=None;self.save(self.config_path,self.config)
        result=self.cli(None,'--print-hook');self.assertEqual(result.returncode,2)
        self.assertEqual(result.stderr,'Hook definition failed: invalid_ignored_session_ids\n')

    def test_closed_registered_stop_imports_once_and_preserves_actors(self):
        before=self.data();result=self.run_hook();after=self.data()
        usage=[e for e in after['events'] if e['kind']=='usage']
        self.assertEqual(result['status'],'collected');self.assertEqual(len(usage),1)
        self.assertEqual(usage[0]['detail']['usage']['measurements']['total_tokens'],120)
        self.assertEqual(before['actors'],after['actors']);self.assertFalse(result['worker_exit_verified'])
        self.assertTrue(self.run_hook()['replay']);self.assertEqual(after,self.data())
        text=''.join(p.read_text() for p in Path(self.config['directory']).glob('*.json'))
        self.assertNotIn('PRIVATE_NOT_TO_STORE',text);self.assertNotIn('PRIVATE_TASK_BODY',text)

    def test_stop_before_source_closes_remains_pending_and_later_replay_collects(self):
        final=self.rows.pop();self.write_source();before=self.data()
        self.assertEqual(self.run_hook()['status'],'pending');self.assertEqual(before,self.data())
        self.rows.append(final);self.write_source();self.assertEqual(self.run_hook()['status'],'collected')

    def test_bounded_async_flush_race_and_registration_race(self):
        final=self.rows.pop();self.write_source()
        def close(_):
            self.rows.append(final);self.write_source()
        with patch.object(hook.time,'sleep',side_effect=close) as sleeps:
            self.assertEqual(self.run_hook()['status'],'collected');self.assertEqual(sleeps.call_count,1)

    def test_unknown_operation_or_plain_coordinator_turn_is_ignored_without_per_session_files(self):
        self.operation['dispatch_id']='different';self.write_ledger();before=self.data()
        self.assertEqual(self.run_hook()['status'],'ignored');self.assertEqual(before,self.data())
        self.assertEqual(list(Path(self.config['directory']).glob('*')),[])
        self.payload['cwd']=str(self.root);self.assertEqual(self.run_hook()['reason'],'different_project')

    def test_bad_identity_aborted_missing_turn_wrong_request_and_actor_cannot_write_usage(self):
        before=self.data()
        self.payload['session_id']='wrong'
        with self.assertRaises(ValueError):self.run_hook()
        self.payload['session_id']='session_example';self.payload['turn_id']='different'
        self.assertEqual(self.run_hook()['status'],'pending')
        self.payload['turn_id']='turn_one';self.rows[-1]=boundary('turn_aborted');self.write_source()
        self.assertEqual(self.run_hook()['status'],'pending')
        self.assertEqual(self.data(),before)
        self.rows[-1]=boundary('task_complete');self.write_source();self.operation['request_id']='other';self.write_ledger()
        with self.assertRaises(ValueError):self.run_hook()
        self.assertEqual(before,self.data())

    def test_malformed_stop_and_nonfinite_payload_are_not_accepted(self):
        for key,value in [('hook_event_name','SessionEnd'),('transcript_path',None),('stop_hook_active',None),
                          ('turn_id','bad turn'),('analysis',float('inf'))]:
            p=dict(self.payload,**{key:value})
            with self.subTest(key=key),self.assertRaises((ValueError,TypeError)):hook.event_input(p)

    def test_private_config_scope_and_existing_db_are_required(self):
        original=copy.deepcopy(self.config)
        for key,value in [('coordinator','wrong'),('trace_db',str(self.private/'missing.sqlite3')),
                          ('project',str(self.root/'missing')),('ledger','relative.json')]:
            self.config=dict(original,**{key:value});self.save(self.config_path,self.config)
            with self.subTest(key=key),self.assertRaises(ValueError):self.run_hook()
        self.assertFalse((self.private/'missing.sqlite3').exists())

    def test_replay_checks_saved_hash_and_operation_binding(self):
        result=self.run_hook();record=Path(result['record_path']);old=record.read_bytes()
        record.write_text('{}')
        with self.assertRaisesRegex(ValueError,'hook_record_changed'):self.run_hook()
        record.write_bytes(old);self.operation['plan']['usage_collection']['task_title']='changed';self.write_ledger()
        with self.assertRaisesRegex(ValueError,'hook_operation_binding_changed'):self.run_hook()

    def test_failed_db_append_can_retry_without_losing_record_or_adding_twice(self):
        with patch.object(hook,'append_usage',side_effect=ValueError('simulated_db_failure')):
            with self.assertRaises(ValueError):self.run_hook()
        self.assertEqual(self.run_hook()['status'],'collected')
        self.assertTrue(self.run_hook()['replay'])
        self.assertEqual(len([e for e in self.data()['events'] if e['kind']=='usage']),1)

    def test_failed_append_pins_run_and_plan_before_any_retry(self):
        before=self.data()
        with patch.object(hook,'append_usage',side_effect=ValueError('simulated_db_failure')):
            with self.assertRaises(ValueError):self.run_hook()
        self.operation['run_id']='another_run'
        self.operation['plan']['usage_collection']['task_title']='Changed after failed import';self.write_ledger()
        with self.assertRaisesRegex(ValueError,'hook_operation_binding_changed'):self.run_hook()
        self.assertEqual(before,self.data())

    def test_pending_unclosed_turn_already_freezes_its_operation(self):
        self.rows.pop();self.write_source();self.assertEqual(self.run_hook()['status'],'pending')
        self.operation['plan']['usage_collection']['task_title']='changed pending title';self.write_ledger()
        with self.assertRaisesRegex(ValueError,'hook_operation_binding_changed'):self.run_hook()
        self.assertFalse(any(e['kind']=='usage' for e in self.data()['events']))

    def test_intent_recovers_crash_before_metadata_file_but_rejects_snapshot_tamper(self):
        real_save=hook.save
        def fail_metadata(path,*args):
            if str(path).endswith('.metadata.json'):raise OSError('simulated_crash')
            return real_save(path,*args)
        with patch.object(hook,'save',side_effect=fail_metadata):
            with self.assertRaises(OSError):self.run_hook()
        intent=next(Path(self.config['directory']).glob('*.receipt.json'))
        original=intent.read_bytes();value=json.loads(original)
        self.assertIn('snapshot',value);self.assertFalse(Path(value['record_path']).exists())
        value['snapshot']['recorded_at']='tampered';self.save(intent,value)
        with self.assertRaisesRegex(ValueError,'hook_record_changed'):self.run_hook()
        intent.write_bytes(original)
        self.assertEqual(self.run_hook()['status'],'collected')
        self.assertEqual(len([e for e in self.data()['events'] if e['kind']=='usage']),1)

    def test_malformed_ledger_and_deep_json_always_return_json_warning_without_traceback(self):
        cmd=[sys.executable,str(Path(hook.__file__)),'--config',str(self.config_path)]
        for ledger in [[],dict(self.ledger,operations=[]),dict(self.ledger,operations={'bad':None}),
                       dict(self.ledger,operations={'bad':{'plan':[]}})]:
            self.save(Path(self.config['ledger']),ledger)
            result=subprocess.run(cmd,input=json.dumps(self.payload),capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('systemMessage',json.loads(result.stdout));self.assertNotIn('Traceback',result.stderr)
        self.write_ledger()
        for depth in (65,2000):
            raw=json.dumps(self.payload)[:-1]+',"unused":'+'['*depth+'0'+']'*depth+'}'
            result=subprocess.run(cmd,input=raw,capture_output=True,text=True,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            out=json.loads(result.stdout);self.assertIn('systemMessage',out)
            self.assertFalse({'decision','continue'}&set(out));self.assertNotIn('Traceback',result.stderr)
        self.assertFalse(any(e['kind']=='usage' for e in self.data()['events']))

    def test_lock_prevents_concurrent_collection(self):
        from lifecycle_io import locked,digest
        key=digest(dict(session=self.payload['session_id'],turn=self.payload['turn_id']))
        path=Path(self.config['directory'])/(key+'.receipt.lock')
        with locked(path,self.project):
            with self.assertRaisesRegex(ValueError,'lifecycle_already_running'):self.run_hook()

    def test_same_dispatch_in_two_opt_in_operations_is_not_selected_arbitrarily(self):
        self.ledger['operations']['duplicate']=copy.deepcopy(self.operation);self.write_ledger()
        before=self.data()
        with self.assertRaisesRegex(ValueError,'ambiguous_hook_operation'):self.run_hook()
        self.assertEqual(self.data(),before)

    def test_launch_receipt_race_is_bounded_and_can_become_registered(self):
        self.operation['task_id']=self.operation['dispatch_id']=None;self.operation['state']='launching';self.write_ledger()
        def captured(_):
            self.operation.update(task_id='task_example',dispatch_id='ctx_example',state='bound');self.write_ledger()
        with patch.object(hook.time,'sleep',side_effect=captured) as sleeps:
            self.assertEqual(self.run_hook()['status'],'collected');self.assertEqual(sleeps.call_count,1)

    def test_success_replay_can_reimport_a_restored_database_without_adding_twice(self):
        self.run_hook()
        # Simulate restoring a DB snapshot from before the usage event existed.
        with self.store.db:
            self.store.db.execute("DELETE FROM records WHERE kind='event' AND json_extract(body,'$.kind')='usage'")
        self.assertTrue(self.run_hook()['replay'])
        self.assertEqual(len([e for e in self.data()['events'] if e['kind']=='usage']),1)
        self.assertTrue(self.run_hook()['replay'])

    def test_different_provider_or_changed_raw_source_is_not_promoted_to_usage(self):
        before=self.data();self.rows[0]['payload']['originator']='other_app';self.write_source()
        with self.assertRaises(ValueError):self.run_hook()
        self.rows[0]['payload']['originator']='orca_desktop';self.write_source()
        self.operation['plan']['agent']='claude';self.write_ledger()
        with self.assertRaises(ValueError):self.run_hook()
        self.assertEqual(before,self.data())

    def test_cli_definition_is_async_bounded_and_errors_never_request_continuation(self):
        script=Path(hook.__file__)
        cmd=[sys.executable,str(script),'--config',str(self.config_path)]
        r=subprocess.run(cmd+['--print-hook'],capture_output=True,text=True,timeout=10)
        self.assertEqual(r.returncode,0,r.stderr);definition=json.loads(r.stdout)
        handler=definition['hooks']['Stop'][0]['hooks'][0]
        self.assertTrue(handler['async']);self.assertEqual(handler['timeout'],30)
        self.assertFalse((self.project/'.codex/hooks.json').exists())
        for payload in [self.payload,dict(self.payload,session_id='wrong')]:
            r=subprocess.run(cmd,input=json.dumps(payload),capture_output=True,text=True,timeout=10)
            self.assertEqual(r.returncode,0);self.assertNotIn('decision',json.loads(r.stdout));self.assertNotIn('continue',json.loads(r.stdout))

    def test_exact_definition_and_config_validation_have_no_output_directory_side_effect(self):
        cmd=[sys.executable,str(Path(hook.__file__)),'--config',str(self.config_path),'--print-hook']
        result=subprocess.run(cmd,capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
        command=shlex.join([sys.executable,str(Path(hook.__file__).resolve()),'--config',str(self.config_path.resolve())])
        self.assertEqual(json.loads(result.stdout),dict(description='Collect registered Orca/Codex usage after Stop',
            hooks={'Stop':[dict(hooks=[dict(type='command',command=command,**{'async':True},timeout=30)])]}))
        self.assertFalse(Path(self.config['directory']).exists())
        hook.load_config(self.config_path)
        self.assertFalse(Path(self.config['directory']).exists())

    def test_optional_observer_start_failure_preserves_normal_cli_main_result(self):
        output=io.StringIO()
        with io.TextIOWrapper(io.BytesIO(json.dumps(self.payload).encode())) as stdin:
            with patch.object(hook,'Observation',side_effect=RuntimeError('private diagnostic error')):
                with patch.object(sys,'stdin',stdin),patch.object(sys,'stdout',output):
                    result=hook.main(['--config',str(self.config_path)])
        self.assertEqual(result,0);self.assertEqual(output.getvalue(),'{}\n')
        self.assertEqual(len([e for e in self.data()['events'] if e['kind']=='usage']),1)

    def test_usage_metadata_is_reserved_in_guard_plan_and_requires_all_fields(self):
        spec=self.root/'task.txt';spec.write_text('synthetic')
        import argparse
        args=argparse.Namespace(project=self.project,command='start',spec_file=spec,writes=[],effort=None,model=None,
            worktree='current',agent='codex',depends_on=[],subject='test',usage_role='backend',usage_actor_id='sample-worker',usage_task_title='가상 작업')
        plan,_=guard.make_plan(args,None);self.assertEqual(plan['usage_collection']['actor_id'],'sample-worker')
        for key,value in [('usage_role',None),('usage_actor_id',None),('usage_task_title',None),('agent','claude')]:
            changed=copy.copy(args);setattr(changed,key,value)
            with self.assertRaises((ValueError,TypeError)):guard.make_plan(changed,None)
