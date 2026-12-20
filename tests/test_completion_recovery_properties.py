import json
from pathlib import Path
import random
import unittest
from unittest.mock import patch

import test_completion_hook as hook_tests
import test_completion_recovery as recovery_tests


class RecoverySequencePropertyTests(unittest.TestCase):
    def test_reordered_replay_restore_and_ownership_changes_preserve_usage(self):
        for seed in (20261221, 73, 901, 4096):
            rng = random.Random(seed)
            fixture = recovery_tests.RecoveryTests()
            fixture.setUp()
            try:
                hook_tests.CompletionHookTests.opt_forward(fixture)
                if seed % 2:
                    hook_tests.CompletionHookTests.account_alias(fixture)
                fixture.run_hook()
                baseline = fixture.data()
                receipts = {p: p.read_bytes() for p in Path(fixture.config['directory']).glob('*.json')}
                actor = next(a for a in baseline['actors'] if a['id'] == 'sample-backend')
                original = fixture.store.db.execute(
                    "SELECT body FROM records WHERE kind='actor' AND id=?", (actor['id'],)).fetchone()[0]
                # The oracle is the first successful measurement and registered
                # owner, independent of recovery's own status/count summaries.
                actions = ['inspect', 'replay', 'restore', 'revoke'] * 6
                rng.shuffle(actions)
                for step, action in enumerate(actions):
                    with self.subTest(seed=seed, step=step, action=action):
                        if action == 'restore':
                            with fixture.store.db:
                                fixture.store.db.execute(
                                    "DELETE FROM records WHERE kind='event' AND json_extract(body,'$.kind')='usage'")
                            self.assertEqual(fixture.status()['receipts'][0]['reason'], 'usage_missing_from_database')
                            self.assertEqual(fixture.retry()['outcome'], 'collected')
                        elif action == 'revoke':
                            changed = json.loads(original)
                            field = rng.choice(('role', 'request_id', 'parent_id'))
                            changed[field] = f'foreign-{rng.randrange(1000000)}'
                            with fixture.store.db:
                                fixture.store.db.execute(
                                    "UPDATE records SET body=? WHERE kind='actor' AND id=?",
                                    (json.dumps(changed), actor['id']))
                            try:
                                before = fixture.data()
                                with patch.object(recovery_tests.hook, 'read_session',
                                                  side_effect=AssertionError('unexpected source read')):
                                    status = fixture.status()
                                    self.assertEqual(status['status'], 'attention_required')
                                    self.assertEqual(status['coverage_summary']['verified_worker_receipts'], 0)
                                self.assertEqual(fixture.retry()['outcome'], 'error')
                                self.assertEqual(fixture.data(), before)
                            finally:
                                with fixture.store.db:
                                    fixture.store.db.execute(
                                        "UPDATE records SET body=? WHERE kind='actor' AND id=?", (original, actor['id']))
                        elif action == 'replay':
                            self.assertTrue(fixture.run_hook()['replay'])
                        else:
                            with patch.object(recovery_tests.hook, 'read_session',
                                              side_effect=AssertionError('unexpected source read')):
                                status = fixture.status()
                            self.assertEqual(status['request_status'], 'observed_receipts_verified')
                            self.assertFalse(status['coverage_summary']['full_usage_complete'])
                        self.assertEqual(fixture.data(), baseline)
                        current = {p: p.read_bytes() for p in Path(fixture.config['directory']).glob('*.json')}
                        self.assertEqual(current, receipts)
            finally:
                fixture.doCleanups()


if __name__ == '__main__':
    unittest.main()
