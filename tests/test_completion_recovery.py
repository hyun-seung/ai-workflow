import copy
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import completion_hook as hook
import completion_recovery as recovery
from lifecycle_io import digest, locked
import test_completion_hook as hook_tests
from test_dispatch_usage import boundary, count
from test_native_record import assigned, context


class WorkerResponseRecoveryTests(unittest.TestCase):
    def setUp(self):
        from test_completion_hook import WorkerResponseHookTests
        self.h=WorkerResponseHookTests('test_first_durable_pin_and_programmatic_replay')
        self.h.setUp();self.addCleanup(self.h.doCleanups)

    def status(self):return recovery.inspect(self.h.config_now(),'sample-request')
    def retry(self):
        path,_=self.h.receipt()
        return recovery.retry(self.h.config_now(),'example',path.name.removesuffix('.receipt.json'))

    def assert_verified_status(self,workers):
        before=self.h.saved_state();status=self.status()
        result=subprocess.run([sys.executable,recovery.__file__,'--config',str(self.h.config_path),
            'status','--request-id','sample-request'],capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,(result.stdout,result.stderr))
        for observed in (status,json.loads(result.stdout)):
            self.assertEqual(observed['status'],'observed_receipts_verified')
            self.assertEqual(observed['request_status'],'observed_receipts_verified')
            self.assertEqual(observed['coverage_summary']['verified_worker_receipts'],workers)
            self.assertEqual(observed['coverage_summary']['recorded_coordinator_turns'],0)
            self.assertEqual(observed['coordinator_observation_errors'],[])
            if 'usage_forward' in self.h.f.operation['plan']:
                self.assertEqual(observed['operations'][0]['original_stop_status'],'verified')
        self.assertEqual(before,self.h.saved_state())

    def test_valid_v5_aggregate_api_and_status_cli(self):
        self.h.run_collect();self.assert_verified_status(1)

    def test_valid_original_v5_authorized_v6_aggregate_api_and_status_cli(self):
        self.h.opt_forward();self.h.run_collect();self.h.payload['turn_id']='turn_two';self.h.run_collect()
        self.assertEqual({e['detail']['usage']['version'] for e in self.h.usage()},{5,6})
        self.assert_verified_status(2)

    def test_worker_coverage_refuses_owner_root_operation_and_downgrade(self):
        self.h.run_collect();event=self.h.usage()[0]
        operations=recovery.catalog(self.h.config_now())
        def coverage(ops):return recovery.coordinator_coverage(self.h.store,{'sample-request'},ops)
        self.assertEqual(coverage(operations),(0,[]))
        for drift in ('owner','root','operation','downgrade'):
            with self.subTest(drift=drift):
                ops=copy.deepcopy(operations);bad=copy.deepcopy(event)
                if drift in ('owner','root'):
                    aid='sample-worker' if drift=='owner' else bad['detail']['usage']['worker_snapshot_evidence']['root_actor_id']
                    original=self.h.store.db.execute("SELECT body FROM records WHERE kind='actor' AND id=?",(aid,)).fetchone()[0]
                    actor=json.loads(original);actor['role']='frontend'
                    with self.h.store.db:self.h.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id=?",(json.dumps(actor),aid))
                elif drift=='operation':ops['example']['operation']['run_id']='changed'
                else:
                    bad['detail']['usage']['version']=1
                    with self.h.store.db:self.h.store.db.execute("UPDATE records SET body=? WHERE kind='event' AND id=?",(json.dumps(bad),event['id']))
                before=self.h.saved_state();count,errors=coverage(ops)
                self.assertEqual(count,0);self.assertEqual([e['event_id'] for e in errors],[event['id']])
                self.assertEqual(before,self.h.saved_state())
                if drift in ('owner','root'):
                    with self.h.store.db:self.h.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id=?",(original,aid))
                elif drift=='downgrade':
                    with self.h.store.db:self.h.store.db.execute("UPDATE records SET body=? WHERE kind='event' AND id=?",(json.dumps(event),event['id']))

    def test_interruption_after_pin_intent_metadata_and_db_retries_once(self):
        from test_completion_hook import WorkerResponseHookTests
        for point in ('pin','intent','metadata','db'):
            h=WorkerResponseHookTests('test_first_durable_pin_and_programmatic_replay');h.setUp()
            self.addCleanup(h.doCleanups);original=hook.bounded_save;append=hook.append_usage;fired=[]
            def save(path,value,project):
                result=original(path,value,project)
                match=(point=='pin' and str(path).endswith('.receipt.json') and 'snapshot' not in value or
                       point=='intent' and str(path).endswith('.receipt.json') and 'snapshot' in value or
                       point=='metadata' and str(path).endswith('.metadata.json'))
                if match and not fired:fired.append(True);raise RuntimeError('bounded_interruption')
                return result
            def commit(*args):
                result=append(*args)
                if point=='db' and not fired:fired.append(True);raise RuntimeError('bounded_interruption')
                return result
            with self.subTest(point=point),patch.object(hook,'bounded_save',side_effect=save),patch.object(hook,'append_usage',side_effect=commit):
                with self.assertRaises(RuntimeError):h.run_collect()
            self.assertTrue(fired);path,row=h.receipt()
            self.assertEqual(row['version'],2);pin=row['worker_snapshot_evidence']
            if point!='db':self.assertFalse(h.usage())
            if point=='pin':self.assertNotIn('snapshot',row);self.assertFalse(list(Path(h.config['directory']).glob('*.metadata.json')))
            result=recovery.retry(h.config_now(),'example',path.name.removesuffix('.receipt.json'))
            self.assertEqual(result['outcome'],'collected');self.assertEqual(h.receipt()[1]['worker_snapshot_evidence'],pin)
            before=h.rows();self.assertTrue(h.run_collect(worker_snapshot=None)['replay']);self.assertEqual(before,h.rows())
            self.assertEqual(len(h.usage()),1)

    def test_no_effects_before_first_pin_and_missing_fresh_snapshot_refuses(self):
        before=self.h.rows()
        with patch.object(hook,'bounded_save',side_effect=RuntimeError('before_pin')):
            with self.assertRaises(RuntimeError):self.h.run_collect()
        self.assertEqual(before,self.h.rows());self.assertFalse(list(Path(self.h.config['directory']).glob('*.metadata.json')))
        with self.assertRaises(ValueError):self.h.run_collect(worker_snapshot=None)
        self.assertEqual(before,self.h.rows())

    def test_pending_and_collected_status_freshly_refuse_snapshot_native_and_registration_drift(self):
        self.h.run_collect();self.assertEqual(self.status()['counts']['collected'],1)
        before=self.h.rows();raw=self.h.f.snapshot.read_bytes()
        self.h.f.snapshot.chmod(0o644)
        self.assertEqual(self.status()['counts']['needs_attention'],1)
        with self.assertRaises(ValueError):self.retry()
        self.h.f.snapshot.chmod(0o600)
        self.assertEqual(self.status()['counts']['collected'],1)
        original=copy.deepcopy(self.h.f.rows)
        self.h.f.rows[2]['payload']['model']='changed';self.h.f.save()
        self.assertEqual(self.status()['counts']['needs_attention'],1)
        with self.assertRaises(ValueError):self.retry()
        self.h.f.rows=original;self.h.f.save()
        self.h.f.operation['run_id']='changed';self.h.write_ledger()
        self.assertEqual(self.status()['counts']['needs_attention'],1)
        self.assertEqual(before,self.h.rows())

    def test_collected_receipt_downgrade_and_current_owner_drift_refuse_status(self):
        self.h.run_collect();path,row=self.h.receipt();before=self.h.rows()
        self.assertTrue(self.status()['recovery_plan']['source_reads'])
        downgraded={k:v for k,v in row.items() if k not in ('accounting_source','worker_snapshot_evidence')}
        downgraded['version']=1;self.h.write(path,downgraded)
        self.assertEqual(self.status()['counts']['needs_attention'],1)
        self.h.write(path,row)
        original=self.h.store.db.execute("SELECT body FROM records WHERE kind='actor' AND id='sample-worker'").fetchone()[0]
        for key,value in [('provider','foreign'),('role','frontend'),('parent_id','sample-worker')]:
            actor=json.loads(original);actor[key]=value
            with self.h.store.db:
                self.h.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='sample-worker'",(json.dumps(actor),))
            with self.subTest(key=key):
                self.assertEqual(self.status()['counts']['needs_attention'],1)
                with self.assertRaises(ValueError):self.h.run_collect()
        with self.h.store.db:
            self.h.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='sample-worker'",(original,))
        self.assertEqual(before,self.h.rows())


class AutomaticRecoveryTests(unittest.TestCase):
    def fixture(self):
        h=hook_tests.WorkerResponseHookTests();h.setUp();self.addCleanup(h.doCleanups)
        h.automatic_mode();h.acquire();return h

    def collect(self,h):return hook.collect(h.config_now(),h.payload,attempts=1,delay=0)

    def test_selected_interruptions_keep_waiting_through_pin_intent_metadata_and_db(self):
        for point in ('waiting','pin','intent','metadata','db'):
            h=self.fixture();save=hook.bounded_save;immutable=hook.immutable_json;append=hook.append_usage;fired=[]
            def interrupt(path,value,project):
                result=save(path,value,project)
                match=(point=='pin' and str(path).endswith('.receipt.json') and 'snapshot' not in value or
                    point=='intent' and str(path).endswith('.receipt.json') and 'snapshot' in value or
                    point=='metadata' and str(path).endswith('.metadata.json'))
                if match and not fired:fired.append(True);raise RuntimeError('durable interruption')
                return result
            def waiting(path,value,project,maximum=8*1024*1024):
                result=immutable(path,value,project,maximum)
                if point=='waiting' and str(path).endswith('.waiting.json') and not fired:
                    fired.append(True);raise RuntimeError('durable interruption')
                return result
            def commit(*args):
                result=append(*args)
                if point=='db' and not fired:fired.append(True);raise RuntimeError('durable interruption')
                return result
            with self.subTest(point=point),patch.object(hook,'bounded_save',side_effect=interrupt),\
                    patch.object(hook,'immutable_json',side_effect=waiting),patch.object(hook,'append_usage',side_effect=commit):
                with self.assertRaises(RuntimeError):self.collect(h)
            self.assertTrue(fired);path=hook.waiting_path(h.config,h.payload);raw=path.read_bytes();inode=path.stat().st_ino
            result=subprocess.run([sys.executable,recovery.__file__,'--config',str(h.config_path),'retry',
                '--operation-id','example','--receipt-key',path.name.removesuffix('.waiting.json')],capture_output=True,text=True,timeout=15)
            self.assertEqual(result.returncode,0,(point,result.stdout,result.stderr))
            self.assertEqual((path.read_bytes(),path.stat().st_ino),(raw,inode));self.assertEqual(len(h.usage()),1)
            self.assertEqual(recovery.inspect(h.config_now(),'sample-request')['counts']['collected'],1)
            before=h.rows();self.collect(h);self.assertEqual(before,h.rows())

    def test_selected_status_and_retry_recheck_config_root_actor_selection_and_raw(self):
        h=self.fixture();self.collect(h);before=h.rows()
        wait=hook.waiting_path(h.config,h.payload);key=wait.name.removesuffix('.waiting.json')
        def denied():
            self.assertEqual(recovery.inspect(h.config_now(),'sample-request')['counts']['needs_attention'],1)
            with self.assertRaises((ValueError,OSError)):recovery.retry(h.config_now(),'example',key)
            self.assertEqual(before,h.rows())
        plan=copy.deepcopy(h.f.operation['plan'])
        h.f.operation['plan']['usage_response']['accounting_source']='other';h.write_ledger();denied()
        h.f.operation['plan']=plan;h.write_ledger()
        config_raw=h.config_path.read_bytes();h.config_path.write_bytes(config_raw+b' ');denied();h.config_path.write_bytes(config_raw)
        original=h.store.db.execute("SELECT body FROM records WHERE kind='actor' AND id='sample-worker'").fetchone()[0]
        for field,value in [('role','frontend'),('provider','other'),('parent_id','other')]:
            actor=json.loads(original);actor[field]=value
            with h.store.db:h.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='sample-worker'",(json.dumps(actor),))
            # The intended drift is part of the pre-refusal state.
            changed=h.rows();before=changed;denied()
            with h.store.db:h.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='sample-worker'",(original,))
        root=json.loads(h.store.db.execute("SELECT body FROM records WHERE kind='actor' AND id='sample-coordinator'").fetchone()[0])
        root['id']='other-root';h.store.import_bundle(dict(schema_version=1,requests=[],actors=[root],events=[]))
        actor=json.loads(original);actor['parent_id']='other-root'
        with h.store.db:h.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='sample-worker'",(json.dumps(actor),))
        before=h.rows();denied()
        with h.store.db:h.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='sample-worker'",(original,))
        before=h.rows();source=h.f.source.read_bytes();h.f.rows[2]['payload']['model']='changed';h.f.save();denied()
        h.f.source.write_bytes(source)
        acquired=hook.acquired_response(h.config_now(),'example',h.f.operation)
        raw_path=Path(acquired['path']);raw=raw_path.read_bytes();raw_path.chmod(0o644);denied();raw_path.chmod(0o600)
        raw_path.write_bytes(raw+b' ');denied();raw_path.write_bytes(raw)
        original_inode=raw_path.stat().st_ino;replacement=raw_path.with_suffix('.replacement');replacement.write_bytes(raw);replacement.chmod(0o600)
        replacement.replace(raw_path);self.assertNotEqual(raw_path.stat().st_ino,original_inode);denied()


class RecoveryTests(unittest.TestCase):
    def test_opted_original_saved_record_rejects_current_ownership_and_config_drift(self):
        for pending in (False, True):
            for drift in ('role', 'root', 'registration', 'config'):
                with self.subTest(pending=pending, drift=drift):
                    fixture = hook_tests.CompletionHookTests()
                    fixture.setUp()
                    try:
                        fixture.opt_forward()
                        fixture.account_alias()
                        if pending:
                            with patch.object(hook, 'append_usage', side_effect=ValueError('synthetic_import_failure')):
                                with self.assertRaisesRegex(ValueError, 'synthetic_import_failure'):
                                    fixture.run_hook()
                        else:
                            fixture.run_hook()
                        paths = list(Path(fixture.config['directory']).glob('*.json'))
                        saved = {p: p.read_bytes() for p in paths}
                        usage = [e for e in fixture.data()['events'] if e['kind'] == 'usage']
                        reason = 'usage_forward_owner_mismatch'
                        if drift == 'config':
                            fixture.config['ignored_session_ids'] = []
                            fixture.save(fixture.config_path, fixture.config)
                            reason = 'usage_forward_config_changed'
                        elif drift == 'registration':
                            with fixture.store.db:
                                fixture.store.db.execute("DELETE FROM records WHERE kind='actor' AND id='sample-backend'")
                            reason = 'usage_forward_registration_missing'
                        else:
                            actor = next(a for a in fixture.data()['actors'] if a['id'] == 'sample-backend')
                            aid = actor['id'] if drift == 'role' else actor['parent_id']
                            row = json.loads(fixture.store.db.execute(
                                "SELECT body FROM records WHERE kind='actor' AND id=?", (aid,)).fetchone()[0])
                            row['role'] = 'frontend'
                            with fixture.store.db:
                                fixture.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id=?", (json.dumps(row), aid))
                        with self.assertRaisesRegex(ValueError, reason):
                            fixture.run_hook()
                        fixture.source.unlink()
                        with patch.object(hook, 'read_session', side_effect=AssertionError('source read')):
                            status = recovery.inspect(hook.load_config(fixture.config_path))
                        self.assertEqual(status['status'], 'attention_required')
                        self.assertEqual(status['operations'][0]['status'], 'needs_attention')
                        self.assertNotEqual(status['operations'][0]['original_stop_status'], 'verified')
                        self.assertEqual(status['receipts'][0]['reason'], reason)
                        self.assertEqual(status['coverage_summary']['verified_worker_receipts'], 0)
                        self.assertEqual(saved, {p: p.read_bytes() for p in paths})
                        self.assertEqual(usage, [e for e in fixture.data()['events'] if e['kind'] == 'usage'])
                    finally:
                        fixture.doCleanups()

    def test_opted_original_unchanged_source_free_status_and_replay(self):
        hook_tests.CompletionHookTests.opt_forward(self)
        self.run_hook()
        saved = {p: p.read_bytes() for p in Path(self.config['directory']).glob('*.json')}
        before = self.data()
        self.assertTrue(self.run_hook()['replay'])
        with patch.object(hook, 'read_session', side_effect=AssertionError('source read')):
            status = self.status()
        self.assertEqual(status['status'], 'observed_receipts_verified')
        self.assertEqual(status['operations'][0]['original_stop_status'], 'verified')
        self.assertEqual(before, self.data())
        self.assertEqual(saved, {p: p.read_bytes() for p in saved})

    def test_forward_v4_crash_new_process_retry_restore(self):
        hook_tests.CompletionHookTests.opt_forward(self)
        self.run_hook()
        self.rows+=hook_tests.CompletionHookTests.later_rows(self);self.write_source();self.payload['turn_id']='turn_two'
        code='''import os,sys,json
sys.path.insert(0,sys.argv[1])
import completion_hook as h
real=h.append_usage
def crash(*args):
 real(*args)
 os._exit(77)
h.append_usage=crash
h.collect(h.load_config(sys.argv[2]),json.loads(sys.argv[3]),attempts=1,delay=0)
'''
        dead=subprocess.run([sys.executable,'-c',code,str(Path(hook.__file__).parent),str(self.config_path),json.dumps(self.payload)],
                            capture_output=True,text=True,timeout=10)
        self.assertEqual(dead.returncode,77,dead.stderr);self.assertEqual(len(self.usage()),2)
        result=self.cli('retry','--operation-id','example','--receipt-key',self.key())
        self.assertEqual(result.returncode,0,result.stdout);self.assertEqual(len(self.usage()),2)
        saved=self.data()['actors']
        with self.store.db:
            self.store.db.execute("DELETE FROM records WHERE kind='event' AND json_extract(body,'$.detail.usage.version')=4")
        self.assertEqual(self.status()['counts']['needs_attention'],1)
        self.assertEqual(self.retry()['outcome'],'collected');self.assertEqual(len(self.usage()),2)
        self.assertEqual(saved,self.data()['actors'])

    def test_private_parser_actual_cli(self):
        for option in ('--config','--conf','--c'):
            for equals in (False,True):
                extra=[option+'=/PRIVATE_SENTINEL'] if equals else [option,'/PRIVATE_SENTINEL']
                result=subprocess.run([sys.executable,recovery.__file__,*extra,'status','--unknown','PRIVATE_SENTINEL'],
                                      capture_output=True,text=True,timeout=10)
                self.assertEqual(result.returncode,2)
                self.assertEqual(result.stderr,'Usage collection failed: invalid_arguments\n')

    setUp = hook_tests.CompletionHookTests.setUp
    save = hook_tests.CompletionHookTests.save
    write_source = hook_tests.CompletionHookTests.write_source
    write_ledger = hook_tests.CompletionHookTests.write_ledger
    run_hook = hook_tests.CompletionHookTests.run_hook
    data = hook_tests.CompletionHookTests.data

    def key(self):
        return digest(dict(session=self.payload['session_id'], turn=self.payload['turn_id']))

    def status(self, **kwargs): return recovery.inspect(hook.load_config(self.config_path), **kwargs)
    def retry(self): return recovery.retry(hook.load_config(self.config_path), 'example', self.key())
    def receipts(self): return list(Path(self.config['directory']).glob('*.receipt.json'))
    def usage(self): return [e for e in self.data()['events'] if e['kind'] == 'usage']

    def test_old_receipt_status_and_retry_accept_routing_only_config(self):
        self.run_hook();original=self.receipts()[0].read_bytes()
        self.config['ignored_session_ids']=['other_session'];self.save(self.config_path,self.config)
        self.assertEqual(self.status()['request_status'],'observed_receipts_verified')
        self.assertEqual(self.retry()['outcome'],'collected')
        self.assertEqual(self.receipts()[0].read_bytes(),original)
        config=hook.load_config(self.config_path);config['coordinator']='changed'
        with self.assertRaisesRegex(ValueError,'recovery_receipt_binding_mismatch'):
            recovery.receipt(config,self.key())
    def cli(self, *args):
        return subprocess.run([sys.executable, str(Path(recovery.__file__)), '--config', str(self.config_path), *args],
                              capture_output=True, text=True, timeout=10)

    def test_additive_missing_pending_and_collected_coverage(self):
        status = self.status()
        self.assertEqual(status['request_status'], 'attention_required')
        self.assertEqual(status['suggested_actions'][0]['action'], 'provide_explicit_source')
        self.assertEqual(status['coverage_summary']['registered_worker_operations'], 1)
        final = self.rows.pop(); self.write_source(); self.run_hook()
        self.assertEqual(self.status()['suggested_actions'][0]['action'], 'retry_saved_receipt')
        self.rows.append(final); self.write_source(); self.retry()
        self.source.unlink()
        status = self.status()
        self.assertEqual(status['request_status'], 'observed_receipts_verified')
        self.assertEqual(status['coverage_summary']['verified_worker_receipts'], 1)
        self.assertEqual(status['coverage_summary']['recorded_coordinator_turns'], 0)
        self.assertFalse(status['coverage_summary']['full_usage_complete'])
        self.assertEqual(status['suggested_actions'], [])

    def test_unassociated_error_does_not_mask_selected_request_coverage(self):
        self.run_hook()
        path = Path(self.config['directory']) / ('0' * 64 + '.receipt.json')
        self.save(path, {})
        status = self.status(request_id='sample-request')
        self.assertEqual(status['status'], 'attention_required')
        self.assertEqual(status['request_status'], 'observed_receipts_verified')
        self.assertEqual(status['unassociated_receipts'], status['receipt_errors'])
        self.assertEqual(status['coverage_summary']['unassociated_receipts'], 1)
        self.assertEqual(status['suggested_actions'], [])

    def test_malformed_pending_snapshot_with_matching_hash_is_not_retryable(self):
        with patch.object(hook, 'append_usage', side_effect=ValueError('import_failure')):
            with self.assertRaises(ValueError): self.run_hook()
        path = self.receipts()[0]; row = json.loads(path.read_text())
        row['snapshot'] = {}; row['record_sha256'] = digest({})
        self.save(Path(row['record_path']), {}); self.save(path, row)
        status = self.status()
        self.assertEqual(status['operations'][0]['status'], 'needs_attention')
        self.assertEqual(status['suggested_actions'][0]['action'], 'inspect_binding_or_storage')
        with patch.object(hook, 'collect', side_effect=AssertionError('must not retry malformed intent')):
            with self.assertRaises(ValueError): self.retry()

    def test_invalid_pending_audit_cannot_offer_retry(self):
        self.rows.pop(); self.write_source(); self.run_hook()
        path = recovery.audit_path(self.config, self.key()); path.parent.mkdir(mode=0o700, exist_ok=True)
        self.save(path, {})
        self.assertEqual(self.status()['suggested_actions'][0]['action'], 'inspect_binding_or_storage')

    def test_not_ready_and_no_registered_operations_actions(self):
        self.operation['state'] = 'launching'; self.write_ledger()
        self.assertEqual(self.status()['suggested_actions'][0]['action'], 'inspect_native_receipt')
        self.operation['plan'].pop('usage_collection'); self.write_ledger()
        self.assertEqual(self.status()['request_status'], 'no_registered_operations')

    def test_ambiguous_receipts_do_not_offer_automatic_retry(self):
        self.rows.pop(); self.write_source(); self.run_hook()
        path = self.receipts()[0]; row = json.loads(path.read_text())
        row['binding']['event']['turn_id'] = 'another_turn'
        key = digest(dict(session=self.payload['session_id'], turn='another_turn'))
        self.save(path.parent / (key + '.receipt.json'), row)
        status = self.status()
        self.assertEqual(status['counts']['pending'], 1)
        self.assertEqual(len(status['suggested_actions']), 2)
        self.assertTrue(all(a['action'] == 'inspect_binding_or_storage' for a in status['suggested_actions']))

    def test_coordinator_count_validates_selected_saved_db_observations_only(self):
        self.run_hook()
        worker = self.usage()[0]; event = copy.deepcopy(worker)
        u = event['detail']['usage']
        u.update(version=2, scope='native_turn', role='coordinator', actor_id='sample-coordinator',
                 dispatch_id=None, request_binding='explicit_native_turn', message_sha256='a'*64)
        u['interval']['binding_line'] = u['interval'].pop('assignment_line')
        event.update(actor_id='sample-coordinator', id=recovery.event_id(u['measurement_key']))
        # Replace the virtual worker observation to avoid inventing a second physical interval.
        self.store.db.execute("UPDATE records SET body=? WHERE kind='event' AND id=?",
                              (json.dumps(event), worker['id'])); self.store.db.commit()
        with patch.object(hook, 'read_session', side_effect=AssertionError('no source reads')):
            status = self.status(request_id='sample-request')
        self.assertEqual(status['coverage_summary']['recorded_coordinator_turns'], 1)
        self.assertEqual(status['coordinator_observation_errors'], [])
        u['status'] = 'unavailable'
        self.store.db.execute("UPDATE records SET body=? WHERE kind='event' AND id=?",
                              (json.dumps(event), worker['id'])); self.store.db.commit()
        status = self.status(request_id='sample-request')
        self.assertEqual(status['coverage_summary']['recorded_coordinator_turns'], 0)
        self.assertEqual(len(status['coordinator_observation_errors']), 1)
        # A different request's corrupt record must not enter selected-request coverage.
        self.store.db.execute("UPDATE records SET request_id='other-request' WHERE kind='event' AND id=?",
                              (worker['id'],)); self.store.db.commit()
        self.assertEqual(self.status(request_id='sample-request')['coordinator_observation_errors'], [])

    def insert_coordinator_observation(self, valid=False, request_id='sample-request'):
        if valid:
            event = copy.deepcopy(self.usage()[0]); event.pop('detail_sha256', None)
            u = event['detail']['usage']
            u.update(version=2, scope='native_turn', role='coordinator', actor_id='sample-coordinator',
                     session_id='coordinator-test', dispatch_id=None, request_binding='explicit_native_turn',
                     message_sha256='a'*64)
            u['interval']['binding_line'] = u['interval'].pop('assignment_line')
            u['measurement_key'] = 'codex.session:coordinator-test:turn:'+u['interval']['native_turn_id']
            event.update(actor_id='sample-coordinator', id=recovery.event_id(u['measurement_key']),
                         source_id=u['measurement_key'])
            recovery.validate_event(event)
        else:
            event = dict(id='invalid-coordinator', request_id=request_id, actor_id='sample-coordinator',
                         kind='usage', source='trace.native-usage',
                         detail=dict(usage=dict(scope='native_turn', role='coordinator')))
        with self.store.db:
            self.store.db.execute("INSERT INTO records(kind,id,request_id,body) VALUES ('event',?,?,?)",
                                  (event['id'], request_id, json.dumps(event)))

    def status_cli(self, selected=True):
        args = ['--config', str(self.config_path), 'status']
        if selected: args += ['--request-id', 'sample-request']
        output = io.StringIO()
        with contextlib.redirect_stdout(output): exit_code = recovery.main(args)
        return exit_code, json.loads(output.getvalue())

    def test_selected_coordinator_corruption_requires_attention_and_cli_exit_one(self):
        self.run_hook(); self.insert_coordinator_observation()
        for selected in (True, False):
            code, status = self.status_cli(selected)
            self.assertEqual(code, 1)
            self.assertEqual(status['status'], 'attention_required')
            self.assertEqual(status['request_status'], 'attention_required')
            self.assertEqual(status['unassociated_receipts'], [])
        # Unassociated events remain visible beside the coordinator error.
        self.save(Path(self.config['directory'])/('0'*64+'.receipt.json'), {})
        for selected in (True, False):
            code, status = self.status_cli(selected)
            self.assertEqual(code, 1)
            self.assertEqual(status['status'], 'attention_required')
            self.assertEqual(status['request_status'], 'attention_required')
            self.assertEqual(len(status['coordinator_observation_errors']), 1)
            self.assertEqual(len(status['unassociated_receipts']), 1)
            self.assertEqual(status['coverage_summary']['verified_worker_receipts'], 1)

    def test_other_request_coordinator_corruption_does_not_contaminate_selection(self):
        self.run_hook(); self.insert_coordinator_observation(request_id='other-request')
        code, status = self.status_cli()
        self.assertEqual(code, 0)
        self.assertEqual(status['status'], 'observed_receipts_verified')
        self.assertEqual(status['request_status'], 'observed_receipts_verified')
        self.assertEqual(status['coordinator_observation_errors'], [])

    def test_valid_saved_coordinator_observation_preserves_success_and_count(self):
        self.run_hook(); self.insert_coordinator_observation(valid=True)
        code, status = self.status_cli()
        self.assertEqual(code, 0)
        self.assertEqual(status['status'], 'observed_receipts_verified')
        self.assertEqual(status['request_status'], 'observed_receipts_verified')
        self.assertEqual(status['coverage_summary']['recorded_coordinator_turns'], 1)
        self.assertEqual(status['coordinator_observation_errors'], [])

    def test_status_reports_missing_without_reading_source_or_mutating_database(self):
        before = self.data()
        with patch.object(hook, 'read_session', side_effect=AssertionError('source must not be read')):
            status = self.status()
        self.assertEqual(status['counts']['missing'], 1)
        self.assertEqual(status['operations'][0]['reason'], 'no_received_stop_receipt')
        self.assertFalse(status['full_usage_complete']); self.assertEqual(before, self.data())
        self.assertEqual(self.receipts(), [])

    def test_missing_diagnosis_requires_new_input_without_inventing_restart_cause(self):
        self.source.unlink(); before = self.data()
        with patch.object(hook, 'read_session', side_effect=AssertionError('no source reads')), \
                patch.object(hook, 'collect', side_effect=AssertionError('no implicit recovery')):
            first = self.status(); second = self.status()
        plan = first['recovery_plan']; item = plan['operations'][0]
        self.assertEqual(item['disposition'], 'blocked_missing_input')
        self.assertEqual(item['root_cause'], 'undetermined')
        self.assertTrue(item['new_evidence_required'])
        self.assertTrue(item['explicit_source_does_not_replace_stop'])
        self.assertFalse(item['retry_saved_receipt_available'])
        self.assertNotIn('receipt_key', item)
        self.assertFalse(plan['automatic_retry']); self.assertFalse(plan['source_reads'])
        self.assertFalse(plan['reconstructs_missing_stop']); self.assertFalse(plan['full_usage_complete'])
        self.assertEqual(plan, second['recovery_plan'])
        self.assertEqual(before, self.data()); self.assertEqual(self.receipts(), [])

    def test_pending_plan_exposes_only_exact_saved_retry_and_revalidation_condition(self):
        final = self.rows.pop(); self.write_source(); self.run_hook()
        saved = self.receipts()[0].read_bytes(); before = self.data()
        item = self.status()['recovery_plan']['operations'][0]
        self.assertEqual(item['disposition'], 'explicit_retry_available')
        self.assertEqual(item['receipt_key'], self.key())
        self.assertEqual(item['resume_when'], 'pinned_source_ready_for_revalidation')
        self.assertTrue(item['retry_saved_receipt_available'])
        self.assertTrue(item['new_evidence_required'])
        self.assertEqual(saved, self.receipts()[0].read_bytes()); self.assertEqual(before, self.data())
        self.rows.append(final); self.write_source(); self.retry()
        item = self.status()['recovery_plan']['operations'][0]
        self.assertEqual(item['disposition'], 'verified_received_receipts')
        self.assertFalse(item['retry_saved_receipt_available'])
        self.assertFalse(item['new_evidence_required'])

    def test_ambiguous_pending_plan_and_unconfirmed_launch_do_not_offer_retry(self):
        self.rows.pop(); self.write_source(); self.run_hook()
        path = self.receipts()[0]; row = json.loads(path.read_text())
        row['binding']['event']['turn_id'] = 'another_turn'
        key = digest(dict(session=self.payload['session_id'], turn='another_turn'))
        self.save(path.parent / (key + '.receipt.json'), row)
        item = self.status()['recovery_plan']['operations'][0]
        self.assertEqual(item['disposition'], 'inspection_required')
        self.assertFalse(item['retry_saved_receipt_available']); self.assertNotIn('receipt_key', item)
        # Exercise an unconfirmed launch without conflicting old fixture receipts.
        for receipt_path in self.receipts():
            receipt_path.unlink()
        self.operation['state'] = 'launching'; self.write_ledger()
        item = self.status()['recovery_plan']['operations'][0]
        self.assertEqual(item['disposition'], 'blocked_native_binding')
        self.assertFalse(item['retry_saved_receipt_available'])

    def test_unassociated_issue_stays_separate_from_verified_operation_plan(self):
        self.run_hook(); self.save(Path(self.config['directory']) / ('0' * 64 + '.receipt.json'), {})
        status = self.status(request_id='sample-request')
        self.assertEqual(status['status'], 'attention_required')
        self.assertEqual(status['request_status'], 'observed_receipts_verified')
        self.assertEqual(status['recovery_plan']['operations'][0]['disposition'], 'verified_received_receipts')
        self.assertEqual(len(status['unassociated_receipts']), 1)

    def test_cli_missing_plan_is_diagnostic_and_preserves_exit_code(self):
        before = self.data(); result = self.cli('status', '--request-id', 'sample-request')
        self.assertEqual(result.returncode, 1, result.stderr)
        output = json.loads(result.stdout)
        self.assertEqual(output['recovery_plan']['operations'][0]['disposition'], 'blocked_missing_input')
        self.assertEqual(output['suggested_actions'][0]['action'], 'provide_explicit_source')
        self.assertEqual(before, self.data()); self.assertEqual(self.receipts(), [])

    def test_collected_status_verifies_saved_record_and_database_without_source(self):
        self.run_hook(); self.source.unlink(); before = self.data()
        self.assertEqual(self.status()['counts']['collected'], 1)
        self.assertEqual(self.retry()['outcome'], 'error')
        self.assertEqual(self.status()['receipts'][0]['last_recovery']['outcome'], 'error')
        self.assertEqual(before, self.data())

    def test_restart_retries_saved_pending_in_new_process_without_duplicate_tokens(self):
        final = self.rows.pop(); self.write_source(); self.run_hook()
        self.assertEqual(self.status()['counts']['pending'], 1)
        self.rows.append(final); self.write_source()
        for _ in range(2):
            result = self.cli('retry', '--operation-id', 'example', '--receipt-key', self.key())
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len(self.usage()), 1)
        self.assertEqual(self.usage()[0]['detail']['usage']['measurements']['total_tokens'], 120)
        self.assertEqual(self.status()['counts']['collected'], 1)
        self.assertFalse(json.loads(result.stdout)['worker_exit_verified'])

    def test_import_failure_reason_and_later_retry_preserve_intent_and_actor(self):
        before = self.data()['actors']
        with patch.object(hook, 'append_usage', side_effect=ValueError('simulated_import_failure')):
            with self.assertRaises(ValueError): self.run_hook()
            result = self.retry()
        self.assertEqual(result['outcome'], 'error')
        self.assertEqual(result['issue'], 'simulated_import_failure')
        status = self.status()
        self.assertEqual(status['receipts'][0]['reason'], 'saved_import_intent')
        self.assertEqual(status['receipts'][0]['last_recovery']['issue'], 'simulated_import_failure')
        self.assertEqual(self.retry()['outcome'], 'collected')
        self.assertEqual(self.data()['actors'], before); self.assertEqual(len(self.usage()), 1)

    def test_database_restore_is_detected_and_replay_restores_one_event(self):
        self.run_hook()
        with self.store.db:
            self.store.db.execute("DELETE FROM records WHERE kind='event' AND json_extract(body,'$.kind')='usage'")
        self.assertEqual(self.status()['receipts'][0]['reason'], 'usage_missing_from_database')
        self.assertEqual(self.retry()['outcome'], 'collected')
        self.assertEqual(len(self.usage()), 1); self.assertEqual(self.status()['counts']['collected'], 1)

    def test_changed_native_counters_refuse_collected_replay_before_and_after_db_restore(self):
        self.run_hook(); before = self.data(); receipt_before = self.receipts()[0].read_bytes()
        info = self.rows[4]['payload']['info']
        for name in ('total_token_usage', 'last_token_usage'):
            info[name]['input_tokens'] += 100; info[name]['total_tokens'] += 100
        self.write_source()
        self.assertEqual(self.retry()['issue'], 'hook_measurement_changed')
        self.assertEqual(before, self.data()); self.assertEqual(self.receipts()[0].read_bytes(), receipt_before)
        with self.store.db:
            self.store.db.execute("DELETE FROM records WHERE kind='event' AND json_extract(body,'$.kind')='usage'")
        self.assertEqual(self.retry()['outcome'], 'error'); self.assertEqual(self.usage(), [])

    def test_profile_change_is_rejected_but_future_assigned_turn_append_is_allowed(self):
        self.run_hook(); original = copy.deepcopy(self.rows); before = self.data()
        self.rows[2]['payload']['effort'] = 'high'; self.write_source()
        self.assertEqual(self.retry()['issue'], 'hook_source_context_or_binding_changed')
        self.rows = original + [boundary('task_started', 'turn_two'), context(effort='high'), assigned('task_two','ctx_two'),
                                count((300, 50, 200, 10), (200, 30, 130, 5)), boundary('task_complete','turn_two')]
        self.write_source(); self.assertEqual(self.retry()['outcome'], 'collected')
        self.assertEqual(before, self.data())

    def test_process_death_before_and_after_db_commit_recovers_in_fresh_process(self):
        for phase in ('before', 'after'):
            with self.subTest(phase=phase):
                code = '''import os,sys
sys.path.insert(0,sys.argv[1])
import completion_hook as h
real=h.append_usage
def crash(*args):
 if sys.argv[3]=='after': real(*args)
 os._exit(77)
h.append_usage=crash
import json
h.collect(h.load_config(sys.argv[2]),json.loads(sys.argv[4]),attempts=1,delay=0)
'''
                # Reset to the pre-import state for the second crash point.
                if phase == 'after':
                    self.store.db.execute("DELETE FROM records WHERE kind='event' AND json_extract(body,'$.kind') IN ('usage','profile')")
                    self.store.db.execute('DELETE FROM collections'); self.store.db.commit()
                    for p in Path(self.config['directory']).glob('*.json'): p.unlink()
                    audit = recovery.audit_path(self.config, self.key())
                    if audit.exists(): audit.unlink()
                dead = subprocess.run([sys.executable, '-c', code, str(Path(hook.__file__).parent), str(self.config_path), phase,
                                       json.dumps(self.payload)], capture_output=True, text=True, timeout=10)
                self.assertEqual(dead.returncode, 77, dead.stderr)
                pending = json.loads(self.receipts()[0].read_text()); self.assertEqual(pending['status'], 'pending')
                self.assertIn('snapshot', pending)
                if phase == 'after': self.assertEqual(len(self.usage()), 1)
                result = self.cli('retry', '--operation-id', 'example', '--receipt-key', self.key())
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertEqual(len(self.usage()), 1)
                self.assertEqual(self.status()['counts']['collected'], 1)

    def test_two_requests_in_reused_session_keep_independent_intervals_and_replay(self):
        first = self.run_hook()
        bundle = self.data(); request = dict(bundle['requests'][0], id='request-two')
        actor = dict(bundle['actors'][0], id='actor-two', request_id='request-two', role='backend', parent_id=None)
        self.store.import_bundle(dict(schema_version=1, requests=[request], actors=[actor], events=[]))
        op = copy.deepcopy(self.operation)
        op.update(task_id='task_two', dispatch_id='ctx_two', request_id='request-two')
        op['plan']['usage_collection']['actor_id'] = 'actor-two'
        self.ledger['operations']['second'] = op; self.write_ledger()
        self.assertEqual(self.status()['counts']['missing'], 1)
        self.rows += [boundary('task_started', 'turn_two'), context(), assigned('task_two', 'ctx_two'),
                      count((300, 50, 200, 10), (200, 30, 130, 5)), boundary('task_complete', 'turn_two')]
        self.write_source(); self.payload['turn_id'] = 'turn_two'; self.run_hook()
        self.payload['turn_id'] = 'turn_one'; self.run_hook()
        self.assertEqual(first['event_id'], self.usage()[0]['id'])
        other = self.store.request('request-two'); u = next(e for e in other['events'] if e['kind'] == 'usage')
        self.assertEqual(u['detail']['usage']['measurements']['total_tokens'], 230)
        self.assertEqual(self.status()['counts']['collected'], 2)
        selected = self.status(request_id='request-two')
        self.assertEqual(selected['expected_operations'], 1)
        self.assertEqual(selected['coverage_summary']['verified_worker_receipts'], 1)

    def test_aborted_or_unclosed_turn_is_not_promoted_to_zero_or_collected(self):
        self.rows[-1] = boundary('turn_aborted'); self.write_source(); self.run_hook()
        result = self.cli('retry', '--operation-id', 'example', '--receipt-key', self.key())
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertEqual(self.status()['counts']['pending'], 1); self.assertEqual(self.usage(), [])

    def test_concurrent_sessions_keep_separate_receipts_and_commit_each_usage_once(self):
        op = copy.deepcopy(self.operation); op.update(task_id='task_two', dispatch_id='ctx_two')
        self.ledger['operations']['second'] = op; self.write_ledger()
        rows = copy.deepcopy(self.rows); rows[0]['payload']['id'] = 'session_two'
        rows[3] = assigned('task_two', 'ctx_two')
        source = self.root/'session-two.jsonl'; source.write_text(''.join(json.dumps(r)+'\n' for r in rows))
        payloads = [self.payload, dict(self.payload, session_id='session_two', transcript_path=str(source))]
        code = 'import json,sys;sys.path.insert(0,sys.argv[1]);import completion_hook as h;print(json.dumps(h.collect(h.load_config(sys.argv[2]),json.loads(sys.argv[3]),attempts=1,delay=0)))'
        processes = [subprocess.Popen([sys.executable,'-c',code,str(Path(hook.__file__).parent),str(self.config_path),json.dumps(p)],
                                      stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True) for p in payloads]
        try:
            for process in processes:
                stdout,stderr = process.communicate(timeout=10)
                self.assertEqual(process.returncode,0,stderr); self.assertEqual(json.loads(stdout)['status'],'collected')
        finally:
            for process in processes:
                if process.poll() is None: process.kill(); process.wait(timeout=5)
        self.assertEqual(len(self.usage()),2); self.assertEqual(len(self.receipts()),2)
        self.assertEqual(self.status()['counts']['collected'],2)
        self.assertEqual(sum(e['detail']['usage']['measurements']['total_tokens'] for e in self.usage()),240)

    def test_binding_change_rejects_retry_before_reading_source_or_writing_audit(self):
        self.rows.pop(); self.write_source(); self.run_hook()
        self.operation['plan']['usage_collection']['actor_id'] = 'another'; self.write_ledger()
        with patch.object(hook, 'collect', side_effect=AssertionError('must not collect')):
            with self.assertRaisesRegex(ValueError, 'hook_operation_binding_changed'): self.retry()
        self.assertEqual(self.status()['counts']['needs_attention'], 1)
        self.assertFalse((Path(self.config['directory'])/'recovery').exists())

    def test_tampered_metadata_intent_or_database_never_reports_collected(self):
        row = self.run_hook(); path = Path(row['record_path']); raw = path.read_bytes()
        path.write_text('{}'); self.assertEqual(self.status()['counts']['needs_attention'], 1); path.write_bytes(raw)
        original = self.usage()[0]; bad = copy.deepcopy(original); bad['actor_id'] = 'sample-coordinator'
        self.store.db.execute("UPDATE records SET body=? WHERE id=?", (json.dumps(bad), original['id'])); self.store.db.commit()
        self.assertEqual(self.status()['receipts'][0]['reason'], 'usage_database_binding_or_value_mismatch')

    def test_pending_snapshot_tamper_is_visible_without_opening_source(self):
        with patch.object(hook, 'append_usage', side_effect=ValueError('import_failure')):
            with self.assertRaises(ValueError): self.run_hook()
        path = self.receipts()[0]; row = json.loads(path.read_text()); row['snapshot']['recorded_at'] = 'changed'; self.save(path,row)
        self.assertEqual(self.status()['counts']['needs_attention'], 1)

    def test_malformed_saved_metadata_is_reported_even_with_a_matching_digest(self):
        row = self.run_hook(); self.save(Path(row['record_path']), [])
        path = self.receipts()[0]; saved = json.loads(path.read_text()); saved['record_sha256'] = digest([]); self.save(path,saved)
        result = self.cli('status')
        self.assertEqual(result.returncode,1,result.stderr)
        self.assertEqual(json.loads(result.stdout)['receipts'][0]['reason'],'invalid_saved_metadata')
        self.assertNotIn('Traceback',result.stderr)

    def test_invalid_key_or_unbound_receipt_does_not_trigger_collection(self):
        self.rows.pop(); self.write_source(); self.run_hook()
        with self.assertRaisesRegex(ValueError, 'invalid_receipt_key'):
            recovery.retry(self.config, 'example', '../outside')
        path = self.receipts()[0]; row = json.loads(path.read_text()); row.pop('operation_id'); row.pop('operation_binding'); self.save(path,row)
        self.assertEqual(len(self.status()['receipt_errors']), 1)
        with self.assertRaises(ValueError): self.retry()

    def test_launching_and_non_opt_in_operations_are_not_counted_as_collected(self):
        self.operation.update(state='launching', task_id=None, dispatch_id=None); self.write_ledger()
        self.assertEqual(self.status()['counts']['not_ready'], 1)
        self.operation['plan'].pop('usage_collection'); self.write_ledger()
        self.assertEqual(self.status()['status'], 'no_registered_operations')

    def test_recovery_lock_and_interrupted_audit_cannot_create_duplicate_import(self):
        self.rows.pop(); self.write_source(); self.run_hook(); key = self.key()
        path = recovery.audit_path(self.config,key)
        with locked(path.with_suffix('.lock'), self.project):
            with self.assertRaisesRegex(ValueError, 'lifecycle_already_running'): self.retry()
        final = boundary('task_complete'); self.rows.append(final); self.write_source()
        row = recovery.receipt(self.config,key)
        self.save(path,dict(version=1,key=key,binding_sha256=recovery.audit_binding(row),attempts=1,outcome='running',time=None))
        self.assertEqual(self.status()['receipts'][0]['last_recovery']['outcome'],'running')
        self.assertEqual(self.retry()['outcome'],'collected'); self.assertEqual(len(self.usage()),1)

    def test_cli_errors_are_json_and_status_does_not_mask_bad_receipts(self):
        self.run_hook(); path = self.receipts()[0]; path.write_text('['*2000+'0'+']'*2000)
        result = self.cli('status')
        self.assertEqual(result.returncode,1,result.stderr); self.assertTrue(json.loads(result.stdout)['receipt_errors'])
        self.assertNotIn('Traceback',result.stderr)
        self.operation['plan']['usage_collection']['role']='invalid'; self.write_ledger()
        result = self.cli('status'); self.assertEqual(result.returncode,2); self.assertEqual(json.loads(result.stdout)['status'],'error')


class FollowupRecoveryTests(unittest.TestCase):
    """Saved synthetic evidence only; do not inherit the collector's test suite."""

    def setUp(self):
        import test_collect_request_usage as fixtures
        self.f = fixtures.CollectionTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.followup_fixture()
        self.f.run_collect()
        self.operations = {'operation': dict(
            operation=self.f.ledger['operations']['operation'], ready=True)}
        self.followups = self.f.store.db.execute(
            "SELECT id,body FROM records WHERE kind='event' "
            "AND json_extract(body,'$.detail.usage.version')=4 ORDER BY id").fetchall()
        self.assertEqual(len(self.followups), 2)
        # Exactly one followup must remain: a second v4 can detect the corruption
        # incidentally through physical/provenance validation.
        with self.f.store.db:
            self.f.store.db.execute("DELETE FROM records WHERE kind='event' AND id=?",
                                    (self.followups[1][0],))
        self.row = self.followups[0]

    def coverage(self, operations=None, store=None):
        with patch.object(hook, 'read_session', side_effect=AssertionError('no source reads')), \
                patch.object(subprocess, 'Popen', side_effect=AssertionError('no native reads')):
            return recovery.coordinator_coverage(
                store or self.f.store, {'sample-request'},
                self.operations if operations is None else operations)

    def replace(self, event):
        with self.f.store.db:
            self.f.store.db.execute("UPDATE records SET body=? WHERE kind='event' AND id=?",
                                    (json.dumps(event), self.row[0]))

    def test_single_disguised_v4_cannot_use_legacy_exclusion(self):
        event = json.loads(self.row[1])
        event['detail']['usage'].update(version=1, scope='dispatch')
        self.replace(event)
        count, errors = self.coverage()
        self.assertEqual(count, 0)
        self.assertEqual([e['event_id'] for e in errors], [self.row[0]])

    def test_independent_and_combined_classification_markers(self):
        # Retain each possible marker alone, combinations, and none. The latter
        # still has the followup interval format, so cannot masquerade as v1.
        for mask in range(8):
            with self.subTest(retained_markers=mask):
                event = json.loads(self.row[1]); u = event['detail']['usage']
                u.update(version=1, scope='dispatch')
                if not mask & 1: u['request_binding'] = 'explicit'
                if not mask & 2: u.pop('message_bindings')
                if not mask & 4: u.pop('assignment_provenance')
                self.replace(event)
                self.assertEqual(self.coverage()[0], 0)
                self.assertTrue(self.coverage()[1])
        for key, value in [
                ('version', 1), ('version', 3), ('version', True), ('version', '4'),
                ('version', None), ('scope', 'dispatch'), ('scope', []),
                ('role', 'coordinator'), ('request_binding', 'explicit'),
                ('request_binding', None), ('message_bindings', None),
                ('assignment_provenance', []), ('request_id', 'another-request')]:
            with self.subTest(key=key, value=value):
                event = json.loads(self.row[1]); event['detail']['usage'][key] = value
                self.replace(event)
                count, errors = self.coverage()
                self.assertEqual(count, 0); self.assertTrue(errors)

    def test_valid_one_two_followups_and_restored_database(self):
        self.assertEqual(self.coverage(), (0, []))
        with self.f.store.db:
            self.f.store.db.execute(
                "INSERT INTO records(kind,id,request_id,body) VALUES ('event',?,'sample-request',?)",
                self.followups[1])
        self.assertEqual(self.coverage(), (0, []))
        from trace_store import Store
        data = self.f.data()
        restored = Store(self.f.inputs / 'restored-recovery.sqlite3')
        self.addCleanup(restored.close)
        restored.import_bundle(dict(schema_version=1, **{
            k: data[k] for k in ('requests', 'actors', 'events', 'collections')}))
        self.assertEqual(self.coverage(store=restored), (0, []))

    def test_saved_operation_registration_owner_and_provenance_errors(self):
        self.assertTrue(self.coverage(operations={})[1])
        for key, value in [('ready', False), ('operation', {})]:
            with self.subTest(registration=key):
                operations = copy.deepcopy(self.operations)
                operations['operation'][key] = value
                self.assertTrue(self.coverage(operations=operations)[1])
        operations = copy.deepcopy(self.operations)
        operations['operation']['operation']['run_id'] = 'changed'
        self.assertTrue(self.coverage(operations=operations)[1])
        for key, value in [('operation_id', 'missing'), ('registered_actor_id', 'sample-coordinator'),
                           ('operation_binding', {}), ('assignment', {})]:
            with self.subTest(provenance=key):
                event = json.loads(self.row[1])
                event['detail']['usage']['assignment_provenance'][key] = value
                self.replace(event)
                self.assertTrue(self.coverage()[1])
        event = json.loads(self.row[1]); event['actor_id'] = 'sample-coordinator'
        self.replace(event)
        self.assertTrue(self.coverage()[1])
        self.replace(json.loads(self.row[1]))
        with self.f.store.db:
            self.f.store.db.execute("DELETE FROM records WHERE kind='actor' AND id='followup-worker'")
        self.assertTrue(self.coverage()[1])

    def test_legacy_exclusion_and_coordinator_count_and_errors(self):
        # Keep a normal v1 original and genuine v2 coordinator alongside v4.
        data = self.f.data()
        original = next(e for e in data['events']
                        if e.get('source') == 'trace.native-usage' and e['detail']['usage']['version'] == 1)
        event = copy.deepcopy(original); u = event['detail']['usage']
        u.update(version=2, scope='native_turn', role='coordinator', actor_id='sample-coordinator',
                 session_id='coordinator-test', dispatch_id=None,
                 request_binding='explicit_native_turn', message_sha256='a'*64)
        u['interval']['binding_line'] = u['interval'].pop('assignment_line')
        u['measurement_key'] = 'codex.session:coordinator-test:turn:' + u['interval']['native_turn_id']
        event.update(actor_id='sample-coordinator', id=recovery.event_id(u['measurement_key']),
                     source_id=u['measurement_key'])
        self.f.store.import_bundle(dict(schema_version=1, requests=[], actors=[], events=[event]))
        self.assertEqual(self.coverage(), (1, []))
        event['detail']['usage']['status'] = 'unavailable'
        with self.f.store.db:
            self.f.store.db.execute("UPDATE records SET body=? WHERE kind='event' AND id=?",
                                    (json.dumps(event), event['id']))
        count, errors = self.coverage()
        self.assertEqual(count, 0)
        # Store validation may also flag the v4 that encounters this corrupt
        # sibling; the malformed coordinator itself must remain visible.
        self.assertIn(event['id'], [e['event_id'] for e in errors])


if __name__ == '__main__': unittest.main()
