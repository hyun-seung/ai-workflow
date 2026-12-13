import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import coordinator_collection_flow as flow
import test_collect_request_usage as fixtures
from test_dispatch_usage import boundary


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.CollectionTests()
        self.f.setUp(); self.addCleanup(self.f.doCleanups)
        self.directory = self.f.root / 'prepared'
        self.recipe = self.f.inputs / 'flow.json'
        self.data = dict(schema_version=1, project=str(self.f.project), trace_db=str(self.f.db),
            request_id='sample-request', actor_id='sample-coordinator', task_id='logical_task',
            session_file=str(self.f.inputs/'source.jsonl'), session_id='session_example',
            native_turn_id='turn_0', scope='single_work', hook_config=str(self.f.inputs/'config.json'),
            task_title='Synthetic selection', collection_id='selected', collection_directory=str(self.f.out))
        self.save()

    def save(self):
        self.recipe.write_text(json.dumps(self.data)); self.recipe.chmod(0o600)

    def cli(self, mode='prepare', *extra):
        return subprocess.run([sys.executable, flow.__file__, mode, '--input', str(self.recipe),
            '--directory', str(self.directory), *extra], capture_output=True, text=True, timeout=30)

    def prepare(self):
        result = self.cli(); self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout)['approve_sha256']

    def collect(self, digest):
        return flow.run_import(str(self.recipe), str(self.directory), digest, 'forbidden-native')

    def test_cli_review_import_replay_and_coverage(self):
        before = self.f.data(); raw_db=self.f.db.read_bytes()
        digest = self.prepare(); self.assertEqual(before, self.f.data())
        self.assertEqual(raw_db,self.f.db.read_bytes())
        review = json.loads((self.directory/'review.json').read_bytes())
        self.assertEqual(digest, hashlib.sha256(flow.canonical(review)).hexdigest())
        self.assertTrue(review['requires_review']); self.assertFalse(review['execution_authorized'])
        identities = {p.name:(p.stat().st_ino,p.stat().st_mtime_ns) for p in self.directory.glob('*.json')}
        self.assertEqual(self.prepare(), digest)
        self.assertEqual(identities, {p.name:(p.stat().st_ino,p.stat().st_mtime_ns) for p in self.directory.glob('*.json')})
        with mock.patch.dict(os.environ, ORCA_AGENT_SESSION_ID='native-coordinator'):
            result = self.cli('import', '--approve-sha256', digest, '--orca-cli', 'forbidden-native')
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            first = self.f.data(); self.collect(digest); self.assertEqual(first,self.f.data())
        self.assertEqual(len([e for e in first['events'] if e['kind']=='usage']),1)
        self.assertFalse(json.loads(result.stdout)['coverage']['full_usage_complete'])
        self.assertFalse(list((self.f.root/'hooks').glob('*.receipt.json')))
        for p in self.directory.glob('*.json'):
            self.assertNotIn('SYNTHETIC_PRIVATE_TEXT',p.read_text())
            self.assertEqual(p.stat().st_mode & 0o777,0o600)

    def test_no_approval_or_wrong_approval_db_unchanged(self):
        digest = self.prepare(); before = self.f.data()
        for args in [[], ['--approve-sha256','0'*64], ['--approve-sha256',digest+'x']]:
            result = self.cli('import', '--orca-cli', 'forbidden-native', *args)
            self.assertEqual(result.returncode,2); self.assertNotIn('Traceback',result.stderr)
        self.assertEqual(before,self.f.data()); self.assertFalse(list(self.f.out.glob('*.journal.json')))

    def test_changed_review_and_artifacts_refused(self):
        digest=self.prepare(); before=self.f.data()
        for name in ('review.json','binding.json','manifest.json','draft-recipe.json'):
            p=self.directory/name; raw=p.read_bytes(); value=json.loads(raw)
            value['unexpected']='change';p.write_text(json.dumps(value))
            with self.assertRaises((ValueError,KeyError)): self.collect(digest)
            p.write_bytes(raw)
        self.assertEqual(before,self.f.data())

    def test_changed_recipe_config_source_refused(self):
        digest=self.prepare();before=self.f.data()
        for key, value in [('request_id','other'),('actor_id','other'),('task_id','other'),
                           ('session_id','other'),('session_file',str(self.f.inputs/'missing.jsonl')),('task_title','changed'),('collection_id','other')]:
            old=self.data[key];self.data[key]=value;self.save()
            with self.assertRaises((ValueError,OSError)):self.collect(digest)
            self.data[key]=old;self.save()
        config=self.f.inputs/'config.json';raw=config.read_bytes()
        config.write_bytes(raw+b' ')
        with self.assertRaises(ValueError):self.collect(digest)
        config.write_bytes(raw)
        self.f.rows[3]['payload']['content'][0]['text']='CHANGED';self.f.write_source()
        with self.assertRaises(ValueError):self.collect(digest)
        self.assertEqual(before,self.f.data())

    def test_current_native_coordinator_required(self):
        digest=self.prepare(); before=self.f.data()
        with mock.patch.dict(os.environ, ORCA_AGENT_SESSION_ID='other'):
            with self.assertRaises(ValueError):self.collect(digest)
        self.assertEqual(before,self.f.data())

    def test_open_mixed_ids_ambiguous_and_over_limit(self):
        before=self.f.data()
        for index, changes in enumerate([dict(scope='mixed'),dict(task_id='bad id'),dict(schema_version=True),
                        dict(unknown=True),dict(actor_id='sample-worker'),dict(task_title='')]):
            self.directory=self.f.root/('invalid-'+str(index))
            old=self.data.copy();self.data.update(changes);self.save()
            self.assertEqual(self.cli().returncode,2);self.data=old;self.save()
        self.directory=self.f.root/'open'
        self.data['native_turn_id']='turn_1';self.save();self.f.rows.pop();self.f.write_source()
        self.assertEqual(self.cli().returncode,1)
        self.assertFalse((self.directory/'review.json').exists())
        self.assertEqual(before,self.f.data())

    def test_ambiguous_turn_rejected(self):
        before=self.f.data()
        self.f.rows.insert(5,boundary('task_started','nested'));self.f.write_source()
        self.assertEqual(self.cli().returncode,1)
        self.assertEqual(before,self.f.data())

    def test_message_limit_rejected(self):
        # More than the binding schema's finite message limit, within one explicit turn.
        message=self.f.rows[3]
        self.f.rows[4:4]=[message]*1000;self.f.write_source()
        before=self.f.data()
        self.assertEqual(self.cli().returncode,1)
        self.assertFalse((self.directory/'review.json').exists())
        self.assertEqual(before,self.f.data())

    def test_parser_limit_and_no_native_or_db_writes_prepare(self):
        before=self.f.data()
        with mock.patch('native_record.MAX_BYTES',1):
            with self.assertRaises(ValueError):flow.prepare(str(self.recipe),str(self.directory))
        with mock.patch('subprocess.run',side_effect=AssertionError('native forbidden')):
            result,code=flow.prepare(str(self.recipe),str(self.directory))
            self.assertEqual(code,0)
        self.assertEqual(before,self.f.data())

    def test_private_paths_output_collision_and_duplicate_keys(self):
        original=self.recipe.read_bytes()
        for raw in [b'{"schema_version":1,"schema_version":1}', b'{"x":NaN}',b' '*1048577]:
            self.recipe.write_bytes(raw);self.assertEqual(self.cli().returncode,2)
        self.recipe.write_bytes(original)
        self.directory.mkdir(mode=0o700)
        p=self.directory/'binding.json';p.write_bytes(b'other');p.chmod(0o600)
        self.assertEqual(self.cli().returncode,2);self.assertEqual(p.read_bytes(),b'other')
        p.unlink();p.symlink_to(self.recipe)
        self.assertEqual(self.cli().returncode,2);p.unlink()
        os.link(self.recipe,p);self.assertEqual(self.cli().returncode,2);p.unlink()
        self.data['collection_directory']=str(self.f.inputs/'nested');self.save()
        self.assertEqual(self.cli().returncode,2)

    def test_physical_duplicate_rejected_atomically(self):
        digest=self.prepare();self.collect(digest)
        before=self.f.data()
        other=self.f.root/'other';self.data['collection_id']='other';self.data['task_id']='other'
        self.data['collection_directory']=str(self.f.root/'other-output');self.save()
        result,code=flow.prepare(str(self.recipe),str(other));self.assertEqual(code,0)
        with self.assertRaises(ValueError):flow.run_import(str(self.recipe),str(other),result['approve_sha256'],'unused')
        self.assertEqual(before,self.f.data())


class SelectedFlowTests(unittest.TestCase):
    setUp = FlowTests.setUp
    save = FlowTests.save
    cli = FlowTests.cli
    collect = FlowTests.collect

    def selected(self):
        self.data.update(schema_version=2, source_selection=dict(kind='closed_coordinator_turn', scan_max_bytes=1073741824))
        self.save()
        result, code = flow.prepare(str(self.recipe), str(self.directory))
        self.assertEqual(code, 0, result)
        return result['approve_sha256']

    def test_one_scan_append_replay_immutable_provenance_and_anchors(self):
        import native_record
        original = native_record._read_session_snapshot
        with mock.patch.object(native_record, '_read_session_snapshot', wraps=original) as scan:
            digest = self.selected(); self.assertEqual(scan.call_count, 1)
        review = (self.directory/'review.json').read_bytes()
        source = self.f.inputs/'source.jsonl'
        self.f.rows += [boundary('task_started','later')]; self.f.write_source()
        with mock.patch.object(native_record, '_read_session_snapshot', wraps=original) as scan:
            result = self.collect(digest); self.assertEqual(scan.call_count, 1)
        saved = self.f.out/'selected.turn.0.json'; historical = saved.read_bytes(); before = self.f.data()
        self.f.rows += [fixtures.context()]; self.f.write_source()
        result = self.collect(digest)
        self.assertTrue(result['replay']); self.assertTrue(result['imported_source_observation_is_historical'])
        self.assertGreater(result['current_source_observation']['bytes'], json.loads(historical)['source']['bytes'])
        self.assertEqual(saved.read_bytes(), historical); self.assertEqual(self.f.data(), before)
        self.assertEqual((self.directory/'review.json').read_bytes(), review)
        # Initial EOF included turn_1; changing that suffix must refuse too.
        original_bytes = source.read_bytes()
        source.write_bytes(original_bytes.replace(b'turn_1', b'turn_x'))
        with self.assertRaises(ValueError): self.collect(digest)
        source.write_bytes(original_bytes)
        source.write_bytes(original_bytes.replace(b'later', b'other'))
        with self.assertRaises(ValueError): self.collect(digest)
        source.write_bytes(original_bytes)
        source.write_bytes(original_bytes[:-10])
        with self.assertRaises(ValueError): self.collect(digest)
        source.write_bytes(original_bytes)
        replacement = source.with_suffix('.new'); replacement.write_bytes(original_bytes); replacement.replace(source)
        with self.assertRaises(ValueError): self.collect(digest)
        self.assertEqual(self.f.data(), before)

    def test_v2_approval_and_private_cli_errors(self):
        digest = self.selected(); before = self.f.data()
        with self.assertRaises(ValueError):
            flow.collector.collect(str(self.directory/'manifest.json'), str(self.f.out), 'forbidden')
        for approval in (None, '0'*64):
            with self.assertRaises(ValueError): self.collect(approval)
        for extra in (['--unknown','PRIVATE_ARGUMENT'], ['--unknown=PRIVATE_ARGUMENT'], ['--approve-sha256=PRIVATE_ARGUMENT']):
            result = self.cli('import', *extra)
            self.assertEqual(result.returncode,2); self.assertNotIn('PRIVATE_ARGUMENT',result.stdout+result.stderr)
        self.assertEqual(before,self.f.data())

    def test_v2_guards_before_stage_and_commit(self):
        digest = self.selected(); before = self.f.data()
        import collect_request_usage as collector
        original = collector.import_usage
        def mutate(clone, *args):
            value = original(clone,*args)
            with (self.f.inputs/'source.jsonl').open('ab') as stream: stream.write(b'\n')
            return value
        with mock.patch.object(collector,'import_usage',side_effect=mutate):
            with self.assertRaises((ValueError, fixtures.collector.sqlite3.Error)): self.collect(digest)
        self.assertEqual(before,self.f.data())

    def test_v1_append_stays_refused(self):
        digest = FlowTests.prepare(self)
        self.f.rows += [boundary('task_started','later')]; self.f.write_source()
        with self.assertRaises(ValueError): self.collect(digest)

    def test_5000_context_compact_evidence_replay_and_tamper(self):
        context = fixtures.context(model='m'*200, effort='e'*200, approvals_reviewer='r'*200,
            approval_policy='a'*200, sandbox_policy=dict(type='s'*200,network_access=False))
        self.f.rows[3:3] = [context]*5000; self.f.write_source()
        before = self.f.data(); digest = self.selected()
        self.collect(digest); after = self.f.data()
        self.assertEqual(before['actors'],after['actors'])
        self.assertTrue(all(row in after['events'] for row in before['events']))
        dest = self.f.out/'selected.turn.0.json'; raw = dest.read_bytes(); saved = json.loads(raw)
        self.assertLessEqual(len(raw),8388608)
        review_file = self.directory/'review.json'; review_raw = review_file.read_bytes(); reviewed=json.loads(review_raw)
        selection=saved['source_selection']
        self.assertNotIn('metadata',selection)
        self.assertEqual(selection['selected_metadata_sha256'],flow.sha(flow.canonical(reviewed['source_selection']['metadata'])))
        self.f.rows += [boundary('task_started','later')]; self.f.write_source()
        replay=self.collect(digest)
        self.assertTrue(replay['replay']); self.assertEqual(after,self.f.data()); self.assertEqual(raw,dest.read_bytes())
        for key,value in [('selected_metadata_sha256','0'*64),('review_reference',dict(path=str(self.directory/'missing'),sha256='0'*64)),
                          ('initial_observation_reference',dict(path=str(self.directory/'missing'),sha256='0'*64))]:
            with self.subTest(key=key):
                changed=json.loads(raw); changed['source_selection'][key]=value; dest.write_bytes(flow.canonical(changed))
                with self.assertRaises(ValueError):self.collect(digest)
                dest.write_bytes(raw)
        review_file.write_bytes(review_raw+b' ')
        with self.assertRaises(ValueError):self.collect(digest)
        review_file.write_bytes(review_raw)
        self.f.rows[3]=fixtures.context(model='changed');self.f.write_source()
        with self.assertRaises(ValueError):self.collect(digest)
        self.assertEqual(after,self.f.data())

    def test_final_evidence_limit_before_publication(self):
        # Exercise the actual serialized-byte boundary without another large source.
        collector=flow.collector; current=dict(payload='')
        overhead=len(flow.canonical(current)); current['payload']='x'*(8388608-overhead)
        dest=self.f.root/'evidence'/'boundary.json'
        dest.parent.mkdir(mode=0o700)
        collector.stable_record(dest,current,self.f.project,compact=True)
        self.assertEqual(dest.stat().st_size,8388608)
        current['payload']+='x'; other=dest.with_name('oversized.json')
        with self.assertRaisesRegex(ValueError,'selected_source_limit'):
            collector.stable_record(other,current,self.f.project,compact=True)
        self.assertFalse(other.exists())

    def test_v2_real_cli_prepare_import_replay(self):
        self.data.update(schema_version=2,source_selection=dict(kind='closed_coordinator_turn',scan_max_bytes=1073741824));self.save()
        digest=FlowTests.prepare(self)
        for _ in range(2):
            result=self.cli('import','--approve-sha256',digest,'--orca-cli','forbidden-native')
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertFalse(json.loads(result.stdout)['full_usage_complete'])
        self.assertEqual(len([e for e in self.f.data()['events'] if e['kind']=='usage']),1)
        self.assertNotIn('SYNTHETIC_PRIVATE_TEXT',(self.directory/'review.json').read_text())

    def test_v2_input_actor_drift_and_commit_rollback(self):
        collector=flow.collector; digest=self.selected(); before=self.f.data()
        row=self.f.store.db.execute("SELECT body FROM records WHERE kind='actor' AND id='sample-coordinator'").fetchone()[0]
        for key,value in [('role','reviewer'),('parent_id','sample-worker'),('environment','changed')]:
            actor=json.loads(row);actor[key]=value
            self.f.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='sample-coordinator'",(json.dumps(actor),));self.f.store.db.commit()
            with self.assertRaises(ValueError):self.collect(digest)
            self.f.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='sample-coordinator'",(row,));self.f.store.db.commit()
        config=self.f.inputs/'config.json';raw=config.read_bytes();config.write_bytes(raw+b' ')
        with self.assertRaises(ValueError):self.collect(digest)
        config.write_bytes(raw)
        with mock.patch.dict(os.environ,ORCA_AGENT_SESSION_ID='other'):
            with self.assertRaises(ValueError):self.collect(digest)
        original=collector._inspect_parsed_turn
        def late_input(*args):
            result=original(*args);self.recipe.write_bytes(self.recipe.read_bytes()+b' ');return result
        recipe_raw=self.recipe.read_bytes()
        with mock.patch.object(collector,'_inspect_parsed_turn',side_effect=late_input):
            with self.assertRaises(ValueError):self.collect(digest)
        self.recipe.write_bytes(recipe_raw)
        import_bundle=collector.Store.import_bundle
        def at_commit(store,bundle):
            if store.path==self.f.db:
                with (self.f.inputs/'source.jsonl').open('ab') as stream:stream.write(b'\n')
            return import_bundle(store,bundle)
        with mock.patch.object(collector.Store,'import_bundle',at_commit):
            with self.assertRaises(collector.sqlite3.DatabaseError):self.collect(digest)
        self.assertEqual(before,self.f.data())

    def test_v2_different_request_physical_collision_preserves_prior_rows(self):
        digest=self.selected();self.collect(digest);before=self.f.data()
        sample=fixtures.load_bundle(Path(__file__).parent/'fixtures/traces/sample.json')
        request=dict(sample['requests'][0],id='other-request')
        actor=dict(next(a for a in sample['actors'] if a['id']=='sample-coordinator'),
            id='other-coordinator',request_id='other-request')
        self.f.store.import_bundle(dict(schema_version=1,requests=[request],actors=[actor],events=[],collections=[]))
        other_before=self.f.store.request('other-request')
        self.data.update(request_id='other-request',actor_id='other-coordinator',task_id='other-task',
            collection_id='other-collection',collection_directory=str(self.f.root/'other-output'))
        self.directory=self.f.root/'other-prepared';self.save()
        result,code=flow.prepare(str(self.recipe),str(self.directory));self.assertEqual(code,0)
        with self.assertRaises(ValueError):self.collect(result['approve_sha256'])
        self.assertEqual(before,self.f.data());self.assertEqual(other_before,self.f.store.request('other-request'))

    def test_source_input_actor_rechecked_after_scan_and_at_commit(self):
        import native_record
        collector=flow.collector;digest=self.selected();before=self.f.data()
        source=self.f.inputs/'source.jsonl';source_raw=source.read_bytes();recipe_raw=self.recipe.read_bytes()
        root_raw=self.f.store.db.execute("SELECT body FROM records WHERE kind='actor' AND id='sample-coordinator'").fetchone()[0]
        def actor(body):
            self.f.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='sample-coordinator'",(body,));self.f.store.db.commit()
        def mutate(kind):
            if kind=='source':source.write_bytes(source_raw+b'\n')
            elif kind=='input':self.recipe.write_bytes(recipe_raw+b' ')
            else:actor(json.dumps(dict(json.loads(root_raw),environment='changed')))
        for phase in ('after_scan','commit'):
            for kind in ('source','input','actor'):
                with self.subTest(phase=phase,kind=kind):
                    if phase=='after_scan':
                        original=native_record._SelectedSource.read_coordinator_turn
                        def scanned(reader,*args,**kwargs):
                            data=original(reader,*args,**kwargs);mutate(kind);return data
                        patcher=mock.patch.object(native_record._SelectedSource,'read_coordinator_turn',scanned)
                    else:
                        original_import=collector.Store.import_bundle
                        def commit(store,bundle):
                            if store.path==self.f.db:mutate(kind)
                            return original_import(store,bundle)
                        patcher=mock.patch.object(collector.Store,'import_bundle',commit)
                    with patcher:
                        with self.assertRaises((ValueError,collector.sqlite3.DatabaseError)):self.collect(digest)
                    source.write_bytes(source_raw);self.recipe.write_bytes(recipe_raw);actor(root_raw)
                    self.assertEqual(before,self.f.data())


if __name__=='__main__':unittest.main()


class ResponseRecordFlowTests(unittest.TestCase):
    setUp = FlowTests.setUp
    save = FlowTests.save
    cli = FlowTests.cli
    collect = FlowTests.collect
    def selected(self):
        from test_native_record import event
        for n, index in enumerate((4, 9)):
            def values(mult):
                return dict(input_tokens=6*mult, output_tokens=2*mult,
                    cached_input_tokens=3*mult, reasoning_output_tokens=mult,
                    cache_write_input_tokens=0, total_tokens=8*mult)
            self.f.rows[index] = event("token_usage_record", dict(thread_id="session_example",
                session_id="session_example", turn_id="turn_"+str(n), root_turn_id="turn_"+str(n),
                response_id="response_"+str(n), usage=values(1), turn_token_usage=values(1),
                thread_token_usage=values(n+1)))
        # A contradictory compaction notification remains invalid in legacy mode.
        bad = fixtures.count((6,2,3,1),(0,0,0,0))
        bad["payload"]["info"]["last_token_usage"]["total_tokens"] = 9
        self.f.rows[5:5] = [fixtures.count((6,2,3,1),(6,2,3,1)), bad]
        self.f.write_source()
        self.data.update(schema_version=2, source_selection=dict(kind="closed_coordinator_turn",
            scan_max_bytes=1073741824, accounting_source="token_usage_record"))
        self.save()
        result,code=flow.prepare(str(self.recipe),str(self.directory))
        self.assertEqual(code,0,result)
        return result["approve_sha256"]


    def test_projected_turn_validates_all_later_response_boundaries(self):
        import copy
        import native_record
        from test_native_record import event
        self.selected()
        payload = copy.deepcopy(next(row['payload'] for row in reversed(self.f.rows)
            if row['type'] == 'token_usage_record'))
        for n in (2, 3, 4):
            later = copy.deepcopy(payload)
            later.update(turn_id='turn_' + str(n), root_turn_id='turn_' + str(n),
                response_id='response_' + str(n))
            later['thread_token_usage'] = {k: v * (n + 1) for k, v in payload['usage'].items()}
            self.f.rows.extend([boundary('task_started', later['turn_id']),
                event('token_usage_record', later), boundary('task_complete', later['turn_id'])])
        original = copy.deepcopy(self.f.rows)

        def read():
            self.f.write_source()
            return native_record._SelectedSource().read_coordinator_turn(self.f.project,
                self.f.inputs / 'source.jsonl', 'session_example', 'turn_0', 1073741824,
                accounting_source='token_usage_record')

        read()
        # These records are outside the retained projection, but must still be validated.
        for failure, expected in [('identity', 'selected_response_identity'),
                ('duplicate', 'selected_response_identity'),
                ('counter', 'selected_response_reconciliation'),
                ('task_complete', 'selected_response_identity'),
                ('turn_aborted', 'selected_response_identity')]:
            with self.subTest(failure=failure):
                self.f.rows = copy.deepcopy(original)
                later = self.f.rows[-2]['payload']
                if failure == 'identity':
                    later['session_id'] = 'other_session'
                elif failure == 'duplicate':
                    later['response_id'] = 'response_0'
                elif failure == 'counter':
                    later['thread_token_usage']['input_tokens'] += 1
                    later['thread_token_usage']['total_tokens'] += 1
                else:
                    self.f.rows.insert(-2, boundary(failure, later['turn_id']))
                with self.assertRaisesRegex(ValueError, '^' + expected + '$'):
                    read()

    def test_optional_response_model_survives_import_and_replay(self):
        import trace_usage
        self.selected()
        for row in self.f.rows:
            if row['type'] == 'token_usage_record': row['payload']['model'] = 'example-model'
        self.f.write_source(); self.directory = self.f.root/'with-model'
        result, code = flow.prepare(str(self.recipe), str(self.directory))
        self.assertEqual(code, 0, result)
        usage = json.loads((self.directory/'review.json').read_bytes())['turn_usage']
        self.assertEqual([r['payload']['model'] for r in usage['response_records']], ['example-model'])
        trace_usage.validate_usage(usage)
        before = self.f.data(); self.collect(result['approve_sha256']); after = self.f.data()
        self.assertEqual(before['actors'], after['actors'])
        self.assertTrue(all(event in after['events'] for event in before['events']))
        self.collect(result['approve_sha256'])
        self.assertEqual(after, self.f.data())

    def test_malformed_model_and_extra_fields_refused_by_source_and_import(self):
        import copy
        import native_record
        import trace_usage
        from trace_store import Store
        self.selected(); original = copy.deepcopy(self.f.rows)
        usage = json.loads((self.directory/'review.json').read_bytes())['turn_usage']
        before = self.f.data()
        for key, value in [('model', value) for value in (None, True, 7, '', 'bad model', 'x'*201)] + [('unexpected', 'example-model')]:
            with self.subTest(key=key, value=value):
                self.f.rows = copy.deepcopy(original); self.f.rows[4]['payload'][key] = value; self.f.write_source()
                with self.assertRaisesRegex(ValueError, 'selected_response_invalid'):
                    native_record._SelectedSource().read_coordinator_turn(self.f.project, self.f.inputs/'source.jsonl',
                        'session_example', 'turn_0', 1073741824, accounting_source='token_usage_record')
                changed = copy.deepcopy(usage); changed['response_records'][0]['payload'][key] = value
                record = self.f.inputs/'invalid-model.json'; record.write_text(json.dumps({'turn_usage': changed}))
                with self.assertRaisesRegex(ValueError, 'selected_response_invalid'):
                    trace_usage.import_usage(Store(self.f.db), record)
                self.assertEqual(before, self.f.data())

    def test_compaction_explicit_api_cli_append_replay(self):
        digest = self.selected()
        review = json.loads((self.directory/"review.json").read_bytes())
        self.assertEqual(review["turn_usage"]["source"], "codex.token_usage_record.cumulative_delta.v1")
        self.assertEqual(review["turn_usage"]["measurements"]["total_tokens"],8)
        prepared=self.cli();self.assertEqual(prepared.returncode,0,prepared.stdout+prepared.stderr)
        before=self.f.data()
        self.collect(digest)
        after=self.f.data()
        self.assertEqual(before["actors"],after["actors"])
        self.assertTrue(all(e in after["events"] for e in before["events"]))
        self.f.rows.append(boundary("task_started","later"));self.f.write_source()
        result=self.cli("import","--approve-sha256",digest,"--orca-cli","forbidden")
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertEqual(after,self.f.data())
        self.data["source_selection"].pop("accounting_source");self.save()
        self.directory=self.f.root/"legacy"
        result,code=flow.prepare(str(self.recipe),str(self.directory))
        self.assertEqual(code,1,result)

    def test_response_refusals_and_prior_turn_witness(self):
        import copy
        import native_record
        import trace_usage
        self.selected()
        original=copy.deepcopy(self.f.rows)
        # Reused response, identity, missing/detail/type/count and chronology failures.
        mutations=[("response_id", "bad id"),("thread_id","other"),("session_id","other"),
            ("root_turn_id","other"),("turn_id","other"),("usage",{}),
            ("thread_token_usage",{}),("turn_token_usage",{})]
        for key,value in mutations:
            self.f.rows=copy.deepcopy(original);self.f.rows[4]["payload"][key]=value;self.f.write_source()
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    native_record._SelectedSource().read_coordinator_turn(self.f.project,self.f.inputs/"source.jsonl",
                        "session_example","turn_0",1073741824,accounting_source="token_usage_record")
        self.f.rows=original;self.f.write_source()
        self.data["native_turn_id"]="turn_1";self.save();self.directory=self.f.root/"second"
        result,code=flow.prepare(str(self.recipe),str(self.directory));self.assertEqual(code,0,result)
        usage=json.loads((self.directory/"review.json").read_bytes())["turn_usage"]
        self.assertEqual(usage["baseline"]["method"],"prior_turn_counter")
        trace_usage.validate_usage(usage)
        for key,value in [("source","unknown"),("version",4),("response_records",[])]:
            changed=copy.deepcopy(usage);changed[key]=value
            with self.assertRaises(ValueError):trace_usage.validate_usage(changed)
        changed=copy.deepcopy(usage);changed["response_records"][-1]["payload"]=[]
        with self.assertRaises(ValueError):trace_usage.validate_usage(changed)
        self.collect(result["approve_sha256"])


    def test_counter_duplicate_order_window_and_tamper_refusals(self):
        import copy
        import native_record
        self.selected();original=copy.deepcopy(self.f.rows)
        changes=[]
        for family in ("usage","turn_token_usage","thread_token_usage"):
            for key,value in [("total_tokens",9),("input_tokens",True),("cached_input_tokens",7),
                    ("reasoning_output_tokens",3),("cache_write_input_tokens",4),("output_tokens",-1),
                    ("input_tokens",2**53)]:
                rows=copy.deepcopy(original);rows[4]["payload"][family][key]=value;changes.append(rows)
        rows=copy.deepcopy(original);rows.insert(5,copy.deepcopy(rows[4]));changes.append(rows)
        rows=copy.deepcopy(original);rows[11]["payload"]["response_id"]="response_0";changes.append(rows)
        rows=copy.deepcopy(original);rows.insert(7,rows.pop(4));changes.append(rows)
        rows=copy.deepcopy(original);rows[4]["timestamp"]="bad";changes.append(rows)
        rows=copy.deepcopy(original);rows.pop(4);changes.append(rows)
        for index,rows in enumerate(changes):
            self.f.rows=rows;self.f.write_source()
            with self.subTest(index=index):
                with self.assertRaises(ValueError):native_record._SelectedSource().read_coordinator_turn(
                    self.f.project,self.f.inputs/"source.jsonl","session_example","turn_0",1073741824,
                    accounting_source="token_usage_record")
        self.f.rows=original;self.f.write_source()
        digest=json.loads((self.directory/"review.json").read_bytes())
        approval=flow.sha(flow.canonical(digest));self.collect(approval);before=self.f.data()
        raw=(self.directory/"review.json").read_bytes()
        (self.directory/"review.json").write_bytes(raw+b" ")
        with self.assertRaises(ValueError):self.collect(approval)
        self.assertEqual(before,self.f.data())

    test_physical_collision = SelectedFlowTests.test_v2_different_request_physical_collision_preserves_prior_rows
    test_commit_atomicity = SelectedFlowTests.test_v2_guards_before_stage_and_commit
