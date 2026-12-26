#!/usr/bin/env python3
"""Collect registered Orca/Codex usage from a Stop hook; never approve or clean up."""
import argparse
import hashlib
import json
import os
import shlex
import sqlite3
import stat
from pathlib import Path
import sys
import time

from dispatch_usage import ROLE_IDS
from lifecycle_io import digest, locked, now, private_file, read_json, save
from native_record import identifier, read_session, inspect_session
from trace_observation import read_input, reject_nonfinite
from trace_store import Store
from trace_usage import import_usage
from completion_diagnostics import Observation, checked_private_path, reason_code

MAX_INPUT = 1024 * 1024
MAX_IGNORED_SESSIONS = 64


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, 'Usage collection failed: invalid_arguments\n')


def forward_config(path):
    p = Path(path)
    if (not p.is_absolute() or len(str(p)) > 4096 or '..' in p.parts or
            str(p.resolve(strict=True)) != str(p)):
        raise ValueError('usage_forward_invalid_options')
    config = load_config(p)
    for key in ('project','ledger','directory','trace_db'):
        target = Path(config[key])
        if len(str(target)) > 4096 or '..' in target.parts or str(target.resolve()) != str(target):
            raise ValueError('usage_forward_invalid_options')
    _, raw, again = read_input(p)
    if config != again: raise ValueError('usage_forward_config_changed')
    return config, hashlib.sha256(raw).hexdigest()


def forward_owner(config, request_id, collection, *, worker_response=False):
    store = Store(config['trace_db'], readonly=True)
    try:
        store.db.execute('BEGIN')
        def row(kind, key):
            rows = store.db.execute('SELECT body FROM records WHERE kind=? AND id=?', (kind, key)).fetchall()
            if len(rows) != 1: raise ValueError('usage_forward_registration_missing')
            return json.loads(rows[0][0])
        request = row('request', request_id)
        actor = row('actor', collection['actor_id'])
        if (request.get('id') != request_id or actor.get('id') != collection['actor_id'] or
                actor.get('request_id') != request_id or actor.get('role') != collection['role'] or
                not actor.get('parent_id')):
            raise ValueError('usage_forward_owner_mismatch')
        root = row('actor', actor['parent_id'])
        if root.get('request_id') != request_id or root.get('role') != 'coordinator' or root.get('parent_id') is not None:
            raise ValueError('usage_forward_owner_mismatch')
        if worker_response and (actor.get('environment') != 'orca' or actor.get('provider') != 'codex'):
            raise ValueError('worker_response_owner_mismatch')
        return root['id']
    finally: store.close()


def forward_authorization(config, request_id, operation_id, plan):
    f = plan.get('usage_forward')
    keys = set('version scope config_path config_sha256 config_binding request_id operation_id coordinator'.split())
    if not isinstance(f, dict) or set(f) != keys or type(f['version']) is not int or f['version'] != 1:
        raise ValueError('usage_forward_invalid_plan')
    if (f['scope'] != 'operation' or f['request_id'] != request_id or f['operation_id'] != operation_id or
            f['coordinator'] != config['coordinator'] or f['config_binding'] != measurement_config(config)):
        raise ValueError('usage_forward_scope_mismatch')
    actual, sha = forward_config(f['config_path'])
    if actual != config or sha != f['config_sha256']: raise ValueError('usage_forward_config_changed')
    for value in (request_id, operation_id, f['coordinator']): identifier(value)
    c = validate_collection(plan.get('usage_collection'))
    if (plan.get('action') != 'start' or plan.get('worktree') != 'current' or plan.get('agent') != 'codex' or
            plan.get('project') != config['project'] or c['role'] == 'coordinator'):
        raise ValueError('usage_forward_unsupported_combination')
    forward_owner(config, request_id, c)
    if 'usage_response' in plan:
        response_selection(config, request_id, plan)
    return f


def response_selection(config, request_id, plan):
    selection = plan.get('usage_response')
    if (not isinstance(selection, dict) or set(selection) != {'version','accounting_source','root_actor_id'} or
            type(selection['version']) is not int or selection['version'] != 1 or
            selection['accounting_source'] != 'token_usage_record'):
        raise ValueError('usage_response_invalid_selection')
    identifier(selection['root_actor_id'])
    if (plan.get('action') != 'start' or plan.get('worktree') != 'current' or plan.get('agent') != 'codex' or
            plan.get('model') is not None or plan.get('effort') is not None or
            any(k in plan for k in ('development_profile','routing_choice','dispatch_brief','access_mode','reads')) or
            'usage_forward' not in plan):
        raise ValueError('usage_response_unsupported_combination')
    root = forward_owner(config, request_id, validate_collection(plan.get('usage_collection')), worker_response=True)
    if root != selection['root_actor_id']: raise ValueError('usage_response_root_changed')
    return selection


def forward_readiness(ledger, request_id, operation_id, plan, config_path, *, reserved=False):
    config, _ = forward_config(config_path)
    f = forward_authorization(config, request_id, operation_id, plan)
    if (str(config_path) != f['config_path'] or config['project'] != str(ledger.project) or
            config['ledger'] != str(ledger.path) or config['coordinator'] != ledger.coordinator):
        raise ValueError('usage_forward_scope_mismatch')
    data = ledger.read()
    if 'usage_response' in plan:
        limits = data['requests'].get(request_id)
        if limits is not None and limits.get('max_active_workers') != 1:
            raise ValueError('usage_response_concurrency_one_required')
    if len(data['operations']) > 1000: raise ValueError('usage_forward_invalid_plan')
    op = data['operations'].get(operation_id)
    if reserved and (not op or op['state'] != 'launching' or op['request_id'] != request_id or op['plan'] != plan):
        raise ValueError('usage_forward_custody_changed')
    if not reserved and op and (op['request_id'] != request_id or op['plan'] != plan):
        raise ValueError('usage_forward_new_operation_required')
    return dict(version=1, status='ready', scope='operation', hook_delivery='unverified', full_usage_complete=False)


def prepare_forward_collection(ledger, request_id, operation_id, plan, config_path):
    if operation_id in ledger.read()['operations']:
        raise ValueError('usage_forward_new_operation_required')
    config, sha = forward_config(config_path)
    result = dict(plan, usage_forward=dict(version=1, scope='operation', config_path=str(config_path),
        config_sha256=sha, config_binding=measurement_config(config), request_id=request_id,
        operation_id=operation_id, coordinator=ledger.coordinator))
    forward_readiness(ledger, request_id, operation_id, result, config_path)
    return result


def bounded_save(path, value, project):
    if len((json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n').encode()) > 8*1024*1024:
        raise ValueError('usage_forward_payload_too_large')
    save(path, value, project)


def immutable_bytes(path, raw, project):
    """Publish private write-once custody; an interrupted publication is never replaced."""
    from completion_diagnostics import directory_fd
    path = checked_private_path(path, project)
    if not 0 < len(raw) <= 8*1024*1024: raise ValueError('usage_response_storage_limit')
    with directory_fd(path.parent) as parent:
        info = os.fstat(parent)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError('usage_response_private_parent_required')
        fd = os.open(path.name, os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW, 0o600, dir_fd=parent)
        with os.fdopen(fd, 'wb') as stream:
            if stat.S_IMODE(os.fstat(stream.fileno()).st_mode) != 0o600:
                raise ValueError('usage_response_private_file_required')
            stream.write(raw); stream.flush(); os.fsync(stream.fileno())
        os.fsync(parent)


def immutable_json(path, value, project, maximum=8*1024*1024):
    raw = (json.dumps(value, sort_keys=True, allow_nan=False)+'\n').encode()
    if len(raw) > maximum: raise ValueError('usage_response_storage_limit')
    immutable_bytes(path, raw, project)


def custody_json(path, project, maximum=8*1024*1024):
    from native_record import strict_worker_snapshot, unique_object, reject_constant
    raw, _ = strict_worker_snapshot(str(path), project)
    if len(raw) > maximum: raise ValueError('usage_response_storage_limit')
    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)


def response_paths(config, oid, operation):
    f = forward_authorization(config, operation['request_id'], oid, operation['plan'])
    key = digest(dict(coordinator=config['coordinator'], request=operation['request_id'], operation=oid,
                      config_sha256=f['config_sha256']))
    return Path(f['config_path']).parent / ('worker-response-'+key)


def acquisition_binding(config, oid, operation):
    selection = response_selection(config, operation['request_id'], operation['plan'])
    return dict(operation_binding_sha256=digest(operation_binding(operation)),
                config_sha256=operation['plan']['usage_forward']['config_sha256'], root_actor_id=selection['root_actor_id'])


def acquired_response(config, oid, operation):
    """Revalidate acquired bytes and native identity on every selected use."""
    from native_record import strict_worker_snapshot, _launch_profile
    base = response_paths(config, oid, operation)
    row = custody_json(str(base)+'.acquired.json', config['project'])
    expected = {'version','binding','command','path','sha256','bytes','identity','incarnation'}
    if (not isinstance(row,dict) or set(row)!=expected or type(row['version']) is not int or row['version']!=1 or
            row['binding']!=acquisition_binding(config,oid,operation) or row['path']!=str(base)+'.raw.json'):
        raise ValueError('usage_response_acquisition_changed')
    intent = custody_json(str(base)+'.acquiring.json', config['project'])
    if (not isinstance(intent,dict) or type(intent.get('version')) is not int or
            intent != dict(version=1,binding=row['binding'],path=row['path'],command=row['command'])):
        raise ValueError('usage_response_acquisition_changed')
    first=custody_json(str(base)+'.attempt-1.json',config['project'])
    if (not isinstance(first,dict) or type(first.get('version')) is not int or type(first.get('attempt')) is not int or
            first!=dict(version=1,intent=digest(intent),attempt=1)): raise ValueError('usage_response_acquisition_changed')
    second=Path(str(base)+'.attempt-2.json')
    if second.exists():
        value=custody_json(second,config['project'])
        if (not isinstance(value,dict) or type(value.get('version')) is not int or type(value.get('attempt')) is not int or
                value!=dict(version=1,intent=digest(intent),attempt=2)): raise ValueError('usage_response_acquisition_changed')
    command=row['command']
    if (not isinstance(command,list) or len(command)!=9 or not isinstance(command[0],str) or
            not Path(command[0]).is_absolute() or command[1:]!=[
                'orchestration','worker-show','--dispatch',operation['dispatch_id'],'--full','--environment','local','--json']):
        raise ValueError('usage_response_acquisition_changed')
    raw, identity = strict_worker_snapshot(row['path'], config['project'])
    if row['identity']!=identity or row['sha256']!=hashlib.sha256(raw).hexdigest() or row['bytes']!=len(raw):
        raise ValueError('usage_response_acquisition_changed')
    snapshot = json.loads(raw)
    from dispatch_guard import receipt_binding, validate_acquisition_snapshot
    if validate_acquisition_snapshot(snapshot,operation)!=row['incarnation']:
        raise ValueError('usage_response_native_identity_changed')
    receipt = operation.get('receipt')
    if receipt_binding(receipt)!={k:operation.get(k) for k in ('task_id','dispatch_id','run_id')}:
        raise ValueError('usage_response_native_identity_changed')
    incarnation = row['incarnation']
    if not isinstance(incarnation,str) or not incarnation.startswith('structured:'):
        raise ValueError('usage_response_native_identity_changed')
    identifier(incarnation.removeprefix('structured:'))
    target=dict(task_id=operation['task_id'],dispatch_id=operation['dispatch_id'],
                orca_session_id=incarnation.removeprefix('structured:'))
    _launch_profile(raw,row['path'],target,'requested')
    return row


def selected_operation(config, oid, expected=None):
    data = read_json(config['ledger']); bounded_json(data)
    if (not isinstance(data,dict) or type(data.get('version')) is not int or data['version']!=1 or data.get('coordinator')!=config['coordinator'] or
            not isinstance(data.get('operations'),dict) or len(data['operations'])>1000):
        raise ValueError('hook_ledger_scope_mismatch')
    op=data['operations'].get(oid)
    if not isinstance(op,dict) or not isinstance(op.get('plan'),dict) or 'usage_response' not in op['plan']:
        raise ValueError('usage_response_selection_changed')
    if expected is not None and operation_binding(op)!=operation_binding(expected):
        raise ValueError('hook_operation_binding_changed')
    forward_authorization(config,op['request_id'],oid,op['plan'])
    if data.get('requests',{}).get(op['request_id'],{}).get('max_active_workers')!=1:
        raise ValueError('usage_response_concurrency_one_required')
    return op


def waiting_path(config, event):
    key=digest(dict(session=event['session_id'],turn=event['turn_id']))
    return Path(config['directory'])/(key+'.waiting.json')


def waiting_binding(config, event, oid, op):
    f=forward_authorization(config,op['request_id'],oid,op['plan'])
    return dict(event=event,config=measurement_config(config),config_path=f['config_path'],
                config_sha256=f['config_sha256'],operation_id=oid,request_id=op['request_id'],
                plan_sha256=digest(op['plan']),selection=op['plan']['usage_response'])


def read_waiting(config, event, oid=None, operation=None):
    path=waiting_path(config,event)
    if not path.exists() and not path.is_symlink(): return None
    row=custody_json(path,config['project'],16384)
    if (not isinstance(row,dict) or set(row)!={'version','kind','binding','observed_at'} or
            type(row['version']) is not int or row['version']!=1 or row['kind']!='worker_response_stop_wait' or
            not isinstance(row['binding'],dict) or not isinstance(row['observed_at'],str)):
        raise ValueError('usage_response_waiting_changed')
    b=row['binding']; selected=b.get('operation_id')
    if oid is not None and selected!=oid: raise ValueError('usage_response_waiting_changed')
    op=selected_operation(config,selected,operation)
    if b!=waiting_binding(config,event,selected,op): raise ValueError('usage_response_waiting_changed')
    return row


def response_inventory(config):
    from itertools import islice
    paths=list(islice((p for p in Path(config['directory']).iterdir()
        if p.name.endswith(('.receipt.json','.waiting.json'))),1001)) if Path(config['directory']).exists() else []
    if len(paths)>1000: raise ValueError('usage_response_inventory_limit')
    return paths


def save_waiting(config,event,oid,op):
    existing=read_waiting(config,event,oid,op)
    if existing is not None: return existing
    response_inventory(config)
    # The output directory is the existing private lifecycle destination.
    path=private_file(waiting_path(config,event),config['project'])
    if len(response_inventory(config))>=1000: raise ValueError('usage_response_inventory_limit')
    row=dict(version=1,kind='worker_response_stop_wait',binding=waiting_binding(config,event,oid,op),observed_at=now())
    try: immutable_json(path,row,config['project'],16384)
    except FileExistsError: return read_waiting(config,event,oid,op)
    return row


def automatic_choice(config,event,saved,observation=None):
    """Choose registered authority before parsing the selected counter family."""
    try:
        data=read_json(config['ledger']); bounded_json(data)
        if (not isinstance(data,dict) or type(data.get('version')) is not int or data['version']!=1 or data.get('coordinator')!=config['coordinator'] or
                not isinstance(data.get('operations'),dict) or not isinstance(data.get('requests'),dict)):
            raise ValueError('hook_ledger_scope_mismatch')
    except (OSError,ValueError,RecursionError):
        # Automatic selection reads registration before the legacy source phase.
        observe(observation,'phase','registration')
        raise
    operations=data['operations']
    selected=[(oid,op) for oid,op in operations.items() if isinstance(op,dict) and 'usage_response' in op.get('plan',{})]
    if not selected and saved is None: return None
    if len(operations)>1000: raise ValueError('usage_response_inventory_limit')
    for oid,op in operations.items():
        identifier(oid)
        if not isinstance(op,dict) or not isinstance(op.get('plan'),dict): raise ValueError('invalid_hook_ledger_operation')
    plausible=[(oid,op) for oid,op in operations.items() if op['plan'].get('usage_collection') is not None and
        op.get('state') in {'launching','bound','unknown','not_started'}]
    live_selected=any('usage_response' in op['plan'] for _,op in plausible)
    if len(plausible)>1 and live_selected: raise ValueError('ambiguous_hook_operation')
    source=None
    try: source=read_session(config['project'],event['transcript_path'],event['session_id'])
    except FileNotFoundError: pass
    except ValueError as error:
        if str(error)=='session_identity_or_project_mismatch':
            if saved: raise ValueError('usage_response_source_excluded') from None
            if not live_selected: return None
            return dict(excluded=True)
        if str(error)!='session_changed_during_read': raise
    if source:
        matches=select_operation(config,source)
        if len(matches)>1: raise ValueError('ambiguous_hook_operation')
        if matches:
            oid,op=matches[0]
            if any(other!=oid for other,_ in plausible): raise ValueError('ambiguous_hook_operation')
            if 'usage_response' not in op['plan']:
                if saved: raise ValueError('usage_response_selection_changed')
                return None
            candidates=matches
        elif source['assignments']:
            if not live_selected and saved is None: return None
            unbound=(len(plausible)==1 and 'usage_response' in plausible[0][1]['plan'] and
                plausible[0][1].get('state')=='launching' and plausible[0][1].get('task_id') is None and
                plausible[0][1].get('dispatch_id') is None)
            if not unbound:
                if saved: raise ValueError('usage_response_source_excluded')
                return dict(excluded=True)
            candidates=[]
        else: candidates=[]
    else: candidates=[]
    if not candidates:
        if not live_selected and saved is None: return None
        # Include old/new/unknown live registrations before choosing a provisional
        # operation. Concurrency one constrains choice, never worker identity.
        if saved:
            oid=saved['binding']['operation_id'];op=selected_operation(config,oid)
            if any(other!=oid for other,_ in plausible): raise ValueError('ambiguous_hook_operation')
            candidates=[(oid,op)]
        else:
            if not plausible: return None
            if len(plausible)!=1: raise ValueError('ambiguous_hook_operation')
            oid,op=plausible[0]
            if 'usage_response' not in op['plan']: return None
            if op.get('state') not in {'launching','bound'}: raise ValueError('usage_response_native_binding_unresolved')
            candidates=plausible
    oid,op=candidates[0];op=selected_operation(config,oid,op)
    if registered_root_session(config,event,[(oid,op)]):
        if saved: raise ValueError('usage_response_source_excluded')
        return dict(excluded=True)
    if source is not None:
        starts=[b for b in source['boundaries'] if b['kind']=='task_started' and b['turn_id']==event['turn_id']]
        if len(starts)>1: raise ValueError('usage_response_source_conflict')
        closed=starts and next((b for b in source['boundaries'] if b['line']>starts[0]['line']),None)
        if closed and not source['assignments']: raise ValueError('usage_response_closed_unmatched')
    return dict(operation_id=oid,operation=op,source=source)


def registered_root_session(config,event,selected):
    """Only validated, explicitly recorded provider-session evidence excludes roots."""
    from trace_usage import validate_event, validate_store
    store=Store(config['trace_db'],readonly=True)
    try:
        for oid,op in selected:
            forward_authorization(config,op['request_id'],oid,op['plan'])
            root=op['plan']['usage_response']['root_actor_id']
            rows=store.db.execute("SELECT id,body FROM records WHERE kind='event' AND request_id=? LIMIT 1001",
                                  (op['request_id'],)).fetchall()
            if len(rows)>1000: raise ValueError('usage_response_inventory_limit')
            for eid,body in rows:
                row=json.loads(body)
                if not isinstance(row,dict): raise ValueError('usage_response_source_conflict')
                usage=row.get('detail',{}).get('usage') if isinstance(row.get('detail'),dict) else None
                if (row.get('actor_id')!=root or not isinstance(usage,dict) or usage.get('scope')!='native_turn' or
                        usage.get('role')!='coordinator' or usage.get('session_id')!=event['session_id']): continue
                validate_event(row);validate_store(store,row)
                if row.get('id')!=eid: raise ValueError('usage_response_source_conflict')
                return True
        return False
    finally: store.close()


def automatic_response(config,event,attempts,delay,observation,filename=None):
    saved=read_waiting(config,event)
    choice=automatic_choice(config,event,saved,observation)
    if choice is None: return None
    if choice.get('excluded'): return dict(status='ignored',reason='positively_excluded_source')
    oid,op=choice['operation_id'],choice['operation']
    save_waiting(config,event,oid,op)
    issue='waiting_source'
    for attempt in range(attempts):
        saved=read_waiting(config,event,oid,op)
        choice=automatic_choice(config,event,saved,observation)
        current=selected_operation(config,oid,op)
        if current.get('state') not in {'launching','bound','released'}:
            raise ValueError('usage_response_native_binding_unresolved')
        if current.get('state')=='launching': issue='waiting_native_binding'
        else:
            try: acquired=acquired_response(config,oid,current)
            except FileNotFoundError: issue='waiting_snapshot'
            else:
                if filename is not None and filename!=acquired['path']: raise ValueError('worker_snapshot_changed')
                source=choice['source']
                if source is not None:
                    targets=[a for a in source['assignments'] if (a['task_id'],a['dispatch_id'])==
                             (current['task_id'],current['dispatch_id'])]
                    if len(targets)>1: raise ValueError('missing_or_ambiguous_assignment')
                    starts=[b for b in source['boundaries'] if b['kind']=='task_started' and b['turn_id']==event['turn_id']]
                    if targets and len(starts)==1:
                        return collect_response(config,dict(event,hook_event_name='Stop',stop_hook_active=False),
                            attempts-attempt,delay,acquired['path'],observation)
                issue='waiting_source'
        if attempt+1<attempts: time.sleep(delay)
    return dict(status='waiting',issue=issue,operation_id=oid,worker_exit_verified=False,task_acceptance_evaluated=False)


def catchup_response(config,oid):
    """One saved original event after capture; followup Stop cannot stand in for it."""
    for path in sorted(response_inventory(config)):
        if not path.name.endswith('.waiting.json'): continue
        row=custody_json(path,config['project'],16384)
        if not isinstance(row,dict) or not isinstance(row.get('binding'),dict):
            raise ValueError('usage_response_waiting_changed')
        if row.get('binding',{}).get('operation_id')!=oid: continue
        event=row['binding']['event'];read_waiting(config,event,oid)
        try: source=read_session(config['project'],event['transcript_path'],event['session_id'])
        except FileNotFoundError: continue
        op=selected_operation(config,oid)
        targets=[a for a in source['assignments'] if (a['task_id'],a['dispatch_id'])==(op['task_id'],op['dispatch_id'])]
        if len(targets)!=1: continue
        starts=[b for b in source['boundaries'] if b['kind']=='task_started' and b['line']<targets[0]['line']]
        if starts and starts[-1]['turn_id']==event['turn_id']:
            return automatic_response(config,event,1,0,None)
    return None


def ignored_sessions(config):
    values = config.get('ignored_session_ids', [])
    if not isinstance(values, list) or len(values) > MAX_IGNORED_SESSIONS:
        raise ValueError('invalid_ignored_session_ids')
    try:
        for value in values: identifier(value)
    except ValueError:
        raise ValueError('invalid_ignored_session_ids') from None
    if len(set(values)) != len(values): raise ValueError('invalid_ignored_session_ids')
    return values


def measurement_config(config):
    # Routing has no measurement meaning. Keep the original six-field binding,
    # including every other key, for old receipts and recovery verification.
    return {key: value for key, value in config.items() if key != 'ignored_session_ids'}


def bounded_json(value):
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > 64: raise ValueError('hook_json_too_deep')
        if isinstance(item, dict): stack.extend((v, depth + 1) for v in item.values())
        elif isinstance(item, list): stack.extend((v, depth + 1) for v in item)
    reject_nonfinite(value)


def validate_collection(value):
    if (not isinstance(value, dict) or set(value) != {'role', 'actor_id', 'task_title'} or
            value.get('role') not in ROLE_IDS or not isinstance(value.get('task_title'), str) or
            not 1 <= len(value['task_title'].strip()) <= 200):
        raise ValueError('invalid_usage_collection')
    identifier(value['actor_id'])
    return value


def load_config(filename):
    if any(p.is_symlink() for p in (Path(filename).absolute(), *Path(filename).absolute().parents)):
        raise ValueError('hook_config_must_not_use_symlinks')
    path, raw, config = read_input(filename)
    bounded_json(config)
    if (not isinstance(config, dict) or set(config) - {'ignored_session_ids'} != {'version', 'project', 'ledger', 'directory', 'trace_db', 'coordinator'} or
            type(config['version']) is not int or config['version'] != 1):
        raise ValueError('invalid_completion_hook_config')
    ignored_sessions(config)
    if not isinstance(config['project'], str): raise ValueError('invalid_hook_project')
    project = Path(config['project'])
    if not project.is_absolute() or not project.is_dir() or project.resolve() != project:
        raise ValueError('hook_project_must_be_existing_absolute_directory')
    identifier(config['coordinator'])
    checked_private_path(path, project)
    for key in ('ledger', 'directory', 'trace_db'):
        if not isinstance(config[key], str) or not Path(config[key]).is_absolute():
            raise ValueError('hook_paths_must_be_absolute')
    for key in ('ledger', 'trace_db'):
        target = checked_private_path(config[key], project)
        if not target.is_file(): raise ValueError('hook_input_must_already_exist')
    checked_private_path(Path(config['directory'])/'probe.json', project)
    store = Store(config['trace_db'], readonly=True); store.close()
    return config


def event_input(payload):
    bounded_json(payload)
    if not isinstance(payload, dict) or payload.get('hook_event_name') != 'Stop':
        raise ValueError('only_stop_hook_supported')
    for key in ('session_id', 'turn_id'): identifier(payload.get(key))
    for key in ('cwd', 'transcript_path'):
        if not isinstance(payload.get(key), str) or not Path(payload[key]).is_absolute():
            raise ValueError('hook_source_path_unavailable')
    if type(payload.get('stop_hook_active')) is not bool:
        raise ValueError('hook_stop_state_unknown')
    # Never persist the assistant message or permission/model fields from stdin.
    return {key: payload[key] for key in ('session_id', 'turn_id', 'cwd', 'transcript_path')}


def select_operation(config, source):
    data = read_json(config['ledger'])
    bounded_json(data)
    if (not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1 or
            data.get('coordinator') != config['coordinator'] or not isinstance(data.get('operations'), dict) or
            not isinstance(data.get('requests'), dict)):
        raise ValueError('hook_ledger_scope_mismatch')
    assignments = {(a['task_id'], a['dispatch_id']) for a in source['assignments']}
    if len(data['operations']) > 1000 and any('usage_forward' in o.get('plan', {}) for o in data['operations'].values() if isinstance(o, dict)):
        raise ValueError('usage_forward_invalid_plan')
    operations = []
    for operation_id, operation in data['operations'].items():
        identifier(operation_id)
        if not isinstance(operation, dict) or not isinstance(operation.get('plan'), dict):
            raise ValueError('invalid_hook_ledger_operation')
        for key in ('task_id', 'dispatch_id', 'run_id'):
            if operation.get(key) is not None: identifier(operation[key])
        collection = operation['plan'].get('usage_collection')
        if collection is None or (operation.get('task_id'), operation.get('dispatch_id')) not in assignments:
            continue
        validate_collection(collection)
        if (operation['plan'].get('project') != config['project'] or operation['plan'].get('agent') != 'codex' or
                operation.get('state') not in {'bound', 'released'}):
            raise ValueError('hook_operation_not_confirmed')
        for key in ('task_id', 'dispatch_id', 'run_id'): identifier(operation.get(key))
        identifier(operation_id); identifier(operation['request_id'])
        if 'usage_forward' in operation['plan']:
            forward_authorization(config, operation['request_id'], operation_id, operation['plan'])
        operations.append((operation_id, operation))
    return operations


def turn_operations(config, source, turn_id):
    starts = [b['line'] for b in source['boundaries'] if b['kind'] == 'task_started' and b['turn_id'] == turn_id]
    if len(starts) != 1: return []
    start = starts[0]
    end = next((b['line'] for b in source['boundaries'] if b['line'] > start), source['lines'] + 1)
    pairs = {(a['task_id'], a['dispatch_id']) for a in source['assignments'] if start < a['line'] < end}
    return [(oid, op) for oid, op in select_operation(config, source)
            if (op['task_id'], op['dispatch_id']) in pairs or 'usage_forward' in op['plan']]


def source_binding(event, record):
    return dict(version=1, declared_path=event['transcript_path'],
                observed_path=record['source']['path'], session_id=record['session']['id'],
                measurement_key=record['dispatch_usage']['measurement_key'])


def saved_source_path(event, record):
    """Validate persisted names without resolving or opening the raw source."""
    binding = record.get('source_binding')
    if binding is None:
        if record['source']['path'] != event['transcript_path']:
            raise ValueError('usage_forward_receipt_mismatch')
    elif (binding != source_binding(event, record) or type(binding.get('version')) is not int or
          binding['session_id'] != event['session_id']):
        raise ValueError('usage_forward_receipt_mismatch')
    return record['source']['path']


def saved_record(config, event, operation_id, operation, record, *, worker_snapshot_evidence=None):
    """Source-free strict evidence check shared by recovery and source replay."""
    from trace_usage import validate_usage
    u = record['dispatch_usage']; validate_usage(u)
    if worker_snapshot_evidence is not None and u['version'] not in (5,6):
        raise ValueError('worker_receipt_downgrade')
    from trace_usage import validate_worker_metadata
    validate_worker_metadata(record,u)
    if u['version'] in (5,6):
        p=u['assignment_provenance']
        root=forward_owner(config,operation['request_id'],operation['plan']['usage_collection'],worker_response=True)
        if (worker_snapshot_evidence is None or worker_snapshot_evidence != u['worker_snapshot_evidence'] or
                root != p['root_actor_id'] or p['operation_id'] != operation_id or
                p['operation_binding'] != operation_binding(operation) or p['registered_actor_id'] != operation['plan']['usage_collection']['actor_id']):
            raise ValueError('worker_snapshot_custody_mismatch')
    if 'usage_forward' in operation['plan'] or u['version'] == 4:
        forward_authorization(config, operation['request_id'], operation_id, operation['plan'])
    c = operation['plan']['usage_collection']
    observed_path = saved_source_path(event, record)
    if (any(u[k] != operation[k] for k in ('request_id', 'task_id', 'dispatch_id')) or
            u['role'] != c['role'] or u['session_id'] != event['session_id'] or
            u['interval']['native_turn_id'] != event['turn_id'] or
            record['session']['id'] != event['session_id']):
        raise ValueError('usage_forward_receipt_mismatch')
    if u['version'] in (1,5):
        if u['scope'] != 'dispatch': raise ValueError('usage_forward_receipt_mismatch')
        b = record['binding']
        if any(b[k] != operation[k] for k in ('task_id', 'dispatch_id')) or b['line'] != u['interval']['assignment_line']:
            raise ValueError('usage_forward_receipt_mismatch')
    elif u['version'] in (4,6):
        from native_turn_record import validate_worker_followup_binding
        b = record['worker_followup_binding']; validate_worker_followup_binding(b)
        p = u['assignment_provenance']
        if (record.get('kind') != 'orca_codex_worker_followup' or record.get('assignment_provenance') != p or
                p['operation_id'] != operation_id or p['operation_binding'] != operation_binding(operation) or
                p['registered_actor_id'] != c['actor_id'] or p['source_path'] != observed_path or
                b['operation_id'] != operation_id or b['actor_id'] != c['actor_id'] or b['role'] != c['role'] or
                any(b[k] != operation[k] for k in ('request_id','task_id','dispatch_id','run_id')) or
                b['session_id'] != event['session_id'] or b['native_turn_id'] != event['turn_id'] or
                b['project'] != config['project'] or b['source_path'] != observed_path or
                b['messages'] != u['message_bindings'] or
                b['assignment'] != dict(line=p['assignment']['line'], sha256=p['message_sha256'])):
            raise ValueError('usage_forward_receipt_mismatch')
    else: raise ValueError('usage_forward_receipt_mismatch')
    return u


def original_anchor(config, operation_id, operation):
    from itertools import islice
    paths = list(islice(Path(config['directory']).glob('*.receipt.json'), 1001))
    if len(paths) > 1000: raise ValueError('usage_forward_invalid_plan')
    anchors = []
    for path in paths:
        row = read_json(private_file(path, config['project']))
        if row.get('operation_id') != operation_id: continue
        record = row.get('snapshot')
        if record is None and row.get('status') == 'collected':
            record = read_json(private_file(row['record_path'], config['project']))
        if not isinstance(record, dict) or record.get('dispatch_usage', {}).get('version') != 1: continue
        event = row['binding']['event']
        key = digest(dict(session=event['session_id'], turn=event['turn_id']))
        expected_path = str(Path(config['directory'])/(key+'.metadata.json'))
        if (path.name != key+'.receipt.json' or row.get('version') != 1 or
                row['binding']['config'] != measurement_config(config) or
                row.get('operation_binding') != operation_binding(operation) or
                row.get('record_path') != expected_path or digest(record) != row.get('record_sha256')):
            raise ValueError('usage_forward_receipt_mismatch')
        u = saved_record(config, event, operation_id, operation, record)
        if row.get('status') == 'collected':
            from trace_usage import event_id
            if row.get('event_id') != event_id(u['measurement_key']):
                raise ValueError('usage_forward_receipt_mismatch')
        elif row.get('status') != 'pending': raise ValueError('usage_forward_receipt_mismatch')
        metadata = private_file(expected_path, config['project'])
        if metadata.exists() and digest(read_json(metadata)) != row['record_sha256']:
            raise ValueError('hook_record_changed')
        anchors.append((event, record))
    if len(anchors) > 1: raise ValueError('usage_forward_receipt_mismatch')
    return anchors[0] if anchors else None


def forward_record(config, event, operation_id, operation, data):
    from native_record import _inspect_parsed_session
    from native_turn_record import collect_worker_followup
    c = operation['plan']['usage_collection']
    anchor = original_anchor(config, operation_id, operation)
    selected = None
    if anchor:
        selected = {k: anchor[1]['dispatch_usage']['interval'][k] for k in
                    ('native_turn_id','start_line','assignment_line','end_line')}
    else:
        targets = [a for a in data['assignments'] if (a['task_id'],a['dispatch_id']) ==
                   (operation['task_id'],operation['dispatch_id'])]
        if len(targets) != 1: raise ValueError('usage_forward_receipt_mismatch')
        target = targets[0]
        starts = [b for b in data['boundaries'] if b['kind'] == 'task_started' and b['line'] < target['line']]
        if starts:
            start = starts[-1]
            end = next((b for b in data['boundaries'] if b['line'] > start['line'] and
                        b['kind'] in ('task_complete','turn_aborted')), None)
            if end and end['kind'] == 'task_complete' and end['turn_id'] == start['turn_id']:
                selected = dict(native_turn_id=start['turn_id'], start_line=start['line'],
                                assignment_line=target['line'], end_line=end['line'])
    original = _inspect_parsed_session(data, operation['task_id'], operation['dispatch_id'],
                                      request_id=operation['request_id'], role=c['role'], selected_interval=selected)
    if anchor and any(anchor[0][k] != event[k] for k in ('session_id','transcript_path')):
        raise ValueError('usage_forward_receipt_mismatch')
    if anchor and saved_source_path(anchor[0], anchor[1]) != str(data['path']):
        raise ValueError('usage_forward_receipt_mismatch')
    if (original['dispatch_usage'].get('interval') or {}).get('native_turn_id') == event['turn_id']:
        original['source_binding'] = source_binding(event, original)
        return original
    if anchor is None: return None
    verify_saved_measurement(config, anchor[0], operation, anchor[1])
    starts = [b for b in data['boundaries'] if b['kind'] == 'task_started' and b['turn_id'] == event['turn_id']]
    if len(starts) != 1: return None
    start = starts[0]['line']
    terminal = next((b for b in data['boundaries'] if b['line'] > start), None)
    if terminal is None or terminal['kind'] != 'task_complete' or terminal['turn_id'] != event['turn_id']: return None
    messages = [dict(line=u['line'], sha256=u['content_sha256']) for u in data['user_lines']
                if start < u['line'] < terminal['line']]
    assignment = anchor[1]['binding']
    user = next(u for u in data['user_lines'] if u['line'] == assignment['line'])
    b = dict(schema_version=1, kind='worker_followup', scope='single_work', operation_id=operation_id,
             request_id=operation['request_id'], task_id=operation['task_id'], dispatch_id=operation['dispatch_id'],
             run_id=operation['run_id'], actor_id=c['actor_id'], role=c['role'], project=config['project'],
             source_path=str(data['path']), session_id=event['session_id'], native_turn_id=event['turn_id'],
             assignment=dict(line=assignment['line'], sha256=user['content_sha256']), messages=messages)
    usage = collect_worker_followup(data, b, operation)
    before = [v for v in data['contexts'] if v['line'] <= start]
    contexts = before[-1:] + [v for v in data['contexts'] if start < v['line'] < terminal['line']]
    record = _inspect_parsed_session(dict(data, contexts=contexts), operation['task_id'], operation['dispatch_id'],
                                    request_id=operation['request_id'], role=c['role'])
    record.update(kind='orca_codex_worker_followup', worker_followup_binding=b,
                  assignment_provenance=usage['assignment_provenance'], dispatch_usage=usage)
    for k in ('binding','usage','request_context','archived_project'): record.pop(k, None)
    record['source'].pop('assignment_end_exclusive', None)
    record['source_binding'] = source_binding(event, record)
    return record


def pin_operation(old, binding, operation_id, operation, receipt_path, project):
    if old and 'operation_binding' in old:
        if old['operation_id'] != operation_id or old['operation_binding'] != operation_binding(operation):
            raise ValueError('hook_operation_binding_changed')
        return old
    intent = dict(old or {}, version=1, binding=binding, status='pending', operation_id=operation_id,
                  operation_binding=operation_binding(operation), worker_exit_verified=False,
                  task_acceptance_evaluated=False)
    bounded_save(receipt_path, intent, project)
    return intent


def verify_saved_measurement(config, event, operation, saved, current=None, *, worker_snapshot_evidence=None):
    if worker_snapshot_evidence is not None or saved.get('dispatch_usage',{}).get('version') in (5,6) or 'accounting_source' in saved or 'worker_snapshot_evidence' in saved:
        return verify_response_measurement(config,event,operation,saved,worker_snapshot_evidence=worker_snapshot_evidence)
    collection = operation['plan']['usage_collection']
    observed_path = saved_source_path(event, saved)
    u = saved['dispatch_usage']
    if u.get('version') == 4:
        from native_turn_record import collect_worker_followup
        oid = saved['worker_followup_binding']['operation_id']
        saved_record(config, event, oid, operation, saved)
        anchor = original_anchor(config, oid, operation)
        if anchor is None: raise ValueError('usage_forward_anchor_missing')
        if any(anchor[0][k] != event[k] for k in ('session_id','transcript_path')):
            raise ValueError('usage_forward_receipt_mismatch')
        verify_saved_measurement(config, anchor[0], operation, anchor[1])
        data = read_session(config['project'], event['transcript_path'], event['session_id'])
        if str(data['path']) != observed_path:
            raise ValueError('usage_forward_receipt_mismatch')
        if collect_worker_followup(data, saved['worker_followup_binding'], operation) != u:
            raise ValueError('hook_measurement_changed')
        current = forward_record(config, event, oid, operation, data)
        if current is None or current['observed_contexts'] != saved['observed_contexts']:
            raise ValueError('hook_source_context_or_binding_changed')
        return
    if current is None:
        from trace_usage import validate_usage
        validate_usage(saved['dispatch_usage'])
        u = saved['dispatch_usage']
        if u['version'] != 1 or u['interval']['native_turn_id'] != event['turn_id']:
            raise ValueError('hook_measurement_changed')
        selected = {k: u['interval'][k] for k in
                    ('native_turn_id', 'start_line', 'assignment_line', 'end_line')}
        current = inspect_session(config['project'], event['transcript_path'], event['session_id'],
                                  operation['task_id'], operation['dispatch_id'],
                                  request_id=operation['request_id'], role=collection['role'], selected_interval=selected)
    if current['dispatch_usage'] != saved['dispatch_usage']:
        raise ValueError('hook_measurement_changed')
    interval = saved['dispatch_usage']['interval']
    def contexts(record):
        return [c for c in record['observed_contexts'] if interval['start_line'] < c['line'] < interval['end_line']]
    if (current['binding'] != saved['binding'] or current['session'] != saved['session'] or
            current['source']['path'] != saved['source']['path'] or contexts(current) != contexts(saved)):
        raise ValueError('hook_source_context_or_binding_changed')
    # A later turn may be appended legitimately. Compare the measured interval,
    # baseline/increments and its contexts, not the whole growing file's hash.


def collect(config, payload, attempts=5, delay=0.5, *, accounting_source=None, worker_snapshot=None):
    # Direct callers/recovery retain the existing API and create no observations.
    return _collect(config, payload, attempts, delay, accounting_source=accounting_source, worker_snapshot=worker_snapshot)


def observe(observation, method, *args, **kwargs):
    if observation is not None:
        try: getattr(observation, method)(*args, **kwargs)
        except Exception: pass  # Optional diagnostics must not change collection.


class Invocation:
    """Track classification phase even if optional persistence is unavailable."""
    def __init__(self):
        self.current = 'entry'
        self.journal = None

    def phase(self, phase):
        self.current = phase
        observe(self.journal, 'phase', phase)

    def bind_event(self, event): observe(self.journal, 'bind_event', event)
    def finish(self, **kwargs): observe(self.journal, 'finish', **kwargs)


def _collect(config, payload, attempts=5, delay=0.5, observation=None, *, accounting_source=None, worker_snapshot=None):
    if accounting_source is not None or worker_snapshot is not None:
        if accounting_source != 'token_usage_record': raise ValueError('invalid_accounting_source')
        event=event_input(payload)
        if Path(event['cwd']).resolve()!=Path(config['project']): return dict(status='ignored',reason='different_project')
        if event['session_id'] in ignored_sessions(config): return dict(status='ignored',reason='explicit_session_exclusion')
        # Explicit APIs keep their manual contract; selected operations require
        # the same acquired custody as installed automatic delivery.
        observe(observation, 'phase', 'source')
        automatic=automatic_response(config,event,attempts,delay,observation,worker_snapshot)
        if automatic is not None: return automatic
        return collect_response(config,payload,attempts,delay,worker_snapshot,observation)
    event = event_input(payload)
    observe(observation, 'bind_event', event)
    if Path(event['cwd']).resolve() != Path(config['project']):
        return dict(status='ignored', reason='different_project')
    if event['session_id'] in ignored_sessions(config):
        return dict(status='ignored', reason='explicit_session_exclusion')
    observe(observation, 'phase', 'source')
    automatic=automatic_response(config,event,attempts,delay,observation)
    if automatic is not None: return automatic
    project = Path(config['project'])
    # Ignore unregistered sessions without creating per-session files. A short
    # bounded grace period covers a Stop racing the managed launch receipt.
    for attempt in range(attempts):
        try:
            observe(observation, 'phase', 'source')
            source = read_session(project, event['transcript_path'], event['session_id'])
            observe(observation, 'phase', 'registration')
            automatic=automatic_response(config,event,attempts-attempt,delay,observation)
            if automatic is not None: return automatic
            registered=select_operation(config, source)
            if any('usage_response' in op['plan'] for _,op in registered):
                return automatic_response(config,event,attempts-attempt,delay,observation)
            if registered: break
        except ValueError as error:
            if str(error) != 'session_changed_during_read': raise
        if attempt + 1 < attempts: time.sleep(delay)
    else:
        return dict(status='ignored', reason='no_registered_dispatch')
    key = digest(dict(session=event['session_id'], turn=event['turn_id']))
    observe(observation, 'phase', 'collection')
    receipt_path = private_file(Path(config['directory'])/(key+'.receipt.json'), project)
    binding = dict(event=event, config=measurement_config(config))
    # Five bounded reads accommodate an async Stop handler arriving before the
    # source writer flushes task_complete. There is no native inbox polling.
    with locked(receipt_path.with_suffix('.lock'), project):
        old = None
        if receipt_path.exists():
            old = read_json(receipt_path)
            bounded_json(old)
            validate_response_receipt(old)
            if old.get('version') == 2: raise ValueError('explicit_accounting_source_required')
            if old['binding'] != binding: raise ValueError('hook_event_binding_conflict')
            if old['status'] == 'collected':
                record_path = private_file(old['record_path'], project)
                saved = read_json(record_path)
                if digest(saved) != old['record_sha256']:
                    raise ValueError('hook_record_changed')
                operation = next((o for oid, o in select_operation(config, source) if oid == old['operation_id']), None)
                if operation is None or operation_binding(operation) != old['operation_binding']:
                    raise ValueError('hook_operation_binding_changed')
                verify_saved_measurement(config, event, operation, saved)
                append_usage(config, record_path, operation['plan']['usage_collection'])
                return dict(old, replay=True)
        issue = 'unregistered_or_unclosed_turn'
        for attempt in range(attempts):
            try:
                source = read_session(project, event['transcript_path'], event['session_id'])
                operations = select_operation(config, source)
                candidates = turn_operations(config, source, event['turn_id'])
                if len(candidates) > 1: raise ValueError('ambiguous_hook_operation')
                if candidates:
                    old = pin_operation(old, binding, *candidates[0], receipt_path, project)
                matches = []
                for operation_id, operation in operations:
                    collection = operation['plan']['usage_collection']
                    selection = None
                    if old and isinstance(old.get('snapshot'), dict):
                        from trace_usage import validate_usage
                        saved_usage = old['snapshot'].get('dispatch_usage')
                        validate_usage(saved_usage)
                        if saved_usage['version'] not in (1, 4) or saved_usage['interval']['native_turn_id'] != event['turn_id']:
                            raise ValueError('hook_measurement_changed')
                        if saved_usage['version'] == 1:
                            selection = {k:saved_usage['interval'][k] for k in ('native_turn_id','start_line','assignment_line','end_line')}
                    if 'usage_forward' in operation['plan']:
                        record = forward_record(config, event, operation_id, operation, source)
                        if record is None:
                            issue = 'usage_forward_anchor_missing' if original_anchor(config, operation_id, operation) is None else 'unregistered_or_unclosed_turn'
                            continue
                    else:
                        record = inspect_session(project, event['transcript_path'], event['session_id'],
                                             operation['task_id'], operation['dispatch_id'],
                                             request_id=operation['request_id'], role=collection['role'], selected_interval=selection)
                    usage = record['dispatch_usage']
                    if (usage.get('interval') or {}).get('native_turn_id') == event['turn_id'] and usage['status'] == 'measured':
                        matches.append((operation_id, operation, record))
                if len(matches) > 1: raise ValueError('ambiguous_hook_operation')
                if matches:
                    operation_id, operation, record = matches[0]
                    old = pin_operation(old, binding, operation_id, operation, receipt_path, project)
                    collection = operation['plan']['usage_collection']
                    record_path = private_file(Path(config['directory'])/(key+'.metadata.json'), project)
                    if 'snapshot' in old:
                        if digest(old['snapshot']) != old['record_sha256']:
                            raise ValueError('hook_record_changed')
                        verify_saved_measurement(config, event, operation, old['snapshot'], record)
                    else:
                        if record_path.exists(): raise ValueError('hook_orphan_record_requires_review')
                        # Durable intent precedes both the snapshot file and DB
                        # append, so every partial-failure retry keeps its plan.
                        old = dict(old, snapshot=record, record_path=str(record_path), record_sha256=digest(record))
                        bounded_save(receipt_path, old, project)
                    if record_path.exists():
                        prior = read_json(record_path)
                        if digest(prior) != old['record_sha256']: raise ValueError('hook_record_changed')
                    else:
                        bounded_save(record_path, old['snapshot'], project)
                    imported = append_usage(config, record_path, collection)
                    receipt = dict(version=1, binding=binding, status='collected', operation_id=operation_id,
                                   event_id=imported['event_id'], record_path=str(record_path), operation_binding=operation_binding(operation),
                                   record_sha256=digest(read_json(record_path)), worker_exit_verified=False,
                                   task_acceptance_evaluated=False)
                    bounded_save(receipt_path, receipt, project)
                    return dict(receipt, replay=False)
            except ValueError as error:
                # Only a source-write race is automatically retried. Other bad
                # source identities, records and DB conflicts remain errors.
                if str(error) != 'session_changed_during_read': raise
                issue = str(error)
            if attempt + 1 < attempts: time.sleep(delay)
        receipt = dict(old or {}, version=1, binding=binding, status='pending', issue=issue,
                       worker_exit_verified=False, task_acceptance_evaluated=False)
        bounded_save(receipt_path, receipt, project)
        return receipt



def validate_response_receipt(row):
    """Discriminate receipt versions before a pending/collected shortcut."""
    from trace_usage import validate_snapshot_pin, validate_worker_metadata, validate_usage
    markers={'accounting_source','worker_snapshot_evidence'}
    snapshot=row.get('snapshot',{}) if isinstance(row,dict) else {}
    if not isinstance(row,dict): raise ValueError('invalid_response_receipt')
    new=type(row.get('version')) is int and row['version']==2
    if not new:
        if (markers & row.keys() or isinstance(snapshot,dict) and
                (markers & snapshot.keys() or snapshot.get('dispatch_usage',{}).get('version') in (5,6))):
            raise ValueError('worker_receipt_downgrade')
        return
    common=set('version binding status operation_id operation_binding accounting_source worker_snapshot_evidence worker_exit_verified task_acceptance_evaluated'.split())
    if (row.get('accounting_source')!='token_usage_record' or row.get('worker_exit_verified') is not False or
            row.get('task_acceptance_evaluated') is not False or not isinstance(row.get('binding'),dict) or
            set(row['binding'])!={'config','event'}): raise ValueError('invalid_response_receipt')
    pin=row.get('worker_snapshot_evidence'); validate_snapshot_pin(pin)
    if pin['operation_id']!=row.get('operation_id') or pin['operation_binding_sha256']!=digest(row.get('operation_binding')):
        raise ValueError('worker_snapshot_custody_mismatch')
    if row.get('status')=='pending':
        triple={'snapshot','record_path','record_sha256'} & row.keys()
        if triple and triple!={'snapshot','record_path','record_sha256'}: raise ValueError('incomplete_saved_import_intent')
        expected=common|triple|({'issue'} if 'issue' in row else set())
        if triple:
            validate_usage(snapshot.get('dispatch_usage')); validate_worker_metadata(snapshot,snapshot['dispatch_usage'])
            if snapshot['worker_snapshot_evidence']!=pin or digest(snapshot)!=row['record_sha256']:
                raise ValueError('worker_snapshot_custody_mismatch')
    elif row.get('status')=='collected': expected=common|{'event_id','record_path','record_sha256'}
    else: raise ValueError('invalid_response_receipt')
    if set(row)!=expected: raise ValueError('invalid_response_receipt')
    if 'record_path' in row:
        from trace_usage import canonical_path, evidence_hash
        canonical_path(row['record_path']); evidence_hash(row['record_sha256'])
        event=row['binding']['event']; identifier(event.get('session_id')); identifier(event.get('turn_id'))
        key=digest(dict(session=event['session_id'],turn=event['turn_id']))
        expected_path=str(Path(row['binding']['config']['directory'])/(key+'.metadata.json'))
        if row['record_path']!=expected_path: raise ValueError('recovery_record_path_mismatch')


def response_operation_evidence(config, source, oid, operation):
    root=forward_owner(config,operation['request_id'],operation['plan']['usage_collection'],worker_response=True)
    if 'usage_forward' in operation['plan']:
        forward_authorization(config,operation['request_id'],oid,operation['plan'])
    if 'usage_response' in operation['plan']:
        selected_operation(config,oid,operation)
        acquired_response(config,oid,operation)
    return dict(operation_id=oid,operation=operation,root_actor_id=root)


def fresh_response_pin(config, event, oid, operation, pin, *, manual=False):
    from native_record import worker_evidence
    if 'usage_response' in operation['plan']:
        if read_waiting(config,event,oid,operation) is None: raise ValueError('usage_response_waiting_missing')
        current=selected_operation(config,oid,operation)
        acquired=acquired_response(config,oid,current)
        if (pin['path']!=acquired['path'] or pin['sha256']!=acquired['sha256'] or
                pin['identity']!=acquired['identity'] or pin['bytes']!=acquired['bytes']):
            raise ValueError('usage_response_acquisition_changed')
    source=read_session(config['project'],event['transcript_path'],event['session_id'],accounting_source='token_usage_record')
    candidates=([item for item in select_operation(config,source) if
        (item[1]['task_id'],item[1]['dispatch_id'])==(operation['task_id'],operation['dispatch_id'])]
        if manual else turn_operations(config,source,event['turn_id']))
    if len(candidates)!=1 or candidates[0][0]!=oid or operation_binding(candidates[0][1])!=operation_binding(operation):
        raise ValueError('hook_operation_binding_changed')
    targets=[a for a in source['assignments'] if (a['task_id'],a['dispatch_id'])==(operation['task_id'],operation['dispatch_id'])]
    if len(targets)!=1: raise ValueError('missing_or_ambiguous_assignment')
    evidence=response_operation_evidence(config,source,oid,operation)
    current,_,_=worker_evidence(source,targets[0],evidence,pin['path'],operation['request_id'],operation['plan']['usage_collection']['role'])
    if current!=pin: raise ValueError('worker_snapshot_changed')
    return source,evidence


def response_anchor(config, oid, operation, pin):
    from itertools import islice
    paths=list(islice(Path(config['directory']).glob('*.receipt.json'),1001))
    if len(paths)>1000: raise ValueError('usage_forward_invalid_plan')
    anchors=[]
    for path in paths:
        row=read_json(private_file(path,config['project']))
        if row.get('operation_id')!=oid: continue
        validate_response_receipt(row)
        if row.get('version')!=2: continue
        record=row.get('snapshot')
        if row.get('status')=='collected': record=read_json(private_file(row['record_path'],config['project']))
        if not isinstance(record,dict) or record.get('dispatch_usage',{}).get('version')!=5: continue
        event=row['binding']['event']; key=digest(dict(session=event['session_id'],turn=event['turn_id']))
        expected=str(Path(config['directory'])/(key+'.metadata.json'))
        if (path.name!=key+'.receipt.json' or row['binding']['config']!=measurement_config(config) or
                row.get('operation_binding')!=operation_binding(operation) or row.get('worker_snapshot_evidence')!=pin or
                row.get('record_path')!=expected or row.get('record_sha256')!=digest(record)):
            raise ValueError('usage_forward_receipt_mismatch')
        metadata=private_file(expected,config['project'])
        if metadata.exists() and digest(read_json(metadata))!=row['record_sha256']: raise ValueError('hook_record_changed')
        u=saved_record(config,event,oid,operation,record,worker_snapshot_evidence=pin)
        if row['status']=='collected':
            from trace_usage import event_id
            if row['event_id']!=event_id(u['measurement_key']): raise ValueError('usage_forward_receipt_mismatch')
            if 'usage_response' in operation['plan']:
                store=Store(config['trace_db'],readonly=True)
                try: verify_collected_event(row,operation,u,store)
                finally: store.close()
        verify_saved_measurement(config,event,operation,record,worker_snapshot_evidence=pin)
        anchors.append((event,record))
    if len(anchors)>1: raise ValueError('usage_forward_receipt_mismatch')
    return anchors[0] if anchors else None


def response_record(config,event,oid,operation,source,evidence,pin):
    from native_record import _inspect_parsed_session
    target=next(a for a in source['assignments'] if (a['task_id'],a['dispatch_id'])==(operation['task_id'],operation['dispatch_id']))
    starts=[b for b in source['boundaries'] if b['kind']=='task_started' and b['line']<target['line']]
    if not starts: return None
    start=starts[-1]
    terminal=next((b for b in source['boundaries'] if b['line']>start['line']),None)
    args=dict(request_id=operation['request_id'],role=operation['plan']['usage_collection']['role'],
        accounting_source='token_usage_record',operation_evidence=evidence,worker_snapshot=pin['path'])
    if start['turn_id']==event['turn_id']:
        if terminal is None: return None
        if terminal['kind']!='task_complete' or terminal['turn_id']!=event['turn_id']:
            raise ValueError('native_turn_aborted_or_overlapping')
        args['selected_interval']=dict(native_turn_id=start['turn_id'],start_line=start['line'],assignment_line=target['line'],end_line=terminal['line'])
    else:
        if 'usage_forward' not in operation['plan']: return None
        anchor=response_anchor(config,oid,operation,pin)
        if anchor is None: return None
        if any(anchor[0][k]!=event[k] for k in ('session_id','transcript_path')): raise ValueError('usage_forward_receipt_mismatch')
        starts=[b for b in source['boundaries'] if b['kind']=='task_started' and b['turn_id']==event['turn_id']]
        if len(starts)!=1: return None
        start=starts[0]; terminal=next((b for b in source['boundaries'] if b['line']>start['line']),None)
        if terminal is None: return None
        if terminal['kind']!='task_complete' or terminal['turn_id']!=event['turn_id']: raise ValueError('native_turn_aborted_or_overlapping')
        user=next(u for u in source['user_lines'] if u['line']==target['line'])
        args['followup_binding']=dict(schema_version=1,kind='worker_followup',scope='single_work',operation_id=oid,
            request_id=operation['request_id'],task_id=operation['task_id'],dispatch_id=operation['dispatch_id'],
            run_id=operation['run_id'],actor_id=operation['plan']['usage_collection']['actor_id'],role=args['role'],
            project=config['project'],source_path=str(source['path']),session_id=event['session_id'],native_turn_id=event['turn_id'],
            assignment=dict(line=target['line'],sha256=user['content_sha256']),messages=[dict(line=u['line'],sha256=u['content_sha256'])
                for u in source['user_lines'] if start['line']<u['line']<terminal['line']])
    record=_inspect_parsed_session(source,operation['task_id'],operation['dispatch_id'],**args)
    if record['worker_snapshot_evidence']!=pin: raise ValueError('worker_snapshot_changed')
    record['source_binding']=source_binding(event,record)
    return record


def verify_response_measurement(config,event,operation,saved,*,worker_snapshot_evidence=None):
    pin=worker_snapshot_evidence
    if pin is None: raise ValueError('worker_snapshot_custody_mismatch')
    oid=pin['operation_id']; saved_record(config,event,oid,operation,saved,worker_snapshot_evidence=pin)
    source,evidence=fresh_response_pin(config,event,oid,operation,pin,manual=True)
    s=saved['source']
    if source['identity']!=s['identity'] or source['size']<s['bytes']: raise ValueError('hook_source_changed')
    # Reread only the saved prefix, with the same full-source upper bound.
    from native_record import _source_identity
    import os
    import stat
    before=_source_identity(source['path'])
    with os.fdopen(os.open(source['path'],os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW),'rb') as stream:
        info=os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or
                (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns)!=before):
            raise ValueError('hook_source_changed')
        raw=stream.read(s['bytes'])
    if before!=_source_identity(source['path']) or hashlib.sha256(raw).hexdigest()!=s['sha256']:
        raise ValueError('hook_source_changed')
    from native_record import _inspect_parsed_session
    u=saved['dispatch_usage']
    selection=(dict(followup_binding=saved['worker_followup_binding']) if u['version']==6 else
        dict(selected_interval={k:u['interval'][k] for k in ('native_turn_id','start_line','assignment_line','end_line')}))
    current=_inspect_parsed_session(source,operation['task_id'],operation['dispatch_id'],
        request_id=operation['request_id'],role=operation['plan']['usage_collection']['role'],
        accounting_source='token_usage_record',operation_evidence=evidence,worker_snapshot=pin['path'],**selection)
    if current is None or current['dispatch_usage']!=saved['dispatch_usage'] or current['session']!=saved['session']:
        raise ValueError('hook_measurement_changed')
    interval=saved['dispatch_usage']['interval']
    contexts=lambda r:[c for c in r['observed_contexts'] if interval['start_line']<c['line']<interval['end_line']]
    if contexts(current)!=contexts(saved): raise ValueError('hook_source_context_or_binding_changed')


def verify_response_anchor(config,event,operation,usage,pin):
    """Runtime Stop custody is separate from manual saved-measurement verification."""
    if usage['version']!=6: return
    anchor=response_anchor(config,pin['operation_id'],operation,pin)
    if anchor is None: raise ValueError('usage_forward_anchor_missing')
    if any(anchor[0][k]!=event[k] for k in ('session_id','transcript_path')):
        raise ValueError('usage_forward_receipt_mismatch')


def selected_stop_pin(config,event,oid,operation,source,filename):
    """Prove an original assignment or genuine anchor without publishing a pin."""
    from native_record import worker_evidence
    targets=[a for a in source['assignments'] if (a['task_id'],a['dispatch_id'])==(operation['task_id'],operation['dispatch_id'])]
    if not targets: return None
    if len(targets)!=1: raise ValueError('missing_or_ambiguous_assignment')
    evidence=response_operation_evidence(config,source,oid,operation)
    pin,_,_=worker_evidence(source,targets[0],evidence,filename,operation['request_id'],operation['plan']['usage_collection']['role'])
    original=[b for b in source['boundaries'] if b['kind']=='task_started' and b['line']<targets[0]['line']]
    if not original: raise ValueError('usage_response_source_conflict')
    if original[-1]['turn_id']!=event['turn_id'] and response_anchor(config,oid,operation,pin) is None:
        starts=[b for b in source['boundaries'] if b['kind']=='task_started' and b['turn_id']==event['turn_id']]
        closed=starts and next((b for b in source['boundaries'] if b['line']>starts[0]['line']),None)
        if closed: raise ValueError('usage_response_closed_unmatched')
        return None
    return pin


def collect_response(config,payload,attempts,delay,filename,observation):
    from native_record import worker_evidence
    event=event_input(payload); observe(observation,'bind_event',event)
    if Path(event['cwd']).resolve()!=Path(config['project']): return dict(status='ignored',reason='different_project')
    if event['session_id'] in ignored_sessions(config): return dict(status='ignored',reason='explicit_session_exclusion')
    source=read_session(config['project'],event['transcript_path'],event['session_id'],accounting_source='token_usage_record')
    candidates=turn_operations(config,source,event['turn_id'])
    if len(candidates)>1: raise ValueError('ambiguous_hook_operation')
    if not candidates: return dict(status='ignored',reason='no_registered_dispatch')
    oid,operation=candidates[0]; project=config['project']
    if 'usage_response' in operation['plan']:
        selected_operation(config,oid,operation)
        if read_waiting(config,event,oid,operation) is None: raise ValueError('usage_response_waiting_missing')
        acquired=acquired_response(config,oid,operation)
        if filename!=acquired['path']: raise ValueError('worker_snapshot_changed')
        if selected_stop_pin(config,event,oid,operation,source,filename) is None:
            return dict(status='waiting',issue='waiting_source',operation_id=oid,
                        worker_exit_verified=False,task_acceptance_evaluated=False)
    key=digest(dict(session=event['session_id'],turn=event['turn_id']))
    path=private_file(Path(config['directory'])/(key+'.receipt.json'),project)
    binding=dict(event=event,config=measurement_config(config))
    with locked(path.with_suffix('.lock'),project):
        old=read_json(path) if path.exists() else None
        if old:
            bounded_json(old); validate_response_receipt(old)
            if old.get('version')!=2 or old['binding']!=binding or old['operation_binding']!=operation_binding(operation):
                raise ValueError('hook_operation_binding_changed')
            pin=old['worker_snapshot_evidence']
            if filename is not None and filename!=pin['path']: raise ValueError('worker_snapshot_changed')
            source,evidence=fresh_response_pin(config,event,oid,operation,pin)
        else:
            evidence=response_operation_evidence(config,source,oid,operation)
            targets=[a for a in source['assignments'] if (a['task_id'],a['dispatch_id'])==(operation['task_id'],operation['dispatch_id'])]
            if len(targets)!=1: raise ValueError('missing_or_ambiguous_assignment')
            pin,_,_=worker_evidence(source,targets[0],evidence,filename,operation['request_id'],operation['plan']['usage_collection']['role'])
            old=dict(version=2,binding=binding,status='pending',operation_id=oid,operation_binding=operation_binding(operation),
                accounting_source='token_usage_record',worker_snapshot_evidence=pin,worker_exit_verified=False,task_acceptance_evaluated=False)
            # First durable write contains the whole pin, before metadata or DB effects.
            fresh_response_pin(config,event,oid,operation,pin)
            validate_response_receipt(old); bounded_save(path,old,project)
        if old['status']=='collected':
            saved=read_json(private_file(old['record_path'],project))
            if digest(saved)!=old['record_sha256']: raise ValueError('hook_record_changed')
            verify_response_anchor(config,event,operation,saved['dispatch_usage'],pin)
            verify_saved_measurement(config,event,operation,saved,worker_snapshot_evidence=pin)
            store=Store(config['trace_db'],readonly=True)
            try:
                store.db.execute('BEGIN')
                verify_collected_event(old,operation,saved['dispatch_usage'],store)
            finally: store.close()
            return dict(old,replay=True)
        for attempt in range(attempts):
            source,evidence=fresh_response_pin(config,event,oid,operation,pin)
            record=response_record(config,event,oid,operation,source,evidence,pin)
            if record is not None: break
            if attempt+1<attempts: time.sleep(delay)
        else:
            old=dict(old,issue='unregistered_or_unclosed_turn' if event['turn_id']==next(b['turn_id'] for b in source['boundaries'] if b['kind']=='task_started') else 'usage_forward_anchor_missing')
            validate_response_receipt(old); bounded_save(path,old,project); return old
        record_path=private_file(Path(config['directory'])/(key+'.metadata.json'),project)
        if 'snapshot' in old:
            if old['record_path']!=str(record_path): raise ValueError('hook_record_changed')
            verify_saved_measurement(config,event,operation,old['snapshot'],worker_snapshot_evidence=pin)
        else:
            if record_path.exists(): raise ValueError('hook_orphan_record_requires_review')
            old=dict(old,snapshot=record,record_path=str(record_path),record_sha256=digest(record))
            old.pop('issue',None); validate_response_receipt(old); bounded_save(path,old,project)
        if record_path.exists():
            if digest(read_json(record_path))!=old['record_sha256']: raise ValueError('hook_record_changed')
        else: bounded_save(record_path,old['snapshot'],project)
        # Recheck snapshot, source, registration, operation and config before import.
        verify_saved_measurement(config,event,operation,old['snapshot'],worker_snapshot_evidence=pin)
        imported=append_usage(config,record_path,operation['plan']['usage_collection'])
        result={k:v for k,v in old.items() if k not in ('snapshot','issue')}
        result.update(status='collected',event_id=imported['event_id'])
        validate_response_receipt(result); bounded_save(path,result,project)
        return dict(result,replay=False)


def operation_binding(operation):
    return {key:operation.get(key) for key in ('request_id', 'task_id', 'dispatch_id', 'run_id', 'plan')}


def verify_collected_event(row, operation, usage, store):
    """Verify an immutable collected receipt against its existing DB event."""
    from trace_store import stamp
    from trace_usage import event_id, validate_event, validate_store
    event=row['binding']['event']; collection=operation['plan']['usage_collection']
    if (usage['scope'] not in ('dispatch', 'worker_followup') or usage['request_id'] != operation['request_id'] or
            usage['role'] != collection['role'] or usage['task_id'] != operation['task_id'] or
            usage['dispatch_id'] != operation['dispatch_id'] or usage['session_id'] != event['session_id'] or
            usage['interval']['native_turn_id'] != event['turn_id'] or
            row.get('event_id') != event_id(usage['measurement_key'])):
        raise ValueError('recovery_usage_binding_mismatch')
    found=store.db.execute("SELECT body FROM records WHERE kind='event' AND id=?",(row['event_id'],)).fetchone()
    if not found: raise ValueError('usage_missing_from_database')
    expected=dict(id=row['event_id'],request_id=operation['request_id'],actor_id=collection['actor_id'],kind='usage',
                  source='trace.native-usage',source_id=usage['measurement_key'],completeness='partial',
                  time=stamp(usage['interval']['finished_at']),
                  detail=dict(version=1,task_title=collection['task_title'],usage=usage))
    actual=json.loads(found[0]);actual.pop('detail_sha256',None)
    if actual != expected: raise ValueError('usage_database_binding_or_value_mismatch')
    validate_event(actual)
    if usage['version'] in (4,5,6): validate_store(store,actual)


def append_usage(config, record_path, collection):
    if not Path(config['trace_db']).is_file(): raise ValueError('hook_trace_db_missing')
    store = Store(config['trace_db'])
    try: return import_usage(store, record_path, collection['actor_id'], collection['task_title'])
    finally: store.close()

def main(argv=None):
    parser = Parser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--print-hook', action='store_true', help='Print candidate definition only; never install or trust it')
    args = parser.parse_args(argv)
    observation = Invocation()
    try:
        if args.print_hook:
            load_config(args.config)
            command = shlex.join([sys.executable, str(Path(__file__).resolve()), '--config', str(Path(args.config).resolve())])
            print(json.dumps(dict(description='Collect registered Orca/Codex usage after Stop',
                                  hooks={'Stop':[dict(hooks=[dict(type='command',command=command,**{'async':True},timeout=30)])]}), indent=2))
            return 0
        # No destination is selected until all existing config validation passes.
        config = load_config(args.config)
        try: observation.journal = Observation(config)
        except Exception: pass
        observe(observation, 'phase', 'payload')
        raw = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(raw) > MAX_INPUT: raise ValueError('hook_input_oversized')
        from trace_observation import unique, invalid_number, finite_float
        payload = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_number, parse_float=finite_float)
        result = _collect(config, payload, observation=observation)
        observe(observation, 'finish', result=result)
        if result.get('reason') == 'explicit_session_exclusion':
            # Worker exclusion is unchanged. Coordinator accounting requires
            # a separate, matching local enrollment and never writes worker events.
            try:
                from turn_usage_store import on_stop
                on_stop(config, event_input(payload))
            except Exception:
                print(json.dumps({'systemMessage': 'Coordinator usage not saved. Check local turn usage sync.'}))
                return 0
        # Stop hook stdout is JSON, never a continuation or permission decision.
        if result['status'] in {'pending','waiting'}:
            print(json.dumps({'systemMessage': 'Usage collection pending: source turn is unregistered or not closed.'}))
        else: print('{}')
        return 0
    except (OSError, ValueError, KeyError, TypeError, RecursionError, sqlite3.Error) as error:
        observe(observation, 'finish', error=error)
        if args.print_hook:
            print('Hook definition failed: '+reason_code(error, observation.current),file=sys.stderr);return 2
        print(json.dumps({'systemMessage': 'Usage collection failed: ' + reason_code(error, observation.current)}))
        return 0  # telemetry failure must never block/continue the work turn


if __name__ == '__main__':
    raise SystemExit(main())
