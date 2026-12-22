import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import native_record as nr
from dispatch_usage import ROLE_IDS
from test_native_record import event, context, assigned


def boundary(kind, turn='turn_one'):
    return event('event_msg', dict(type=kind, turn_id=turn))


def count(total=(100, 20, 70, 5), last=None):
    def values(parts):
        i, o, c, r = parts
        result = dict(input_tokens=i, output_tokens=o, total_tokens=i + o)
        if c is not None: result['cached_input_tokens'] = c
        if r is not None: result['reasoning_output_tokens'] = r
        return result
    return event('event_msg', dict(type='token_count', info=dict(
        total_token_usage=values(total), last_token_usage=values(last or total))))


class DispatchUsageTests(unittest.TestCase):
    def test_response_family_zero_and_prior_response_are_exact(self):
        from test_native_record import WorkerResponseFixture
        with tempfile.TemporaryDirectory() as root:
            fixture=WorkerResponseFixture(root)
            original=fixture.record()['dispatch_usage'];later=fixture.record(True)['dispatch_usage']
            self.assertEqual(original['baseline']['method'],'zero_reconciled_with_first_usage')
            self.assertEqual(later['baseline']['line'],original['final']['line'])
            self.assertEqual(later['baseline']['values'],original['final']['values'])
            p=fixture.rows[5]['payload']
            for family in ('usage','turn_token_usage','thread_token_usage'):
                p[family]=dict.fromkeys(p[family],0)
            fixture.rows=fixture.rows[:7];fixture.save()
            zero=fixture.record()['dispatch_usage']
            self.assertEqual(zero['measurements']['total_tokens'],0);self.assertEqual(zero['increments'],[])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve(); self.source = self.root / 'session.jsonl'
        self.meta = event('session_meta', dict(id='session_example', cwd=str(self.root),
                                             source='vscode', originator='orca_desktop'))
        self.first = [boundary('task_started'), context(), assigned(), count(), boundary('task_complete')]
        self.rows = [self.meta] + copy.deepcopy(self.first)

    def inspect(self, **changes):
        self.source.write_text(''.join(json.dumps(r) + '\n' for r in self.rows))
        args = dict(project=self.root, session_file=self.source, session_id='session_example',
                    task_id='task_example', dispatch_id='ctx_example', request_id='request_example', role='backend')
        args.update(changes)
        return nr.inspect_session(**args)

    def followup(self):
        return [boundary('task_started', 'turn_two'), context(), assigned('task_two', 'ctx_two'),
                count((300, 50, 200, 10), (200, 30, 130, 5)), boundary('task_complete', 'turn_two')]

    def test_leading_explicit_null_compatibility(self):
        normal = self.inspect()['dispatch_usage']
        for size in (1, 3):
            self.rows = [self.meta] + copy.deepcopy(self.first)
            self.rows[4:4] = [event('event_msg', dict(type='token_count', info=None)) for _ in range(size)]
            value = self.inspect()['dispatch_usage']
            self.assertEqual(value['status'], 'measured')
            self.assertEqual(value['measurements'], normal['measurements'])
            self.assertEqual(value['baseline'], normal['baseline'])
            interval = {k: value['interval'][k] for k in ('native_turn_id', 'start_line', 'assignment_line', 'end_line')}
            self.assertEqual(self.inspect(selected_interval=interval)['dispatch_usage'], value)

    def test_null_prefix_shared_coordinator_and_v4_followup_route(self):
        from native_turn_record import collect_turn, collect_worker_followup
        null = event('event_msg', dict(type='token_count', info=None))
        message = event('response_item', dict(type='message', role='user', content=[]))
        self.rows += [boundary('task_started', 'turn_two'), context(), message, null,
                      count((160, 30, 100, 7), (60, 10, 30, 2)), boundary('task_complete', 'turn_two')]
        self.inspect(selected_interval=dict(native_turn_id='turn_one', start_line=2, assignment_line=4, end_line=6))
        data = nr.read_session(self.root, self.source, 'session_example')
        messages = [dict(line=9, sha256=data['user_lines'][-1]['content_sha256'])]
        proxy = dict(schema_version=2, scope='single_work', request_id='request_example',
                     actor_id='actor_example', task_id='task_example', role='coordinator',
                     native_turn_id='turn_two', messages=messages)
        self.assertEqual(collect_turn(data, proxy)['measurements']['total_tokens'], 70)
        binding = dict(schema_version=1, kind='worker_followup', scope='single_work',
                       request_id='request_example', operation_id='operation_example', task_id='task_example',
                       dispatch_id='ctx_example', run_id='run_example', actor_id='actor_example', role='backend',
                       project=str(self.root), source_path=str(self.source), session_id='session_example',
                       native_turn_id='turn_two', assignment=dict(line=4, sha256=data['user_lines'][0]['content_sha256']),
                       messages=messages)
        operation = dict(state='bound', request_id='request_example', task_id='task_example',
                         dispatch_id='ctx_example', run_id='run_example', plan=dict(agent='codex',
                         project=str(self.root), usage_collection=dict(actor_id='actor_example', role='backend')))
        value = collect_worker_followup(data, binding, operation)
        self.assertEqual((value['version'], value['scope'], value['measurements']['total_tokens']), (4, 'worker_followup', 70))
        self.rows.insert(-1, null); self.inspect(selected_interval=dict(native_turn_id='turn_one', start_line=2, assignment_line=4, end_line=6))
        data = nr.read_session(self.root, self.source, 'session_example')
        self.assertEqual(collect_turn(data, proxy)['issues'], ['invalid_dispatch_counter'])
        with self.assertRaisesRegex(ValueError, 'worker_followup_message_binding_mismatch'):
            collect_worker_followup(data, binding, operation)

    def test_null_prefix_does_not_hide_errors_or_invent_zero(self):
        null = event('event_msg', dict(type='token_count', info=None))
        original = copy.deepcopy(self.rows)
        for info in ({}, [], 12, 'bad', {'total_token_usage': {}},
                     {'last_token_usage': count()['payload']['info']['last_token_usage']}):
            self.rows = copy.deepcopy(original)
            self.rows.insert(4, event('event_msg', dict(type='token_count', info=info)))
            self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['invalid_dispatch_counter'])
        self.rows = copy.deepcopy(original)
        self.rows.insert(4, event('event_msg', dict(type='token_count')))
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['invalid_dispatch_counter'])
        self.rows = copy.deepcopy(original); self.rows[4:5] = [null, null]
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['missing_dispatch_usage'])
        self.rows = copy.deepcopy(original); self.rows.insert(-1, null)
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['invalid_dispatch_counter'])
        self.rows = copy.deepcopy(original); self.rows.insert(4, null)
        self.rows[5] = count((200, 40, 140, 10), (100, 20, 70, 5))
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['counter_increment_mismatch'])
        for parts in ((True, 20, 0, 0), (-1, 20, 0, 0), (10, 20, 11, 0)):
            self.rows[5] = count(parts)
            self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['invalid_dispatch_counter'])

    def test_null_prefix_preserves_baselines_and_boundaries(self):
        null = event('event_msg', dict(type='token_count', info=None))
        self.rows += self.followup(); self.rows.insert(-2, null)
        self.assertEqual(self.inspect(task_id='task_two', dispatch_id='ctx_two')['dispatch_usage']['measurements']['total_tokens'], 230)
        self.rows[0]['payload']['forked_from_id'] = 'parent'
        self.assertEqual(self.inspect(task_id='task_two', dispatch_id='ctx_two')['dispatch_usage']['measurements']['total_tokens'], 230)
        self.rows[4] = null
        self.assertEqual(self.inspect(task_id='task_two', dispatch_id='ctx_two')['dispatch_usage']['issues'], ['invalid_baseline'])
        self.rows = [copy.deepcopy(self.meta)] + copy.deepcopy(self.first)
        self.rows[0]['payload']['forked_from_id'] = 'parent'; self.rows.insert(4, null)
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['initial_baseline_unknown'])
        self.rows[0]['payload'].pop('forked_from_id'); self.rows.pop()
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['native_turn_not_closed'])
        self.rows = [self.meta] + copy.deepcopy(self.first); self.rows.insert(3, null)
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['usage_before_assignment'])
        self.rows = [self.meta] + copy.deepcopy(self.first); self.rows.append(null)
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['usage_outside_native_turn'])

    def test_selected_original_stable_after_unbound_append_and_strict_default(self):
        first = self.inspect()['dispatch_usage']
        interval = {k:first['interval'][k] for k in ('native_turn_id','start_line','assignment_line','end_line')}
        self.rows += [boundary('task_started','later'),context(),event('response_item',dict(type='message',role='user',content=[])),count((160,30,100,7),(60,10,30,2)),boundary('task_complete','later')]
        self.assertEqual(self.inspect()['dispatch_usage']['issues'],['unbound_followup_turn'])
        self.assertEqual(self.inspect(selected_interval=interval)['dispatch_usage'],first)
        self.rows[4]=count((101,20,70,5))
        self.assertNotEqual(self.inspect(selected_interval=interval)['dispatch_usage'],first)

    def test_saved_hook_original_reinspection_after_append(self):
        from completion_hook import verify_saved_measurement
        saved=self.inspect()
        self.rows += [boundary('task_started','later'),context(),event('response_item',dict(type='message',role='user',content=[])),count((160,30,100,7),(60,10,30,2)),boundary('task_complete','later')]
        self.inspect()
        op=dict(request_id='request_example',task_id='task_example',dispatch_id='ctx_example',plan=dict(usage_collection=dict(role='backend')))
        verify_saved_measurement(dict(project=str(self.root)),dict(transcript_path=str(self.source),session_id='session_example',turn_id='turn_one'),op,saved)

    def test_fresh_closed_assignment_and_explicit_request_binding(self):
        record = self.inspect(); value = record['dispatch_usage']
        self.assertEqual(value['measurements']['total_tokens'], 120)
        self.assertTrue(value['task_attributed']); self.assertEqual(value['request_id'], 'request_example')
        self.assertEqual(value['role'], 'backend'); self.assertEqual(value['actor_id'], 'ctx_example')
        self.assertEqual(value['baseline']['method'], 'zero_reconciled_with_first_usage')
        self.assertEqual(value['interval']['end_line'], 6)
        self.assertEqual(record['usage']['scope'], 'session_cumulative')
        self.assertFalse(record['usage']['task_attributed'])
        self.assertNotIn('PRIVATE_', json.dumps(record))
        self.assertEqual(ROLE_IDS, set(json.loads((Path(__file__).parents[1] / 'workflow.json').read_text())['roles']))

    def test_reused_session_subtracts_prior_assignment_without_double_counting(self):
        original = self.inspect()['dispatch_usage']; self.rows += self.followup()
        first = self.inspect()['dispatch_usage']
        second = self.inspect(task_id='task_two', dispatch_id='ctx_two', request_id='request_two', role='frontend')['dispatch_usage']
        self.assertEqual(first, original)
        self.assertEqual(second['measurements'], dict(input_tokens=200, output_tokens=30,
                          cached_input_tokens=130, reasoning_output_tokens=5, total_tokens=230))
        self.assertEqual(first['measurements']['total_tokens'] + second['measurements']['total_tokens'], 350)
        self.assertNotEqual(first['measurement_key'], second['measurement_key'])
        rebound = self.inspect(request_id='another')['dispatch_usage']
        self.assertEqual(first['measurement_key'], rebound['measurement_key'])

    def test_learning_roles_preserve_measured_assignment_binding(self):
        import trace_store
        self.assertEqual(ROLE_IDS, trace_store.ROLE_IDS)
        for role in ('tutor', 'learning-concepts', 'learning-visuals', 'learning-connections'):
            with self.subTest(role=role):
                value = self.inspect(role=role)['dispatch_usage']
                self.assertEqual(value['status'], 'measured')
                self.assertEqual(value['role'], role)
                self.assertEqual(value['measurements']['total_tokens'], 120)

    def test_duplicate_counter_notifications_not_added_again(self):
        self.rows.insert(-1, count()); self.rows.insert(-1, count())
        value = self.inspect()['dispatch_usage']
        self.assertEqual(value['measurements']['total_tokens'], 120)
        self.assertEqual(len(value['increments']), 1)

    def test_incomplete_and_conflicting_counters_not_attributed(self):
        original = copy.deepcopy(self.rows)
        cases = [count((80, 20, 70, 5), (1, 0, 0, 0)),
                 count((200, 30, 140, 7), (50, 10, 70, 2)),
                 count((200, 30, 140, 7), (100, 10, 69, 2))]
        for sample in cases:
            self.rows = copy.deepcopy(original); self.rows.insert(-1, sample)
            with self.subTest(sample=sample):
                value = self.inspect()['dispatch_usage']
                self.assertEqual(value['status'], 'unavailable'); self.assertFalse(value['task_attributed'])
                self.assertEqual(value['measurements'], {})
        self.rows = copy.deepcopy(original); self.rows[4]['payload']['info'].pop('last_token_usage')
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['last_usage_unavailable'])

    def test_native_terminal_must_match_and_close_the_assignment(self):
        original = copy.deepcopy(self.rows)
        variants = [original[:-1], original[:-1] + [boundary('turn_aborted')],
                    original[:-1] + [boundary('task_complete', 'different')],
                    original[:-1] + [boundary('task_started', 'overlap'), original[-1]]]
        for rows in variants:
            self.rows = rows
            with self.subTest(rows=rows):
                self.assertFalse(self.inspect()['dispatch_usage']['task_attributed'])

    def test_missing_data_is_not_zero_but_explicit_zero_is_measured(self):
        self.rows.pop(4)
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['missing_dispatch_usage'])
        self.rows.insert(4, count((0, 0, 0, 0)))
        self.assertEqual(self.inspect()['dispatch_usage']['measurements']['total_tokens'], 0)

    def test_optional_subcounts_not_assumed_zero(self):
        self.rows[4] = count((100, 20, None, None))
        value = self.inspect()['dispatch_usage']['measurements']
        self.assertEqual(value['total_tokens'], 120)
        self.assertIsNone(value['cached_input_tokens']); self.assertIsNone(value['reasoning_output_tokens'])
        self.rows[4] = count((0, 0, None, None))
        value = self.inspect()['dispatch_usage']['measurements']
        self.assertEqual(value['total_tokens'], 0)
        self.assertIsNone(value['cached_input_tokens']); self.assertIsNone(value['reasoning_output_tokens'])

    def test_initial_inherited_or_missing_baseline_is_unknown(self):
        self.rows[4] = count((200, 40, 140, 10), (100, 20, 70, 5))
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['counter_increment_mismatch'])
        self.rows[4] = count(); self.rows[0]['payload']['forked_from_id'] = 'parent'
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['initial_baseline_unknown'])
        self.meta['payload'].pop('forked_from_id')
        self.rows = [self.meta] + self.first[:3] + [self.first[-1]] + self.followup()
        self.assertEqual(self.inspect(task_id='task_two', dispatch_id='ctx_two')['dispatch_usage']['issues'], ['initial_baseline_unknown'])

    def test_bad_latest_baseline_not_replaced_by_earlier_valid_counter(self):
        self.rows.insert(-1, event('event_msg', dict(type='token_count', info=None)))
        self.rows += self.followup()
        self.assertEqual(self.inspect(task_id='task_two', dispatch_id='ctx_two')['dispatch_usage']['issues'], ['invalid_baseline'])

    def test_unbound_user_and_followup_turns_not_assigned_silently(self):
        self.rows.insert(-1, event('response_item', dict(role='user', content=[dict(type='input_text', text='PRIVATE_UNRELATED')])) )
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['unbound_user_message'])
        self.rows = [self.meta] + self.first + [boundary('task_started', 'unbound')]
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['unbound_followup_turn'])

    def test_mid_turn_messages_require_matching_native_routing_not_text_claims(self):
        message=event('response_item',dict(role='user',content=[dict(type='input_text',text='PRIVATE_GUIDANCE')],
            internal_chat_message_metadata_passthrough=dict(turn_id='turn_one')))
        self.rows.insert(-1,message)
        self.assertEqual(self.inspect()['dispatch_usage']['status'],'measured')
        message['payload']['internal_chat_message_metadata_passthrough']['turn_id']='other'
        self.assertEqual(self.inspect()['dispatch_usage']['issues'],['unbound_user_message'])

    def test_malformed_routing_on_initial_or_mid_turn_message_is_not_absence(self):
        key='internal_chat_message_metadata_passthrough'
        original=copy.deepcopy(self.rows)
        for routing in [None,123,'routing',[],{'turn_id':None},{'turn_id':123},
                        {'turn_id':'invalid turn'},{'turn_id':'invalid/turn'}]:
            for initial in [True,False]:
                self.rows=copy.deepcopy(original)
                if initial:
                    self.rows[3]['payload'][key]=routing
                else:
                    self.rows.insert(-1,event('response_item',dict(role='user',content=[],**{key:routing})))
                with self.subTest(routing=routing,initial=initial):
                    u=self.inspect()['dispatch_usage']
                    self.assertEqual(u['issues'],['invalid_user_message_routing'])
                    self.assertFalse(u['task_attributed']);self.assertEqual(u['measurements'],{})
        self.rows=copy.deepcopy(original)
        self.assertEqual(self.inspect()['dispatch_usage']['status'],'measured')
        self.rows[3]['payload'][key]={}
        self.assertEqual(self.inspect()['dispatch_usage']['status'],'measured')

    def test_multiple_dispatches_in_one_native_turn_are_ambiguous(self):
        self.rows.insert(-1, context()); self.rows.insert(-1, assigned('task_two', 'ctx_two'))
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['ambiguous_turn_assignment'])

    def test_counter_before_assignment_is_not_included(self):
        self.rows.insert(3, count())
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['usage_before_assignment'])

    def test_counter_after_terminal_and_reused_native_id_are_ambiguous(self):
        self.rows.append(count((200, 40, 140, 10), (100, 20, 70, 5)))
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['usage_outside_native_turn'])
        followup=self.followup()
        followup[0]['payload']['turn_id']='turn_one';followup[-1]['payload']['turn_id']='turn_one'
        self.rows=[self.meta]+self.first+followup
        self.assertEqual(self.inspect()['dispatch_usage']['issues'], ['duplicate_native_turn_id'])

    def test_unknown_native_boundary_keeps_session_reference(self):
        self.rows = [self.meta, context(), assigned(), count()]
        record = self.inspect()
        self.assertEqual(record['dispatch_usage']['status'], 'unavailable')
        self.assertEqual(record['usage']['tokens']['total_tokens'], 120)

    def test_request_context_is_paired_and_validated(self):
        for change in [dict(role=None), dict(request_id=None), dict(request_id='../other'), dict(role='arbitrary')]:
            with self.subTest(change=change), self.assertRaises(ValueError):self.inspect(**change)
        value = self.inspect(request_id=None, role=None)['dispatch_usage']
        self.assertEqual(value['status'], 'measured'); self.assertFalse(value['task_attributed'])
        self.assertEqual(value['request_binding'], 'unlinked')


if __name__ == '__main__': unittest.main()
