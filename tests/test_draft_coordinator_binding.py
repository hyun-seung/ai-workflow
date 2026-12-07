import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1] / 'scripts'))
import draft_coordinator_binding as draft
import test_native_turn_record as fixtures
from trace_store import Store, load_bundle
from trace_usage import import_usage
from native_turn_record import inspect_turn
from test_dispatch_usage import boundary, count


class DraftBindingTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.NativeTurnTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.project = self.fixture.root
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.private = Path(self.tmp.name).resolve()
        self.db = self.private / 'trace.sqlite3'
        store = Store(self.db)
        store.import_bundle(load_bundle(Path(__file__).parent / 'fixtures/traces/sample.json'))
        store.close()
        self.recipe = self.private / 'recipe.json'; self.output = self.private / 'binding.json'
        self.data = dict(schema_version=1, project=str(self.project), trace_db=str(self.db),
                         request_id='sample-request', actor_id='sample-coordinator', task_id='logical',
                         session_file=str(self.fixture.source), session_id='session_example',
                         native_turn_id='turn_one', scope='single_work')
        self.save()

    def save(self):
        self.fixture.source.write_text(''.join(json.dumps(r)+'\n' for r in self.fixture.rows))
        self.recipe.write_text(json.dumps(self.data)); self.recipe.chmod(0o600)

    def run_cli(self):
        return subprocess.run([sys.executable, str(Path(draft.__file__)), '--input', str(self.recipe),
                               '--output', str(self.output)], capture_output=True, text=True, timeout=30)

    def test_binding_import_replay_and_private_content(self):
        self.fixture.multi_binding(); self.save()
        before = {p:p.read_bytes() for p in (self.db,self.recipe,self.fixture.source)}
        result = self.run_cli(); self.assertEqual(result.returncode,0,result.stdout)
        binding = json.loads(self.output.read_bytes())
        self.assertEqual(binding['messages'],self.fixture.binding['messages'])
        self.assertNotIn('PRIVATE',self.output.read_text())
        self.assertEqual(self.output.stat().st_mode & 0o777,0o600)
        identity = self.output.stat()
        self.assertTrue(draft.build(str(self.recipe),str(self.output))[0]['replay'])
        self.assertEqual((identity.st_ino,identity.st_mtime_ns),
                         (self.output.stat().st_ino,self.output.stat().st_mtime_ns))
        for p,raw in before.items(): self.assertEqual(p.read_bytes(),raw)
        record = inspect_turn(self.project,self.fixture.source,'session_example',binding)
        record_file = self.private/'record.json'; record_file.write_text(json.dumps(record))
        store=Store(self.db)
        try:
            import_usage(store,record_file); import_usage(store,record_file)
            self.assertEqual(len([e for e in store.request('sample-request')['events'] if e['kind']=='usage']),1)
        finally: store.close()

    def test_single_exact_selection_and_missing_foreign_inputs(self):
        self.assertEqual(self.run_cli().returncode,0)
        binding=json.loads(self.output.read_bytes())
        self.assertEqual(binding['messages'],[dict(line=4,sha256=self.fixture.binding['message_sha256'])])
        self.output.unlink()
        for changes in [dict(trace_db=str(self.private/'absent.sqlite3')),dict(session_id='foreign'),
                        dict(project=str(self.private/'missing')),dict(native_turn_id='absent')]:
            old=self.data.copy();self.data.update(changes);self.save()
            result=self.run_cli()
            self.assertEqual(result.returncode,1 if changes.get('native_turn_id') else 2)
            self.assertFalse(self.output.exists());self.data=old

    def test_ineligible_boundaries_routing_and_counters(self):
        original=copy.deepcopy(self.fixture.rows)
        cases=[original[:-1],original[:-1]+[boundary('turn_aborted')],
               original+[boundary('task_started')],
               original[:-1]+[boundary('task_started','nested'),original[-1]],
               original+[boundary('task_complete')]]
        bad=copy.deepcopy(original);bad[3]['payload']['internal_chat_message_metadata_passthrough']=None;cases.append(bad)
        bad=copy.deepcopy(original);bad[4]=count((200,40,140,10),(100,20,70,5));cases.append(bad)
        bad=copy.deepcopy(original);bad[0]['payload']['forked_from_id']='parent';cases.append(bad)
        bad=copy.deepcopy(original);bad[3]=fixtures.assigned();cases.append(bad)
        for rows in cases:
            self.fixture.rows=rows;self.save()
            result=self.run_cli()
            self.assertEqual(result.returncode,1,result.stdout)
            self.assertTrue(json.loads(result.stdout)['issues']);self.assertFalse(self.output.exists())

    def test_invalid_root_and_recipe(self):
        for changes in [dict(actor_id='sample-worker'),dict(actor_id='absent'),dict(request_id='missing'),
                        dict(scope='mixed'),dict(schema_version=True),dict(task_id='bad id'),dict(extra=1)]:
            old=self.data.copy();self.data.update(changes);self.save()
            self.assertEqual(self.run_cli().returncode,2);self.assertFalse(self.output.exists());self.data=old
        for raw in ['{"schema_version":1,"schema_version":1}', '{"x":NaN}', '['*2000+']'*2000, ' '*1048577]:
            self.recipe.write_text(raw)
            self.assertEqual(self.run_cli().returncode,2)

    def test_private_paths_collisions_links_and_conflict(self):
        for output in [self.recipe,self.db,self.fixture.source,self.project/'out.json',self.private/'missing/out.json',Path(str(self.db)+'-wal')]:
            with self.assertRaises((ValueError,OSError)):draft.build(str(self.recipe),str(output))
        self.output.symlink_to(self.recipe)
        self.assertEqual(self.run_cli().returncode,2);self.output.unlink()
        os.link(self.recipe,self.output)
        self.assertEqual(self.run_cli().returncode,2);self.output.unlink()
        self.output.write_bytes(b'other');self.output.chmod(0o600)
        self.assertEqual(self.run_cli().returncode,2);self.assertEqual(self.output.read_bytes(),b'other')

    def test_source_change_guard_and_append_replay(self):
        original=draft._SelectedSource.check
        def changed(selected):
            original(selected)
            if selected.data:
                with self.fixture.source.open('a') as stream:stream.write('\n')
                original(selected)
        with mock.patch.object(draft._SelectedSource,'check',changed):
            with self.assertRaises(ValueError):draft.build(str(self.recipe),str(self.output))
        self.assertFalse(self.output.exists());self.save()
        self.assertEqual(self.run_cli().returncode,0)
        self.fixture.rows += [boundary('task_started','later'),boundary('task_complete','later')]
        self.save();self.assertEqual(self.run_cli().returncode,0)

    def test_size_parser_and_no_native_actions(self):
        with mock.patch('native_record.MAX_BYTES',1):
            with self.assertRaises(ValueError):draft.build(str(self.recipe),str(self.output))
        self.fixture.source.write_text('invalid')
        result=self.run_cli();self.assertEqual(result.returncode,2)
        self.assertNotIn('Traceback',result.stderr)
        self.save()
        with mock.patch('subprocess.run',side_effect=AssertionError('native forbidden')), mock.patch('os.chmod',side_effect=AssertionError('chmod forbidden')):
            self.assertEqual(draft.build(str(self.recipe),str(self.output))[1],0)



class WorkerDraftTests(unittest.TestCase):
    def setUp(self):
        import test_collect_request_usage as collection_fixtures
        from lifecycle_io import digest
        self.fixture = collection_fixtures.CollectionTests()
        self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        self.source = f.followup_fixture()
        Path(f.config["directory"]).mkdir(mode=0o700)
        self.source.chmod(0o600); f.db.chmod(0o600)
        # Unicode is allowed in the complete registered operation.
        f.ledger["operations"]["operation"]["plan"]["usage_collection"]["task_title"] = "후속 입력"
        f.save("ledger.json", f.ledger)
        self.recipe = f.inputs/"worker-recipe.json"
        self.output = f.root/"selection.json"
        self.data = dict(schema_version=1, hook_config=str(f.inputs/"config.json"), operation_id="operation",
            session_file=str(self.source), session_id="worker_session", native_turn_id="later", scope="single_work",
            source_sha256=self.sha(self.source), config_sha256=self.sha(f.inputs/"config.json"),
            registration_sha256=digest(f.ledger["operations"]["operation"]))
        self.save()

    def sha(self, p):
        import hashlib
        return hashlib.sha256(p.read_bytes()).hexdigest()

    def save(self):
        self.recipe.write_text(json.dumps(self.data)); self.recipe.chmod(0o600)

    def build(self): return draft.build_worker(str(self.recipe), str(self.output))

    def cli(self, flags=None):
        return subprocess.run([sys.executable, draft.__file__] + (flags if flags is not None else
            ["--worker", "--input", str(self.recipe), "--output", str(self.output)]), capture_output=True, text=True, timeout=30)

    def test_exact_fixture_unicode_digest_replay_and_no_actions(self):
        from lifecycle_io import digest
        f = self.fixture
        before = {p:p.read_bytes() for p in (self.recipe, self.source, f.db, f.inputs/"ledger.json", f.inputs/"config.json")}
        rows = f.data()
        with mock.patch("subprocess.run", side_effect=AssertionError("native forbidden")), mock.patch("os.chmod", side_effect=AssertionError("repair forbidden")):
            result, code = self.build()
        self.assertEqual(code, 0, result)
        self.assertEqual(json.loads(self.output.read_bytes()), json.loads((f.inputs/"later.json").read_bytes()))
        self.assertEqual(result["registration_sha256"], digest(f.ledger["operations"]["operation"]))
        self.assertEqual(result["selection_sha256"], self.sha(self.output))
        info = self.output.stat(); self.assertEqual(info.st_mode & 0o777, 0o600)
        self.assertTrue(self.build()[0]["replay"])
        self.assertEqual((info.st_ino, info.st_mtime_ns), (self.output.stat().st_ino, self.output.stat().st_mtime_ns))
        self.assertEqual(rows, f.data())
        for p, raw in before.items(): self.assertEqual(raw, p.read_bytes())
        self.assertEqual(list(Path(f.config["directory"]).iterdir()), [])
        self.assertNotIn("FOLLOWUP_RAW_SENTINEL", self.output.read_text())

    def provider_source(self):
        parent = self.fixture.root / "provider-sources"
        parent.mkdir(mode=0o700)
        source = parent / "worker.jsonl"
        self.source.rename(source)  # Relocate synthetic fixture; never copy provider data.
        source.chmod(0o644); parent.chmod(0o755)
        self.source = source
        self.data["session_file"] = str(source)
        self.data["source_sha256"] = self.sha(source)
        self.save()
        return parent

    def test_provider_readonly_source_modes_and_replay(self):
        parent = self.provider_source()
        paths = (self.source, self.recipe, self.fixture.db,
                 self.fixture.inputs/"config.json", self.fixture.inputs/"ledger.json")
        before = {p:(p.read_bytes(), p.stat().st_mode, p.stat().st_ino, p.stat().st_mtime_ns) for p in paths}
        rows = self.fixture.data()
        with mock.patch("os.chmod", side_effect=AssertionError("repair forbidden")), \
             mock.patch("subprocess.run", side_effect=AssertionError("native forbidden")):
            result, code = self.build()
        self.assertEqual(code, 0, result)
        actual = json.loads(self.output.read_bytes())
        expected = json.loads((self.fixture.inputs/"later.json").read_bytes())
        expected["source_path"] = str(self.source)
        self.assertEqual(actual, expected)
        info = self.output.stat()
        self.assertEqual(info.st_mode & 0o777, 0o600)
        encoded = self.output.read_bytes()
        for _ in range(2):
            cli = self.cli()
            self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
            self.assertTrue(json.loads(cli.stdout)["replay"])
            self.assertEqual(self.output.read_bytes(), encoded)
        self.assertEqual((info.st_ino,info.st_mtime_ns),
                         (self.output.stat().st_ino,self.output.stat().st_mtime_ns))
        self.assertEqual(rows, self.fixture.data())
        self.assertEqual(self.source.stat().st_mode & 0o777,0o644)
        self.assertEqual(parent.stat().st_mode & 0o777,0o755)
        for p, state in before.items():
            self.assertEqual((p.read_bytes(), p.stat().st_mode, p.stat().st_ino, p.stat().st_mtime_ns), state)

    def test_provider_source_cli_publication(self):
        self.provider_source()
        cli = self.cli()
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
        self.assertFalse(json.loads(cli.stdout)["replay"])
        expected = json.loads((self.fixture.inputs/"later.json").read_bytes())
        expected["source_path"] = str(self.source)
        self.assertEqual(json.loads(self.output.read_bytes()), expected)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)

    def test_provider_source_path_owner_and_alias_guards(self):
        parent = self.provider_source()
        original = self.source
        link = parent/"link.jsonl"
        link.symlink_to(original)
        self.data["session_file"] = str(link); self.save()
        self.assertEqual(self.build()[1], 2); link.unlink()
        os.link(original, link)
        self.data["session_file"] = str(original); self.save()
        self.assertEqual(self.build()[1], 2); link.unlink()
        os.mkfifo(link, 0o600)
        self.data["session_file"] = str(link); self.save()
        self.assertEqual(self.build()[1], 2); link.unlink()
        link.symlink_to(parent, target_is_directory=True)
        self.data["session_file"] = str(link/original.name); self.save()
        self.assertEqual(self.build()[1], 2); link.unlink()
        self.data["session_file"] = str(original); self.save()
        real_stat = Path.stat
        for foreign in (original, parent):
            def foreign_stat(p, *args, **kwargs):
                result = real_stat(p, *args, **kwargs)
                if p == foreign:
                    fields = list(result); fields[4] = os.getuid() + 1
                    return os.stat_result(fields)
                return result
            with mock.patch.object(Path, "stat", foreign_stat):
                self.assertEqual(self.build()[1], 2)
        for alias in (self.recipe, self.fixture.db, self.fixture.inputs/"config.json", self.fixture.inputs/"ledger.json"):
            self.data["session_file"] = str(alias); self.save()
            with mock.patch.object(draft._SelectedSource, "read", side_effect=AssertionError("alias parsed")):
                self.assertEqual(self.build()[1], 2)
        self.assertFalse(self.output.exists())

    def test_provider_source_drift_before_publication_and_replay(self):
        parent = self.provider_source()
        collect = draft.collect_worker_followup
        raw = self.source.read_bytes()
        for replay in (False, True):
            if replay:
                self.assertEqual(self.build()[1], 0)
                state = (self.output.read_bytes(), self.output.stat().st_ino, self.output.stat().st_mtime_ns)
            for target in (self.source, parent, None):
                def drift(*args):
                    result = collect(*args)
                    if target is None:
                        self.source.write_bytes(raw+b"\n")
                    else:
                        target.chmod(0o666 if target == self.source else 0o777)
                    return result
                with mock.patch.object(draft, "collect_worker_followup", drift):
                    self.assertEqual(self.build()[1], 2)
                if target is None: self.source.write_bytes(raw)
                else: target.chmod(0o644 if target == self.source else 0o755)
                if replay:
                    self.assertEqual((self.output.read_bytes(), self.output.stat().st_ino, self.output.stat().st_mtime_ns), state)
                else: self.assertFalse(self.output.exists())

    def test_provider_source_foreign_write_permissions_rejected(self):
        parent = self.provider_source()
        for p, mode, original in ((self.source,0o666,0o644),(parent,0o777,0o755)):
            p.chmod(mode)
            self.assertEqual(self.build()[1],2)
            self.assertFalse(self.output.exists())
            self.assertEqual(p.stat().st_mode & 0o777,mode)
            p.chmod(original)

    def test_cli_and_fixed_private_errors(self):
        good = self.cli(); self.assertEqual(good.returncode, 0, good.stdout)
        equals = self.cli(['--worker', '--input='+str(self.recipe), '--output='+str(self.output)])
        self.assertEqual(equals.returncode, 0, equals.stdout)
        for flags in [["--work"], ["--worker", "--inp", "RAW_SENTINEL"], ["--worker", "--input=RAW_SENTINEL"],
                      ["--worker", "--unknown=RAW_SENTINEL"], ["--worker", "--input"],
                      ["--work", "--input", str(self.recipe), "--output", str(self.output)]]:
            bad = self.cli(flags); self.assertEqual(bad.returncode, 2)
            self.assertEqual(json.loads(bad.stdout), dict(status="error", error="draft_validation_failed"))
            for secret in ("RAW_SENTINEL", str(self.recipe), "Traceback"): self.assertNotIn(secret, bad.stdout+bad.stderr)
        for raw in ['{"x":NaN}', '{"x":1,"x":2}', '['*70+']'*70, ' '*65537]:
            self.recipe.write_text(raw)
            bad=self.cli(); self.assertEqual(bad.returncode,2)
            self.assertEqual(json.loads(bad.stdout), dict(status='error',error='draft_validation_failed'))
            self.assertEqual(bad.stderr,'')

    def test_stale_pins_and_registration(self):
        self.assertEqual(self.build()[1], 0)
        for p in (self.source, self.fixture.inputs/"config.json"):
            raw = p.read_bytes(); p.write_bytes(raw+b" ")
            self.assertEqual(self.build()[1], 2); p.write_bytes(raw)
        for key, value in [("session_id", "foreign"), ("operation_id", "missing"), ("scope", "mixed"), ("source_sha256", "0"*64), ("registration_sha256", "0"*64), ("config_sha256", "0"*64), ("schema_version", True)]:
            old=self.data[key]; self.data[key]=value; self.save(); self.assertEqual(self.build()[1],2); self.data[key]=old
        self.save()
        for raw in [b"{\"x\":NaN}", b"{\"x\":1,\"x\":2}", b"["*70+b"]"*70, b" "*65537]:
            self.recipe.write_bytes(raw); self.assertEqual(self.build()[1],2)

    def test_output_alias_sidecars_and_conflicts(self):
        f=self.fixture; original=self.output
        for p in (self.recipe,self.source,f.db,f.inputs/"ledger.json",f.inputs/"config.json"):
            for suffix in ("", "-wal", "-shm", "-journal"):
                self.output=Path(str(p)+suffix); self.assertEqual(self.build()[1],2)
        for p in (Path(f.config["directory"])/"out.json",f.project/"out.json",f.root/"missing/out.json"):
            self.output=p; self.assertEqual(self.build()[1],2)
        self.output=original
        for suffix in ("-wal", "-shm", "-journal"):
            side=Path(str(original)+suffix); side.write_bytes(b"sentinel")
            self.assertEqual(self.build()[1],2); self.assertEqual(side.read_bytes(),b"sentinel"); side.unlink()
        original.symlink_to(self.recipe); self.assertEqual(self.build()[1],2); original.unlink()
        os.link(self.recipe,original); self.assertEqual(self.build()[1],2); original.unlink()
        os.mkfifo(original,0o600); self.assertEqual(self.build()[1],2); original.unlink()
        original.write_bytes(b"sentinel"); original.chmod(0o600)
        self.assertEqual(self.build()[1],2); self.assertEqual(original.read_bytes(),b"sentinel")

    def test_preflight_no_directory_creation_and_private_inputs(self):
        f=self.fixture; cfg=f.inputs/"config.json"; raw=cfg.read_bytes()
        f.config["directory"]=str(f.root/"absent"); f.save("config.json",f.config)
        self.data["config_sha256"]=self.sha(cfg); self.save()
        self.assertEqual(self.build()[1],2); self.assertFalse((f.root/"absent").exists())
        cfg.write_bytes(raw); self.data["config_sha256"]=self.sha(cfg); self.save()
        for p in (self.recipe,cfg,f.db,f.inputs/"ledger.json"):
            p.chmod(0o644); self.assertEqual(self.build()[1],2); p.chmod(0o600)

    def test_drift_recheck_and_partial_fsync_failure(self):
        original=draft._SelectedSource.check
        def drift(selected):
            original(selected)
            self.recipe.write_bytes(self.recipe.read_bytes()+b" ")
        with mock.patch.object(draft._SelectedSource,"check",drift): self.assertEqual(self.build()[1],2)
        self.assertFalse(self.output.exists()); self.save()
        with mock.patch("os.fsync",side_effect=OSError("PRIVATE_SENTINEL")):
            self.assertEqual(self.build()[1],2)
        self.assertTrue(self.output.exists()); self.assertEqual(self.output.stat().st_mode & 0o777,0o600)

    def test_registry_actor_rechecks_and_original_digest(self):
        from lifecycle_io import digest
        f=self.fixture; op=f.ledger['operations']['operation']; original=copy.deepcopy(op)
        for key,value in [('state','running'),('dispatch_id',None),('request_id','absent')]:
            op[key]=value; f.save('ledger.json',f.ledger)
            self.data['registration_sha256']=digest(op); self.save()
            self.assertEqual(self.build()[1],2); op.clear(); op.update(copy.deepcopy(original))
        for key,value in [('usage_collection',None),('agent','other'),('project',str(f.root))]:
            op['plan'][key]=value; f.save('ledger.json',f.ledger)
            self.data['registration_sha256']=digest(op); self.save()
            self.assertEqual(self.build()[1],2); op.clear(); op.update(copy.deepcopy(original))
        f.save('ledger.json',f.ledger); self.data['registration_sha256']=digest(op); self.save()
        # Registry mutation with the original pin is refused.
        op['plan']['usage_collection']['task_title']='changed'; f.save('ledger.json',f.ledger)
        self.assertEqual(self.build()[1],2)
        op.clear(); op.update(copy.deepcopy(original)); f.save('ledger.json',f.ledger)
        original_actor=f.store.db.execute("SELECT body FROM records WHERE kind='actor' AND id='followup-worker'").fetchone()[0]
        changed=json.loads(original_actor); changed['parent_id']='missing'
        f.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='followup-worker'",(json.dumps(changed),)); f.store.db.commit()
        self.assertEqual(self.build()[1],2)
        f.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='followup-worker'",(original_actor,)); f.store.db.commit()
        original_check=draft._SelectedSource.check
        def drift(selected):
            original_check(selected)
            f.store.db.execute("UPDATE records SET body=? WHERE kind='actor' AND id='followup-worker'",(json.dumps(changed),)); f.store.db.commit()
        with mock.patch.object(draft._SelectedSource,'check',drift):
            self.assertEqual(self.build()[1],2)
        self.assertFalse(self.output.exists())

    def test_failed_write_keeps_replaced_sentinel(self):
        def fail(_fd):
            self.output.unlink(); self.output.write_bytes(b'replacement sentinel'); self.output.chmod(0o600)
            raise OSError('private failure')
        with mock.patch('os.fsync',side_effect=fail): self.assertEqual(self.build()[1],2)
        self.assertEqual(self.output.read_bytes(),b'replacement sentinel')

    def test_eligibility_and_complete_multimessage(self):
        from test_native_record import event
        rows=[json.loads(line) for line in self.source.read_text().splitlines()]
        start=next(i for i,r in enumerate(rows) if r.get("payload",{}).get("type")=="task_started" and r["payload"].get("turn_id")=="later")
        # Insert a second user before the measurement; collector must bind both.
        second=copy.deepcopy(rows[start+2]); second["payload"]["internal_chat_message_metadata_passthrough"] = dict(turn_id="later")
        rows.insert(start+3,second)
        self.source.write_text("".join(json.dumps(r)+"\n" for r in rows)); self.data["source_sha256"]=self.sha(self.source); self.save()
        result,code=self.build(); self.assertEqual(code,0,result)
        self.assertEqual(len(json.loads(self.output.read_bytes())["messages"]),2)
        self.output.unlink()
        baseline=copy.deepcopy(rows)
        variants=[]
        bad=copy.deepcopy(rows); bad[start+5]["payload"]["type"]="turn_aborted"; variants.append(bad)
        bad=copy.deepcopy(rows); del bad[start+5]; variants.append(bad)
        bad=copy.deepcopy(rows); bad.insert(start+3,copy.deepcopy(rows[3])); variants.append(bad)
        bad=copy.deepcopy(rows); bad[start+3]['payload']['internal_chat_message_metadata_passthrough']=None; variants.append(bad)
        bad=copy.deepcopy(rows); bad[start+4]=count((1,0,0,0),(1,0,0,0)); variants.append(bad)
        bad=copy.deepcopy(rows); bad.insert(start+5,boundary('task_started','nested')); variants.append(bad)
        bad=copy.deepcopy(rows); bad.insert(start+6,boundary('task_complete','later')); variants.append(bad)
        bad=copy.deepcopy(rows); bad.insert(start+3,copy.deepcopy(rows[start+4])); variants.append(bad)
        bad=copy.deepcopy(rows); bad[start+3:start+3]=[copy.deepcopy(rows[start+3]) for _ in range(1000)]; variants.append(bad)
        for bad in variants:
            self.source.write_text("".join(json.dumps(r)+"\n" for r in bad)); self.data["source_sha256"]=self.sha(self.source); self.save()
            self.assertEqual(self.build()[1],1, str(variants.index(bad))); self.assertFalse(self.output.exists())

if __name__=='__main__':unittest.main()
