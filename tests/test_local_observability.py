import copy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import feedback_exchange as exchange
import local_observability as local
from trace_store import Store, encoded, load_bundle
from trace_usage import import_usage

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'tests' / 'fixtures' / 'traces'
CANARY = '/Users/secret-person/private-code Bearer secret-key-value'


class LocalObservabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.root.chmod(0o700)
        self.trace = self.root / 'trace.sqlite3'
        store = Store(self.trace)
        source = load_bundle(FIXTURES / 'sample.json')
        source['requests'][0]['title'] = CANARY
        source['actors'][0]['requested'] = {'model': CANARY, 'effort': 'high'}
        source['events'][-1]['detail']['input']['cmd'] = CANARY
        store.import_bundle(source)
        native = self.root / 'native.json'
        native.write_bytes((FIXTURES / 'native-usage.json').read_bytes())
        import_usage(store, native)
        store.close()
        self.key = self.root / 'key'
        exchange.write_private(self.key, bytes(range(32)))
        self.output = self.root / 'feedback.sqlite3'
        self.reg = self.root / 'registry.json'
        self.entry = dict(source_db=str(self.trace), project_id='example-project', request_id='sample-request',
                          workflow_commit='a' * 40, app='orca', verification='unknown', rework='unknown')
        self.data = dict(version=1, enabled=True, key_path=str(self.key), output_db=str(self.output),
                         entries=[self.entry])
        self.write_registry()

    def write_registry(self):
        if not self.reg.exists():
            exchange.write_private(self.reg, encoded(self.data).encode())
        else:
            self.reg.write_text(encoded(self.data))

    def cli(self, command='collect', expected=0):
        result = subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/local_observability.py'), command,
                                 '--registry', str(self.reg)], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        self.assertEqual(result.stderr, '')
        for secret in (CANARY, str(self.root), 'sample-request', 'session_example', 'Traceback'):
            self.assertNotIn(secret, result.stdout)
        return json.loads(result.stdout)

    def mutate_row(self, kind, record_id, fn):
        with sqlite3.connect(self.trace) as db:
            body = json.loads(db.execute('SELECT body FROM records WHERE kind=? AND id=?', (kind, record_id)).fetchone()[0])
            fn(body)
            db.execute('UPDATE records SET body=? WHERE kind=? AND id=?', (encoded(body), kind, record_id))

    def test_cli_preview_collect_replay_privacy_and_source_preservation(self):
        before = self.trace.read_bytes()
        preview = self.cli('preview')
        self.assertEqual(preview['counts']['ready'], 1)
        self.assertFalse(self.output.exists())
        first = self.cli()
        self.assertEqual(first['counts']['imported'], 1)
        self.assertEqual(first['coverage']['measured_total_tokens'], 120)
        self.assertEqual(first['coverage']['actors_without_measurements'], 1)
        output_before = self.output.read_bytes()
        self.assertEqual(self.cli()['counts']['duplicate'], 1)
        self.assertEqual(self.cli('preview')['counts']['duplicate'], 1)
        self.assertEqual(self.trace.read_bytes(), before)
        self.assertEqual(self.output.read_bytes(), output_before)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        with sqlite3.connect(self.output) as db:
            text = db.execute('SELECT body FROM feedback').fetchone()[0]
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 101)
        for secret in (CANARY, str(self.root), 'sample-request', 'sample-worker', 'session_example',
                       'task_title', 'increments', 'source_id', 'requested', 'private-code'):
            self.assertNotIn(secret, text)
        payload = json.loads(text)['payload']
        self.assertFalse(payload['full_usage_complete'])
        self.assertTrue(all(a['model'] is None and a['effort'] is None for a in payload['actors']))

    def test_disabled_does_not_touch_source_key_or_output_even_if_missing(self):
        self.data.update(enabled=False, key_path='/absent/key', output_db='/absent/out')
        self.entry['source_db'] = '/absent/source'
        self.write_registry()
        with patch.object(local, 'paths', side_effect=AssertionError('paths touched')), \
                patch.object(exchange, 'read_key', side_effect=AssertionError('key touched')), \
                patch.object(local, 'snapshot', side_effect=AssertionError('db touched')):
            self.assertEqual(local.run(self.reg, 'collect')['status'], 'disabled')
        self.assertEqual(self.cli()['status'], 'disabled')
        self.assertFalse(self.output.exists())
        self.data['entries'][0]['workflow_commit'] = 'invalid'
        self.write_registry()
        self.assertEqual(self.cli(expected=2)['status'], 'invalid')

    def test_registry_bad_duplicate_deep_large_and_unknown_fields(self):
        original = self.reg.read_bytes()
        bad = [b'{', b'{"version":1,"version":1}', b'[' * 100 + b']' * 100,
               b' ' * (local.REGISTRY_BYTES + 1), original[:-1] + b',"secret":"x"}',
               b'{"version":NaN}']
        for raw in bad:
            with self.subTest(raw=raw[:20]):
                self.reg.write_bytes(raw)
                self.cli(expected=2)
                self.assertFalse(self.output.exists())
        for field, value in [('source_db', '~/trace'), ('source_db', '/tmp/*.db'), ('request_id', '*')]:
            self.reg.write_bytes(original)
            self.data = json.loads(original)
            self.data['entries'][0][field] = value
            self.write_registry()
            self.cli(expected=2)
        self.data = json.loads(original)
        self.data['entries'] *= 2
        self.write_registry()
        self.cli(expected=2)
        self.data['entries'] *= local.MAX_ENTRIES
        self.write_registry()
        self.cli(expected=2)

    def test_partial_missing_request_source_and_replay(self):
        missing = dict(self.entry, request_id='missing-request')
        absent = dict(self.entry, source_db=str(self.root / 'absent.sqlite3'), request_id='absent')
        self.data['entries'] += [missing, absent]
        self.write_registry()
        first = self.cli(expected=2)
        self.assertEqual(first['counts']['selected'], 3)
        self.assertEqual(first['counts']['imported'], 1)
        self.assertEqual(first['counts']['unavailable'], 2)
        again = self.cli(expected=2)
        self.assertEqual(again['counts']['duplicate'], 1)
        self.assertEqual(again['coverage']['measured_total_tokens'], 120)
        self.assertEqual([e['index'] for e in again['entries']], [0, 1, 2])

    def test_same_request_changed_is_conflict_and_preserves_prior(self):
        self.cli()
        before = self.output.read_bytes()
        self.entry['verification'] = 'passed'
        self.write_registry()
        result = self.cli(expected=2)
        self.assertEqual(result['entries'][0]['code'], 'request_conflict')
        self.assertEqual(self.output.read_bytes(), before)

    def test_cross_project_physical_measurement_and_overlap_refused(self):
        self.cli()
        before = self.output.read_bytes()
        self.entry['project_id'] = 'other-project'
        self.write_registry()
        self.assertEqual(self.cli(expected=2)['entries'][0]['code'], 'measurement_conflict')
        # A valid source row with a different turn/key but the same physical span.
        with sqlite3.connect(self.trace) as db:
            rid, body = db.execute("SELECT id,body FROM records WHERE id LIKE 'usage:%'").fetchone()
            event = json.loads(body)
            usage = event['detail']['usage']
            usage['interval']['native_turn_id'] = 'other-turn'
            usage['measurement_key'] = 'codex.session:session_example:turn:other-turn'
            from trace_usage import event_id
            event['id'] = event_id(usage['measurement_key'])
            event['source_id'] = usage['measurement_key']
            db.execute('UPDATE records SET id=?,body=? WHERE id=?', (event['id'], encoded(event), rid))
        self.assertEqual(self.cli(expected=2)['entries'][0]['code'], 'measurement_conflict')
        self.assertEqual(before, self.output.read_bytes())

    def test_key_conflict_preserves_output(self):
        self.cli()
        before = self.output.read_bytes()
        self.key.write_bytes(b'x' * 32)
        self.assertEqual(self.cli(expected=2)['entries'][0]['code'], 'key_conflict')
        self.assertEqual(before, self.output.read_bytes())

    def test_no_metrics_and_legacy_actor_values_remain_unavailable(self):
        with sqlite3.connect(self.trace) as db:
            db.execute("DELETE FROM records WHERE id LIKE 'usage:%'")
        self.mutate_row('actor', 'sample-worker', lambda a: a.update(usage={'measurements': {'total_tokens': 999}}))
        result = self.cli()
        self.assertIsNone(result['coverage']['measured_total_tokens'])
        self.assertEqual(result['coverage']['actors_with_measurements'], 0)
        self.assertFalse(result['coverage']['full_usage_complete'])

    def test_unknown_or_malformed_usage_is_never_measurement(self):
        with sqlite3.connect(self.trace) as db:
            rid, original = db.execute("SELECT id,body FROM records WHERE id LIKE 'usage:%'").fetchone()
        changes = [lambda u: u.update(source='unknown'), lambda u: u.update(actor_id='other-actor'),
                   lambda u: u['measurements'].update(total_tokens=None), lambda u: u.update(request_id='other-request')]
        for change in changes:
            with self.subTest(change=change):
                event = json.loads(original)
                change(event['detail']['usage'])
                with sqlite3.connect(self.trace) as db:
                    db.execute('UPDATE records SET body=? WHERE id=?', (encoded(event), rid))
                self.assertEqual(self.cli(expected=2)['counts']['failed'], 1)
                self.assertFalse(self.output.exists())

    def test_source_identity_and_actor_binding(self):
        self.mutate_row('actor', 'sample-worker', lambda a: a.update(request_id='wrong-request'))
        self.assertEqual(self.cli(expected=2)['counts']['failed'], 1)
        self.assertFalse(self.output.exists())

    def assert_invalid_headers_rejected(self, changes):
        destination_before = self.output.read_bytes() if self.output.exists() else None
        for kind in ('request', 'actor', 'event'):
            for column in ('kind', 'id'):
                with sqlite3.connect(self.trace) as db:
                    rowid, original = db.execute(
                        'SELECT rowid,' + column + ' FROM records WHERE kind=?' +
                        (" AND id LIKE 'usage:%'" if kind == 'event' else '') + ' LIMIT 1',
                        (kind,)).fetchone()
                for name, change in changes:
                    with self.subTest(kind=kind, column=column, change=name,
                                      existing_destination=destination_before is not None):
                        try:
                            with sqlite3.connect(self.trace) as db:
                                db.execute('UPDATE records SET ' + column + '=? WHERE rowid=?',
                                           (change(original), rowid))
                            source_before = self.trace.read_bytes()
                            result = self.cli(expected=2)
                            self.assertEqual(result['counts']['failed'], 1)
                            self.assertEqual(result['entries'][0]['code'], 'invalid_source_data')
                            self.assertEqual(self.trace.read_bytes(), source_before)
                            if destination_before is None:
                                self.assertFalse(self.output.exists())
                            else:
                                self.assertEqual(self.output.read_bytes(), destination_before)
                        finally:
                            with sqlite3.connect(self.trace) as db:
                                db.execute('UPDATE records SET ' + column + '=? WHERE rowid=?',
                                           (original, rowid))

    def test_cli_nul_headers_rejected_without_creating_destination(self):
        self.assert_invalid_headers_rejected([('nul_suffix', lambda value: value + '\0unsupported')])

    def test_cli_nul_headers_rejected_preserving_existing_destination(self):
        self.assertEqual(self.cli()['coverage']['measured_total_tokens'], 120)
        self.assert_invalid_headers_rejected([('nul_suffix', lambda value: value + '\0unsupported')])

    def test_cli_header_type_byte_bounds_and_near_misses(self):
        self.assert_invalid_headers_rejected([
            ('blob', lambda value: sqlite3.Binary(value.encode())),
            ('null', lambda value: None),
            ('oversized', lambda value: value + 'x' * local.MAX_ROW_BYTES),
            ('multibyte_suffix', lambda value: value + '\u00e9'),
            ('ordinary_suffix', lambda value: value + '-extra'),
        ])

    def test_cli_full_ascii_identifier_boundary_is_preserved(self):
        request_id = 'R' + 'x' * 199
        actor_id = 'A' + 'x' * 196 + '_.:'
        with sqlite3.connect(self.trace) as db:
            db.execute('INSERT INTO records VALUES (?,?,?,?)',
                       ('request', request_id, request_id, encoded({'id': request_id})))
            db.execute('INSERT INTO records VALUES (?,?,?,?)',
                       ('actor', actor_id, request_id, encoded({'id': actor_id, 'request_id': request_id})))
        self.entry['request_id'] = request_id
        self.write_registry()
        result = self.cli()
        self.assertEqual(result['counts']['imported'], 1)
        self.assertEqual(result['coverage']['actors'], 1)
        self.assertIsNone(result['coverage']['measured_total_tokens'])
        self.assertEqual(self.cli()['counts']['duplicate'], 1)

    def test_structured_model_is_not_promoted_to_observed_string(self):
        self.mutate_row('actor', 'sample-worker', lambda a: a.update(observed={'model': {'raw': CANARY}}))
        self.assertEqual(self.cli(expected=2)['counts']['failed'], 1)
        self.assertFalse(self.output.exists())

    def test_partial_conflict_then_success_and_restart(self):
        self.cli()
        self.entry['verification'] = 'passed'
        second = dict(self.entry, request_id='second-request')
        with sqlite3.connect(self.trace) as db:
            db.execute('INSERT INTO records VALUES (?,?,?,?)',
                       ('request', 'second-request', 'second-request', '{"id":"second-request"}'))
        self.data['entries'].append(second)
        self.write_registry()
        result = self.cli(expected=2)
        self.assertEqual((result['counts']['failed'], result['counts']['imported']), (1, 1))
        result = self.cli(expected=2)
        self.assertEqual((result['counts']['failed'], result['counts']['duplicate']), (1, 1))
        self.assertEqual(result['coverage']['requests'], 2)
        self.assertEqual(result['coverage']['measured_total_tokens'], 120)

    def test_actual_cli_row_and_destination_body_limits(self):
        with sqlite3.connect(self.trace) as db:
            db.executemany('INSERT INTO records VALUES (?,?,?,?)',
                           [('event', 'extra-' + str(i), 'sample-request', '{"kind":"tool_call"}')
                            for i in range(local.MAX_SOURCE_ROWS)])
        self.assertEqual(self.cli(expected=2)['entries'][0]['code'], 'source_limit')
        self.assertFalse(self.output.exists())
        with sqlite3.connect(self.trace) as db:
            db.execute("DELETE FROM records WHERE id LIKE 'extra-%'")
        self.cli()
        with sqlite3.connect(self.output) as db:
            db.execute('UPDATE feedback SET body=?', ('x' * (local.MAX_ROW_BYTES + 1),))
        before = self.output.read_bytes()
        self.cli(expected=2)
        self.assertEqual(before, self.output.read_bytes())

    def test_private_output_parent_and_nonregular_source(self):
        public = self.root / 'public'
        public.mkdir(mode=0o755)
        self.data['output_db'] = str(public / 'out.sqlite3')
        self.write_registry()
        self.cli(expected=2)
        self.assertFalse((public / 'out.sqlite3').exists())
        self.data['output_db'] = str(self.output)
        fifo = self.root / 'pipe'
        os.mkfifo(fifo, 0o600)
        self.entry['source_db'] = str(fifo)
        self.write_registry()
        self.cli(expected=2)
        self.assertFalse(self.output.exists())

    def test_malformed_oversize_deep_duplicate_source_rows(self):
        with sqlite3.connect(self.trace) as db:
            original = db.execute("SELECT body FROM records WHERE kind='request'").fetchone()[0]
        for raw in ['{', '{"id":"sample-request","id":"sample-request"}',
                    '{"id":"sample-request","large":"' + 'x' * local.MAX_ROW_BYTES + '"}',
                    '{"id":"sample-request","deep":' + '[' * 20 + '0' + ']' * 20 + '}']:
            with self.subTest(raw=raw[:40]):
                with sqlite3.connect(self.trace) as db:
                    db.execute("UPDATE records SET body=? WHERE kind='request'", (raw,))
                self.assertEqual(self.cli(expected=2)['counts']['failed'], 1)
                self.assertFalse(self.output.exists())
        with sqlite3.connect(self.trace) as db:
            db.execute("UPDATE records SET body=? WHERE kind='request'", (original,))

    def test_unrelated_requests_and_collection_bodies_are_not_decoded(self):
        with sqlite3.connect(self.trace) as db:
            db.execute("INSERT INTO records VALUES ('request','unrelated','unrelated',?)", ('{' * 100000,))
            db.execute("INSERT INTO collections VALUES ('evidence','sample-request',?)", ('{' * 100000,))
        self.assertEqual(self.cli()['counts']['imported'], 1)

    def test_path_collision_symlink_hardlink_and_private_permissions(self):
        original = copy.deepcopy(self.data)
        for other in (self.trace, self.key, self.reg):
            self.data['output_db'] = str(other)
            self.write_registry()
            self.cli(expected=2)
        self.data = original
        self.write_registry()
        os.link(self.trace, self.output)
        before = self.trace.read_bytes()
        self.cli(expected=2)
        self.assertEqual(before, self.trace.read_bytes())
        self.output.unlink()
        self.output.symlink_to(self.trace)
        self.cli(expected=2)
        self.output.unlink()
        self.reg.chmod(0o644)
        self.cli(expected=2)
        self.reg.chmod(0o600)
        self.key.chmod(0o644)
        self.cli(expected=2)
        self.key.chmod(0o600)
        self.trace.chmod(0o644)
        self.cli(expected=2)
        self.assertFalse(self.output.exists())

    def test_wrong_destination_schema_and_trigger_rejected_before_write(self):
        with sqlite3.connect(self.output) as db:
            db.execute('CREATE TABLE unrelated(body TEXT)')
        self.output.chmod(0o600)
        before = self.output.read_bytes()
        self.cli(expected=2)
        self.assertEqual(before, self.output.read_bytes())
        self.output.unlink()
        self.cli()
        with sqlite3.connect(self.output) as db:
            db.execute('CREATE TRIGGER harmful AFTER INSERT ON feedback BEGIN DELETE FROM feedback; END')
        before = self.output.read_bytes()
        self.cli(expected=2)
        self.assertEqual(before, self.output.read_bytes())

    def test_database_types_wal_sidecars_and_output_in_repo_rejected(self):
        self.data['output_db'] = str(ROOT / 'forbidden.sqlite3')
        self.write_registry()
        self.cli(expected=2)
        self.assertFalse((ROOT / 'forbidden.sqlite3').exists())
        self.data['output_db'] = str(self.output)
        self.write_registry()
        sidecar = Path(str(self.trace) + '-journal')
        exchange.write_private(sidecar, b'')
        self.assertEqual(self.cli(expected=2)['counts']['failed'], 1)
        sidecar.unlink()
        with sqlite3.connect(self.trace) as db:
            db.execute('PRAGMA journal_mode=WAL')
        self.assertEqual(self.cli(expected=2)['counts']['failed'], 1)
        self.assertFalse(self.output.exists())

    def test_limits_on_selected_rows_destination_and_sql_work(self):
        with patch.object(local, 'MAX_SOURCE_ROWS', 1):
            self.assertEqual(local.run(self.reg, 'collect')['counts']['failed'], 1)
        with patch.object(local, 'MAX_BATCH_BYTES', 1):
            self.assertEqual(local.run(self.reg, 'collect')['counts']['failed'], 1)
        with patch.object(local, 'SQL_SECONDS', -1):
            self.assertEqual(local.run(self.reg, 'collect')['counts']['failed'], 1)
        self.cli()
        before = self.output.read_bytes()
        with patch.object(local, 'MAX_FEEDBACK_ROWS', 0):
            with self.assertRaises(ValueError):
                local.run(self.reg, 'collect')
        with patch.object(local, 'MAX_MEASUREMENTS', 0):
            with self.assertRaises(ValueError):
                local.run(self.reg, 'collect')
        self.assertEqual(before, self.output.read_bytes())

    def test_import_has_no_io_or_cli_side_effects(self):
        before = set(self.root.iterdir())
        result = subprocess.run([sys.executable, '-B', '-c',
                                 'import sys; sys.path.insert(0,sys.argv[1]); import local_observability',
                                 str(ROOT / 'scripts')], cwd=self.root, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b'')
        self.assertEqual(set(self.root.iterdir()), before)


if __name__ == '__main__':
    unittest.main()
