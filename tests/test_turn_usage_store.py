import copy
from contextlib import closing
import io
import json
import os
import subprocess
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

import test_preview_turn_usage as preview
from test_native_record import event
import completion_hook
import turn_usage_store as store


class AccountingTests(unittest.TestCase):
    def setUp(self):
        fixture = preview.TurnPreviewTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.parent = fixture
        self.session = 'session_example'
        self.private = fixture.root / 'private'
        self.private.mkdir(mode=0o700)
        project = fixture.root / 'project'
        project.mkdir()
        self.config = dict(project=str(project), directory=str(self.private),
                           ignored_session_ids=[self.session])
        meta = fixture.rows[0]['payload']
        meta.update(creator_user_id='owner', creator_account_id='account',
                    session_id=self.session, cwd=str(project))
        for row in fixture.rows:
            p = row['payload']
            if p.get('type') in ('task_started', 'task_complete'):
                p['root_turn_id'] = p['turn_id']
        fixture.write()
        self.stop = dict(session_id=self.session, cwd=str(project),
                         transcript_path=str(fixture.source), turn_id='original')
        self.child = fixture.root / 'review.jsonl'
        self.rows = [event('session_meta', dict(meta, id='guardian', parent_thread_id=self.session,
            thread_source='guardian_review', source={'subagent': {'other': 'guardian'}}))]
        for i in (1, 2):
            turn = 'child_' + str(i)
            ids = dict(turn_id=turn, root_turn_id='original')
            self.rows.extend([
                event('event_msg', dict(ids, type='task_started', turn_attribution=dict(ids,
                    parent_turn_id='original', turn_trigger='guardian_review'))),
                event('token_usage_record', dict(ids, thread_id='guardian', session_id=self.session,
                    response_id='response_'+turn, usage=preview.values(i), turn_token_usage=preview.values(i),
                    thread_token_usage=preview.values(1 if i == 1 else 3))),
                event('event_msg', dict(ids, type='task_complete', last_agent_message='PRIVATE_TEXT'))])
        self.write(self.rows)
        index = fixture.root / '.codex' / 'state_5.sqlite'
        index.parent.mkdir(mode=0o700)
        with sqlite3.connect(index) as db:
            db.execute("""CREATE TABLE threads (id,rollout_path,cwd,originator,creator_user_id,
                creator_account_id,source,thread_source,attached_thread_parent_id,created_at,updated_at)""")
            for key, path, source, role in [(self.session,fixture.source,'vscode',None),
                                             ('guardian',self.child,'subagent','guardian_review')]:
                db.execute('INSERT INTO threads VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                           (key,str(path),str(project),'orca_desktop','owner','account',source,role,None,
                            1767225600,1767225600))
        db.close()
        mock = patch.object(store, 'index', side_effect=lambda: sqlite3.connect(index))
        mock.start()
        self.addCleanup(mock.stop)
        self.db = store.destination(self.config, self.session)

    def write(self, rows):
        self.child.write_text(''.join(json.dumps(r)+'\n' for r in rows))

    def sync(self):
        return store.sync(self.config, self.session, ['original'])

    def query(self, sql):
        db = sqlite3.connect(self.db)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

    def hook(self):
        payload = dict(self.stop, stop_hook_active=False, hook_event_name='Stop')
        stream = io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode()))
        with patch.object(completion_hook, 'load_config', return_value=self.config), \
                patch.object(completion_hook, 'Observation', side_effect=OSError), \
                patch.object(sys, 'stdin', stream), patch.object(sys, 'stdout', new_callable=io.StringIO) as out:
            self.assertEqual(completion_hook.main(['--config','fixture']), 0)
            return json.loads(out.getvalue())

    def test_hook_opt_in_replay_and_privacy(self):
        self.assertEqual(self.hook(), {})
        self.assertFalse(self.db.exists())
        store.enable(self.config, self.session)
        self.assertEqual(self.hook(), {})
        self.assertEqual(self.query('SELECT kind,count(*) FROM usage GROUP BY kind ORDER BY kind'),
                         [('approval_review',2),('coordinator',1)])
        before = self.db.read_bytes()
        report = self.sync()
        self.assertEqual(report['approval_tokens'], 24)
        self.assertEqual(report['measured_subtotal']['total_tokens'], 32)
        self.assertEqual(report['added'], 0)
        self.assertEqual(self.db.read_bytes(), before)
        self.assertNotIn(b'PRIVATE_TEXT', before)
        self.assertNotIn(b'response_child_', before)
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)

    def test_pending_stop_recovers_after_source_flush(self):
        store.enable(self.config, self.session)
        rows = self.parent.rows
        self.parent.rows = rows[:5]
        self.parent.write()
        self.assertEqual(self.hook(), {})
        self.assertEqual(self.query('SELECT * FROM pending'), [('original',)])
        self.assertEqual(self.query('SELECT * FROM usage'), [])
        self.assertEqual(store.status(self.config, self.session, 'original'),
                         dict(status='pending', enabled=True, pending=True, first_save=None,
                              review_first_saves=None))
        self.parent.rows = rows
        self.parent.write()
        self.stop['turn_id'] = 'followup'
        self.assertEqual(self.hook(), {})
        self.assertEqual(self.query('SELECT count(*) FROM usage'), [(4,)])
        self.assertEqual(self.query('SELECT * FROM pending'), [])
        self.assertEqual(store.status(self.config, self.session, 'original')['first_save'], 'stop_retry')
        self.assertEqual(store.status(self.config, self.session, 'followup')['first_save'], 'stop')

    def test_manual_save_is_not_reclassified_by_later_stop(self):
        store.enable(self.config, self.session)
        self.assertEqual(store.status(self.config, self.session, 'original')['status'], 'missing')
        self.sync()
        self.assertEqual(self.hook(), {})
        self.assertEqual(store.status(self.config, self.session, 'original')['first_save'], 'sync')

    def test_late_manual_reviews_have_their_own_origin(self):
        store.enable(self.config, self.session)
        self.write(self.rows[:1])
        self.assertEqual(self.hook(), {})
        self.assertIsNone(store.status(self.config, self.session, 'original')['review_first_saves'])
        self.write(self.rows)
        self.assertEqual(self.sync()['added'], 2)
        self.assertEqual(self.hook(), {})
        result = store.status(self.config, self.session, 'original')
        self.assertEqual(result['first_save'], 'stop')
        self.assertEqual(result['review_first_saves'], {'sync': 2})

    def test_repeat_stop_for_same_pending_turn_counts_as_retry(self):
        store.enable(self.config, self.session)
        rows = self.parent.rows
        self.parent.rows = rows[:5]
        self.parent.write()
        self.assertEqual(self.hook(), {})
        self.parent.rows = rows
        self.parent.write()
        self.assertEqual(self.hook(), {})
        self.assertEqual(store.status(self.config, self.session, 'original')['first_save'], 'stop_retry')
        self.assertEqual(store.status(self.config, self.session, 'original')['review_first_saves'],
                         {'stop_retry': 2})

    def test_parent_response_must_be_inside_closed_interval(self):
        store.enable(self.config, self.session)
        for position, stamp in [(4, '2025-12-31T23:59:59Z'), (9, '2026-01-01T00:00:01Z')]:
            with self.subTest(position=position):
                original = self.parent.rows[position]['timestamp']
                self.parent.rows[position]['timestamp'] = stamp
                self.parent.write()
                with self.assertRaises(ValueError):
                    store.sync(self.config, self.session, ['original', 'followup'])
                self.assertEqual(self.query('SELECT count(*) FROM usage'), [(0,)])
                self.parent.rows[position]['timestamp'] = original

    def test_legacy_measurement_stays_unknown_even_after_replay(self):
        store.enable(self.config, self.session)
        self.sync()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('DROP TABLE first_save')
        before = self.db.read_bytes()
        with patch.object(store, 'index', side_effect=AssertionError):
            self.assertEqual(store.status(self.config, self.session, 'original')['first_save'], 'unknown')
            self.assertEqual(store.status(self.config, self.session, 'original')['review_first_saves'],
                             {'unknown': 2})
        self.assertEqual(self.sync()['added'], 0)
        self.assertEqual(self.db.read_bytes(), before)
        self.stop['turn_id'] = 'followup'
        self.assertEqual(self.hook(), {})
        self.assertEqual(store.status(self.config, self.session, 'original')['first_save'], 'unknown')
        self.assertEqual(store.status(self.config, self.session, 'followup')['first_save'], 'stop')

    def test_missing_review_is_not_zero_or_a_coverage_claim(self):
        store.enable(self.config, self.session)
        self.write(self.rows[:1])
        report = self.sync()
        self.assertIsNone(report['approval_tokens'])
        self.assertFalse(report['full_usage_complete'])
        self.write(self.rows)
        self.assertEqual(self.sync()['added'], 2)

    def test_wrong_ownership_duplicate_and_false_counters_refused_atomically(self):
        store.enable(self.config, self.session)
        for pos, key, value in [
                (0,'creator_user_id','other'), (0,'parent_thread_id','other'), (0,'source','vscode'),
                (1,'turn_attribution',{}), (2,'thread_id','foreign'), (2,'session_id','foreign'),
                (2,'root_turn_id','followup'), (2,'response_id','response_original'),
                (3,'type','turn_aborted'), (5,'response_id','response_child_1'),
                (5,'thread_token_usage',preview.values(2)), (6,'turn_id','foreign')]:
            with self.subTest(pos=pos, key=key):
                rows = copy.deepcopy(self.rows)
                rows[pos]['payload'][key] = value
                self.write(rows)
                with self.assertRaises(ValueError):
                    self.sync()
                self.assertEqual(self.query('SELECT count(*) FROM usage'), [(0,)])

    def test_replay_refuses_changed_or_missing_review(self):
        store.enable(self.config, self.session)
        self.sync()
        before = self.db.read_bytes()
        self.rows[5]['payload']['response_id'] = 'other'
        for rows in (self.rows, self.rows[:4], self.rows[:-1]):
            self.write(rows)
            with self.assertRaises(ValueError):
                self.sync()
            self.assertEqual(self.db.read_bytes(), before)

    def test_hook_failure_is_nonblocking_and_source_pinned(self):
        store.enable(self.config, self.session)
        self.stop['transcript_path'] = str(self.child)
        message = self.hook()
        self.assertEqual(set(message), {'systemMessage'})
        self.assertNotIn(str(self.child), str(message))
        self.assertFalse(self.query('SELECT * FROM usage'))

    def test_private_store_required(self):
        self.db.symlink_to(self.child)
        with self.assertRaises(ValueError):
            store.enable(self.config, self.session)

    def test_unrelated_parent_and_close_time_cannot_supply_attribution(self):
        store.enable(self.config, self.session)
        self.rows[0]['payload'].update(parent_thread_id='elsewhere', session_id='elsewhere')
        self.write(self.rows)
        self.assertIsNone(self.sync()['approval_tokens'])
        self.rows[0]['payload'].update(parent_thread_id=self.session, session_id=self.session)
        self.rows[-1]['timestamp'] = '2026-01-01T00:00:01Z'
        self.write(self.rows)
        with self.assertRaises(ValueError):
            self.sync()
        self.assertEqual(self.query('SELECT kind FROM usage'), [('coordinator',)])

    def test_change_during_commit_rolls_back_every_row(self):
        store.enable(self.config, self.session)
        collect = store.collect
        def append(*args):
            records = collect(*args)
            with self.child.open('a') as stream:
                stream.write('\n')
            return records
        with patch.object(store, 'collect', side_effect=append), self.assertRaises(ValueError):
            self.sync()
        for table in ('usage','responses'):
            self.assertEqual(self.query('SELECT count(*) FROM '+table), [(0,)])

    def test_disable_retains_history_and_skips_index(self):
        store.enable(self.config, self.session)
        self.sync()
        with patch.object(completion_hook,'load_config',return_value=self.config), \
                patch.object(sys, 'stdout', new_callable=io.StringIO):
            self.assertEqual(store.main(['disable','--config','fixture','--session-id',self.session]),0)
        with patch.object(store,'index',side_effect=AssertionError):
            self.assertEqual(store.on_stop(self.config,self.stop),dict(status='not_enabled'))
        self.assertEqual(self.query('SELECT count(*) FROM usage'), [(3,)])

    def test_response_id_cannot_move_between_roots(self):
        store.enable(self.config, self.session)
        self.sync()
        before = self.db.read_bytes()
        # A later coordinator response repeats a hash already owned by the first review.
        self.parent.rows[9]['payload']['response_id'] = 'response_child_1'
        self.parent.write()
        self.write(self.rows[:1])
        with self.assertRaises(sqlite3.IntegrityError):
            store.sync(self.config, self.session, ['followup'])
        self.assertEqual(self.db.read_bytes(), before)

    def test_real_cli_stop_and_sync_with_isolated_home(self):
        trace = self.private / 'trace.sqlite3'
        completion_hook.Store(trace).close()
        trace.chmod(0o600)
        ledger = self.private / 'ledger.json'
        ledger.write_text('{}')
        ledger.chmod(0o600)
        config = self.private / 'hook.json'
        config.write_text(json.dumps(dict(self.config, version=1, ledger=str(ledger),
            trace_db=str(trace), coordinator='coordinator_example')))
        config.chmod(0o600)
        before = trace.read_bytes()

        def invoke(script, *args, payload=None):
            result = subprocess.run([sys.executable, '-B', script, '--config', str(config), *args],
                input=json.dumps(payload), capture_output=True, text=True, timeout=15,
                env=dict(os.environ, HOME=str(self.parent.root)))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn('PRIVATE_TEXT', result.stdout + result.stderr)
            return json.loads(result.stdout)

        args = ['--session-id', self.session]
        self.assertEqual(invoke(store.__file__, 'enable', *args)['status'], 'enabled')
        stop = dict(self.stop, hook_event_name='Stop', stop_hook_active=False)
        self.assertEqual(invoke(completion_hook.__file__, payload=stop), {})
        self.assertEqual(self.query('SELECT count(*) FROM usage'), [(3,)])
        replay = invoke(store.__file__, 'sync', *args, '--turn-id', 'original')
        self.assertEqual((replay['approval_tokens'], replay['added']), (24, 0))
        result = invoke(store.__file__, 'status', *args, '--turn-id', 'original')
        self.assertEqual(result, dict(status='saved', enabled=True, pending=False, first_save='stop',
                                      review_first_saves={'stop': 2}))
        self.assertEqual(trace.read_bytes(), before)
