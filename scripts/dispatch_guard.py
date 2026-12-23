#!/usr/bin/env python3
"""Reserve a bounded local Orca assignment before making one native call."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import shutil
import stat
import subprocess
import sys
import time
import unicodedata

from harness_policy import load as load_policy
from lifecycle_io import digest, exited, locked, now, orca, private_file, read_json, save
from native_record import identifier, unique_object, reject_constant
from startup import executable_for

ACTIVE = {'launching', 'unknown', 'not_started', 'bound'}
SHARED_READ = 'shared-read-v1'
MAX_ACCESS_SCOPES = 128
MAX_ACCESS_DEPTH = 128


def access_scopes(plan):
    """Interpret only an explicit versioned contract; legacy writes stay exclusive."""
    if 'access_mode' not in plan and 'reads' not in plan:
        return [], plan['writes']
    if plan.get('access_mode') != SHARED_READ or 'reads' not in plan:
        raise ValueError('explicit_shared_read_contract_required')
    for key in ('reads', 'writes'):
        items = plan.get(key)
        if (not isinstance(items, list) or len(items) > MAX_ACCESS_SCOPES or
                any(not isinstance(p, str) or not p.strip() or len(p) > 4096 or
                    any(ord(c) < 32 or ord(c) == 127 for c in p) for p in items)):
            raise ValueError('bounded_access_scope_list_required')
    return plan['reads'], plan['writes']


def normalize_access(project, plan, *, check_files=True):
    """Normalize new declarations using guard containment, without migrating legacy."""
    reads, writes = access_scopes(plan)
    if 'access_mode' not in plan: return {'writes': writes}
    result = {'access_mode': SHARED_READ}
    for key, items in (('reads', reads), ('writes', writes)):
        paths = []
        for name in items:
            path = project / name
            if '..' in path.parts:
                raise ValueError('access_scope_outside_project')
            if check_files:
                try:
                    scope_identity(str(path))
                    path = path.resolve()
                except (OSError, RuntimeError):
                    raise ValueError('invalid_access_scope') from None
            if not path.is_relative_to(project):
                raise ValueError('access_scope_outside_project')
            paths.append(str(path))
        result[key] = sorted(set(paths))
    return result


def scope_identity(name):
    """Observe one scope and bounded ancestors, never enumerate their children.

    Inode anchors recognize existing aliases; folded suffixes conservatively
    compare missing leaves on case/Unicode-insensitive filesystems too. Nothing
    is persisted or substituted into the caller's declared plan.
    """
    path = Path(name)
    if not path.is_absolute() or len(path.parts) > MAX_ACCESS_DEPTH or '..' in path.parts:
        raise ValueError('unsupported_access_scope_depth_or_path')
    anchors, suffix, kind = {}, (), 'missing'
    for index, current in enumerate((path, *path.parents)):
        try:
            info = current.lstat()
        except FileNotFoundError:
            info = None
        except OSError:
            raise ValueError('unverifiable_access_filesystem') from None
        if info is not None:
            if stat.S_ISLNK(info.st_mode): raise ValueError('invalid_access_scope')
            if (not (stat.S_ISDIR(info.st_mode) or (index == 0 and stat.S_ISREG(info.st_mode))) or
                    info.st_ino <= 0 or info.st_nlink < 1):
                raise ValueError('unsupported_access_filesystem')
            if index == 0:
                kind = 'directory' if stat.S_ISDIR(info.st_mode) else 'file'
            anchors.setdefault((info.st_dev, info.st_ino), []).append(suffix)
        suffix = (unicodedata.normalize('NFD', current.name.casefold()),) + suffix
    if not anchors: raise ValueError('unverifiable_access_filesystem')
    return dict(anchors=anchors, kind=kind)


def identity_overlap(a, b):
    for anchor in a['anchors'].keys() & b['anchors'].keys():
        for left in a['anchors'][anchor]:
            for right in b['anchors'][anchor]:
                if left[:len(right)] == right or right[:len(left)] == left:
                    return True
    # A directory may hide hardlinks or mount aliases, even to a single-link
    # file on another device. Without scanning children we cannot prove a
    # write comparison involving a directory disjoint. Read/read never calls us;
    # callers can declare explicit files for more precise mixed concurrency.
    return a['kind'] == 'directory' or b['kind'] == 'directory'


def access_conflict(a, b):
    """One prefix rule for Batch width/readiness and locked guard admission."""
    ar, aw = access_scopes(a); br, bw = access_scopes(b)
    shared = a.get('access_mode') == SHARED_READ or b.get('access_mode') == SHARED_READ
    if shared:
        # Bound legacy scopes too when comparing with the new mode; do not alter
        # their records or the legacy-only lexical behavior.
        for reads, writes in ((ar, aw), (br, bw)):
            access_scopes(dict(access_mode=SHARED_READ, reads=reads, writes=writes))
    observed = {}
    def identity(name):
        if name not in observed: observed[name] = scope_identity(name)
        return observed[name]
    for left, right in ((aw, bw + br), (ar, bw)):
        for x in left:
            for y in right:
                if Path(x).is_relative_to(Path(y)) or Path(y).is_relative_to(Path(x)):
                    return True
                if shared and identity_overlap(identity(x), identity(y)):
                    return True
    return False


class LimitReached(ValueError):
    pass


def denied_before_start(receipt, returncode):
    if (not isinstance(receipt, dict) or receipt.get('ok') is not False or
            type(returncode) is not int or returncode == 0 or
            set(receipt) - {'id', 'ok', 'error', '_meta'}):
        return False
    error = receipt.get('error')
    return isinstance(error, dict) and error.get('code') == 'runtime_access_denied'


def lineage(operations, operation_id):
    seen = set()
    while operation_id not in seen:
        seen.add(operation_id)
        previous = operations[operation_id]['plan'].get('previous')
        if not previous:
            return operation_id
        operation_id = previous
    raise ValueError('operation_lineage_cycle')


class Ledger:
    def __init__(self, directory, project, coordinator):
        identifier(coordinator)
        self.project = Path(project).resolve()
        try:
            self.path = private_file(Path(directory) / 'dispatches.json', self.project)
        except FileExistsError:
            # Concurrent first-use directory creation: revalidate the existing path.
            self.path = private_file(Path(directory) / 'dispatches.json', self.project)
        self.coordinator = coordinator

    def read(self):
        if not self.path.exists():
            return {'version': 1, 'coordinator': self.coordinator, 'requests': {}, 'operations': {}}
        data = read_json(self.path)
        if data.get('version') != 1 or data.get('coordinator') != self.coordinator:
            raise ValueError('delegation_ledger_scope_mismatch')
        return data

    def lock(self):
        return locked(self.path.with_suffix('.lock'), self.project)

    def write(self, data):
        save(self.path, data, self.project)

    def replan(self, request_id, revision_id, expected, proposed, approval_ref):
        """Explicit, quiescent compare-and-swap; never resets spent operations."""
        identifier(request_id); identifier(revision_id)
        if (type(expected) is not int or type(proposed) is not int or
                not 1 <= expected < proposed or not isinstance(approval_ref, str) or
                not approval_ref.strip() or len(approval_ref) > 4096):
            raise ValueError('invalid_limit_replan')
        intent = dict(request_id=request_id, revision_id=revision_id,
                      expected_max_dispatches=expected, proposed_max_dispatches=proposed,
                      approval_ref=approval_ref)
        with self.lock():
            data = self.read()
            revisions = data.get('limit_revisions', [])
            for previous in revisions:
                if previous['revision_id'] == revision_id:
                    if any(previous.get(k) != v for k, v in intent.items()):
                        raise ValueError('limit_replan_revision_conflict')
                    return dict(previous, replay=True)
            known = data['requests'].get(request_id)
            if not known or known['max_dispatches_per_request'] != expected:
                raise ValueError('limit_replan_stale_or_unknown_request')
            operations = [o for o in data['operations'].values() if o['request_id'] == request_id]
            if (any(o['state'] in ACTIVE for o in data['operations'].values()) or
                    not operations or any(o['state'] != 'released' for o in operations)):
                raise ValueError('limit_replan_requires_confirmed_quiescence')
            if proposed < len(operations):
                raise ValueError('limit_replan_below_spent_count')
            record = dict(intent, at=now(), coordinator=self.coordinator,
                          previous_limits=dict(known), spent_dispatches=len(operations),
                          operations_digest=digest(data['operations']))
            known['max_dispatches_per_request'] = proposed
            data.setdefault('limit_revisions', []).append(record)
            self.write(data)
            return dict(record, replay=False)

    def reserve(self, request_id, operation_id, plan, limits):
        identifier(request_id); identifier(operation_id)
        if set(limits) != {'max_active_workers', 'max_dispatches_per_request'} or any(type(v) is not int or v < 1 for v in limits.values()):
            raise ValueError('explicit_positive_delegation_limits_required')
        with self.lock():
            data = self.read()
            if 'usage_response' in plan:
                if 'usage_forward' not in plan: raise ValueError('usage_response_invalid_options')
                if limits['max_active_workers']!=1: raise ValueError('usage_response_concurrency_one_required')
                from completion_hook import forward_readiness
                forward_readiness(self,request_id,operation_id,plan,plan['usage_forward']['config_path'])
            known = data['requests'].get(request_id)
            if known and known != limits:
                raise ValueError('request_limits_changed_replan_explicitly')
            old = data['operations'].get(operation_id)
            if any(o['request_id'] == request_id and o['plan'].get('technical_launch') is not None
                   for o in data['operations'].values()) and plan.get('technical_launch') is None:
                raise ValueError('technical_design_launch_binding_required')
            if 'technical_launch' in plan:
                from development_design import guard_validate
                guard_validate(self,request_id,operation_id,plan,limits,
                               fresh=old is None or old['state'] == 'not_started',data=data)
            access = normalize_access(self.project, plan, check_files=False)
            if any(plan.get(k) != v for k, v in access.items()):
                raise ValueError('canonical_access_scopes_required')
            if 'access_mode' in plan:
                if (plan.get('action') != 'start' or plan.get('worktree') != 'current' or
                        plan.get('project') != str(self.project) or
                        plan.get('development_profile') is not None or plan.get('routing_choice') is not None):
                    raise ValueError('shared_read_unsupported_combination')
                # Existing reservations retain custody after path drift. Only a
                # genuinely new submission or proven not-started retry rechecks IO.
                if old is None or (old['state'] == 'not_started' and not old.get('stop_request')):
                    if normalize_access(self.project, plan) != access:
                        raise ValueError('access_scope_changed_before_launch')
            if plan.get('development_profile') is not None:
                from development_profiles import guard_admission
                guard_admission(self, request_id, operation_id, plan, limits, data['operations'],
                                before_start=old is None or old['state'] == 'not_started')
            if old:
                if old['request_id'] != request_id or old['plan'] != plan:
                    raise ValueError('operation_binding_conflict')
                if old.get('stop_request'):
                    return old, False
                if old['state'] == 'not_started':
                    if not denied_before_start(old.get('receipt'), old.get('returncode')):
                        old['state'] = 'unknown'
                        self.write(data)
                        return old, False
                    for key, current in data['operations'].items():
                        if (key != operation_id and current['state'] in ACTIVE and
                                (plan.get('access_mode') == SHARED_READ or current['plan'].get('access_mode') == SHARED_READ) and
                                access_conflict(plan, current['plan'])):
                            raise LimitReached('write_scope_owned_by_active_worker')
                    old['state'] = 'launching'
                    old['updated_at'] = now()
                    self.write(data)
                    return old, True
                return old, False
            active = [o for o in data['operations'].values() if o['state'] in ACTIVE]
            # Concurrent requests share a coordinator ledger. The strictest live
            # request's cap remains in force; a new request cannot raise it.
            cap = min([limits['max_active_workers']] + [data['requests'][o['request_id']]['max_active_workers'] for o in active])
            if len(active) >= cap:
                raise LimitReached('max_active_workers_reached')
            used = sum(o['request_id'] == request_id for o in data['operations'].values())
            if used >= limits['max_dispatches_per_request']:
                raise LimitReached('max_dispatches_per_request_reached')
            for dependency in plan['depends_on']:
                dep = data['operations'].get(dependency)
                if not dep or dep['state'] != 'released' or dep.get('outcome') != 'succeeded':
                    raise LimitReached('dependency_not_successfully_released')
            for current in active:
                if access_conflict(plan, current['plan']):
                    raise LimitReached('write_scope_owned_by_active_worker')
            if plan['action'] in ('followup', 'retry'):
                previous = data['operations'].get(plan['previous'])
                if not previous or previous['request_id'] != request_id or previous['state'] != 'released':
                    raise LimitReached('predecessor_exit_not_confirmed')
                if plan['action'] == 'retry' and previous.get('outcome') not in {'failed', 'cancelled', 'stopped'}:
                    raise ValueError('retry_requires_failed_or_cancelled_or_stopped_predecessor')
                if previous.get('dispatch_id') != plan['previous_dispatch']:
                    raise ValueError('predecessor_binding_changed')
                origin = lineage(data['operations'], plan['previous'])
                if any(o['state'] in ACTIVE and lineage(data['operations'], key) == origin
                       for key,o in data['operations'].items()):
                    raise LimitReached('predecessor_lineage_already_owned')
            data['requests'][request_id] = dict(limits)
            operation = dict(request_id=request_id, plan=plan, state='launching', created_at=now(), updated_at=now(),
                             task_id=None, dispatch_id=None, run_id=None, outcome=None, receipt=None)
            data['operations'][operation_id] = operation
            self.write(data)
            return operation, True

    def capture(self, operation_id, receipt, returncode):
        with self.lock():
            data = self.read(); operation = data['operations'][operation_id]
            if operation['state'] != 'launching':
                raise ValueError('operation_not_awaiting_receipt')
            operation.update(receipt=receipt, returncode=returncode, updated_at=now(), state='unknown')
            if denied_before_start(receipt, returncode):
                operation['state'] = 'not_started'
            else:
                binding = receipt_binding(receipt)
                if binding:
                    if (operation['plan']['action'] == 'retry' and
                            (binding['task_id'], binding['run_id']) !=
                            (operation['plan'].get('previous_task'), operation['plan'].get('previous_run'))):
                        self.write(data)
                        raise ValueError('retry_native_binding_mismatch')
                    if any(o is not operation and o.get('dispatch_id') == binding['dispatch_id'] for o in data['operations'].values()):
                        self.write(data)
                        raise ValueError('native_dispatch_already_accounted')
                    operation.update(binding, state='bound')
            self.write(data)
            return operation

    def refresh(self, operation_id, cli):
        operation=self.read()['operations'][operation_id]
        if 'usage_response' in operation['plan']:
            return refresh_response(self,operation_id,cli)
        with self.lock():
            data = self.read(); operation = data['operations'][operation_id]
            if operation['state'] == 'released':
                return operation
            if not operation.get('dispatch_id'):
                raise ValueError('unknown_start_requires_native_receipt_inspection')
            binding = (operation['task_id'], operation['dispatch_id'])
        snapshot = orca(cli, 'orchestration', 'worker-show', '--dispatch', binding[1], '--full')
        try:
            exited(snapshot, *binding)
        except ValueError as error:
            if str(error) != 'worker_exit_unconfirmed':
                raise
            # Approval waits, completed-but-live and unknown liveness retain a slot.
            return dict(operation, release='unconfirmed')
        with self.lock():
            data = self.read(); current = data['operations'][operation_id]
            if (current['task_id'], current['dispatch_id']) != binding:
                raise ValueError('operation_changed_during_refresh')
            current.update(state='released', outcome=snapshot['result']['worker']['state'],
                           exit_evidence={'observed_at': now(), 'dispatch_id': binding[1], 'exact_worker': True}, updated_at=now())
            self.write(data)
            return current

    def stop(self, operation_id, cli):
        """Cancel once; release only proven exit or proven pre-start denial."""
        identifier(operation_id)
        with self.lock():
            data = self.read(); operation = data['operations'][operation_id]
            if operation['plan']['project'] != str(self.project):
                raise ValueError('stop_project_mismatch')
            if operation['state'] == 'released':
                return dict(operation, replay=True)
            if (operation['state'] == 'not_started' and
                    all(operation.get(key) is None for key in ('task_id', 'dispatch_id', 'run_id')) and
                    denied_before_start(operation.get('receipt'), operation.get('returncode'))):
                # An exact pre-start access denial proves no native assignment
                # was made. Cancellation settles the reservation locally, while
                # retaining the original receipt and cumulative request budget.
                observed_at = now()
                operation.update(state='released', outcome='cancelled', updated_at=observed_at,
                                 stop_request={'state': 'not_started', 'requested_at': observed_at, 'native_call': False},
                                 cancellation_evidence={'kind': 'not_started_permission_denied', 'observed_at': observed_at})
                self.write(data)
                return dict(operation, replay=False)
            if not operation.get('dispatch_id') or not operation.get('task_id'):
                raise ValueError('unknown_start_requires_native_receipt_inspection')
            binding = (identifier(operation['task_id']), identifier(operation['dispatch_id']))
            replay = bool(operation.get('stop_request'))
        if not replay:
            # Native guarded stop decides custody/Keep open. Do not infer ownership
            # from a process name, or require proof of prior exit for cancellation.
            snapshot = orca(cli, 'orchestration', 'worker-show', '--dispatch', binding[1], '--full')
            result = snapshot.get('result') if isinstance(snapshot, dict) else None
            dispatch = result.get('dispatch') if isinstance(result, dict) else None
            worker = result.get('worker') if isinstance(result, dict) else None
            host = dispatch.get('hostScope') if isinstance(dispatch, dict) else None
            if (not all(isinstance(value, dict) for value in (result, dispatch, worker, host)) or
                    snapshot.get('ok') is not True or dispatch.get('id') != binding[1] or
                    dispatch.get('taskId') != binding[0] or worker.get('dispatchId') != binding[1] or
                    host.get('kind') != 'local'):
                raise ValueError('stop_worker_identity_mismatch')
            with self.lock():
                data = self.read(); operation = data['operations'][operation_id]
                if (operation['task_id'], operation['dispatch_id']) != binding:
                    raise ValueError('operation_changed_during_stop')
                if operation['state'] == 'released':
                    return dict(operation, replay=True)
                replay = bool(operation.get('stop_request'))
                if not replay:
                    operation['stop_request'] = {'state': 'pending', 'requested_at': now()}
                    self.write(data)
            if not replay:
                try:
                    receipt, code = invoke_stop(cli, self.project, binding[1])
                except (OSError, subprocess.TimeoutExpired):
                    receipt, code = {'error': {'code': 'stop_transport_outcome_unknown'}}, None
                with self.lock():
                    data = self.read(); operation = data['operations'][operation_id]
                    operation['stop_request'].update(state='responded' if code is not None else 'unknown',
                                                     receipt=receipt, returncode=code)
                    operation['updated_at'] = now()
                    self.write(data)
        try:
            operation = self.refresh(operation_id, cli)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            operation = dict(self.read()['operations'][operation_id], release='unconfirmed')
        return dict(operation, replay=replay)


def receipt_binding(receipt):
    if (not isinstance(receipt, dict) or receipt.get('ok') is not True or
            receipt.get('error') is not None or not isinstance(receipt.get('result'), dict)):
        return None
    result = receipt['result']
    # Known concise worker-start and reopened send receipts. Unknown shapes retain the slot.
    if not all(isinstance(result.get(k), str) for k in ('taskId', 'dispatchId', 'runId')):
        return None
    return {'task_id': identifier(result['taskId']), 'dispatch_id': identifier(result['dispatchId']),
            'run_id': identifier(result['runId'])}


def invoke(cli, plan, text):
    if plan['action'] == 'followup':
        args = ['orchestration', 'send', '--to', 'dispatch:' + plan['previous_dispatch'],
                '--subject', plan['subject'], '--body', text]
        stdin = None
    else:
        args = ['orchestration', 'worker-start', '--worktree', plan['worktree'], '--agent', plan['agent']]
        if plan['action'] == 'retry':
            args += ['--task', plan['previous_task'], '--retry-of', plan['previous_dispatch'], '--run', plan['previous_run']]
            stdin = None
        else:
            args += ['--spec-file', '-']
            stdin = text
        for key in ('model', 'effort'):
            if plan[key]: args += ['--' + key, plan[key]]
    result = subprocess.run([str(cli), *args, '--environment', 'local', '--json'], input=stdin,
                            cwd=plan['project'], capture_output=True, text=True, timeout=90)
    try:
        if len(result.stdout) > 8*1024*1024: raise ValueError('oversized_native_receipt')
        receipt = json.loads(result.stdout, object_pairs_hook=unique_object, parse_constant=reject_constant)
    except ValueError:
        receipt = {'error': {'code': 'unparseable_native_receipt'}}
    return receipt, result.returncode


def invoke_stop(cli, project, dispatch_id):
    result = subprocess.run([str(cli), 'orchestration', 'worker-stop', '--dispatch', dispatch_id,
                             '--environment', 'local', '--json'], cwd=project,
                            capture_output=True, text=True, timeout=30)
    try:
        if len(result.stdout) > 8 * 1024 * 1024:
            raise ValueError('oversized_stop_receipt')
        receipt = json.loads(result.stdout, object_pairs_hook=unique_object, parse_constant=reject_constant)
        if not isinstance(receipt, dict):
            raise ValueError('invalid_stop_receipt')
    except ValueError:
        receipt = {'error': {'code': 'unparseable_stop_receipt'}}
    return receipt, result.returncode


def response_stdout(command, project):
    """Finite raw native acquisition, including inherited pipes and owned children."""
    child=subprocess.Popen(command,cwd=project,stdout=subprocess.PIPE,stderr=subprocess.PIPE,start_new_session=True)
    output=bytearray();size=0;deadline=time.monotonic()+10
    try:
        with selectors.DefaultSelector() as selector:
            for stream in (child.stdout,child.stderr):
                os.set_blocking(stream.fileno(),False);selector.register(stream,selectors.EVENT_READ)
            while selector.get_map():
                remaining=deadline-time.monotonic()
                if remaining<=0: raise ValueError('usage_response_capture_timeout')
                for key,_ in selector.select(remaining):
                    raw=os.read(key.fd,65536)
                    if not raw: selector.unregister(key.fileobj);continue
                    size+=len(raw)
                    if size>8*1024*1024: raise ValueError('usage_response_capture_limit')
                    if key.fileobj is child.stdout: output.extend(raw)
        remaining=deadline-time.monotonic()
        if remaining<=0: raise ValueError('usage_response_capture_timeout')
        if child.wait(timeout=remaining)!=0: raise ValueError('usage_response_capture_failed')
        return bytes(output)
    finally:
        # This process group belongs solely to the acquisition, never the worker.
        try: os.killpg(child.pid,signal.SIGKILL)
        except ProcessLookupError: pass
        child.wait(timeout=2)
        child.stdout.close();child.stderr.close()


def acquire_response(ledger,oid,cli,*,retry=False):
    import completion_hook as hook
    from native_record import strict_worker_snapshot, _launch_profile
    op=ledger.read()['operations'][oid]
    if op.get('state') not in {'bound','released'} or not op.get('dispatch_id'):
        raise ValueError('usage_response_native_binding_unresolved')
    config=hook.forward_config(op['plan']['usage_forward']['config_path'])[0]
    hook.selected_operation(config,oid,op)
    base=hook.response_paths(config,oid,op)
    command=[response_cli(cli),'orchestration','worker-show','--dispatch',op['dispatch_id'],
             '--full','--environment','local','--json']
    binding=hook.acquisition_binding(config,oid,op)
    intent=dict(version=1,binding=binding,path=str(base)+'.raw.json',command=command)
    with locked(str(base)+'.acquisition.lock',ledger.project):
        if Path(str(base)+'.acquired.json').exists(): return hook.acquired_response(config,oid,op)
        intent_path=Path(str(base)+'.acquiring.json')
        raw_path=Path(intent['path'])
        had_intent=intent_path.exists()
        if intent_path.exists():
            prior=hook.custody_json(intent_path,ledger.project)
            if not isinstance(prior,dict) or type(prior.get('version')) is not int or prior!=intent:
                raise ValueError('usage_response_acquisition_changed')
        elif raw_path.exists(): raise ValueError('usage_response_orphan_without_intent')
        else: hook.immutable_json(intent_path,intent,ledger.project)
        if raw_path.exists() and (not had_intent or not Path(str(base)+'.attempt-1.json').exists()):
            raise ValueError('usage_response_orphan_without_intent')
        attempts=[Path(str(base)+'.attempt-'+str(n)+'.json') for n in (1,2)]
        used=sum(p.exists() for p in attempts)
        if used==1 and attempts[1].exists(): raise ValueError('usage_response_acquisition_changed')
        for n,p in enumerate(attempts[:used],1):
            prior=hook.custody_json(p,ledger.project)
            if (not isinstance(prior,dict) or type(prior.get('version')) is not int or type(prior.get('attempt')) is not int or
                    prior!=dict(version=1,intent=digest(intent),attempt=n)):
                raise ValueError('usage_response_acquisition_changed')
        if not raw_path.exists():
            if (not retry and used) or used>=2: raise ValueError('usage_response_capture_attempts_exhausted')
            hook.immutable_json(attempts[used],dict(version=1,intent=digest(intent),attempt=used+1),ledger.project)
            try:
                raw=response_stdout(command,str(ledger.project))
                # Validate shape before publishing; never turn a worker-start
                # receipt into worker-show data or repair interrupted raw bytes.
                from native_record import bounded_json_depth
                bounded_json_depth(raw)
                snapshot=json.loads(raw,object_pairs_hook=unique_object,parse_constant=reject_constant)
                validate_acquisition_snapshot(snapshot,op)
                hook.immutable_bytes(raw_path,raw,ledger.project)
            except (OSError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired,RecursionError) as error:
                hook.immutable_json(str(base)+'.outcome-'+str(used+1)+'.json',
                    dict(version=1,attempt=used+1,outcome='failed',issue=hook.reason_code(error,'collection')),ledger.project)
                raise
            hook.immutable_json(str(base)+'.outcome-'+str(used+1)+'.json',
                dict(version=1,attempt=used+1,outcome='captured'),ledger.project)
        raw,identity=strict_worker_snapshot(str(raw_path),ledger.project)
        snapshot=json.loads(raw,object_pairs_hook=unique_object,parse_constant=reject_constant)
        incarnation=validate_acquisition_snapshot(snapshot,op)
        target=dict(task_id=op['task_id'],dispatch_id=op['dispatch_id'],orca_session_id=incarnation.removeprefix('structured:'))
        _launch_profile(raw,str(raw_path),target,'requested')
        hook.selected_operation(config,oid,op)
        row=dict(version=1,binding=binding,command=command,path=str(raw_path),sha256=hashlib.sha256(raw).hexdigest(),
                 bytes=len(raw),identity=identity,incarnation=incarnation)
        hook.immutable_json(str(base)+'.acquired.json',row,ledger.project)
        return hook.acquired_response(config,oid,op)


def validate_acquisition_snapshot(snapshot,op):
    if not isinstance(snapshot,dict) or snapshot.get('ok') is not True or not isinstance(snapshot.get('result'),dict):
        raise ValueError('usage_response_native_identity_changed')
    result=snapshot['result'];dispatch=result.get('dispatch',{});worker=result.get('worker',{})
    observation=result.get('observation');host=dispatch.get('hostScope') if isinstance(dispatch,dict) else None
    options=worker.get('startOptions') if isinstance(worker,dict) else None
    launch=options.get('launch') if isinstance(options,dict) else None
    requested=launch.get('requested') if isinstance(launch,dict) else None
    if not all(isinstance(v,dict) for v in (dispatch,worker,observation,host,requested)):
        raise ValueError('usage_response_native_identity_changed')
    incarnation=dispatch.get('processIncarnation')
    if (dispatch.get('id')!=op['dispatch_id'] or dispatch.get('taskId')!=op['task_id'] or
            worker.get('dispatchId')!=op['dispatch_id'] or host.get('kind')!='local' or
            observation.get('exactWorker') is not True or
            not isinstance(incarnation,str) or not incarnation.startswith('structured:') or
            requested.get('agent')!='codex'):
        raise ValueError('usage_response_native_identity_changed')
    identifier(incarnation.removeprefix('structured:'))
    for obj in (dispatch,worker):
        if 'runId' in obj and obj['runId']!=op['run_id']: raise ValueError('usage_response_native_identity_changed')
    return incarnation


def response_readiness(ledger,oid,cli,*,retry=False):
    import completion_hook as hook
    op=ledger.read()['operations'][oid]
    try:
        config=hook.forward_config(op['plan']['usage_forward']['config_path'])[0]
        existed=Path(str(hook.response_paths(config,oid,op))+'.acquired.json').exists()
        acquire_response(ledger,oid,cli,retry=retry)
    except (OSError,ValueError,KeyError,TypeError,RecursionError,subprocess.TimeoutExpired,hook.sqlite3.Error):
        # Capture readiness cannot change native receipt/state, return code,
        # quota, exit evidence, or authorize another worker submission.
        return dict(op,usage_response_readiness='unavailable',usage_response_issue='usage_response_evidence_unavailable')
    if not existed:
        try: hook.catchup_response(config,oid)
        except (OSError,ValueError,KeyError,TypeError,RecursionError,hook.sqlite3.Error):
            return dict(op,usage_response_readiness='acquired',usage_response_issue='usage_response_catchup_unavailable')
    return dict(op,usage_response_readiness='acquired')


def response_cli(cli):
    value=str(cli)
    selected=shutil.which(value) if os.sep not in value else value
    if selected is None: raise ValueError('usage_response_cli_unavailable')
    return str(Path(selected).resolve(strict=True))


def refresh_response(ledger,oid,cli):
    import completion_hook as hook
    op=ledger.read()['operations'][oid]
    if not op.get('dispatch_id') or op.get('state') in {'unknown','not_started','launching'}:
        raise ValueError('unknown_start_requires_native_receipt_inspection')
    current=response_readiness(ledger,oid,cli,retry=True)
    if op['state']=='released': return current
    acquired=None
    command=[response_cli(cli),'orchestration','worker-show','--dispatch',op['dispatch_id'],
             '--full','--environment','local','--json']
    if current['usage_response_readiness']=='acquired':
        config=hook.forward_config(op['plan']['usage_forward']['config_path'])[0]
        acquired=hook.acquired_response(config,oid,op);command=acquired['command']
    # Acquisition may have captured a live worker. Exit still needs a fresh
    # official observation; it never replaces the acquired accounting snapshot.
    raw=response_stdout(command,str(ledger.project))
    from native_record import bounded_json_depth
    bounded_json_depth(raw)
    snapshot=json.loads(raw,object_pairs_hook=unique_object,parse_constant=reject_constant)
    incarnation=validate_acquisition_snapshot(snapshot,op)
    if acquired is not None and incarnation!=acquired['incarnation']:
        raise ValueError('usage_response_native_identity_changed')
    try: exited(snapshot,op['task_id'],op['dispatch_id'])
    except ValueError as error:
        if str(error)!='worker_exit_unconfirmed': raise
        return dict(current,release='unconfirmed')
    with ledger.lock():
        data=ledger.read();actual=data['operations'][oid]
        if hook.operation_binding(actual)!=hook.operation_binding(op): raise ValueError('operation_changed_during_refresh')
        if actual['state']!='released':
            actual.update(state='released',outcome=snapshot['result']['worker']['state'],updated_at=now(),
                exit_evidence=dict(observed_at=now(),dispatch_id=op['dispatch_id'],exact_worker=True))
            ledger.write(data)
    return dict(actual,**{k:v for k,v in current.items() if k.startswith('usage_response_')})


def launch(ledger, request_id, operation_id, plan, text, limits, cli, before_invoke=None, *, completion_hook_config=None):
    forward = 'usage_forward' in plan
    if 'usage_response' in plan and not forward: raise ValueError('usage_response_invalid_options')
    if forward:
        from completion_hook import forward_readiness
        if completion_hook_config is None: raise ValueError('usage_forward_invalid_options')
        forward_readiness(ledger, request_id, operation_id, plan, completion_hook_config)
    elif completion_hook_config is not None:
        raise ValueError('usage_forward_invalid_options')
    if 'usage_response' in plan: cli=response_cli(cli)
    brief = plan.get('dispatch_brief')
    if brief is not None:
        from dispatch_brief import revalidate, require
        context = brief.get('context', {})
        usage = plan.get('usage_collection', {})
        require(plan.get('action') == 'start' and plan.get('worktree') == 'current' and
                plan.get('agent') == 'codex' and context.get('project') == str(ledger.project) and
                context.get('consumer') == ledger.coordinator and context.get('request_id') == request_id and
                context.get('operation_id') == operation_id and context.get('role') == usage.get('role') and
                context.get('actor_id') == usage.get('actor_id') and bool(usage) and
                plan.get('spec_digest') == digest(text), 'brief_binding_mismatch')
        revalidate(brief, text)
    operation, fresh = ledger.reserve(request_id, operation_id, plan, limits)
    if not fresh:
        if 'usage_response' in plan and operation['state'] in {'bound','released'}:
            from completion_hook import forward_config, acquired_response
            config=forward_config(plan['usage_forward']['config_path'])[0]
            acquired_response(config,operation_id,operation)
        return dict(operation, replay=True)
    try:
        if before_invoke is not None:
            before_invoke()
        if brief is not None:
            revalidate(brief, text)
        if 'technical_launch' in plan:
            from development_design import guard_invoke
            with guard_invoke(ledger,request_id,operation_id,plan,limits):
                if forward: forward_readiness(ledger, request_id, operation_id, plan, completion_hook_config, reserved=True)
                receipt, code = invoke(cli, plan, text)
        elif forward:
            with ledger.lock():
                forward_readiness(ledger, request_id, operation_id, plan, completion_hook_config, reserved=True)
                receipt, code = invoke(cli, plan, text)
        else:
            receipt, code = invoke(cli, plan, text)
    except (OSError, subprocess.TimeoutExpired):
        receipt, code = {'error': {'code': 'transport_outcome_unknown'}}, None
    captured=ledger.capture(operation_id, receipt, code)
    if 'usage_response' in plan and captured['state']=='bound':
        captured=response_readiness(ledger,operation_id,cli)
    return dict(captured,replay=False)


def make_plan(args, ledger):
    brief_path = getattr(args, 'dispatch_brief', None)
    if brief_path is not None and (args.command != 'start' or args.worktree != 'current' or
                                  args.agent != 'codex' or getattr(args, 'routing_choice_file', None)):
        raise ValueError('brief_unsupported_combination')
    project = Path(args.project).resolve(strict=True)
    if not project.is_dir(): raise ValueError('project_not_directory')
    text = ''
    if args.command != 'retry':
        with Path(args.spec_file).open('rb') as stream: raw = stream.read(65537)
        if not raw.strip() or len(raw) > 65536: raise ValueError('spec_must_be_nonempty_at_most_64KiB')
        text = raw.decode('utf-8')
    mode = getattr(args, 'access_mode', None)
    reads = getattr(args, 'reads', None)
    if mode is not None or reads is not None:
        if mode != [SHARED_READ]: raise ValueError('explicit_shared_read_contract_required')
        if (args.command != 'start' or args.worktree != 'current' or
                getattr(args, 'development_state', None) or getattr(args, 'routing_choice_file', None)):
            raise ValueError('shared_read_unsupported_combination')
        access = normalize_access(project, dict(access_mode=SHARED_READ, reads=reads or [], writes=args.writes))
    else:
        writes = []
        for name in args.writes:
            p = (project / name).resolve()
            if not p.is_relative_to(project): raise ValueError('write_scope_outside_project')
            writes.append(str(p))
        access = dict(writes=sorted(set(writes)))
    if args.effort and not args.model: raise ValueError('effort_requires_explicit_model')
    if args.worktree in ('new-child','new-top-level'):
        raise ValueError('guard_requires_existing_worktree')
    plan = dict(action=args.command, project=str(project), worktree=args.worktree, agent=args.agent,
                model=args.model, effort=args.effort, spec_digest=digest(text), **access,
                depends_on=sorted(set(args.depends_on)), previous=None, subject=args.subject)
    usage_fields = tuple(getattr(args, key, None) for key in ('usage_role','usage_actor_id','usage_task_title'))
    if any(value is not None for value in usage_fields):
        from completion_hook import validate_collection
        collection = validate_collection(dict(zip(('role','actor_id','task_title'),usage_fields)))
        if args.agent != 'codex': raise ValueError('usage_hook_requires_codex')
        plan['usage_collection'] = collection
    if args.command in ('followup','retry'):
        old=ledger.read()['operations'].get(args.previous)
        if not old or not old.get('dispatch_id'): raise ValueError('predecessor_unknown')
        plan.update(previous=args.previous, previous_dispatch=old['dispatch_id'], previous_task=old['task_id'], previous_run=old['run_id'])
        if args.command == 'followup' and (args.model or args.effort):
            raise ValueError('followup_preserves_native_profile')
    development_state = getattr(args, 'development_state', None)
    development_stage = getattr(args, 'development_stage_id', None)
    if development_state is not None or development_stage is not None:
        if not development_state or not development_stage or getattr(args, 'routing_choice_file', None):
            raise ValueError('development_profile_requires_state_stage_and_no_routing_choice')
        from development_workflow import Controller
        state = read_json(private_file(development_state, project))
        c = Controller(project, args.request_id, ledger.coordinator, development_state, state['binding']['coordinator_actor'])
        state = c._read()
        if 'technical_design' in state:
            if (brief_path is not None or args.command != 'start' or args.worktree != 'current' or args.agent != 'codex' or
                    args.model is not None or args.effort is not None or getattr(args,'routing_choice_file',None)):
                raise ValueError('technical_design_guard_unsupported_combination')
            stage = next((x for x in state['stages'] if x['id'] == development_stage), None)
            if stage is None or stage.get('technical_launch') is None:
                raise ValueError('technical_design_launch_reservation_required')
            plan['technical_launch'] = stage['technical_launch']
            return forward_plan(args, ledger, plan), text
        reservation = state.get('execution_profiles', {}).get('reservations', {}).get(development_stage)
        if reservation is None:
            raise ValueError('frozen_development_profile_reservation_required')
        plan['development_profile'] = reservation
    if brief_path is not None:
        from dispatch_brief import prepare
        if 'usage_collection' not in plan:
            raise ValueError('brief_explicit_usage_required')
        usage = plan['usage_collection']
        prepared = prepare(str(brief_path), project=str(project), consumer=ledger.coordinator,
                           request_id=args.request_id, operation_id=args.operation_id,
                           role=usage['role'], actor_id=usage['actor_id'],
                           spec_file=str(Path(args.spec_file).absolute()))
        plan['dispatch_brief'] = prepared['binding']
        text = prepared['text']
        plan['spec_digest'] = digest(text)
    return forward_plan(args, ledger, plan), text


def forward_plan(args, ledger, plan):
    scope = getattr(args, 'usage_forward_scope', None)
    config = getattr(args, 'completion_hook_config', None)
    response = getattr(args, 'usage_accounting_source', None)
    if response is not None and (response!='token_usage_record' or scope!='operation' or config is None):
        raise ValueError('usage_response_invalid_options')
    if scope is None and config is None: return plan
    if scope != 'operation' or config is None: raise ValueError('usage_forward_invalid_options')
    from completion_hook import prepare_forward_collection, forward_readiness
    old = ledger.read()['operations'].get(args.operation_id)
    if response is not None:
        from completion_hook import forward_config, forward_owner
        current=forward_config(config)[0]
        selection=dict(version=1,accounting_source=response,root_actor_id=forward_owner(current,args.request_id,
            plan.get('usage_collection'),worker_response=True))
        plan=dict(plan,usage_response=selection)
    if old:
        if 'usage_forward' not in old['plan']: raise ValueError('usage_forward_new_operation_required')
        if ('usage_response' in old['plan']) != (response is not None): raise ValueError('usage_response_new_operation_required')
        plan = dict(plan, usage_forward=old['plan']['usage_forward'])
        forward_readiness(ledger, args.request_id, args.operation_id, plan, config)
        return plan
    return prepare_forward_collection(ledger, args.request_id, args.operation_id, plan, config)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if getattr(self, 'response_errors', False):
            self.exit(2, 'Delegation stopped: usage_response_invalid_arguments\n')
        if getattr(self, 'forward_errors', False):
            self.exit(2, 'Delegation stopped: usage_forward_invalid_arguments\n')
        if getattr(self, 'brief_errors', False):
            self.exit(2, 'Delegation stopped: brief_invalid_arguments\n')
        if getattr(self, 'access_errors', False):
            self.exit(2, 'Delegation stopped: access_invalid_arguments\n')
        if getattr(self, 'development_errors', False):
            self.exit(2, 'Delegation stopped: development_invalid_arguments\n')
        super().error(message)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    p=Parser(description=__doc__)
    p.response_errors=any(len(option)>2 and '--usage-accounting-source'.startswith(option) and
        not '--usage-forward-scope'.startswith(option)
        for option in (a.partition('=')[0] for a in argv))
    p.forward_errors = any(len(option)>2 and any(flag.startswith(option) for flag in
        ('--usage-forward-scope', '--completion-hook-config')) for option in (a.partition('=')[0] for a in argv))
    p.development_errors = any(len(option)>2 and any(flag.startswith(option) for flag in ('--development-state','--development-stage-id'))
                               for option in (a.partition('=')[0] for a in argv))
    # Argparse accepts unique long-option prefixes, including --prefix=value.
    # Ambiguous prefixes must also fail privately; bare -- keeps legacy behavior.
    p.brief_errors = any(len(option) > 2 and '--dispatch-brief'.startswith(option)
                         for option in (a.partition('=')[0] for a in argv))
    p.access_errors = any(len(option) > 2 and any(flag.startswith(option) for flag in ('--access-mode', '--reads'))
                          for option in (a.partition('=')[0] for a in argv))
    p.add_argument('--project',type=Path,required=True)
    p.add_argument('--directory',type=Path,required=True)
    p.add_argument('--config')
    p.add_argument('--orca-cli')
    sub=p.add_subparsers(dest='command',required=True)
    q=sub.add_parser('replan')
    q.add_argument('--request-id',required=True)
    q.add_argument('--revision-id',required=True)
    q.add_argument('--expected-max-dispatches',type=int,required=True)
    q.add_argument('--max-dispatches-per-request',type=int,required=True)
    q.add_argument('--approval-ref',required=True)
    for command in ('start','followup','retry'):
        q=sub.add_parser(command)
        for key in ('request-id','operation-id'):q.add_argument('--'+key,required=True)
        q.add_argument('--max-active-workers',type=int)
        q.add_argument('--max-dispatches-per-request',type=int)
        q.add_argument('--spec-file',required=command!='retry')
        q.add_argument('--dispatch-brief', type=Path)
        q.add_argument('--previous',required=command!='start')
        q.add_argument('--worktree',default='current')
        q.add_argument('--agent',default='codex')
        q.add_argument('--model');q.add_argument('--effort')
        q.add_argument('--development-state', type=Path)
        q.add_argument('--development-stage-id')
        q.add_argument('--usage-role');q.add_argument('--usage-actor-id');q.add_argument('--usage-task-title')
        q.add_argument('--usage-forward-scope', choices=['operation'])
        q.add_argument('--completion-hook-config')
        q.add_argument('--usage-accounting-source',choices=['token_usage_record'])
        q.add_argument('--routing-choice-file',type=Path)
        q.add_argument('--routing-revision',type=int)
        q.add_argument('--routing-proposal')
        q.add_argument('--routing-proposal-version',type=int)
        q.add_argument('--subject',default='Follow-up assignment')
        q.add_argument('--writes',action='append',default=[])
        q.add_argument('--access-mode', action='append', choices=[SHARED_READ])
        q.add_argument('--reads', action='append')
        q.add_argument('--depends-on',action='append',default=[])
    q=sub.add_parser('refresh');q.add_argument('--operation-id',required=True)
    q=sub.add_parser('stop');q.add_argument('--operation-id',required=True)
    sub.add_parser('status')
    for parser in sub.choices.values():
        parser.response_errors = p.response_errors
        parser.forward_errors = p.forward_errors
        parser.brief_errors = p.brief_errors
        parser.access_errors = p.access_errors
        parser.development_errors = p.development_errors
    args=p.parse_args(argv)
    try:
        if p.response_errors:
            if (args.command!='start' or args.worktree!='current' or args.agent!='codex' or args.model is not None or
                    args.effort is not None or args.dispatch_brief or args.access_mode or args.reads or
                    any(getattr(args,k,None) is not None for k in ('routing_choice_file','routing_revision','routing_proposal','routing_proposal_version')) or
                    args.usage_forward_scope!='operation' or not args.completion_hook_config or not args.usage_role or
                    not args.usage_actor_id or not args.usage_task_title):
                raise ValueError('usage_response_unsupported_combination')
        if p.development_errors:
            if not getattr(args,'development_state',None) or not getattr(args,'development_stage_id',None):
                raise ValueError('development_control_declaration_required')
        coordinator=os.environ.get('ORCA_AGENT_SESSION_ID')
        if not coordinator:raise ValueError('orca_coordinator_session_required')
        if p.development_errors:
            # Control declarations are read-only preflighted before creating a
            # ledger directory, reading specs, or consulting launch policy.
            control=Path(args.development_state)
            control_state=read_json(control)
            if isinstance(control_state,dict) and 'technical_design' in control_state:
                if not control.is_absolute() or str(control)!=str(control.resolve(strict=True)):
                    raise ValueError('development_canonical_control_path_required')
                if (args.command!='start' or args.worktree!='current' or args.agent!='codex' or args.model is not None or
                        args.effort is not None or args.dispatch_brief or args.access_mode or args.reads or args.routing_choice_file):
                    raise ValueError('technical_design_guard_unsupported_combination')
                from development_workflow import Controller
                c=Controller(args.project,args.request_id,coordinator,control,control_state['binding']['coordinator_actor'])
                control_state=c._read()
                if not any(x['id']==args.development_stage_id and x.get('technical_launch') is not None for x in control_state['stages']):
                    raise ValueError('technical_design_launch_reservation_required')
        ledger=Ledger(args.directory,args.project,coordinator)
        cli=args.orca_cli or executable_for('orca',os.environ)
        if args.command=='replan':
            result=ledger.replan(args.request_id,args.revision_id,args.expected_max_dispatches,
                                 args.max_dispatches_per_request,args.approval_ref)
            print(json.dumps(result,ensure_ascii=False))
            return 0
        if args.command=='status':
            data=ledger.read()
            print(json.dumps({'requests':data['requests'],'active':sum(o['state'] in ACTIVE for o in data['operations'].values()),
                              'operations':{k:{f:o.get(f) for f in ('request_id','state','task_id','dispatch_id','run_id','outcome')} for k,o in data['operations'].items()}}))
            return 0
        if args.command in ('refresh', 'stop'):
            op=getattr(ledger,args.command)(args.operation_id,cli)
        else:
            limits={k:getattr(args,k) for k in ('max_active_workers','max_dispatches_per_request') if getattr(args,k) is not None}
            policy=load_policy(args.project,args.config,limits=limits)
            remembered=ledger.read()['requests'].get(args.request_id,{})
            policy['limits']={k:(v if v is not None else remembered.get(k)) for k,v in policy['limits'].items()}
            plan,text=make_plan(args,ledger)
            choice_fields = (args.routing_choice_file, args.routing_revision, args.routing_proposal, args.routing_proposal_version)
            if any(value is not None for value in choice_fields):
                from routing_dispatch import launch_selected
                op=launch_selected(args,ledger,plan,text,policy['limits'],cli,launch)
            else:
                extra = dict(completion_hook_config=args.completion_hook_config) if p.forward_errors else {}
                op=launch(ledger,args.request_id,args.operation_id,plan,text,policy['limits'],cli,**extra)
        output={k:op.get(k) for k in ('state','task_id','dispatch_id','run_id','outcome','replay','release','cancellation_evidence')}
        if 'usage_response_readiness' in op:
            output.update({k:op[k] for k in ('usage_response_readiness','usage_response_issue') if k in op})
        print(json.dumps(output,ensure_ascii=False))
        if args.command != 'stop' and op.get('receipt') and not op.get('replay'):
            # Preserve native next/recovery instructions; no hidden retries.
            print(json.dumps(op['receipt'],ensure_ascii=False))
        if args.command == 'stop':
            if op.get('stop_request', {}).get('receipt'):
                print(json.dumps(op['stop_request']['receipt'], ensure_ascii=False))
            return 0 if op['state'] == 'released' else 2
        return 0 if op['state']=='released' or (op['state']=='bound' and op.get('returncode')==0) else 2
    except LimitReached as error:
        print('Delegation deferred: '+str(error),file=sys.stderr);return 3
    except (OSError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired) as error:
        if p.response_errors:
            code=str(error)
            if not isinstance(error,ValueError) or not re.fullmatch(r'usage_response_[a-z0-9_]{1,100}',code):
                code='usage_response_readiness_failed'
            print('Delegation stopped: '+code,file=sys.stderr);return 2
        if p.forward_errors:
            allowed = {'usage_forward_'+s for s in ('invalid_options','invalid_plan','new_operation_required',
                'unsupported_combination','config_changed','scope_mismatch','registration_missing',
                'owner_mismatch','custody_changed')}
            code = str(error) if isinstance(error, ValueError) and str(error) in allowed else 'usage_forward_readiness_failed'
            print('Delegation stopped: '+code,file=sys.stderr);return 2
        if p.development_errors:
            import re
            code=str(error)
            if not isinstance(error,ValueError) or not re.fullmatch('[a-z][a-z0-9_]{0,127}',code):
                code='development_invalid_or_unavailable_input'
            print('Delegation stopped: '+code,file=sys.stderr);return 2
        print('Delegation stopped: '+(str(error) if isinstance(error,ValueError) else type(error).__name__),file=sys.stderr);return 2


if __name__=='__main__':
    raise SystemExit(main())
