#!/usr/bin/env python3
"""Handle one delivered completion explicitly; no inbox, watcher, acceptance or launch."""
import argparse
import copy
import hashlib
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import stat
import sys
import re
import time

import completion_hook as hook
import completion_recovery as recovery
from dispatch_guard import ACTIVE, Ledger, lineage, normalize_access
from lifecycle_io import digest, exited, locked, now, orca, private_file, read_json, save
from native_record import identifier
from startup import executable_for
from trace_store import Store
from trace_usage import compatible_original


@contextmanager
def phase(attempt, name):
    row = dict(name=name, started_at=now())
    start = time.monotonic()
    try:
        yield
    finally:
        row.update(finished_at=now(), seconds=time.monotonic() - start)
        attempt['phases'].append(row)


def identity(snapshot, operation, expected_incarnation=None):
    hook.bounded_json(snapshot)
    if not isinstance(snapshot, dict) or snapshot.get('ok') is not True:
        raise ValueError('settle_invalid_snapshot')
    result = snapshot.get('result')
    if not isinstance(result, dict): raise ValueError('settle_invalid_snapshot')
    dispatch, worker, observation = (result.get(k) for k in ('dispatch', 'worker', 'observation'))
    if not all(isinstance(v, dict) for v in (dispatch, worker, observation)):
        raise ValueError('settle_invalid_snapshot')
    if (dispatch.get('id') != operation['dispatch_id'] or dispatch.get('taskId') != operation['task_id'] or
            dispatch.get('runId') != operation['run_id'] or worker.get('dispatchId') != operation['dispatch_id'] or
            not isinstance(dispatch.get('hostScope'), dict) or dispatch['hostScope'].get('kind') != 'local'):
        raise ValueError('settle_native_binding_mismatch')
    if expected_incarnation is not None:
        options = worker.get('startOptions', {})
        if not isinstance(options, dict):
            raise ValueError('settle_native_incarnation_mismatch')
        # Official worker settings and the older dispatch shape must agree.
        launches = [container['launch'] for container in (options, dispatch) if 'launch' in container]
        if not launches or any(not isinstance(value, dict) for value in launches):
            raise ValueError('settle_native_incarnation_mismatch')
        requested = launches[0].get('requested')
        if any(value.get('requested') != requested for value in launches[1:]):
            raise ValueError('settle_native_incarnation_mismatch')
        if (not isinstance(requested, dict) or not {'agent','model','effort'} <= set(requested) or dispatch.get('processIncarnation') != expected_incarnation or requested.get('agent') != 'codex' or
                requested.get('model') is not None or requested.get('effort') is not None):
            raise ValueError('settle_native_incarnation_mismatch')
    return dispatch, worker, observation


def stop_metadata(config, row):
    record = read_json(private_file(row['record_path'], config['project']))
    if row['version'] == 2 and digest(record) != row['record_sha256']:
        raise ValueError('hook_record_changed')
    return record


def verify_stop(config, key, operation_id, operation):
    row = recovery.receipt(config, key)
    recovery.bound(row, operation_id, operation)
    if row['status'] != 'collected': raise ValueError('settle_stop_not_collected')
    if 'usage_response' in operation['plan'] and row['version'] != 2:
        raise ValueError('worker_receipt_downgrade')
    store = Store(config['trace_db'], readonly=True)
    try:
        recovery.collected(config, key, row, operation, store)
    finally:
        store.close()
    if row['version'] == 2:
        # Recovery replays the usage and pin against the source. The metadata
        # binding is outside that usage, and only the original carries it.
        record = stop_metadata(config, row)
        usage = record['dispatch_usage']
        provenance = usage['assignment_provenance']
        if usage['version'] == 6:
            if 'binding' in record:
                raise ValueError('closeout_native_mismatch')
            anchor = hook.response_anchor(config, operation_id, operation, row['worker_snapshot_evidence'])
            if anchor is None:
                raise ValueError('usage_forward_anchor_missing')
            record = anchor[1]
        if (record.get('assignment_provenance') != provenance or
                digest(record.get('binding')) != digest(provenance['assignment'])):
            raise ValueError('closeout_native_mismatch')
    return row


def journal(path, binding):
    if not path.exists():
        return dict(version=1, binding=binding, release_intent=None, attempts=[], completed=None)
    value = read_json(path); hook.bounded_json(value)
    if (not isinstance(value, dict) or set(value) != {'version', 'binding', 'release_intent', 'attempts', 'completed'} or
            type(value['version']) is not int or value['version'] != 1 or value['binding'] != binding or
            not isinstance(value['attempts'], list) or len(value['attempts']) > 100):
        raise ValueError('settle_journal_binding_or_shape')
    intent = value['release_intent']
    if intent is not None and (not isinstance(intent, dict) or set(intent) != {'requested_at'} or
                               not isinstance(intent['requested_at'], str)):
        raise ValueError('settle_invalid_release_intent')
    done = value['completed']
    if done is not None and (not isinstance(done, dict) or done.get('status') != 'exited' or
                             done.get('operation_id') != binding['operation_id'] or
                             done.get('worker_exit_verified') is not True or
                             done.get('task_acceptance_evaluated') is not False):
        raise ValueError('settle_invalid_completed_record')
    return value


def settle(config, operation_id, key, directory, cli, release_settled=False, *, expected_incarnation=None):
    """At most two shows and one explicit release; a saved intent forbids resending."""
    identifier(operation_id)
    if os.environ.get('ORCA_AGENT_SESSION_ID') != config['coordinator']:
        raise ValueError('settle_coordinator_mismatch')
    ledger = Ledger(Path(config['ledger']).parent, config['project'], config['coordinator'])
    if str(ledger.path) != config['ledger']: raise ValueError('settle_ledger_path_mismatch')
    path = private_file(Path(directory) / (operation_id + '.settle.json'), config['project'])
    # Serialize with starts/followups, so the observed identity cannot be reopened
    # through this managed ledger during the release. No sleep or polling here.
    with locked(path.with_suffix('.lock'), config['project']), ledger.lock():
        data = ledger.read()
        catalog = recovery.catalog(config)
        if operation_id not in catalog or not catalog[operation_id]['ready']:
            raise ValueError('settle_operation_not_bound')
        operation = data['operations'][operation_id]
        attempt = dict(started_at=now(), phases=[])
        with phase(attempt, 'verify_saved_stop'):
            stop = verify_stop(config, key, operation_id, operation)
        if stop['version'] == 2:
            assignment = stop['worker_snapshot_evidence']['assignment']
            incarnation = 'structured:' + assignment['orca_session_id'].removeprefix('orca_session_id:')
            if expected_incarnation is not None and expected_incarnation != incarnation:
                raise ValueError('settle_native_incarnation_mismatch')
            expected_incarnation = incarnation
        binding = dict(config=config, operation_id=operation_id, receipt_key=key,
                       operation=hook.operation_binding(operation))
        if expected_incarnation is not None:
            binding['expected_incarnation'] = expected_incarnation
        state = journal(path, binding)
        if state['completed'] is not None:
            if expected_incarnation is not None:
                after = any(p['name'] == 'confirm_exact_exit' for p in state['completed']['attempt']['phases'])
                evidence = path.with_name(operation_id + ('.after.json' if after else '.before.json'))
                snapshot = read_json(evidence)
                identity(snapshot, operation, expected_incarnation)
                exited(snapshot, operation['task_id'], operation['dispatch_id'])
            return dict(state['completed'], replay=True, fresh_observation=False)
        if len(state['attempts']) >= 100: raise ValueError('settle_attempt_limit')

        def finish(status, **extra):
            attempt.update(status=status, finished_at=now(), **extra)
            state['attempts'].append(attempt)
            result = dict(operation_id=operation_id, status=status, replay=False, fresh_observation=True,
                          worker_exit_verified=status == 'exited', task_acceptance_evaluated=False,
                          next_action='verify_task_result' if status == 'exited' else 'inspect_and_follow_native_guidance',
                          attempt=attempt)
            if status == 'lineage_active': result['fresh_observation'] = False
            if status == 'exited': state['completed'] = result
            save(path, state, config['project'])
            return result

        try:
            origin = lineage(data['operations'], operation_id)
            if any(oid != operation_id and op['state'] in ACTIVE and
                   lineage(data['operations'], oid) == origin for oid, op in data['operations'].items()):
                return finish('lineage_active', fresh_native_observation=False)
            with phase(attempt, 'observe_worker'):
                snapshot = orca(cli, 'orchestration', 'worker-show', '--dispatch', operation['dispatch_id'], '--full')
                dispatch, worker, observation = identity(snapshot, operation, expected_incarnation)
                save(path.with_name(operation_id + '.before.json'), snapshot, config['project'])
                attempt['agent_wait_observation'] = ('unavailable' if 'agentWait' not in observation
                                                     else 'none' if observation['agentWait'] is None else 'waiting')
            try:
                exited(snapshot, operation['task_id'], operation['dispatch_id'])
            except ValueError as error:
                if str(error) != 'worker_exit_unconfirmed': raise
                if not release_settled: return finish('awaiting_exit')
                if state['release_intent'] is not None: return finish('release_already_requested')
                if (dispatch.get('status') not in {'completed', 'failed'} or
                        worker.get('state') not in {'succeeded', 'failed'} or worker.get('stage') != 'settled' or
                        observation.get('exactWorker') is not True or observation.get('agentWait') is not None):
                    return finish('not_releasable')
                with phase(attempt, 'verify_closed_source'):
                    if stop['version'] == 2:
                        # A follow-up also depends on its original Stop, which
                        # may have changed during the native observation.
                        if verify_stop(config, key, operation_id, operation) != stop:
                            raise ValueError('hook_record_changed')
                    else:
                        saved = read_json(stop['record_path'])
                        hook.verify_saved_measurement(config, stop['binding']['event'], operation, saved)
                # Write-ahead intent: a timeout/crash/unknown reply is not permission
                # to submit the mutation again, even after restarting this command.
                state['release_intent'] = dict(requested_at=now())
                save(path, state, config['project'])
                with phase(attempt, 'request_official_release'):
                    release = orca(cli, 'orchestration', 'worker-release', '--dispatch', operation['dispatch_id'], '--full')
                    save(path.with_name(operation_id + '.release.json'), release, config['project'])
                with phase(attempt, 'confirm_exact_exit'):
                    snapshot = orca(cli, 'orchestration', 'worker-show', '--dispatch', operation['dispatch_id'], '--full')
                    identity(snapshot, operation, expected_incarnation)
                    save(path.with_name(operation_id + '.after.json'), snapshot, config['project'])
                try:
                    exited(snapshot, operation['task_id'], operation['dispatch_id'])
                except ValueError as error:
                    if str(error) != 'worker_exit_unconfirmed': raise
                    return finish('awaiting_exit_after_release')
            with phase(attempt, 'record_exact_exit'):
                # Same checked snapshot, under the same ledger lock: avoid a third
                # query. Exact exit releases capacity; it never accepts the product.
                operation.update(state='released', outcome=snapshot['result']['worker']['state'],
                                 exit_evidence=dict(observed_at=now(), dispatch_id=operation['dispatch_id'], exact_worker=True),
                                 updated_at=now())
                ledger.write(data)
            return finish('exited')
        except (OSError, ValueError, KeyError, TypeError, RecursionError, sqlite3.Error, subprocess.TimeoutExpired) as error:
            finish('error', issue=recovery.issue(error))
            raise


def closeout_read(path, project, expected=None):
    """Pin bounded private JSON by descriptor and pathname, never follow links."""
    from native_record import unique_object, reject_constant
    path = Path(path)
    if not path.is_absolute() or str(path) != str(path.resolve()) or len(str(path)) > 4096:
        raise ValueError('closeout_invalid_path')
    private_file(path, project)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as stream:
        before = os.fstat(stream.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
                stat.S_IMODE(before.st_mode) != 0o600 or before.st_size > 65536):
            raise ValueError('closeout_invalid_file')
        raw = stream.read(65537)
        after = os.fstat(stream.fileno())
    fields = ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_ctime_ns')
    current = path.lstat()
    if len(raw) > 65536 or any(getattr(before, k) != getattr(s, k) for s in (after, current) for k in fields):
        raise ValueError('closeout_input_changed')
    sha = hashlib.sha256(raw).hexdigest()
    if expected is not None and sha != expected: raise ValueError('closeout_input_changed')
    value = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
    closeout_size(value)
    if not isinstance(value, dict): raise ValueError('closeout_object_required')
    return value, sha


def closeout_size(value, limit=65536):
    if len((json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n').encode()) > limit:
        raise ValueError('closeout_size_limit')
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if depth > 24: raise ValueError('closeout_depth_limit')
        if isinstance(item, dict): stack.extend((v, depth + 1) for v in item.values())
        elif isinstance(item, list): stack.extend((v, depth + 1) for v in item)


def closeout(config, operation_id, key, directory, cli, release_settled=False, *, closeout_input):
    """Explicit checked stage closeout; saved checkpoints are custody hints only."""
    import development_workflow as dw
    from development_entry import Entry
    from development_result import proof
    started = time.monotonic()

    def response(summary, *, saved_timing=False):
        result = copy.deepcopy(summary)
        # Persisted timing stays immutable; only this response measures the call.
        result['timing'].update(record_scope='saved_call' if saved_timing else 'current_call',
                                current_call_seconds=time.monotonic()-started)
        closeout_size(result, 4096)
        return result

    closeout_size(closeout_input)
    inp = copy.deepcopy(closeout_input)
    dw.exact(inp, 'version binding controller entry stage_id mode source stop_keys receipt result_report')
    if type(inp['version']) is not int or inp['version'] != 1 or inp['mode'] not in ('ordinary_required', 'technical'):
        raise ValueError('closeout_unsupported_mode')
    if not isinstance(inp['stop_keys'], list): raise ValueError('closeout_invalid_stop_keys')
    for value in (inp['source'], key, *inp['stop_keys']):
        if not isinstance(value, str) or not re.fullmatch('[a-f0-9]{64}', value): raise ValueError('closeout_invalid_hash')
    if (not isinstance(inp['stop_keys'], list) or not 1 <= len(inp['stop_keys']) <= 16 or
            len(set(inp['stop_keys'])) != len(inp['stop_keys']) or inp['stop_keys'][0] != key):
        raise ValueError('closeout_invalid_stop_keys')
    identifier(operation_id)
    if os.environ.get('ORCA_AGENT_SESSION_ID') != config['coordinator']: raise ValueError('settle_coordinator_mismatch')
    dw.exact(inp['binding'], 'project request_id coordinator coordinator_actor')
    if inp['binding']['project'] != config['project'] or inp['binding']['coordinator'] != config['coordinator']:
        raise ValueError('closeout_binding_mismatch')
    for name in ('controller', 'entry'):
        closeout_read(inp[name], config['project'])
    c = dw.Controller(state_path=inp['controller'], **inp['binding'])
    e = Entry(c, inp['entry'])
    receipt_ref = dw.exact(inp['receipt'], 'path sha256')
    receipt, receipt_hash = closeout_read(receipt_ref['path'], config['project'], receipt_ref['sha256'])
    if not isinstance(receipt.get('id'), str) or not 0 < len(receipt['id']) <= 200: raise ValueError('closeout_receipt_id')
    report = None
    if inp['mode'] == 'ordinary_required':
        ref = dw.exact(inp['result_report'], 'path sha256')
        report, _ = closeout_read(ref['path'], config['project'], ref['sha256'])
    elif inp['result_report'] is not None: raise ValueError('closeout_unsupported_mode')
    ledger = Ledger(Path(config['ledger']).parent, config['project'], config['coordinator'])
    if str(ledger.path) != config['ledger']: raise ValueError('settle_ledger_path_mismatch')
    path = private_file(Path(directory) / (operation_id + '.closeout.json'), config['project'])
    copied_report = path.with_name(operation_id + '.report.json')
    links = dict(controller=inp['controller'], entry_report=str(e.path.with_suffix('.report.json')),
                 journal=str(path), adopted_receipt=receipt_ref['path'])
    closeout_size(links, 1800)

    def evidence():
        with ledger.lock():
            data = ledger.read()
        catalog = recovery.catalog(config)
        if operation_id not in catalog or not catalog[operation_id]['ready']: raise ValueError('settle_operation_not_bound')
        op = data['operations'][operation_id]
        plan = op['plan']; collection = plan['usage_collection']
        if (op['request_id'] != c.binding['request_id'] or plan['project'] != config['project'] or
                plan.get('agent') != 'codex' or plan.get('action', 'start') != 'start' or
                plan.get('worktree', 'current') != 'current' or plan.get('previous') is not None or
                any(plan.get(k) is not None for k in ('model', 'effort', 'access', 'profile', 'routing', 'development_profile', 'routing_choice', 'dispatch_brief'))):
            raise ValueError('closeout_unsupported_plan')
        if 'access_mode' in plan or 'reads' in plan:
            if inp['mode'] != 'ordinary_required':
                raise ValueError('closeout_unsupported_plan')
            access = normalize_access(Path(config['project']), plan)
            if access != {k: plan.get(k) for k in ('access_mode', 'reads', 'writes')}:
                raise ValueError('closeout_noncanonical_access')
        # Required even for original-only v1 receipts without usage_forward.
        hook.forward_owner(config, op['request_id'], collection)
        rows = []; originals = []; records = []; measurements = set()
        for selected in inp['stop_keys']:
            row = verify_stop(config, selected, operation_id, op)
            record = stop_metadata(config, row)
            usage = hook.saved_record(config, row['binding']['event'], operation_id, op, record,
                                      worker_snapshot_evidence=row.get('worker_snapshot_evidence'))
            if usage['measurement_key'] in measurements: raise ValueError('closeout_duplicate_measurement')
            measurements.add(usage['measurement_key'])
            if usage['version'] in (1, 5): originals.append((row, record))
            records.append((record, usage))
            rows.append(dict(key=selected, receipt=digest(row), metadata=digest(record)))
        if len(originals) != 1 or originals[0][0] != recovery.receipt(config, key): raise ValueError('closeout_original_required')
        original = originals[0][1]; event = originals[0][0]['binding']['event']
        if original.get('provider') != 'codex' or original.get('environment') != 'orca': raise ValueError('closeout_original_required')
        anchor = original['dispatch_usage']
        binding = original['binding']
        handle = binding['orca_session_id'].removeprefix('orca_session_id:')
        intervals = []
        for record, usage in records:
            if usage['scope'] == 'worker_followup' and not compatible_original(anchor, usage):
                raise ValueError('closeout_incompatible_followup')
            if (record['session']['id'] != event['session_id'] or record['project'] != config['project'] or
                    hook.saved_source_path(event, record) != hook.saved_source_path(event, original)):
                raise ValueError('closeout_selected_source_mismatch')
            interval = usage['interval']; intervals.append((interval['start_line'],interval['end_line']))
        intervals.sort()
        if any(a[1] >= b[0] for a,b in zip(intervals,intervals[1:])): raise ValueError('closeout_overlapping_intervals')
        n = dict(client='orca', handle=handle, provider='codex', provider_session_id=event['session_id'],
                 task_id=op['task_id'], dispatch_id=op['dispatch_id'], guard_directory=str(ledger.path.parent),
                 guard_operation_id=operation_id, usage_actor_id=collection['actor_id'])
        if receipt.get('native') != n or receipt.get('source_tool') != 'orca.orchestration.worker-show':
            raise ValueError('closeout_native_mismatch')
        return op, rows, n

    with locked(path.with_suffix('.lock'), config['project']):
        preflight = dict(phases=[])
        with phase(preflight, 'helper_preflight'):
            op, rows, n = evidence()  # Before even writing a replay checkpoint.
        s = c._read(); admission = e._read()
        request = admission['request']
        if (admission['observation'] != 'before_controller' or admission['choice']['mode'] != 'workflow' or
                admission['native']['status'] != 'available' or admission['policy_acceptance'] is None or
                admission['policy_acceptance']['limits'] != s['policy'] or
                admission['policy_acceptance']['sha256'] != s['policy_source']['sha256'] or
                any(request[k] != s[k] for k in ('acceptance', 'files')) or
                any(k in request or k in s for k in ('plan', 'execution_profiles', 'verification_only'))):
            raise ValueError('closeout_entry_mismatch')
        if inp['mode'] == 'ordinary_required':
            if s.get('result_requirement') != 'required' or request.get('result_requirement') != 'required' or 'technical_design' in s:
                raise ValueError('closeout_unsupported_mode')
        elif (s.get('technical_design', {}).get('mode') != 'required' or
              request.get('technical_design') != s['technical_design'] or s.get('result_requirement') is not None):
            raise ValueError('closeout_unsupported_mode')
        stages = [x for x in s['stages'] if x['id'] == inp['stage_id']]
        if len(stages) != 1: raise ValueError('closeout_stage_mismatch')
        stage = stages[0]
        if receipt.get('binding') != c.binding or receipt.get('stage_id') != stage['id'] or stage['intent'] != dw.intent_for(n):
            raise ValueError('closeout_binding_mismatch')
        c._guard(n, stage['role'])
        if inp['mode'] == 'technical':
            from development_design import guard_validate
            guard_validate(ledger, op['request_id'], operation_id, op['plan'],
                           dict(max_active_workers=1,max_dispatches_per_request=s['policy']['max_dispatches']), fresh=False)
            launch = stage['technical_launch']
            if (launch['entry'] != str(e.path) or launch['controller'] != str(c.path) or
                    launch['entry_digest'] != digest({k:admission[k] for k in ('binding','controller','request','choice','policy_acceptance','observation')}) or
                    launch['selection_hash'] != digest(s['technical_design'])):
                raise ValueError('closeout_entry_mismatch')
        frozen = dict(config=digest(config), input=digest(inp), receipt=receipt_hash, operation=hook.operation_binding(op),
                      admission=digest({k:admission[k] for k in ('binding','controller','request','choice','policy_acceptance','observation')}),
                      intent=stage['intent'], selected=rows, incarnation='structured:' + n['handle'])
        state = read_json(path) if path.exists() else dict(version=1, binding=frozen, phase='prepared', attempts=[], summary=None,
            settlement_ref=str(path.with_name(operation_id+'.settle.json')), proof_digest=digest(proof(receipt,report)) if report is not None else None)
        dw.exact(state, 'version binding phase attempts summary settlement_ref proof_digest')
        if (type(state['version']) is not int or state['version'] != 1 or state['binding'] != frozen or
                state['settlement_ref'] != str(path.with_name(operation_id+'.settle.json')) or
                state['proof_digest'] != (digest(proof(receipt,report)) if report is not None else None)):
            raise ValueError('closeout_input_changed')
        if (state['phase'] not in ('prepared','settled','attached','completed','reported') or
                not isinstance(state['attempts'],list) or len(state['attempts']) > 100 or
                (state['summary'] is not None and not isinstance(state['summary'],dict))):
            raise ValueError('closeout_invalid_journal')
        closeout_size(state)
        done = s['receipts'].get(receipt['id'])
        if state['phase'] in ('completed','reported') and done is None: raise ValueError('closeout_custody_changed')
        if done is not None:
            if done != receipt or (report is not None and s.get('result_proofs', {}).get(receipt['id']) != proof(receipt, report)):
                raise ValueError('closeout_custody_changed')
        else:
            if s['stages'][-1]['id'] != stage['id'] or stage['result'] is not None: raise ValueError('closeout_custody_changed')
            if dw.snapshot(c.project, s['files']) != inp['source']: raise ValueError('closeout_source_changed')
            # Only state storage is projected; all admission and lock methods remain real.
            class Projected(dw.Controller):
                def _read(self): return copy.deepcopy(self.memory)
                def _save(self, value): self.memory = copy.deepcopy(value)
            p = Projected(state_path=c.path, **c.binding); p.memory = copy.deepcopy(s)
            if stage['native'] is None: p.attach(stage['id'], n)
            if report is None: p.complete(receipt)
            else: p._complete(receipt, report=report)

        def recheck():
            current_op, selected, native = evidence()
            if hook.operation_binding(current_op) != frozen['operation'] or selected != rows or native != n:
                raise ValueError('closeout_input_changed')
            if digest({k:e._read()[k] for k in ('binding','controller','request','choice','policy_acceptance','observation')}) != frozen['admission']:
                raise ValueError('closeout_entry_mismatch')
            closeout_read(receipt_ref['path'], config['project'], receipt_hash)
            if report is not None: closeout_read(inp['result_report']['path'], config['project'], inp['result_report']['sha256'])
            current = c._read()
            c._guard(n, stage['role'])
            if receipt['id'] not in current['receipts']:
                if current['stages'][-1]['id'] != stage['id']: raise ValueError('closeout_custody_changed')
                if dw.snapshot(c.project, current['files']) != inp['source']: raise ValueError('closeout_source_changed')
            elif (current['receipts'][receipt['id']] != receipt or
                  (report is not None and current.get('result_proofs',{}).get(receipt['id']) != proof(receipt,report))):
                raise ValueError('closeout_custody_changed')
            return current

        if done is not None and state['phase'] == 'reported':
            if state['summary'] is None: raise ValueError('closeout_invalid_journal')
            closeout_size(state['summary'],4096)
            return response(dict(state['summary'], status='historical', replay=True, fresh_observation=False),
                            saved_timing=True)
        if len(state['attempts']) >= 100: raise ValueError('closeout_attempt_limit')
        attempt = dict(started_at=now(), phases=preflight['phases'])
        state['attempts'].append(attempt)
        # Reserve one bounded phase record before any lifecycle/control mutation.
        closeout_size(dict(state, reserved='x'*8000))
        def checkpoint(name):
            state['phase'] = name
            closeout_size(state)
            save(path, state, config['project'])
        if not path.exists():
            closeout_size(state)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w') as stream:
                json.dump(state, stream, ensure_ascii=False, indent=2, allow_nan=False)
                stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
        else: checkpoint(state['phase'])
        settlement = None
        if done is None:
            with phase(attempt, 'settlement'):
                with locked(c.path.with_suffix('.lock'), c.project):
                    if digest(c._read()) != digest(s): raise ValueError('closeout_custody_changed')
                    recheck()
                    settlement = settle(config, operation_id, key, directory, cli, release_settled,
                                        expected_incarnation=frozen['incarnation'])
            if settlement['status'] != 'exited':
                checkpoint('prepared')
                return response(dict(version=1, input_digest=digest(inp), operation_id=operation_id, stage_id=stage['id'],
                            status='pending', settlement_status=settlement['status'], result_outcome=None,
                            controller_phase=s['phase'], workflow_complete=False, replay=settlement['replay'],
                            fresh_observation=settlement['fresh_observation'], links=links,
                            collection=dict(selected_count=len(rows), scope='selected_saved_stops', full_usage_complete=False),
                            timing=dict(helper_seconds=time.monotonic()-started, basis='transport_included', unmeasured=['provider','reconnect','approval','whole_task','savings'])))
            saved = read_json(path.with_name(operation_id + '.settle.json'))
            after = any(p['name'] == 'confirm_exact_exit' for p in saved['completed']['attempt']['phases'])
            snap = read_json(path.with_name(operation_id + ('.after.json' if after else '.before.json')))
            identity(snap, op, frozen['incarnation']); exited(snap, op['task_id'], op['dispatch_id'])
            if snap['result']['worker']['state'] != receipt['terminal']: raise ValueError('closeout_terminal_mismatch')
            checkpoint('settled')
            with phase(attempt, 'attach'):
                current = recheck()
                if receipt['id'] not in current['receipts']: c.attach(stage['id'], n)
            checkpoint('attached')
            with phase(attempt, 'complete'):
                current = recheck()
                if receipt['id'] not in current['receipts']:
                    if report is None: c.complete(receipt)
                    else:
                        if copied_report.exists():
                            if closeout_read(copied_report, config['project'])[0] != report: raise ValueError('closeout_input_changed')
                        else: save(copied_report, report, config['project'])
                        c.complete_report(receipt, result_report=copied_report)
            checkpoint('completed')
        with phase(attempt, 'entry_report'):
            recheck()
            output = e.report()
        current = c._read()
        passed = (receipt['terminal'] == 'succeeded' and receipt['result']['outcome'] == 'pass' and
                  (inp['mode'] != 'technical' or c._td_pass(receipt['result'])) and current['phase'] != 'cancelled')
        summary = dict(version=1, input_digest=digest(inp), operation_id=operation_id, stage_id=stage['id'],
                       status='completed' if passed else 'nonpass',
                       settlement_status='exited', result_outcome=receipt['result']['outcome'], controller_phase=current['phase'],
                       workflow_complete=output['workflow_complete'], replay=done is not None or bool(settlement and settlement['replay']),
                       fresh_observation=bool(settlement and settlement['fresh_observation']), links=links,
                       collection=dict(selected_count=len(rows), scope='selected_saved_stops', full_usage_complete=False),
                       timing=dict(helper_seconds=time.monotonic()-started, basis='transport_included',
                                   phases=[dict(name=p['name'],seconds=p['seconds']) for p in attempt['phases']],
                                   unmeasured=['provider','reconnect','approval','whole_task','savings']))
        closeout_size(summary, 4096)
        state['summary'] = summary; checkpoint('reported')
        return response(dict(summary, status='historical', fresh_observation=False) if done is not None else summary)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    opted = any(a.startswith('--closeout') for a in argv)
    class PrivateParser(argparse.ArgumentParser):
        def error(self, message): raise ValueError('closeout_invalid_arguments')
    parser = PrivateParser(description=__doc__, allow_abbrev=False) if opted else argparse.ArgumentParser(description=__doc__)
    for key in ('config', 'operation-id', 'receipt-key', 'directory'):
        parser.add_argument('--' + key, required=True)
    parser.add_argument('--orca-cli')
    if opted: parser.add_argument('--closeout-input', required=True)
    parser.add_argument('--release-settled', action='store_true', help='Request official early release once after fresh closed-source validation')
    try:
        if opted:
            flags = [a.split('=',1)[0] for a in argv if a.startswith('--')]
            if len(flags) != len(set(flags)): raise ValueError('closeout_invalid_arguments')
        args = parser.parse_args(argv)
        config = hook.load_config(args.config)
        options = dict(closeout_input=closeout_read(args.closeout_input, config['project'])[0]) if opted else {}
        result = (closeout if opted else settle)(config, args.operation_id, args.receipt_key, args.directory,
                        args.orca_cli or executable_for('orca', os.environ), args.release_settled, **options)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        if opted:
            recorded = read_json(result['links']['journal'])['summary']['status'] if result['status'] == 'historical' else result['status']
            return 0 if recorded == 'completed' else 1
        return 0 if result['status'] == 'exited' else 1
    except (OSError, ValueError, KeyError, TypeError, RecursionError, sqlite3.Error, subprocess.TimeoutExpired) as error:
        print(json.dumps(dict(status='error', issue='closeout_invalid_arguments' if str(error) == 'closeout_invalid_arguments' else 'closeout_failed' if opted else recovery.issue(error))))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
