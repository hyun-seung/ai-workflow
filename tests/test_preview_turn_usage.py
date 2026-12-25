import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_dispatch_usage import boundary
from test_native_record import assigned, context, event
import preview_turn_usage as preview


def values(n):
    return dict(input_tokens=6*n, output_tokens=2*n, total_tokens=8*n, cached_input_tokens=3*n,
                reasoning_output_tokens=n, cache_write_input_tokens=0)


class TurnPreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root/'private.jsonl'
        self.rows = [event('session_meta', dict(id='session_example', cwd=str(self.root),
                                                source='vscode', originator='orca_desktop'))]
        for n, turn in enumerate(('original', 'followup'), 1):
            message = event('response_item', dict(type='message', role='user',
                content=[dict(type='input_text', text='PRIVATE_TEXT')],
                internal_chat_message_metadata_passthrough=dict(turn_id=turn)))
            response = event('token_usage_record', dict(thread_id='session_example',
                session_id='session_example', response_id='response_'+turn, turn_id=turn,
                root_turn_id=turn, usage=values(n), turn_token_usage=values(n),
                thread_token_usage=values(1 if n == 1 else 3)))
            self.rows.extend([boundary('task_started', turn), context(), message, response,
                              boundary('task_complete', turn)])
        self.write()

    def write(self):
        self.source.write_text(''.join(json.dumps(row)+'\n' for row in self.rows))

    def run_cli(self, *turns, code=0):
        command = [sys.executable, '-B', preview.__file__, '--project', str(self.root),
                   '--session-file', str(self.source), '--session-id', 'session_example']
        for turn in turns:
            command.extend(['--turn-id', turn])
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        for private in ('PRIVATE_TEXT', 'session_example', str(self.root), 'response_followup'):
            self.assertNotIn(private, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def test_closed_turns_in_selection_order_not_cumulative_or_per_message(self):
        self.rows.insert(8, self.rows[8])
        self.write()
        before = self.source.read_bytes()
        report = self.run_cli('followup', 'original')
        self.assertEqual([r['measurements']['total_tokens'] for r in report['turns']], [16, 8])
        self.assertEqual(report['measured_subtotal']['total_tokens'], 24)
        self.assertEqual(report['measured_subtotal']['cached_input_tokens'], 9)
        self.assertFalse(report['full_usage_complete'])
        self.assertFalse(report['request_attributed'])
        self.assertEqual(report['approval_review'], 'unverified')
        self.assertEqual(self.run_cli('followup', 'original'), report)
        self.assertEqual(list(self.root.iterdir()), [self.source])
        self.assertEqual(self.source.read_bytes(), before)

    def test_open_and_absent_not_zero(self):
        self.rows.pop()
        self.write()
        result = self.run_cli('original', 'followup', code=1)
        self.assertEqual(result['measured_subtotal']['total_tokens'], 8)
        self.assertEqual(result['turns'][1]['reason'], 'missing_or_open_turn')
        self.assertIsNone(self.run_cli('unknown', code=1)['measured_subtotal'])

    def test_duplicate_selection_or_invalid_series_has_no_subtotal(self):
        self.assertNotIn('measured_subtotal', self.run_cli('followup', 'followup', code=2))
        self.rows[9]['payload']['thread_token_usage'] = values(2)
        self.write()
        self.assertNotIn('measured_subtotal', self.run_cli('original', 'followup', code=2))

    def test_worker_or_separate_reviewer_rejected(self):
        self.rows[3] = assigned()
        self.write()
        self.run_cli('original', code=2)
        self.run_cli('followup', code=2)
        self.rows[0]['payload']['source'] = {'subagent': 'review'}
        self.rows[3] = self.rows[8]
        self.write()
        self.run_cli('followup', code=2)

    def test_prior_open_boundary_cannot_hide_behind_later_completion(self):
        self.rows.pop(5)
        self.write()
        result = self.run_cli('followup', code=1)
        self.assertIsNone(result['measured_subtotal'])
        self.assertEqual(result['turns'][0]['reason'], 'baseline_turn_boundary_unknown')

    def test_missing_response_or_bad_routing_does_not_count_other_families(self):
        from test_dispatch_usage import count
        self.rows[8]['payload']['internal_chat_message_metadata_passthrough']['turn_id'] = 'original'
        self.write()
        result = self.run_cli('followup', code=1)
        self.assertIsNone(result['measured_subtotal'])
        self.rows[4] = count((100,20,70,5),(100,20,70,5))
        self.rows = self.rows[:6]
        self.write()
        self.assertIsNone(self.run_cli('original', code=1)['measured_subtotal'])

    def test_selection_cap_and_source_permissions(self):
        self.run_cli('one', 'two', 'three', 'four', 'five', code=2)
        self.source.chmod(0o666)
        self.run_cli('original', code=2)

    def test_single_scan_and_change_before_return_refuses_combined_result(self):
        from native_record import _read_session_snapshot
        with patch.object(preview, '_read_session_snapshot', wraps=_read_session_snapshot) as scan:
            preview.preview(str(self.root), str(self.source), 'session_example', ['original', 'followup'])
        self.assertEqual(scan.call_count, 1)
        original = preview.inspect_selected
        def inspect(data, turn):
            if turn == 'original':
                self.rows.append(context())
                self.write()
            return original(data, turn)
        with patch.object(preview, 'inspect_selected', side_effect=inspect):
            with self.assertRaisesRegex(ValueError, 'source_changed'):
                preview.preview(str(self.root), str(self.source), 'session_example', ['original', 'followup'])
