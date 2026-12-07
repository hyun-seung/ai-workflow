#!/usr/bin/env python3
"""Draft a review-only binding for one explicitly selected closed coordinator turn."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import stat
import hashlib
import re
import sys

from lifecycle_io import private_file, digest, read_json
from completion_hook import load_config, bounded_json, validate_collection
from completion_diagnostics import checked_private_path
from native_record import _SelectedSource, _source_identity, identifier
from native_turn_record import (load_binding, collect_turn,
                                validate_worker_followup_binding, collect_worker_followup)
from trace_store import Store

FIELDS = {'schema_version', 'project', 'trace_db', 'request_id', 'actor_id',
          'task_id', 'session_file', 'session_id', 'native_turn_id', 'scope'}


def require(ok):
    if not ok:
        raise ValueError('invalid_draft_input')


def path(value, directory=False):
    require(isinstance(value, str) and 0 < len(value) <= 4096 and '\x00' not in value)
    p = Path(value)
    require(p.is_absolute() and str(p) == value and p.resolve() == p and
            not any(x.is_symlink() for x in (p, *p.parents)))
    if directory:
        require(p.is_dir())
    else:
        s = p.stat()
        require(stat.S_ISREG(s.st_mode) and s.st_nlink == 1)
    return p


def root(data):
    store = Store(data['trace_db'], readonly=True)
    try:
        bundle = store.request(data['request_id'])
        require(bundle is not None)
        actors = [a for a in bundle['actors'] if a['id'] == data['actor_id']]
        require(len(actors) == 1 and actors[0]['request_id'] == data['request_id'] and
                actors[0]['role'] == 'coordinator' and actors[0].get('parent_id') is None)
        return actors[0]
    finally:
        store.close()


def build(input_file, output_file, *, sources=None, anchors=()):
    recipe = path(input_file)
    identity = _source_identity(recipe)
    _, raw_recipe, data = load_binding(recipe)
    v2 = isinstance(data, dict) and type(data.get('schema_version')) is int and data['schema_version'] == 2
    require(isinstance(data, dict) and set(data) == FIELDS | ({'source_selection'} if v2 else set()))
    require(type(data['schema_version']) is int and data['schema_version'] in (1, 2) and
            data['scope'] == 'single_work')
    for key in ('request_id', 'actor_id', 'task_id', 'session_id', 'native_turn_id'):
        identifier(data[key])
    project = path(data['project'], True)
    db = path(data['trace_db']); source = path(data['session_file'])
    private_file(recipe, project); private_file(db, project)
    protected = [recipe, db, source] + [Path(str(p) + suffix) for p in (recipe, db, source)
                                      for suffix in ('-wal', '-shm', '-journal')]
    require(len({recipe, db, source}) == 3)
    require(not any(a == b for a in (recipe, db, source) for b in protected[3:]))
    output = Path(output_file)
    require(isinstance(output_file, str) and output.is_absolute() and str(output) == output_file and
            output.resolve() == output and output.parent.is_dir())
    require(not any(output == p or output.is_relative_to(p) or p.is_relative_to(output) for p in protected))
    private_file(output, project)
    if output.exists(): path(str(output))
    root(data)
    selected = sources if sources is not None else _SelectedSource()
    if v2:
        from native_record import validate_source_selection
        validate_source_selection(data['source_selection'])
        worker_source(str(source))
        parsed = selected.read_coordinator_turn(project, source, data['session_id'], data['native_turn_id'],
                    data['source_selection']['scan_max_bytes'], anchors=anchors,
                    accounting_source=data['source_selection'].get('accounting_source'))
    else:
        parsed = selected.read(project, source, data['session_id'])
    starts = [b for b in parsed['boundaries'] if b['kind'] == 'task_started' and b['turn_id'] == data['native_turn_id']]
    # A placeholder allows the existing collector to report missing/open boundaries.
    users = []
    if len(starts) == 1:
        start = starts[0]['line']
        end = next((b['line'] for b in parsed['boundaries'] if b['line'] > start and
                    b['kind'] in ('task_complete', 'turn_aborted')), float('inf'))
        users = [u for u in parsed['user_lines'] if start < u['line'] < end]
    if len(users) > 1000:
        return dict(status='ineligible', issues=['ambiguous_turn_user_messages']), 1
    binding = dict(schema_version=2, role='coordinator', scope='single_work',
                   **{k: data[k] for k in ('request_id', 'actor_id', 'task_id', 'native_turn_id')},
                   messages=[dict(line=u['line'], sha256=u['content_sha256']) for u in users] or
                            [dict(line=1, sha256='0'*64)])
    usage = collect_turn(parsed, binding)
    if usage['status'] != 'measured':
        return dict(status='ineligible', issues=usage['issues'][:20]), 1
    encoded = (json.dumps(binding, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()
    selected.check()
    require(_source_identity(recipe) == identity and load_binding(recipe)[1] == raw_recipe)
    path(str(db)); private_file(db, project); root(data)
    private_file(output, project)
    selected.check()
    replay = output.exists()
    if replay:
        path(str(output))
        require(load_binding(output)[1] == encoded)
    else:
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(encoded); stream.flush(); os.fsync(stream.fileno())
        except BaseException:
            output.unlink()
            raise
    return dict(status='draft', requires_review=True, execution_authorized=False, replay=replay), 0


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('invalid_cli_arguments')


WORKER_FIELDS = set('schema_version hook_config operation_id session_file session_id native_turn_id scope source_sha256 registration_sha256 config_sha256'.split())


def worker_path(value, project=None, directory=False):
    p = path(value, directory)
    s = p.stat()
    require(s.st_uid == os.getuid() and not s.st_mode & 0o077)
    parent = p if directory else p.parent
    require(parent.stat().st_uid == os.getuid() and not parent.stat().st_mode & 0o077)
    if project is not None:
        checked_private_path(p / 'probe.json' if directory else p, project)
    return p


def worker_source(value):
    """Validate only the explicitly named readable source; never repair its mode."""
    p = path(value)
    info, parent = p.stat(), p.parent.stat()
    require(info.st_uid == os.getuid() and parent.st_uid == os.getuid() and
            not info.st_mode & 0o022 and not parent.st_mode & 0o022)
    return p


def worker_json(p, limit):
    require(p.stat().st_size <= limit)
    if limit <= 1048576:
        _, raw, value = load_binding(p)
    else:
        with p.open('rb') as stream:
            raw = stream.read(limit + 1)
        value = read_json(p)
    require(len(raw) <= limit)
    bounded_json(value)
    return raw, value


def worker_actor(config, op):
    store = Store(config['trace_db'], readonly=True)
    try:
        bundle = store.request(op['request_id'])
        require(bundle is not None)
        roots = [a for a in bundle['actors'] if a.get('parent_id') is None and a['role'] == 'coordinator']
        actors = [a for a in bundle['actors'] if a['id'] == op['plan']['usage_collection']['actor_id']]
        require(len(roots) == len(actors) == 1)
        actor, root_actor = actors[0], roots[0]
        require(actor['id'] != root_actor['id'] and actor['request_id'] == root_actor['request_id'] == op['request_id'] and
                actor['parent_id'] == root_actor['id'] and actor['role'] == op['plan']['usage_collection']['role'])
        return roots, actors
    finally:
        store.close()


def _build_worker(input_file, output_file):
    recipe = worker_path(input_file)
    raw_recipe, data = worker_json(recipe, 65536)
    require(isinstance(data, dict) and set(data) == WORKER_FIELDS and
            type(data['schema_version']) is int and data['schema_version'] == 1 and data['scope'] == 'single_work')
    for k in ('operation_id', 'session_id', 'native_turn_id'): identifier(data[k])
    for k in ('source_sha256', 'registration_sha256', 'config_sha256'):
        require(isinstance(data[k], str) and re.fullmatch('[0-9a-f]{64}', data[k]) is not None)
    config_path = worker_path(data['hook_config'])
    config_raw, pre = worker_json(config_path, 1048576)
    require(isinstance(pre, dict))
    project = path(pre['project'], True)
    # Preflight before load_config's destination helper can create anything.
    for k in ('ledger', 'trace_db'): worker_path(pre[k], project)
    directory = worker_path(pre['directory'], project, True)
    for p in (recipe, config_path): worker_path(str(p), project)
    config = load_config(str(config_path))
    require(pre == config)
    ledger_path = Path(config['ledger']); db = Path(config['trace_db'])
    source = worker_source(data['session_file'])
    inputs = [recipe, config_path, ledger_path, db, source]
    protected = inputs + [Path(str(p) + suffix) for p in inputs for suffix in ('-wal', '-shm', '-journal')]
    require(len(set(inputs)) == len(inputs) and not any(p in protected[len(inputs):] for p in inputs))
    identities = {p: _source_identity(p) for p in inputs}
    require(len({(p.stat().st_dev, p.stat().st_ino) for p in inputs}) == len(inputs))
    ledger_raw, ledger = worker_json(ledger_path, 16 * 1024 * 1024)

    def registration(value):
        require(isinstance(value, dict) and type(value.get('version')) is int and value['version'] == 1 and
                value.get('coordinator') == config['coordinator'] and isinstance(value.get('operations'), dict))
        op = value['operations'].get(data['operation_id'])
        require(isinstance(op, dict) and isinstance(op.get('plan'), dict))
        plan = op['plan']; collection = validate_collection(plan.get('usage_collection'))
        require(collection['role'] != 'coordinator' and op.get('state') in ('bound', 'released') and
                plan.get('project') == str(project) and plan.get('agent') == 'codex')
        for k in ('request_id', 'task_id', 'dispatch_id', 'run_id'): identifier(op.get(k))
        require(digest(op) == data['registration_sha256'])
        return op

    op = registration(ledger); actors = worker_actor(config, op)
    require(hashlib.sha256(config_raw).hexdigest() == data['config_sha256'])
    selected = _SelectedSource(); parsed = selected.read(project, source, data['session_id'])
    require(parsed['sha256'] == data['source_sha256'])
    output = Path(output_file)

    def output_check():
        require(isinstance(output_file, str) and 0 < len(output_file) <= 4096 and
                output.is_absolute() and str(output) == output_file and output.resolve() == output)
        worker_path(str(output.parent), directory=True)
        checked_private_path(output, project)
        require(not any(output == p or output.is_relative_to(p) or p.is_relative_to(output) for p in protected + [directory]))
        require(not any(Path(str(output) + s).exists() or Path(str(output) + s).is_symlink() for s in ('-wal', '-shm', '-journal')))
        if output.exists(): worker_path(str(output), project)

    def recheck():
        for p in inputs:
            worker_source(str(p)) if p == source else worker_path(str(p), project)
            require(_source_identity(p) == identities[p])
        require(worker_json(recipe, 65536)[0] == raw_recipe and worker_json(config_path, 1048576)[0] == config_raw)
        fresh_raw, fresh = worker_json(ledger_path, 16 * 1024 * 1024)
        require(fresh_raw == ledger_raw and registration(fresh) == op and worker_actor(config, op) == actors)
        selected.check(); output_check()

    output_check()
    targets = [a for a in parsed['assignments'] if a['task_id'] == op['task_id'] and a['dispatch_id'] == op['dispatch_id']]
    starts = [b for b in parsed['boundaries'] if b['kind'] == 'task_started' and b['turn_id'] == data['native_turn_id']]
    ineligible = dict(status='ineligible', issues=['worker_followup_ineligible'])
    if len(targets) != 1 or len(starts) != 1: return ineligible, 1
    start = starts[0]['line']
    end = next((b['line'] for b in parsed['boundaries'] if b['line'] > start and b['kind'] in ('task_complete', 'turn_aborted')), float('inf'))
    users = [u for u in parsed['user_lines'] if start < u['line'] < end]
    if not 1 <= len(users) <= 1000: return ineligible, 1
    original = next((u for u in parsed['user_lines'] if u['line'] == targets[0]['line']), {})
    binding = dict(schema_version=1, kind='worker_followup', scope='single_work',
                   **{k: op[k] for k in ('request_id', 'task_id', 'dispatch_id', 'run_id')},
                   **{k: op['plan']['usage_collection'][k] for k in ('actor_id', 'role')},
                   operation_id=data['operation_id'], project=str(project), source_path=str(source),
                   session_id=data['session_id'], native_turn_id=data['native_turn_id'],
                   assignment=dict(line=targets[0]['line'], sha256=original.get('content_sha256')),
                   messages=[dict(line=u['line'], sha256=u['content_sha256']) for u in users])
    try:
        validate_worker_followup_binding(binding)
        require(collect_worker_followup(parsed, binding, op)['status'] == 'measured')
    except ValueError:
        return ineligible, 1
    encoded = (json.dumps(binding, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()
    require(len(encoded) <= 1048576)
    recheck()
    replay = output.exists()
    if not replay:
        try:
            fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            recheck(); replay = True
        else:
            # Leave an owned incomplete artifact on write/fsync failure; never unlink.
            with os.fdopen(fd, 'wb') as stream:
                info = os.fstat(stream.fileno())
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o600)
                stream.write(encoded); stream.flush(); os.fsync(stream.fileno())
    if replay:
        recheck(); require(worker_json(output, 1048576)[0] == encoded)
    return dict(status='draft', requires_review=True, execution_authorized=False, replay=replay,
                **{k: data[k] for k in ('source_sha256', 'registration_sha256', 'config_sha256')},
                selection_sha256=hashlib.sha256(encoded).hexdigest()), 0


def build_worker(input_file, output_file):
    """Prepare metadata only; pins do not authenticate the caller's single_work assertion."""
    try:
        return _build_worker(input_file, output_file)
    except (ValueError, OSError, KeyError, TypeError, RecursionError, UnicodeError, sqlite3.DatabaseError):
        return dict(status='error', error='draft_validation_failed'), 2


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--input', required=True); parser.add_argument('--output', required=True)
    try:
        args = parser.parse_args(argv)
        result, code = (build_worker if args.worker else build)(args.input, args.output)
    except (ValueError, OSError, KeyError, TypeError, RecursionError, UnicodeError, sqlite3.DatabaseError):
        result, code = dict(status='error', error='draft_validation_failed'), 2
    print(json.dumps(result)); return code


if __name__ == '__main__':
    raise SystemExit(main())
