#!/usr/bin/env python3
"""Measure one explicitly bound, closed coordinator turn; never invent a dispatch."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

from dispatch_usage import measure_window
from native_record import read_session, identifier, unique_object, reject_constant, write_record


def validate_binding(binding):
    common = {'schema_version', 'request_id', 'actor_id', 'task_id', 'role', 'native_turn_id'}
    if not isinstance(binding, dict) or type(binding.get('schema_version')) is not int:
        raise ValueError('invalid_turn_binding')
    version = binding['schema_version']
    extra = {'message_line', 'message_sha256'} if version == 1 else {'scope', 'messages'}
    if version not in (1, 2) or set(binding) != common | extra or binding['role'] != 'coordinator':
        raise ValueError('invalid_turn_binding')
    for key in ('request_id', 'actor_id', 'task_id', 'native_turn_id'):
        identifier(binding[key])
    messages = binding_messages(binding)
    if version == 2 and binding['scope'] != 'single_work':
        raise ValueError('invalid_turn_binding')
    if not isinstance(messages, list) or not 1 <= len(messages) <= 1000:
        raise ValueError('invalid_turn_binding')
    previous = 0
    for message in messages:
        if (not isinstance(message, dict) or set(message) != {'line', 'sha256'} or
                type(message['line']) is not int or not previous < message['line'] <= 2**53-1 or
                not isinstance(message['sha256'], str) or not re.fullmatch('[a-f0-9]{64}', message['sha256'])):
            raise ValueError('invalid_turn_binding')
        previous = message['line']


def binding_messages(binding):
    return ([dict(line=binding['message_line'], sha256=binding['message_sha256'])]
            if binding['schema_version'] == 1 else binding['messages'])


def collect_turn(data, binding):
    validate_binding(binding)
    multi = binding['schema_version'] == 2
    result = dict(version=3 if multi else 2, status='unavailable', scope='native_turn', task_attributed=False,
                  request_id=binding['request_id'], role='coordinator', task_id=binding['task_id'],
                  dispatch_id=None, actor_id=binding['actor_id'], session_id=data['meta']['id'],
                  source='codex.token_count.cumulative_delta.v1', measurement_key=None,
                  measurements={}, issues=[], interval=None, baseline=None, final=None, increments=[],
                  request_binding='explicit_native_turn')
    if multi:
        result['message_bindings'] = binding['messages']
    else:
        result['message_sha256'] = binding['message_sha256']

    def stop(reason):
        result['issues'] = [reason]
        return result

    boundaries = data['boundaries']; turn_id = binding['native_turn_id']
    starts = [b for b in boundaries if b['kind'] == 'task_started' and b['turn_id'] == turn_id]
    if len(starts) != 1:
        return stop('missing_or_duplicate_native_turn')
    start = starts[0]
    after = [b for b in boundaries if b['line'] > start['line']]
    terminal = next((b for b in after if b['kind'] in {'task_complete', 'turn_aborted'}), None)
    if terminal is None:
        return stop('native_turn_not_closed')
    if terminal['kind'] != 'task_complete' or terminal['turn_id'] != turn_id:
        return stop('native_turn_terminal_mismatch')
    if any(b['kind'] == 'task_started' and b['line'] < terminal['line'] for b in after):
        return stop('overlapping_native_turns')
    if sum(b['kind'] in {'task_complete', 'turn_aborted'} and b['turn_id'] == turn_id for b in boundaries) != 1:
        return stop('ambiguous_native_turn_terminal')
    users = [u for u in data['user_lines'] if start['line'] < u['line'] < terminal['line']]
    messages = binding_messages(binding)
    if len(users) != len(messages):
        return stop('ambiguous_turn_user_messages')
    for index, (message, expected) in enumerate(zip(users, messages)):
        if message.get('routing_status') == 'invalid':
            return stop('invalid_user_message_routing')
        if (message['line'] != expected['line'] or message['content_sha256'] != expected['sha256'] or
                message['turn_id'] not in (None, turn_id) or
                index > 0 and (message.get('routing_status') != 'valid' or message['turn_id'] != turn_id)):
            return stop('turn_message_binding_mismatch')
    if any(start['line'] < a['line'] < terminal['line'] for a in data['assignments']):
        return stop('worker_assignment_in_coordinator_turn')
    next_start = next((b['line'] for b in after if b['kind'] == 'task_started' and b['line'] > terminal['line']), float('inf'))
    if any(terminal['line'] < m['line'] < next_start for m in data['measurements']):
        return stop('usage_outside_native_turn')
    result = measure_window(result, data['meta']['id'], start, terminal, messages[0]['line'], boundaries,
                            data['measurements'], data['inherited'], True, 'explicit_native_turn')
    if result['interval'] is not None:
        result['interval']['binding_line'] = result['interval'].pop('assignment_line')
    if (data.get('source_selection', {}).get('accounting_source') == 'token_usage_record' or
            data.get('accounting_source') == 'token_usage_record'):
        if not multi: return stop('selected_response_binding')
        result['source'] = 'codex.token_usage_record.cumulative_delta.v1'
        result['response_records'] = [dict(line=m['line'], time=m['time'], payload=m['response_record'])
            for m in data['measurements'] if m['line'] < terminal['line']]
    return result


def inspect_turn(project, session_file, session_id, binding):
    data = read_session(project, session_file, session_id)
    return _inspect_parsed_turn(data, binding)


def _inspect_parsed_turn(data, binding):
    usage = collect_turn(data, binding)
    record = dict(schema_version=1, kind='orca_codex_coordinator_turn', environment='orca', provider='codex',
                recorded_at=datetime.now(timezone.utc).isoformat(), project=str(data['project']), session=data['meta'],
                source=dict(path=str(data['path']), sha256=data['sha256'], bytes=data['size'], lines=data['lines']),
                turn_binding=binding, turn_usage=usage, live_state_verified=False, task_acceptance_evaluated=False,
                limitations=['single_closed_native_turn_only', 'explicit_logical_binding_not_source_identity',
                             'not_whole_request_usage', 'no_tool_token_allocation', 'not_a_trace_bundle'])
    if 'source_selection' in data:
        record['source']['identity'] = data['full_observation']['identity']
        record['source_selection'] = data['source_selection']
    return record


def load_binding(filename, *, max_bytes=1024 * 1024):
    path = Path(filename).resolve(strict=True)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > max_bytes:
            raise ValueError('invalid_turn_binding_file')
        raw = stream.read(max_bytes + 1); after = os.fstat(stream.fileno())
    fingerprint = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    if len(raw) > max_bytes or fingerprint(before) != fingerprint(after) or fingerprint(after) != fingerprint(path.stat()):
        raise ValueError('turn_binding_file_changed_or_oversized')
    return path, raw, json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('project', 'session-file', 'session-id', 'binding', 'output'):
        parser.add_argument('--' + name, required=True)
    args = parser.parse_args(argv)
    try:
        binding_path, raw, binding = load_binding(args.binding)
        record = inspect_turn(args.project, args.session_file, args.session_id, binding)
        record['binding_source'] = dict(path=str(binding_path), sha256=hashlib.sha256(raw).hexdigest())
        output = write_record(record, args.output, args.project)
    except (OSError, ValueError) as error:
        print('Turn record failed: ' + (str(error) if isinstance(error, ValueError) else type(error).__name__), file=sys.stderr)
        return 2
    print(json.dumps(dict(output=str(output), usage_status=record['turn_usage']['status'],
                          issues=record['turn_usage']['issues'])))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())


def validate_worker_followup_binding(binding):
    from dispatch_usage import ROLE_IDS
    keys = set('schema_version kind scope request_id operation_id task_id dispatch_id run_id actor_id role project source_path session_id native_turn_id assignment messages'.split())
    if (not isinstance(binding, dict) or set(binding) != keys or
            type(binding['schema_version']) is not int or binding['schema_version'] != 1 or
            binding['kind'] != 'worker_followup' or binding['scope'] != 'single_work' or
            binding['role'] not in ROLE_IDS - {'coordinator'}):
        raise ValueError('invalid_worker_followup_binding')
    for k in ('request_id', 'operation_id', 'task_id', 'dispatch_id', 'run_id', 'actor_id', 'session_id', 'native_turn_id'):
        identifier(binding[k])
    for k in ('project', 'source_path'):
        v = binding[k]
        if not isinstance(v, str) or len(v) > 4096 or not Path(v).is_absolute() or str(Path(v).resolve()) != v:
            raise ValueError('invalid_worker_followup_binding')
    proxy = dict(schema_version=2, request_id=binding['request_id'], actor_id=binding['actor_id'],
                 task_id=binding['task_id'], role='coordinator', native_turn_id=binding['native_turn_id'],
                 scope='single_work', messages=binding['messages'])
    validate_binding(proxy)
    validate_binding(dict(proxy, messages=[binding['assignment']]))


def collect_worker_followup(data, binding, operation, *, accounting_source=None,
                            operation_evidence=None, worker_snapshot_evidence=None):
    from completion_hook import operation_binding
    validate_worker_followup_binding(binding)
    typed=data.get('accounting_source') == 'token_usage_record'
    if typed:
        if (accounting_source != 'token_usage_record' or not isinstance(operation_evidence,dict) or
                operation_evidence.get('operation') != operation or operation_evidence.get('operation_id') != binding['operation_id'] or
                worker_snapshot_evidence is None):
            raise ValueError('worker_response_evidence_required')
    elif any(v is not None for v in (accounting_source,operation_evidence,worker_snapshot_evidence)):
        raise ValueError('accounting_source_mismatch')
    collection = operation['plan']['usage_collection']
    if (operation.get('state') not in ('bound', 'released') or operation['plan'].get('agent') != 'codex' or
            any(binding[k] != operation[k] for k in ('request_id', 'task_id', 'dispatch_id', 'run_id')) or
            binding['project'] != operation['plan']['project'] or binding['project'] != str(data['project']) or
            binding['source_path'] != str(data['path']) or binding['session_id'] != data['meta']['id'] or
            any(binding[k] != collection[k] for k in ('actor_id', 'role'))):
        raise ValueError('worker_followup_operation_changed')
    targets = [a for a in data['assignments'] if a['task_id'] == binding['task_id'] and a['dispatch_id'] == binding['dispatch_id']]
    if len(targets) != 1:
        raise ValueError('worker_followup_assignment_mismatch')
    target = targets[0]
    original = next((u for u in data['user_lines'] if u['line'] == target['line']), {})
    if binding['assignment'] != dict(line=target['line'], sha256=original.get('content_sha256')):
        raise ValueError('worker_followup_assignment_mismatch')
    proxy = dict(schema_version=2, request_id=binding['request_id'], actor_id=binding['actor_id'],
                 task_id=binding['task_id'], role='coordinator', native_turn_id=binding['native_turn_id'],
                 scope='single_work', messages=binding['messages'])
    usage = collect_turn(data, proxy)
    if usage['status'] != 'measured':
        raise ValueError('worker_followup_message_binding_mismatch')
    interval = usage['interval']
    if (target['line'] >= interval['start_line'] or
            any(target['line'] < a['line'] < interval['end_line'] for a in data['assignments']) or
            any(interval['start_line'] < m['line'] < binding['messages'][-1]['line'] for m in data['measurements'])):
        raise ValueError('worker_followup_assignment_mismatch')
    provenance = dict(assignment=target, message_sha256=original['content_sha256'],
        operation_id=binding['operation_id'], operation_binding=operation_binding(operation),
        registered_actor_id=collection['actor_id'], project=binding['project'], source_path=binding['source_path'])
    usage.update(version=4, scope='worker_followup', role=binding['role'], dispatch_id=binding['dispatch_id'],
                 actor_id=binding['dispatch_id'], request_binding='explicit_worker_followup', assignment_provenance=provenance)
    if typed:
        from native_record import worker_response_usage
        usage=worker_response_usage(data,target,usage,operation_evidence,worker_snapshot_evidence)
    return usage
