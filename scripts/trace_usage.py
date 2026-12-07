"""Append measured native usage observations without replacing source actors."""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from dispatch_usage import FIELDS, ROLE_IDS

MAX_SAFE = 2**53 - 1
SOURCE = 'codex.token_count.cumulative_delta.v1'
RESPONSE_SOURCE = 'codex.token_usage_record.cumulative_delta.v1'


def event_id(key):
    return 'usage:' + hashlib.sha256(key.encode()).hexdigest()


def integer(value, minimum=0):
    if type(value) is not int or not minimum <= value <= MAX_SAFE:
        raise ValueError('Invalid usage integer')
    return value


def counters(value):
    if not isinstance(value, dict) or set(value) != set(FIELDS):
        raise ValueError('Invalid usage counters')
    for key, number in value.items():
        if key in ('cached_input_tokens', 'reasoning_output_tokens') and number is None:
            continue
        integer(number)
    if value['total_tokens'] != value['input_tokens'] + value['output_tokens']:
        raise ValueError('Usage total mismatch')
    for detail, primary in [('cached_input_tokens', 'input_tokens'), ('reasoning_output_tokens', 'output_tokens')]:
        if value[detail] is not None and value[detail] > value[primary]:
            raise ValueError('Usage subset mismatch')


def validate_usage(usage):
    from trace_store import ident, stamp
    expected = {'version', 'status', 'scope', 'task_attributed', 'request_id', 'role', 'task_id',
                'dispatch_id', 'actor_id', 'session_id', 'source', 'measurement_key', 'measurements',
                'issues', 'interval', 'baseline', 'final', 'increments', 'request_binding'}
    version = usage.get('version') if isinstance(usage, dict) else None
    followup = type(version) is int and version == 4
    if followup:
        expected.update({'message_bindings', 'assignment_provenance'})
    turn = type(version) is int and version in (2, 3)
    response = isinstance(usage, dict) and usage.get('source') == RESPONSE_SOURCE
    if response:
        expected.add('response_records')
    if turn:
        expected.add('message_bindings' if version == 3 else 'message_sha256')
    if not isinstance(usage, dict) or set(usage) != expected:
        raise ValueError('Unsupported dispatch usage record')
    u = usage
    if (type(u['version']) is not int or u['version'] not in ((2, 3) if turn else (4,) if followup else (1,)) or u['status'] != 'measured' or
            u['scope'] != ('native_turn' if turn else 'worker_followup' if followup else 'dispatch') or u['task_attributed'] is not True or u['issues'] != [] or
            u['source'] not in (SOURCE, RESPONSE_SOURCE) or response and (not turn or version != 3) or u['request_binding'] != ('explicit_native_turn' if turn else 'explicit_worker_followup' if followup else 'explicit') or
            not isinstance(u['role'], str) or u['role'] not in ROLE_IDS):
        raise ValueError('Usage must be measured and explicitly attributed')
    for key in ('request_id', 'task_id', 'actor_id', 'session_id'):
        ident(u[key])
    if turn:
        if (u['dispatch_id'] is not None or u['role'] != 'coordinator' or
                version == 2 and (not isinstance(u['message_sha256'], str) or not re.fullmatch('[0-9a-f]{64}', u['message_sha256']))):
            raise ValueError('Invalid coordinator turn attribution')
    elif ident(u['dispatch_id']) != u['actor_id']:
        raise ValueError('Native usage actor must match dispatch')
    interval = u['interval']
    binding = 'binding_line' if turn or followup else 'assignment_line'
    if not isinstance(interval, dict) or set(interval) != {'native_turn_id', 'start_line', binding, 'end_line', 'started_at', 'finished_at'}:
        raise ValueError('Invalid usage interval')
    ident(interval['native_turn_id'])
    if u['measurement_key'] != 'codex.session:' + u['session_id'] + ':turn:' + interval['native_turn_id']:
        raise ValueError('Usage key does not match physical interval')
    for key in ('start_line', binding, 'end_line'):
        integer(interval[key], 1)
    if not interval['start_line'] < interval[binding] < interval['end_line']:
        raise ValueError('Invalid usage interval order')
    if version in (3, 4):
        messages = u['message_bindings']
        if not isinstance(messages, list) or not 1 <= len(messages) <= 1000:
            raise ValueError('Invalid usage message bindings')
        previous = interval['start_line']
        for message in messages:
            if (not isinstance(message, dict) or set(message) != {'line', 'sha256'} or
                    not isinstance(message['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', message['sha256'])):
                raise ValueError('Invalid usage message binding')
            line = integer(message['line'], 1)
            if not previous < line < interval['end_line']:
                raise ValueError('Invalid usage message binding order')
            previous = line
        if messages[0]['line'] != interval[binding]:
            raise ValueError('Usage first message binding mismatch')
    for key in ('started_at', 'finished_at'): stamp(interval[key])
    if interval['started_at'] and interval['finished_at'] and stamp(interval['started_at']) > stamp(interval['finished_at']):
        raise ValueError('Invalid usage time order')
    counters(u['measurements'])
    for key in ('baseline', 'final'):
        snapshot = u[key]
        if not isinstance(snapshot, dict) or set(snapshot) != ({'line', 'time', 'values', 'method'} if key == 'baseline' else {'line', 'time', 'values'}):
            raise ValueError('Invalid usage counter snapshot')
        counters(snapshot['values']); stamp(snapshot['time'])
    baseline, final = u['baseline'], u['final']
    if baseline['method'] == 'zero_reconciled_with_first_usage':
        if baseline['line'] is not None or any(v != 0 for v in baseline['values'].values()):
            raise ValueError('Invalid initial usage baseline')
    elif baseline['method'] == 'prior_turn_counter':
        if integer(baseline['line'], 1) >= interval['start_line']:
            raise ValueError('Invalid prior usage baseline')
    else:
        raise ValueError('Unsupported usage baseline')
    if not interval[binding] < integer(final['line'], 1) < interval['end_line']:
        raise ValueError('Invalid final usage line')
    for key in FIELDS:
        a, b, measured = baseline['values'][key], final['values'][key], u['measurements'][key]
        if measured is not None and (a is None or b is None or b - a != measured):
            raise ValueError('Usage does not match counter endpoints')
    if not isinstance(u['increments'], list) or len(u['increments']) > 100000:
        raise ValueError('Invalid usage increments')
    previous = interval[binding]; totals = dict.fromkeys(FIELDS, 0)
    for increment in u['increments']:
        if not isinstance(increment, dict) or set(increment) != {'line', 'time', 'values'}:
            raise ValueError('Invalid usage increment')
        line = integer(increment['line'], 1)
        if not previous < line <= final['line']:
            raise ValueError('Invalid usage increment order')
        previous = line; stamp(increment['time']); counters(increment['values'])
        if increment['values']['total_tokens'] == 0:
            raise ValueError('Duplicate or empty usage increment')
        for key in FIELDS:
            value = increment['values'][key]
            totals[key] = None if totals[key] is None or value is None else totals[key] + value
    for key in FIELDS:
        if u['measurements'][key] is not None and totals[key] != u['measurements'][key]:
            raise ValueError('Usage does not match recorded increments')

    if followup:
        validate_provenance(u)
        if u['message_bindings'][-1]['line'] >= min([i['line'] for i in u['increments']] + [u['final']['line']]):
            raise ValueError('worker_followup_message_binding_mismatch')
    if response:
        validate_response_records(u)


def validate_response_records(u):
    from native_record import ResponseSequence, TOKENS
    from trace_store import stamp
    records = u['response_records']
    if not isinstance(records, list) or not 1 <= len(records) <= 8193:
        raise ValueError('selected_response_invalid')
    state = ResponseSequence(u['session_id'])
    interval = u['interval']; baseline = u['baseline']
    previous_line = 0; previous_time = None; increments = []
    for index, record in enumerate(records):
        if not isinstance(record, dict) or set(record) != {'line', 'time', 'payload'}:
            raise ValueError('selected_response_invalid')
        line = integer(record['line'], 1); p = record['payload']
        if not isinstance(p, dict):
            raise ValueError('selected_response_invalid')
        if line <= previous_line or line >= interval['end_line']:
            raise ValueError('selected_response_order')
        time = stamp(record['time'])
        if time is None or previous_time and time < previous_time:
            raise ValueError('selected_response_order')
        prior = line < interval['start_line']
        if prior and (index != 0 or baseline['method'] != 'prior_turn_counter' or line != baseline['line']):
            raise ValueError('selected_response_baseline')
        if not prior and (line <= interval['binding_line'] or p.get('turn_id') != interval['native_turn_id']):
            raise ValueError('selected_response_identity')
        state.accept(p, dict(kind='task_started', turn_id=p.get('turn_id')), predecessor=prior)
        if prior:
            if (p['turn_id'] == interval['native_turn_id'] or baseline['time'] != record['time'] or
                    baseline['values'] != {k:p['thread_token_usage'][k] for k in TOKENS}):
                raise ValueError('selected_response_baseline')
        elif p['usage']['total_tokens']:
            increments.append(dict(line=line, time=record['time'], values={k:p['usage'][k] for k in TOKENS}))
        previous_line = line; previous_time = time
    if (baseline['method'] == 'prior_turn_counter' and records[0]['line'] != baseline['line'] or
            u['increments'] != increments or u['final'] != dict(line=records[-1]['line'],
                time=records[-1]['time'], values={k:records[-1]['payload']['thread_token_usage'][k] for k in TOKENS})):
        raise ValueError('selected_response_reconciliation')


def validate_provenance(u):
    from native_record import identifier
    p = u['assignment_provenance']
    if not isinstance(p, dict) or set(p) != set('assignment message_sha256 operation_id operation_binding registered_actor_id project source_path'.split()):
        raise ValueError('invalid_worker_followup_provenance')
    a, op = p['assignment'], p['operation_binding']
    if not isinstance(a, dict) or set(a) != set('line context_line orca_session_id task_id dispatch_id'.split()):
        raise ValueError('invalid_worker_followup_provenance')
    for k in ('operation_id', 'registered_actor_id'): identifier(p[k])
    identifier(a['orca_session_id'])
    if (not isinstance(p['message_sha256'], str) or not re.fullmatch('[a-f0-9]{64}', p['message_sha256']) or
            not integer(a['line'], 1) < u['interval']['start_line'] or
            not integer(a['context_line'], 1) < a['line'] or u['role'] == 'coordinator' or
            any(a[k] != u[k] for k in ('task_id', 'dispatch_id')) or
            not isinstance(op, dict) or set(op) != set('request_id task_id dispatch_id run_id plan'.split())):
        raise ValueError('invalid_worker_followup_provenance')
    for k in ('request_id', 'task_id', 'dispatch_id'):
        if op[k] != u[k]: raise ValueError('worker_followup_operation_changed')
    identifier(op['run_id'])
    plan = op['plan']; c = plan.get('usage_collection', {})
    if (plan.get('agent') != 'codex' or plan.get('project') != p['project'] or
            c.get('role') != u['role'] or c.get('actor_id') != p['registered_actor_id']):
        raise ValueError('worker_followup_operation_changed')
    for k in ('project', 'source_path'):
        v = p[k]
        if not isinstance(v, str) or len(v) > 4096 or not Path(v).is_absolute() or str(Path(v)) != v or '..' in Path(v).parts:
            raise ValueError('invalid_worker_followup_provenance')


def compatible_original(a, b):
    if b.get('version') != 4: a, b = b, a
    if b.get('version') != 4: return False
    validate_usage(a); validate_usage(b)
    if any(a[k] != b[k] for k in ('request_id', 'task_id', 'dispatch_id', 'actor_id', 'session_id', 'role')):
        return False
    if a['version'] == 4:
        return a['assignment_provenance'] == b['assignment_provenance']
    return (a['version'] == 1 and a['interval']['assignment_line'] == b['assignment_provenance']['assignment']['line']
            and a['interval']['end_line'] < b['interval']['start_line'])


def validate_event(row):
    from trace_store import ident, stamp
    detail = row.get('detail')
    if not isinstance(detail, dict) or set(detail) != {'version', 'task_title', 'usage'} or type(detail['version']) is not int or detail['version'] != 1:
        raise ValueError('Invalid usage event')
    if not isinstance(detail['task_title'], str) or not 1 <= len(detail['task_title'].strip()) <= 200:
        raise ValueError('Invalid usage task title')
    u = detail['usage']; validate_usage(u); ident(row.get('actor_id'))
    if (row['id'] != event_id(u['measurement_key']) or row['request_id'] != u['request_id'] or
            row['source'] != 'trace.native-usage' or row['source_id'] != u['measurement_key'] or
            row['time'] != stamp(u['interval']['finished_at'])):
        raise ValueError('Usage event binding mismatch')


def attributed(usage):
    return (isinstance(usage, dict) and usage.get('status') == 'measured' and
            usage.get('scope') == 'dispatch' and usage.get('task_attributed') is True)


def physical_span(usage):
    key, session = usage.get('measurement_key'), usage.get('session_id')
    if isinstance(key, str) and key.startswith('codex.session:') and ':turn:' in key:
        if session is None:
            encoded = key[len('codex.session:'):]
            if encoded.count(':turn:') != 1:
                raise ValueError('Ambiguous legacy physical session needs reconciliation')
            session = encoded.split(':turn:', 1)[0]
        elif not isinstance(session, str) or not key.startswith('codex.session:' + session + ':turn:'):
            raise ValueError('Conflicting legacy physical session metadata')
    if session is None:
        return None, None
    if not isinstance(session, str) or not session:
        raise ValueError('Invalid legacy physical session')
    interval = usage.get('interval')
    if not isinstance(interval, dict):
        return session, None
    start, end = interval.get('start_line'), interval.get('end_line')
    if type(start) is not int or type(end) is not int or not 1 <= start < end <= MAX_SAFE:
        return session, None
    return session, (start, end)


def reject_physical_conflict(a, b):
    if isinstance(a.get('measurement_key'), str) and a['measurement_key'] == b.get('measurement_key'):
        raise ValueError('Physical usage key already belongs to another actor')
    if isinstance(a.get('dispatch_id'), str) and a['dispatch_id'] == b.get('dispatch_id') and not compatible_original(a, b):
        raise ValueError('Dispatch already has a different usage observation')
    sa, ia = physical_span(a); sb, ib = physical_span(b)
    if sa is not None and sa == sb:
        if ia is None or ib is None:
            raise ValueError('Legacy physical interval needs explicit reconciliation')
        if max(ia[0], ib[0]) <= min(ia[1], ib[1]):
            raise ValueError('Usage intervals overlap in the same session')


def validate_owner_legacy(legacy, usage, *, strict_original=False):
    if not attributed(legacy):
        return
    if usage.get('source') == RESPONSE_SOURCE and legacy.get('source') != RESPONSE_SOURCE:
        raise ValueError('Legacy source needs explicit reconciliation')
    if usage.get('version') == 4 and compatible_original(legacy, usage):
        reject_physical_conflict(legacy, usage)
        return
    if strict_original and legacy.get('version') == 1 and usage.get('version') == 1:
        try: validate_usage(legacy)
        except ValueError: raise ValueError('Legacy attributed actor usage needs explicit reconciliation') from None
        if legacy != usage: raise ValueError('Legacy original representation mismatch')
    if legacy.get('measurement_key') != usage['measurement_key'] or legacy.get('measurements') != usage['measurements']:
        raise ValueError('Legacy attributed actor usage needs explicit reconciliation')
    session, interval = physical_span(legacy)
    if session is not None and (session != usage['session_id'] or interval is not None and
            interval != (usage['interval']['start_line'], usage['interval']['end_line'])):
        raise ValueError('Legacy physical interval needs explicit reconciliation')


def validate_legacy_actor(store, row):
    """Check legacy imports in either order, including different keys/owners."""
    legacy = row.get('usage', {})
    if not attributed(legacy):
        return
    physical_span(legacy)
    events = [json.loads(body) for (body,) in store.db.execute(
        "SELECT body FROM records WHERE kind='event' AND json_extract(body,'$.kind')='usage'")]
    strict_original = any(e['actor_id'] == row['id'] and e['detail']['usage'].get('version') == 4 for e in events)
    for event in events:
        usage = event['detail']['usage']
        if event['actor_id'] == row['id']:
            if usage.get('version') == 4 and (row.get('request_id') != usage['request_id'] or row.get('role') != usage['role']):
                raise ValueError('worker_followup_owner_mismatch')
            validate_owner_legacy(legacy, usage, strict_original=strict_original)
        else:
            if isinstance(legacy.get('dispatch_id'), str) and legacy['dispatch_id'] == usage.get('dispatch_id'): raise ValueError('Physical usage owner mismatch')
            reject_physical_conflict(legacy, usage)
    for (body,) in store.db.execute("SELECT body FROM records WHERE kind='actor' AND id!=?", (row['id'],)):
        other = json.loads(body).get('usage', {})
        if attributed(other):
            reject_physical_conflict(legacy, other)


def validate_store(store, row):
    """Run inside the import transaction, including generic bundle/JSONL restores."""
    u = row['detail']['usage']
    others = store.db.execute("SELECT body FROM records WHERE kind='event' AND "
                             "json_extract(body,'$.kind')='usage' AND id!=?", (row['id'],)).fetchall()
    others = [json.loads(body) for (body,) in others]
    for e in others:
        other = e['detail']['usage']
        if e['actor_id'] != row['actor_id'] and (
                isinstance(other.get('dispatch_id'), str) and other['dispatch_id'] == u.get('dispatch_id') or
                compatible_original(other, u)):
            raise ValueError('Physical usage owner mismatch')
        reject_physical_conflict(other, u)
    actor = json.loads(store.db.execute("SELECT body FROM records WHERE kind='actor' AND id=?", (row['actor_id'],)).fetchone()[0])
    if u['source'] == RESPONSE_SOURCE and (actor['request_id'] != u['request_id'] or actor['role'] != 'coordinator'):
        raise ValueError('selected_response_owner')
    if u['scope'] == 'native_turn' and (actor.get('parent_id') is not None or row['actor_id'] != u['actor_id']):
        raise ValueError('Coordinator turn requires its explicitly bound root actor')
    if u['version'] == 4 and (row['actor_id'] != u['assignment_provenance']['registered_actor_id'] or actor['request_id'] != u['request_id'] or actor['role'] != u['role']):
        raise ValueError('worker_followup_owner_mismatch')
    legacy = actor.get('usage', {})
    # Full original equality is part of the opt-in v4 coexistence contract;
    # legacy-only v1 imports keep accepting their old abbreviated observations.
    strict_original = u['version'] == 4 or any(
        e['actor_id'] == row['actor_id'] and e['detail']['usage'].get('version') == 4 for e in others)
    validate_owner_legacy(legacy, u, strict_original=strict_original)
    if u['version'] == 4:
        for e in others:
            if e['actor_id'] == row['actor_id']:
                validate_owner_legacy(legacy, e['detail']['usage'], strict_original=True)
    for (body,) in store.db.execute("SELECT body FROM records WHERE kind='actor' AND id!=?", (row['actor_id'],)):
        other_actor = json.loads(body); prior = other_actor.get('usage', {})
        if attributed(prior):
            if isinstance(prior.get('dispatch_id'), str) and prior['dispatch_id'] == u.get('dispatch_id'): raise ValueError('Physical usage owner mismatch')
            reject_physical_conflict(prior, u)


def validate_evidence(store, row):
    key = row.get('measurement_key')
    if not isinstance(key, str) or row.get('source_id') != key:
        raise ValueError('Invalid usage evidence key')
    found = store.db.execute("SELECT body FROM records WHERE kind='event' AND id=?", (event_id(key),)).fetchone()
    if not found:
        raise ValueError('Usage evidence has no observation')
    observation = json.loads(found[0])
    if observation['request_id'] != row['request_id'] or observation['actor_id'] != row.get('actor_id'):
        raise ValueError('Usage evidence binding mismatch')
    if not isinstance(row.get('input_sha256'), str) or not re.fullmatch('[0-9a-f]{64}', row['input_sha256']):
        raise ValueError('Invalid usage input hash')
    if not isinstance(row.get('input_path'), str) or len(row['input_path']) > 4096:
        raise ValueError('Invalid usage input path')


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result: raise ValueError('Duplicate usage JSON key')
        result[key] = value
    return result


def invalid_number(_):
    raise ValueError('Invalid usage JSON number')


def import_usage(store, filename, actor_id=None, task_title=None):
    from trace_store import ident, stamp
    path = Path(filename).resolve(strict=True)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode): raise ValueError('Usage input must be a regular file')
        raw = stream.read(8 * 1024 * 1024 + 1); after = os.fstat(stream.fileno())
    fingerprint = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    if len(raw) > 8 * 1024 * 1024 or fingerprint(before) != fingerprint(after) or fingerprint(after) != fingerprint(path.stat()):
        raise ValueError('Usage input oversized or changed while reading')
    record = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_number)
    if not isinstance(record, dict): raise ValueError('Invalid usage input')
    if ('dispatch_usage' in record) == ('turn_usage' in record):
        raise ValueError('Exactly one usage record is required')
    u = record.get('turn_usage') if 'turn_usage' in record else record['dispatch_usage']; validate_usage(u)
    owner = ident(actor_id if actor_id is not None else u['assignment_provenance']['registered_actor_id'] if u['version'] == 4 else u['actor_id'])
    detail = dict(version=1, task_title=task_title if task_title is not None else u['task_id'], usage=copy.deepcopy(u))
    event = dict(id=event_id(u['measurement_key']), request_id=u['request_id'], actor_id=owner, kind='usage',
                 source='trace.native-usage', source_id=u['measurement_key'], time=stamp(u['interval']['finished_at']),
                 completeness='partial', detail=detail)
    # Only explicit input is opened. Native source paths are preserved as references, never followed.
    source = record.get('source', {}); origin = {}
    if not isinstance(source, dict): raise ValueError('Invalid usage source metadata')
    for key in ('path', 'sha256'):
        if key in source:
            if not isinstance(source[key], str) or len(source[key]) > 4096: raise ValueError('Invalid usage source metadata')
            if key == 'sha256' and not re.fullmatch('[0-9a-f]{64}', source[key]): raise ValueError('Invalid usage source hash')
            origin[key] = source[key]
    evidence = dict(request_id=u['request_id'], source='trace.native-usage-evidence', source_id=u['measurement_key'],
                    time=stamp(record.get('recorded_at')), completeness='partial', actor_id=owner,
                    measurement_key=u['measurement_key'], input_path=str(path),
                    input_sha256=hashlib.sha256(raw).hexdigest(), native_source=origin,
                    actor_mapping='explicit' if actor_id is not None else 'native_turn_actor' if u['scope'] == 'native_turn' else 'native_dispatch_actor')
    from trace_profiles import build as build_profile
    profile = None if u['version'] == 4 else build_profile(record, event, path, raw)
    store.import_bundle(dict(schema_version=1, requests=[], actors=[],
                            events=[event] + ([profile[0]] if profile else []),
                            collections=[evidence] + ([profile[1]] if profile else [])))
    return dict(event_id=event['id'], request_id=u['request_id'], actor_id=owner,
                measurement_key=u['measurement_key'])
