#!/usr/bin/env python3
"""Inspect one explicit Orca/Codex session snapshot; never execute or approve work."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys

from prepare_handoff import private_destination
from dispatch_usage import collect as collect_dispatch_usage, ROLE_IDS

MAX_BYTES = 128 * 1024 * 1024
MAX_LINE_BYTES = 8 * 1024 * 1024
SELECTED_MAX_LINES = 2000000
SELECTED_MAX_INTERVAL = 67108864
SELECTED_MAX_METADATA = 8388608
ID = r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}"
FIELDS = ("reviewer", "approval_policy", "model", "effort", "sandbox_mode")
TOKENS = ("input_tokens", "output_tokens", "cached_input_tokens",
          "reasoning_output_tokens", "total_tokens")
PREAMBLE = "You are working inside Orca, a multi-agent IDE. You are a dispatched worker."


class PrivateArgumentParser(argparse.ArgumentParser):
    """Expected input errors must never echo potentially private arguments."""
    def error(self, message):
        self.exit(2, 'Invalid command arguments.\n')


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(ID, value):
        raise ValueError("invalid_identifier")
    return value


def label(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:+-]{0,199}", value) else None


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc).isoformat() if dt.tzinfo else None
    except ValueError:
        return None


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def reject_constant(_):
    raise ValueError("nonfinite_json")


_JSON_STRUCTURE = re.compile(rb'\\.|["{}\[\]]', re.DOTALL)


def bounded_json_depth(raw, maximum=64):
    # Even counting delimiters inside strings gives an upper bound on depth.
    openings = raw.count(b'{') + raw.count(b'[')
    if openings <= maximum:
        return
    # Sparse text benefits from skipping non-structural bytes. Keep escape pairs
    # intact, including escaped newlines. Dense JSON is faster to scan directly.
    if openings + raw.count(b'"') + raw.count(b'\\') < len(raw) // 8:
        raw = (byte for match in _JSON_STRUCTURE.finditer(raw) for byte in match[0])

    depth = 0
    quoted = escaped = False
    for byte in raw:
        if quoted:
            if escaped: escaped = False
            elif byte == 92: escaped = True
            elif byte == 34: quoted = False
        elif byte == 34: quoted = True
        elif byte in (91, 123):
            depth += 1
            if depth > maximum: raise ValueError('json_depth_limit')
        elif byte in (93, 125): depth -= 1


def message_routing(payload):
    """Keep missing routing distinct from explicit malformed routing."""
    key = 'internal_chat_message_metadata_passthrough'
    if key not in payload:
        return {'routing_status': 'absent', 'turn_id': None}
    routing = payload[key]
    if not isinstance(routing, dict):
        return {'routing_status': 'invalid', 'turn_id': None}
    if 'turn_id' not in routing:
        return {'routing_status': 'absent', 'turn_id': None}
    try:
        turn_id = identifier(routing['turn_id'])
    except ValueError:
        return {'routing_status': 'invalid', 'turn_id': None}
    return {'routing_status': 'valid', 'turn_id': turn_id}


def assignment(payload):
    """Read only the generated header; task text/references cannot bind a dispatch."""
    if payload.get("role") != "user":
        return None
    content = payload.get("content")
    if not isinstance(content, list):
        return None
    parts = [b.get("text", "") for b in content
             if isinstance(b, dict) and b.get("type") == "input_text" and isinstance(b.get("text"), str)]
    text = "\n".join(parts)
    if not text.startswith(PREAMBLE + "\n"):
        return None
    match = re.search(r'^=== TASK ===\s*$', text, re.M)
    header, separator = (text[:match.start()], True) if match else (text, False)
    if not separator or len(header) > 16384:
        raise ValueError("unsupported_assignment_header")
    tasks = re.findall(r"^Your task ID is: (" + ID + r")$", header, re.M)
    sessions = re.findall(r"^Your Orca session ID is: (" + ID + r")$", header, re.M)
    if (len(tasks) != 1 or len(sessions) != 1 or header.count('=== CLI COMMANDS ===') != 1 or
            header.count('Your task ID is:') != 1 or header.count('Your Orca session ID is:') != 1):
        raise ValueError("ambiguous_assignment_header")
    commands = header.split('=== CLI COMMANDS ===')[1].split('=== AFTER YOU SEND worker_done ===')[0]
    bindings = []
    for line in commands.splitlines():
        line = line.strip()
        if line.startswith('--'):
            raise ValueError('unsupported_assignment_header')
        if not line.startswith('orca orchestration '):
            continue
        try:
            argv = shlex.split(line)
        except ValueError:
            raise ValueError('unsupported_assignment_header') from None
        if len(argv) < 3 or argv[2] not in ('ask', 'send', 'task-update'):
            raise ValueError('unsupported_assignment_header')
        # Generated options each consume exactly one value. In particular, a
        # quoted body/question equal to an option name is data, never a flag.
        supported = {
            'send': {'--from', '--type', '--subject', '--body', '--task-id',
                     '--dispatch-id', '--outcome', '--files-modified', '--report-path'},
            'ask': {'--from', '--question'},
            'task-update': {'--from', '--note'},
        }[argv[2]]
        values = {}
        index = 3
        while index < len(argv):
            option = argv[index]
            if option not in supported or option in values or index + 1 >= len(argv):
                raise ValueError('unsupported_assignment_header')
            values[option] = argv[index + 1]
            index += 2
        for option in ('--task-id', '--dispatch-id', '--from'):
            if option in values:
                identifier(values[option])
        if '--from' in values and values['--from'] != sessions[0]:
            raise ValueError('ambiguous_assignment_header')
        if argv[2] == 'send':
            if not {'--task-id', '--dispatch-id'} <= values.keys() or values['--task-id'] != tasks[0]:
                raise ValueError('ambiguous_assignment_header')
            if ('--type' in values and values['--type'] not in ('escalation', 'worker_done') or
                    '--outcome' in values and values['--outcome'] not in ('succeeded', 'failed')):
                raise ValueError('unsupported_assignment_header')
            bindings.append(values['--dispatch-id'])
        elif set(values) != supported:
            raise ValueError('unsupported_assignment_header')
    dispatches = set(bindings)
    if len(dispatches) != 1:
        raise ValueError('ambiguous_assignment_header')
    return {"task_id": tasks[0], "dispatch_id": dispatches.pop(), "orca_session_id": sessions[0]}


def observed(payload):
    sandbox = payload.get("sandbox_policy")
    sandbox = sandbox if isinstance(sandbox, dict) else {}
    policy = payload.get("approval_policy")
    return {
        "reviewer": label(payload.get("approvals_reviewer")),
        "approval_policy": label(policy) if isinstance(policy, str) else None,
        "model": label(payload.get("model")), "effort": label(payload.get("effort")),
        "sandbox_mode": label(sandbox.get("type")),
        "network_access": sandbox.get("network_access") if type(sandbox.get("network_access")) is bool else None,
    }


def tokens(info, field="total_token_usage"):
    values = info.get(field) if isinstance(info, dict) else None
    if not isinstance(values, dict) or not values:
        return None, "missing_usage"
    result = {k: values.get(k) for k in TOKENS}
    if all(v is None for v in result.values()):
        return None, "missing_usage"
    if any(v is not None and (type(v) is not int or v < 0) for v in result.values()):
        return None, "invalid_usage"
    for detail, total in (("cached_input_tokens", "input_tokens"), ("reasoning_output_tokens", "output_tokens")):
        if result[detail] is not None and result[total] is not None and result[detail] > result[total]:
            return None, "invalid_usage"
    if result["input_tokens"] is None or result["output_tokens"] is None:
        return result, "incomplete_usage"
    total = result["input_tokens"] + result["output_tokens"]
    if result["total_tokens"] not in (None, total):
        return None, "invalid_usage"
    result["total_tokens"] = total
    return result, None


def launch_requested(snapshot, target, stage="requested"):
    """An explicit worker-show receipt is optional; CLI expectations are not launch facts."""
    unknown = {"model": None, "effort": None, "source": None, "status": "unavailable"}
    if snapshot is None:
        return unknown
    path = Path(snapshot).expanduser().resolve(strict=True)
    if not path.is_file() or path.stat().st_size > MAX_LINE_BYTES:
        raise ValueError("invalid_launch_snapshot_file")
    before = path.stat()
    with path.open('rb') as stream:
        raw = stream.read(MAX_LINE_BYTES + 1)
    after = path.stat()
    if (before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError("launch_snapshot_changed_during_read")
    if len(raw) > MAX_LINE_BYTES:
        raise ValueError("launch_snapshot_limit")
    return _launch_profile(raw, path, target, stage)


def _launch_profile(raw, path, target, stage):
    unknown = {"model": None, "effort": None, "source": None, "status": "unavailable"}
    try:
        row = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
        result = row['result']
        dispatch = result['dispatch']
        worker = result['worker']
        requested = worker['startOptions']['launch']['requested']
        expected_incarnation = 'structured:' + target['orca_session_id'].removeprefix('orca_session_id:')
        if (row['ok'] is not True or dispatch['id'] != target['dispatch_id'] or
                dispatch['taskId'] != target['task_id'] or worker['dispatchId'] != target['dispatch_id'] or
                dispatch['processIncarnation'] != expected_incarnation or requested['agent'] != 'codex'):
            raise ValueError('launch_snapshot_identity_mismatch')
        if stage not in ('requested', 'effective'): raise ValueError('invalid_profile_stage')
        if stage == 'effective':
            if 'effective' not in worker['startOptions']['launch']: return unknown
            requested = worker['startOptions']['launch']['effective']
            if requested['agent'] != 'codex': raise ValueError('invalid_effective_agent')
        values = {k: requested[k] for k in ('model', 'effort')}
        if any(v is not None and label(v) is None for v in values.values()):
            raise ValueError('invalid_requested_profile')
    except (KeyError, TypeError, ValueError, UnicodeError, RecursionError, AttributeError):
        raise ValueError('invalid_or_mismatched_launch_snapshot') from None
    return dict(values, status='observed', source={'kind': 'orca.worker-show.launch.' + stage,
                'path': str(path), 'sha256': hashlib.sha256(raw).hexdigest()})


def _read_session_snapshot(project, session_file, session_id, archived_project=False, *, selection=None,
                           accounting_source=None, projection=None):
    """Read metadata only from one explicit, stable Orca/Codex source."""
    original = Path(project).expanduser()
    if archived_project and not original.is_absolute():
        raise ValueError('archived_project_requires_absolute_path')
    project = original.resolve(strict=not archived_project)
    if (project.exists() and not project.is_dir()) or (not archived_project and not project.is_dir()):
        raise ValueError('project_not_directory')
    identifier(session_id)
    path = Path(session_file).expanduser().resolve(strict=True)
    if not path.is_file():
        raise ValueError("session_not_regular_file")
    contexts, assignments, measurements, boundaries, user_lines = [], [], [], [], []
    inherited = False
    meta = None
    digest = hashlib.sha256()
    size = 0
    if projection is None and selection:
        projection = _TurnProjection(selection)
    if accounting_source not in (None, 'token_usage_record'):
        raise ValueError('invalid_accounting_source')
    typed = accounting_source == 'token_usage_record' or bool(selection and selection.get('accounting_source') == 'token_usage_record')
    assignment_anchors = {}
    response_state = ResponseSequence(session_id) if typed else None
    active_boundary = None
    maximum = selection['scan_max_bytes'] if selection else MAX_BYTES
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > maximum:
            raise ValueError("session_file_limit")
        n = 0
        while True:
            raw = stream.readline(MAX_LINE_BYTES + 1)
            if not raw:
                break
            n += 1
            size += len(raw)
            if len(raw) > MAX_LINE_BYTES or size > maximum:
                raise ValueError("session_file_limit")
            if projection:
                projection.raw(raw, n, size, digest)
            digest.update(raw)
            if not raw.strip():
                continue
            try:
                bounded_json_depth(raw)
                row = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
            except (ValueError, UnicodeError, RecursionError):
                raise ValueError(f"invalid_json_line_{n}") from None
            if not isinstance(row, dict) or not isinstance(row.get("type"), str) or not isinstance(row.get("payload"), dict):
                raise ValueError(f"invalid_event_line_{n}")
            p = row["payload"]
            kind = row["type"]
            if meta is None and kind != "session_meta":
                raise ValueError("missing_initial_session_meta")
            if kind == "session_meta":
                if meta is not None:
                    raise ValueError("multiple_session_meta")
                # Never count a separate reviewer/guardian as the role worker.
                if p.get("source") != "vscode" or p.get("originator") != "orca_desktop":
                    raise ValueError("not_supported_orca_worker_source")
                if p.get("id") != session_id or not isinstance(p.get("cwd"), str) or Path(p["cwd"]).resolve() != project:
                    raise ValueError("session_identity_or_project_mismatch")
                meta = {"id": session_id, "source": "vscode", "originator": "orca_desktop",
                        "cli_version": label(p.get("cli_version")), "line": n}
                inherited = any(v for k, v in p.items() if 'fork' in k or 'parent' in k)
            elif kind == "turn_context":
                contexts.append({"line": n, "time": timestamp(row.get("timestamp")), "values": observed(p)})
            elif kind == "response_item":
                if p.get('role') == 'user':
                    user_lines.append(dict(line=n, **message_routing(p),
                        content_sha256=hashlib.sha256(json.dumps(p.get('content'), ensure_ascii=False,
                            sort_keys=True, separators=(',', ':')).encode()).hexdigest()))
                binding = assignment(p)
                if binding:
                    assignments.append(dict(binding, line=n, context_line=contexts[-1]["line"] if contexts else None))
                    if typed:
                        assignment_anchors[n] = dict(sha256=digest.hexdigest(), bytes=size, end_line=n,
                            identity=dict(dev=before.st_dev, ino=before.st_ino, uid=before.st_uid))
            elif typed and kind == 'token_usage_record':
                observed_time = timestamp(row.get('timestamp'))
                if (observed_time is None or response_state.previous_time is not None and
                        observed_time < response_state.previous_time):
                    raise ValueError('selected_response_order')
                response_state.previous_time = observed_time
                response_state.accept(p, active_boundary)
                values = {k:p['thread_token_usage'][k] for k in TOKENS}
                measurements.append(dict(line=n, time=timestamp(row.get('timestamp')), values=values,
                    issue=None, last_values={k:p['usage'][k] for k in TOKENS}, last_issue=None,
                    response_record=p))
            elif not typed and kind == "event_msg" and p.get("type") == "token_count":
                values, issue = tokens(p.get("info"))
                last_values, last_issue = tokens(p.get('info'), 'last_token_usage')
                measurements.append({"line": n, "time": timestamp(row.get("timestamp")),
                                     "values": values, "issue": issue,
                                     "last_values": last_values, "last_issue": last_issue})
                if 'info' in p and p['info'] is None:
                    # Preserve this observation and its provenance, including as a baseline.
                    measurements[-1]['explicit_info_null'] = True
            elif kind == 'event_msg' and p.get('type') in {'task_started', 'task_complete', 'turn_aborted'}:
                # Global validation must not depend on witnesses pruned by projection.
                active_boundary = dict(line=n, time=timestamp(row.get('timestamp')),
                                       kind=p['type'], turn_id=label(p.get('turn_id')))
                boundaries.append(active_boundary)
            if projection:
                projection.retain((contexts, assignments, measurements, boundaries, user_lines), n, size, digest)
        after = os.fstat(stream.fileno())
    current = path.stat()
    fingerprint = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    if fingerprint(before) != fingerprint(after) or fingerprint(after) != fingerprint(current):
        raise ValueError("session_changed_during_read")
    if meta is None:
        raise ValueError('missing_initial_session_meta')
    data = dict(project=project, path=path, contexts=contexts, assignments=assignments,
                measurements=measurements, boundaries=boundaries, user_lines=user_lines,
                inherited=inherited, meta=meta, sha256=digest.hexdigest(), size=size, lines=n)
    if accounting_source == 'token_usage_record':
        if inherited: raise ValueError('inherited_worker_source')
        data.update(accounting_source=accounting_source, assignment_anchors=assignment_anchors,
                    identity=dict(dev=current.st_dev, ino=current.st_ino, uid=current.st_uid))
    if projection:
        data.update(projection.finish(data, current))
    return data, fingerprint(current)


def validate_source_selection(value):
    if (not isinstance(value, dict) or set(value) not in ({'kind', 'scan_max_bytes'}, {'kind', 'scan_max_bytes', 'accounting_source'}) or
            ('accounting_source' in value and value['accounting_source'] != 'token_usage_record') or
            value['kind'] != 'closed_coordinator_turn' or type(value['scan_max_bytes']) is not int or
            not 134217729 <= value['scan_max_bytes'] <= 1073741824):
        raise ValueError('selected_source_limit')


class ResponseSequence:
    """Validate the canonical family independently; never infer a thread baseline."""
    def __init__(self, session):
        self.session = session
        self.previous = None
        self.previous_time = None
        self.seen = set()

    def matches(self, p, boundary):
        return (p['thread_id'] == self.session and p['session_id'] == self.session and
                p['root_turn_id'] == p['turn_id'] and boundary and
                boundary['kind'] == 'task_started' and boundary['turn_id'] == p['turn_id'])

    def accept(self, p, boundary, *, predecessor=False):
        keys = (*TOKENS, 'cache_write_input_tokens')
        required = {'thread_id', 'session_id', 'turn_id', 'root_turn_id',
                    'response_id', 'usage', 'turn_token_usage', 'thread_token_usage'}
        if (not isinstance(p, dict) or not required <= set(p) <= required | {'model'} or
                'model' in p and (not isinstance(p['model'], str) or label(p['model']) != p['model'])):
            raise ValueError('selected_response_invalid')
        for k in ('thread_id', 'session_id', 'turn_id', 'root_turn_id', 'response_id'):
            identifier(p.get(k))
        if not self.matches(p, boundary) or p['response_id'] in self.seen:
            raise ValueError('selected_response_identity')
        if len(self.seen) >= 100000: raise ValueError('selected_source_limit')
        self.seen.add(p['response_id'])
        for family in ('usage', 'turn_token_usage', 'thread_token_usage'):
            v = p.get(family)
            if (not isinstance(v, dict) or set(v) != set(keys) or
                    any(type(v[k]) is not int or not 0 <= v[k] <= 2**53-1 for k in keys) or
                    v['total_tokens'] != v['input_tokens'] + v['output_tokens'] or
                    v['cached_input_tokens'] + v['cache_write_input_tokens'] > v['input_tokens'] or
                    v['reasoning_output_tokens'] > v['output_tokens']):
                raise ValueError('selected_response_counters')
        prev = self.previous
        for k in (() if predecessor and prev is None else keys):
            turn_before = prev['turn_token_usage'][k] if prev and prev['turn_id'] == p['turn_id'] else 0
            thread_before = prev['thread_token_usage'][k] if prev else 0
            if (p['turn_token_usage'][k] - turn_before != p['usage'][k] or
                    p['thread_token_usage'][k] - thread_before != p['usage'][k]):
                raise ValueError('selected_response_reconciliation')
        self.previous = p


class _TurnProjection:
    """Bounded original metadata witnesses, with raw hashes computed during the scan."""
    def __init__(self, selection):
        self.turn = selection['turn_id']
        self.anchors = [(a, hashlib.sha256()) for a in selection['anchors']]
        self.start = self.end = None
        self.prefix = None
        self.interval = hashlib.sha256()
        self.next_start = False
        self.outside = False
        self.starts = self.terminals = 0
        self.retained_bytes = 0
        self.selected_counts = [0] * 5

    def raw(self, raw, line, end, digest):
        if line > SELECTED_MAX_LINES or not raw.endswith(b'\n'):
            raise ValueError('selected_source_limit' if line > SELECTED_MAX_LINES else 'selected_source_invalid')
        self.current_raw = raw
        self.offset = end - len(raw)
        for anchor, hashed in self.anchors:
            hashed.update(raw[:max(0, min(len(raw), anchor['bytes'] - self.offset))])
        if self.start and not self.end:
            self.interval.update(raw)
            if end - self.start['byte'] > SELECTED_MAX_INTERVAL:
                raise ValueError('selected_source_limit')

    def retain(self, arrays, line, size, digest):
        contexts, assignments, measurements, boundaries, users = arrays
        new = [a[-1] if a and a[-1]['line'] == line else None for a in arrays]
        boundary = new[3]
        for item in new:
            if item: item.update(start_byte=self.offset, end_byte=size)
        if boundary and boundary['turn_id'] == self.turn:
            if boundary['kind'] == 'task_started': self.starts += 1
            else: self.terminals += 1
            if self.starts > 1 or self.terminals > 1:
                raise ValueError('selected_source_invalid')
        if not self.start and boundary and boundary['kind'] == 'task_started' and boundary['turn_id'] == self.turn:
            self.start = dict(line=line, byte=self.offset)
            self.interval.update(self.current_raw)
        if not self.start:
            contexts[:] = contexts[-1:]
            measurements[:] = measurements[-1:]
            assignments.clear(); users.clear()
            starts = [b for b in boundaries if b['kind'] == 'task_started']
            ends = [b for b in boundaries if b['kind'] != 'task_started']
            witnesses = starts[:2] + starts[-1:] + ends[-1:]
            boundaries[:] = sorted({b['line']: b for b in witnesses}.values(), key=lambda b:b['line'])
            self.retained_bytes = sum(len(json.dumps(a, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()) for a in arrays)
        elif not self.end:
            for index, item in enumerate(new):
                if item:
                    self.selected_counts[index] += 1
                    self.retained_bytes += len(json.dumps(item, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()) + 1
            if boundary and boundary['kind'] in ('task_complete', 'turn_aborted'):
                self.end = dict(line=line, byte=size)
                self.prefix = digest.hexdigest()
        else:
            # Only original first-next-start and outside-counter witnesses survive.
            for index, item in enumerate(new):
                if not item: continue
                keep = False
                if index == 3 and item['kind'] == 'task_started' and not self.next_start:
                    self.next_start = True; keep = True
                if index == 2 and not self.next_start and not self.outside:
                    self.outside = True; keep = True
                if not keep: arrays[index].pop()
                else:
                    self.retained_bytes += len(json.dumps(item, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()) + 1
        self.current_raw = None
        if (self.selected_counts[4] > 1000 or self.selected_counts[2] > 8192 or self.selected_counts[0] > 8192 or
                sum(self.selected_counts) > 16384):
            raise ValueError('selected_source_limit')
        if self.retained_bytes > SELECTED_MAX_METADATA - 4096:
            retained = dict(zip(('contexts','assignments','measurements','boundaries','user_lines'), arrays))
            if len(json.dumps(retained, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()) > SELECTED_MAX_METADATA:
                raise ValueError('selected_source_limit')

    def finish(self, data, info):
        if not self.start or not self.end:
            raise ValueError('selected_source_unavailable')
        for anchor, hashed in self.anchors:
            if data['size'] < anchor['bytes'] or hashed.hexdigest() != anchor['sha256']:
                raise ValueError('selected_source_changed')
        identity = {k:getattr(info, 'st_' + k) for k in ('dev','ino','uid','size','mtime_ns','ctime_ns')}
        descriptor = dict(kind='closed_coordinator_turn',
            prefix=dict(sha256=self.prefix, bytes=self.end['byte'], end_line=self.end['line']),
            interval=dict(sha256=self.interval.hexdigest(), bytes=self.end['byte']-self.start['byte'],
                start_line=self.start['line'], end_line=self.end['line'], start_byte=self.start['byte'], end_byte=self.end['byte']),
            identity={k:identity[k] for k in ('dev','ino','uid')},
            metadata={k:data[k] for k in ('meta','inherited','contexts','assignments','measurements','boundaries','user_lines')})
        if 'response_record' in next(iter(data['measurements']), {}):
            descriptor['accounting_source'] = 'token_usage_record'
        # Post-window consistency witnesses are validated, but are not reviewed selected semantics.
        descriptor['metadata'] = {k:([v for v in value if v['line'] <= self.end['line']] if isinstance(value,list) else value)
                                  for k,value in descriptor['metadata'].items()}
        retained = dict(descriptor, metadata={k:data[k] for k in descriptor['metadata']})
        if len(json.dumps(retained, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()) > SELECTED_MAX_METADATA:
            raise ValueError('selected_source_limit')
        return dict(source_selection=descriptor, full_observation=dict(sha256=data['sha256'], bytes=data['size'],
                    lines=data['lines'], identity=identity))


def read_session(project, session_file, session_id, archived_project=False, *, accounting_source=None):
    return _read_session_snapshot(project, session_file, session_id, archived_project, accounting_source=accounting_source)[0]


def _source_identity(path):
    p = Path(path)
    if str(p.resolve(strict=True)) != str(p):
        raise ValueError('session_changed_during_read')
    s = p.stat()
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


class _SelectedSource:
    """One invocation's single parsed source plus bounded metadata guards."""
    def __init__(self):
        self.key = None
        self.data = None
        self.guards = {}

    def check(self):
        for path, identity in self.guards.items():
            if _source_identity(path) != identity:
                raise ValueError('selected_source_changed' if self.key and len(self.key) > 3 else 'session_changed_during_read')

    def read(self, project, source, session):
        self.check()
        if self.key and len(self.key) > 3:
            raise ValueError('selected_source_invalid')
        key = (str(Path(project).resolve(strict=True)), str(source), session)
        if key != self.key:
            data, identity = _read_session_snapshot(project, source, session)
            self.guards[str(data['path'])] = identity
            self.key, self.data = key, data
        self.check()
        return self.data

    def read_coordinator_turn(self, project, source, session, turn_id, scan_max_bytes, *, anchors=(), accounting_source=None):
        from draft_coordinator_binding import worker_source
        validate_source_selection(dict(kind='closed_coordinator_turn', scan_max_bytes=scan_max_bytes))
        if accounting_source is not None and accounting_source != 'token_usage_record':
            raise ValueError('selected_source_invalid')
        identifier(turn_id)
        if len(anchors) > 2 or any(not isinstance(a, dict) or set(a) != {'bytes', 'sha256'} or
                type(a.get('bytes')) is not int or a['bytes'] < 0 or
                not isinstance(a.get('sha256'), str) or not re.fullmatch('[a-f0-9]{64}', a['sha256']) for a in anchors):
            raise ValueError('selected_source_invalid')
        worker_source(str(source))
        before = _source_identity(source)
        key = (str(project), str(source), session, turn_id, scan_max_bytes, json.dumps(anchors, sort_keys=True), accounting_source)
        if self.key is not None and key != self.key:
            raise ValueError('selected_source_invalid')
        if self.key is None:
            try:
                data, identity = _read_session_snapshot(project, source, session, selection=dict(
                    turn_id=turn_id, scan_max_bytes=scan_max_bytes, anchors=anchors, accounting_source=accounting_source))
            except ValueError as error:
                reason = str(error)
                if reason.startswith('selected_'): raise
                if reason == 'session_changed_during_read':
                    raise ValueError('selected_source_changed') from None
                raise ValueError('selected_source_limit' if reason == 'session_file_limit' else 'selected_source_invalid') from None
            self.key, self.data = key, data
            self.guards[str(data['path'])] = identity
            if before != identity:
                raise ValueError('selected_source_changed')
        self.check()
        worker_source(str(source))
        return self.data


def inspect_session(project, session_file, session_id, task_id, dispatch_id, expected=None, worker_snapshot=None,
                    request_id=None, role=None, archived_project=False, *, selected_interval=None,
                    accounting_source=None, operation_evidence=None, followup_binding=None):
    for value in (session_id, task_id, dispatch_id):
        identifier(value)
    if (request_id is None) != (role is None):
        raise ValueError('request_id_and_role_required_together')
    if request_id is not None:
        identifier(request_id)
        if role not in ROLE_IDS:
            raise ValueError('invalid_workflow_role')
    expected = expected or {}
    if set(expected) - set(FIELDS) or any(label(v) is None for v in expected.values()):
        raise ValueError("invalid_expectation")
    if accounting_source not in (None, 'token_usage_record'):
        raise ValueError('invalid_accounting_source')
    if accounting_source is None and (operation_evidence is not None or followup_binding is not None):
        raise ValueError('explicit_accounting_source_required')
    data = read_session(project, session_file, session_id, archived_project, accounting_source=accounting_source)
    return _inspect_parsed_session(data, task_id, dispatch_id, expected, worker_snapshot,
                                   request_id, role, archived_project, selected_interval=selected_interval, accounting_source=accounting_source,
                                   operation_evidence=operation_evidence, followup_binding=followup_binding)


def _inspect_parsed_session(data, task_id, dispatch_id, expected=None, worker_snapshot=None,
                            request_id=None, role=None, archived_project=False, *, selected_interval=None,
                    accounting_source=None, operation_evidence=None, followup_binding=None):
    expected = expected or {}
    session_id = data['meta']['id']
    project, path = data['project'], data['path']
    contexts, assignments, measurements = data['contexts'], data['assignments'], data['measurements']
    boundaries, user_lines, inherited = data['boundaries'], data['user_lines'], data['inherited']
    meta, size, n = data['meta'], data['size'], data['lines']
    targets = [a for a in assignments if a["task_id"] == task_id and a["dispatch_id"] == dispatch_id]
    if len(targets) != 1:
        raise ValueError("missing_or_ambiguous_assignment")
    target = targets[0]
    typed = accounting_source == 'token_usage_record'
    if typed:
        if data.get('accounting_source') != accounting_source or request_id is None or role not in ROLE_IDS - {'coordinator'}:
            raise ValueError('invalid_worker_response_selection')
        if (selected_interval is None) == (followup_binding is None):
            raise ValueError('exactly_one_worker_interval_required')
        pin, requested, effective = worker_evidence(data, target, operation_evidence, worker_snapshot, request_id, role)
    else:
        requested = launch_requested(worker_snapshot, target)
        effective = launch_requested(worker_snapshot, target, "effective")
    start = target["context_line"]
    index = assignments.index(target)
    end = assignments[index + 1]["context_line"] if index + 1 < len(assignments) else n + 1
    if start is None or end is None or end <= target["line"] or (index and start <= assignments[index - 1]["line"]):
        raise ValueError("assignment_context_boundary_unknown")
    if selected_interval is not None:
        from dispatch_usage import validate_selected_interval
        validate_selected_interval(selected_interval)
        end = selected_interval['end_line']
    selected = [c for c in contexts if start <= c["line"] < end]
    checks = {}
    comparisons = [(field, field, wanted) for field, wanted in expected.items()]
    comparisons += [('launch_' + field, field, requested[field]) for field in ('model', 'effort')
                    if requested[field] is not None]
    for key, field, wanted in comparisons:
        values = [c["values"][field] for c in selected]
        state = "unverified" if not values and selected_interval is not None else "fail" if any(v is not None and v != wanted for v in values) else "unverified" if None in values else "pass"
        checks[key] = {"expected": wanted, "status": state}
    verdict = "fail" if any(c["status"] == "fail" for c in checks.values()) else "unverified" if any(c["status"] == "unverified" for c in checks.values()) else "pass" if checks else "not_requested"
    relevant = [m for m in measurements if target["line"] < m["line"] < end]
    last = next((m for m in reversed(relevant) if m["values"] is not None), None)
    issues = {m["issue"] for m in relevant if m["issue"]}
    previous = None
    for m in measurements:
        if m["line"] >= end:
            break
        value = m["values"]
        if value is not None:
            if previous and any(value[k] is not None and previous[k] is not None and value[k] < previous[k]
                                for k in ("input_tokens", "output_tokens")):
                issues.add("non_monotonic_session_usage")
            previous = value
    if not relevant:
        issues.add("missing_usage")
    usage_status = "unavailable" if last is None else "partial" if issues else "measured"
    usage = {"status": usage_status, "scope": "session_cumulative", "task_attributed": False,
             "measurement_key": "codex.session:" + session_id,
             "source": "event_msg.token_count.info.total_token_usage",
             "line": last["line"] if last else None, "time": last["time"] if last else None,
             "tokens": last["values"] if last else dict.fromkeys(TOKENS), "issues": sorted(issues),
             "assignment_count_in_snapshot": len(assignments),
             "includes_coordinator_or_reviewers": False}
    dispatch_usage = collect_dispatch_usage(session_id, target, assignments, boundaries, measurements,
                                            user_lines, request_id, role, inherited, selected_interval=selected_interval,
                                            accounting_source=accounting_source)
    record = {"schema_version": 1, "kind": "orca_codex_metadata", "recorded_at": datetime.now(timezone.utc).isoformat(),
            "environment": "orca", "provider": "codex", "project": str(project), "binding": target,
            "session": meta, "source": {"path": str(path), "sha256": data["sha256"], "bytes": size,
                                         "lines": n, "assignment_end_exclusive": end},
            "requested": requested, "launch_effective": effective, "expected": {k: expected.get(k) for k in FIELDS}, "observed_contexts": selected,
            "verification": {"status": verdict, "checks": checks}, "usage": usage,
            "request_context": {"request_id": request_id, "role": role, "source": 'explicit_coordinator_input'},
            "dispatch_usage": dispatch_usage,
            "live_state_verified": False, "task_acceptance_evaluated": False, "archived_project": archived_project,
            "limitations": ["snapshot_only", "no_permission_grant", "single_closed_native_turn_only",
                            "no_coordinator_or_reviewer_usage", "no_tool_token_allocation", "not_a_trace_bundle"]}

    if typed:
        record['accounting_source'] = accounting_source
        record['worker_snapshot_evidence'] = pin
        record['source']['identity'] = data['identity']
        record['usage'].update(status='unavailable', tokens=dict.fromkeys(TOKENS), line=None, time=None,
                               issues=['explicit_response_family_not_legacy_session_usage'])
        if followup_binding is not None:
            from native_turn_record import collect_worker_followup
            dispatch_usage = collect_worker_followup(data, followup_binding, operation_evidence['operation'],
                accounting_source=accounting_source,operation_evidence=operation_evidence,worker_snapshot_evidence=pin)
            if followup_binding['operation_id'] != operation_evidence['operation_id']:
                raise ValueError('worker_followup_operation_changed')
            record.update(kind='orca_codex_worker_followup', worker_followup_binding=followup_binding)
            for k in ('binding', 'usage', 'request_context', 'archived_project'): record.pop(k, None)
            record['source'].pop('assignment_end_exclusive', None)
        if followup_binding is None:
            dispatch_usage = worker_response_usage(data, target, dispatch_usage, operation_evidence, pin)
        record['dispatch_usage'] = dispatch_usage
        record['assignment_provenance'] = dispatch_usage['assignment_provenance']
        if len(json.dumps(record, ensure_ascii=False, allow_nan=False).encode()) > SELECTED_MAX_METADATA:
            raise ValueError('worker_metadata_limit')
    return record


def strict_worker_snapshot(filename, project):
    """Read one private immutable input; validate launch identity on these same bytes."""
    if not isinstance(filename, str) or not filename or len(filename) > 4096:
        raise ValueError('invalid_worker_snapshot')
    path = Path(filename)
    if (not path.is_absolute() or str(path) != filename or '..' in path.parts or
            str(path.resolve(strict=True)) != filename):
        raise ValueError('invalid_worker_snapshot')
    for excluded in (Path(project).resolve(), Path(__file__).resolve().parents[1]):
        if path.is_relative_to(excluded): raise ValueError('invalid_worker_snapshot')
    # Walk components with nofollow: resolving once alone would leave a parent race.
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd); fd = child
            if part == '.git': raise ValueError('invalid_worker_snapshot')
        parent = os.fstat(fd)
        if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
            raise ValueError('invalid_worker_snapshot')
        child = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
        with os.fdopen(child, 'rb') as stream:
            before = os.fstat(stream.fileno())
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or
                    stat.S_IMODE(before.st_mode) != 0o600 or before.st_nlink != 1 or
                    not 0 < before.st_size <= MAX_LINE_BYTES):
                raise ValueError('invalid_worker_snapshot')
            raw = stream.read(MAX_LINE_BYTES + 1)
            after = os.fstat(stream.fileno())
        current = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        fingerprint = lambda v: (v.st_dev,v.st_ino,v.st_uid,v.st_size,v.st_mtime_ns,v.st_ctime_ns,v.st_mode,v.st_nlink)
        if (len(raw) != before.st_size or fingerprint(before) != fingerprint(after) or
                fingerprint(after) != fingerprint(current) or fingerprint(current) != fingerprint(path.lstat()) or
                str(path.resolve(strict=True)) != filename):
            raise ValueError('worker_snapshot_changed')
    finally:
        os.close(fd)
    bounded_json_depth(raw)
    # Strictly parse even when only structural pin comparison is needed by retry.
    json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
    return raw, dict(dev=before.st_dev, ino=before.st_ino, uid=before.st_uid)


def worker_evidence(data, target, evidence, filename, request_id, role):
    from completion_hook import operation_binding
    from lifecycle_io import digest
    if not isinstance(evidence, dict) or set(evidence) != {'operation_id','operation','root_actor_id'}:
        raise ValueError('invalid_worker_operation_evidence')
    identifier(evidence['operation_id']); identifier(evidence['root_actor_id'])
    op = evidence['operation']
    if not isinstance(op, dict) or not isinstance(op.get('plan'), dict):
        raise ValueError('invalid_worker_operation_evidence')
    plan = op['plan']; c = plan.get('usage_collection', {})
    if not isinstance(c, dict): raise ValueError('worker_operation_changed')
    if (op.get('state') not in ('bound','released') or plan.get('agent') != 'codex' or
            plan.get('project') != str(data['project']) or op.get('request_id') != request_id or
            any(op.get(k) != target[k] for k in ('task_id','dispatch_id')) or
            c.get('role') != role or role == 'coordinator'):
        raise ValueError('worker_operation_changed')
    identifier(op.get('run_id')); identifier(c.get('actor_id'))
    if c['actor_id'] == evidence['root_actor_id']: raise ValueError('worker_owner_mismatch')
    raw, identity = strict_worker_snapshot(filename, data['project'])
    requested = _launch_profile(raw, filename, target, 'requested')
    effective = _launch_profile(raw, filename, target, 'effective')
    pin = dict(version=1, path=filename, sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw), identity=identity,
        assignment={k:target[k] for k in ('task_id','dispatch_id','orca_session_id')},
        operation_id=evidence['operation_id'],operation_binding_sha256=digest(operation_binding(op)),
        registered_actor_id=c['actor_id'],root_actor_id=evidence['root_actor_id'])
    return pin, requested, effective


def worker_response_usage(data, target, usage, evidence, pin):
    from completion_hook import operation_binding
    from trace_usage import validate_usage
    if usage['status'] != 'measured':
        raise ValueError('worker_response_unavailable_' + usage['issues'][0])
    end = usage['interval']['end_line']
    start = usage['interval']['start_line']; turn = usage['interval']['native_turn_id']
    if any(start < u['line'] < end and u['line'] != target['line'] and
            (u.get('routing_status') != 'valid' or u['turn_id'] != turn) for u in data['user_lines']):
        raise ValueError('unbound_user_message')
    original = next(u for u in data['user_lines'] if u['line'] == target['line'])
    usage.update(version=6 if usage['scope'] == 'worker_followup' else 5,
        source='codex.token_usage_record.cumulative_delta.v1',
        worker_snapshot_evidence=pin,
        assignment_provenance=dict(assignment=target,message_sha256=original['content_sha256'],
            operation_id=evidence['operation_id'],operation_binding=operation_binding(evidence['operation']),
            registered_actor_id=pin['registered_actor_id'],root_actor_id=pin['root_actor_id'],
            project=str(data['project']),source_path=str(data['path']),source_anchor=data['assignment_anchors'][target['line']]),
        response_records=[dict(line=m['line'],time=m['time'],payload=m['response_record'])
            for m in data['measurements'] if m['line'] < end],
        response_origin=dict(session=data['meta'],inherited=False,
            boundaries=[b for b in data['boundaries'] if b['line'] <= end]))
    validate_usage(usage)
    return usage


def write_record(record, output, project, archived_project=False):
    if record.get('accounting_source') == 'token_usage_record' and len((json.dumps(record,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode()) > SELECTED_MAX_METADATA:
        raise ValueError('worker_metadata_limit')
    if record.get('accounting_source') == 'token_usage_record':
        pin=record['worker_snapshot_evidence']
        raw,identity=strict_worker_snapshot(pin['path'],project)
        if identity!=pin['identity'] or len(raw)!=pin['bytes'] or hashlib.sha256(raw).hexdigest()!=pin['sha256']:
            raise ValueError('worker_snapshot_changed')
        _launch_profile(raw,pin['path'],pin['assignment'],'requested')
    destination = private_destination(output, Path(project).resolve(strict=not archived_project))
    fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        destination.unlink()
        raise
    return destination


def main(argv=None):
    parser = PrivateArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("project", "session-file", "session-id", "task-id", "dispatch-id", "output"):
        parser.add_argument("--" + name, required=True)
    for field in FIELDS:
        parser.add_argument("--expect-" + field.replace("_", "-"))
    parser.add_argument('--worker-snapshot', help='Optional explicit Orca worker-show --full JSON receipt')
    parser.add_argument('--request-id', help='Logical user request ID from the coordinator')
    parser.add_argument('--role', choices=sorted(ROLE_IDS), help='Workflow role; requires --request-id')
    parser.add_argument('--archived-project', action='store_true', help='Offline metadata only; allow an explicit former project path')
    parser.add_argument('--accounting-source', choices=['token_usage_record'])
    for name in ('operation-evidence','selected-interval','followup-binding'):
        parser.add_argument('--'+name)
    args = parser.parse_args(argv)
    expected = {k: getattr(args, "expect_" + k) for k in FIELDS if getattr(args, "expect_" + k) is not None}
    try:
        from native_turn_record import load_binding
        extra = {k: load_binding(getattr(args,k))[2] if getattr(args,k) is not None else None
                 for k in ('operation_evidence','selected_interval','followup_binding')}
        record = inspect_session(args.project, args.session_file, args.session_id, args.task_id, args.dispatch_id,
                                 expected, args.worker_snapshot, args.request_id, args.role, args.archived_project,
                                 accounting_source=args.accounting_source, **extra)
        output = write_record(record, args.output, args.project, args.archived_project)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        # OS exception strings may contain private paths; do not print them.
        message = str(error) if isinstance(error, ValueError) else type(error).__name__
        print("Native record failed: " + message, file=sys.stderr)
        return 2
    summary_usage = record.get('usage', record['dispatch_usage'])
    print(json.dumps({"output": str(output), "verification": record["verification"]["status"],
                      "usage_status": summary_usage["status"], "usage_scope": summary_usage["scope"],
                      "dispatch_usage_status": record['dispatch_usage']['status']}))
    return 1 if record["verification"]["status"] in ("fail", "unverified") else 0


if __name__ == "__main__":
    raise SystemExit(main())
