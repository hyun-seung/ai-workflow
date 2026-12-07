#!/usr/bin/env python3
"""Explicit finite source recovery; never synthesize Stop delivery."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from completion_hook import (bounded_json, load_config, operation_binding,
                             validate_collection, verify_saved_measurement)
from finish_worker import finish
from lifecycle_io import locked, private_file, read_json, save, now, orca, exited
from native_record import identifier, inspect_session, read_session, _SelectedSource, _inspect_parsed_session, launch_requested
from native_turn_record import inspect_turn, _inspect_parsed_turn, load_binding, validate_binding, validate_worker_followup_binding, collect_worker_followup
from trace_store import Store
from trace_usage import import_usage


def shape(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys.split()):
        raise ValueError('invalid_manifest_shape')


def path(value):
    if not isinstance(value, str) or not Path(value).is_absolute() or str(Path(value).resolve()) != value:
        raise ValueError('canonical_absolute_path_required')
    return Path(value)


def load_manifest(filename):
    p, raw, m = load_binding(filename)
    bounded_json(m)
    shape(m, 'schema_version id hook_config request_id coordinator_id coordinator_turns worker_sources')
    if type(m['schema_version']) is not int or m['schema_version'] not in (1, 2):
        raise ValueError('invalid_manifest_version')
    v2 = m['schema_version'] == 2
    for k in ('id', 'request_id', 'coordinator_id'): identifier(m[k])
    path(m['hook_config'])
    if any(not isinstance(m[k], list) for k in ('coordinator_turns', 'worker_sources')):
        raise ValueError('invalid_manifest_items')
    if not 1 <= len(m['coordinator_turns']) + len(m['worker_sources']) <= 100:
        raise ValueError('manifest_item_limit')
    if v2 and (len(m['coordinator_turns']) != 1 or m['worker_sources']):
        raise ValueError('selected_source_invalid')
    seen = set()
    for t in m['coordinator_turns']:
        shape(t, 'session_file session_id binding_file task_title' + (' source_selection review_file' if v2 else ''))
        if v2:
            from native_record import validate_source_selection
            validate_source_selection(t['source_selection']); path(t['review_file'])
        path(t['session_file']); path(t['binding_file']); identifier(t['session_id'])
        if not isinstance(t['task_title'], str) or not 1 <= len(t['task_title'].strip()) <= 200:
            raise ValueError('invalid_task_title')
        key = ('turn', t['binding_file'])
        if key in seen: raise ValueError('duplicate_manifest_item')
        seen.add(key)
    for w in m['worker_sources']:
        shape(w, 'operation_id session_file session_id expected' + (' selection_file' if 'selection_file' in w else ''))
        if 'selection_file' in w: path(w['selection_file'])
        identifier(w['operation_id']); identifier(w['session_id']); path(w['session_file'])
        shape(w['expected'], 'model effort reviewer')
        if any(not isinstance(v, str) or not v.strip() or len(v) > 200 for v in w['expected'].values()):
            raise ValueError('invalid_expected_profile')
        key = ('worker', w['operation_id'], w.get('selection_file'))
        if key in seen: raise ValueError('duplicate_manifest_item')
        seen.add(key)
    return p, raw, m


def stable_record(destination, current, project, worker=None, *, compact=False):
    """Retain original bytes, but only after validating today's source."""
    if compact:
        from coordinator_collection_flow import canonical
        from draft_coordinator_binding import worker_path
        encoded = canonical(current)
        if len(encoded) > 8388608:
            raise ValueError('selected_source_limit')
        if destination.exists(): worker_path(str(destination), project)
    if destination.exists():
        saved = read_json(destination)
        if worker:
            config, entry, operation = worker
            verify_saved_measurement(config, dict(transcript_path=entry['session_file'],
                session_id=entry['session_id']), operation, saved, current)
            if current['verification'] != saved['verification']:
                raise ValueError('worker_profile_changed')
        else:
            for k in ('turn_binding', 'turn_usage', 'session', 'binding_source', 'recovery_contexts'):
                if saved[k] != current[k]: raise ValueError('coordinator_measurement_changed')
            if saved['source']['path'] != current['source']['path']:
                raise ValueError('coordinator_source_changed')
            if saved.get('source_selection') != current.get('source_selection'):
                raise ValueError('selected_review_changed')
        return saved
    if compact:
        from coordinator_collection_flow import write_exact
        write_exact(destination, encoded, project, max_bytes=8388608)
    else:
        save(destination, current, project)
    return current


def validate_native(snapshot, operation):
    """Verify installed worker-show identity without assuming worker.runId exists."""
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get('result'), dict):
        raise ValueError('invalid_native_worker_snapshot')
    result = snapshot['result']
    dispatch, worker = result.get('dispatch'), result.get('worker')
    if not isinstance(dispatch, dict) or not isinstance(worker, dict):
        raise ValueError('invalid_native_worker_identity')
    host = dispatch.get('hostScope')
    if (dispatch.get('id') != operation['dispatch_id'] or
            dispatch.get('taskId') != operation['task_id'] or
            dispatch.get('runId') != operation['run_id'] or
            not isinstance(host, dict) or host.get('kind') != 'local' or
            worker.get('dispatchId') != operation['dispatch_id'] or
            ('runId' in worker and worker['runId'] != operation['run_id'])):
        raise ValueError('native_worker_mapping_mismatch')
    if not isinstance(result.get('observation'), dict):
        raise ValueError('invalid_native_worker_observation')
    exited(snapshot, operation['task_id'], operation['dispatch_id'])


def fresh_native(cli, operation, directory, project, *, metadata_only=False):
    snapshot = orca(cli, 'orchestration', 'worker-show', '--dispatch', operation['dispatch_id'], '--full')
    # Keep a separate bounded observation for each invocation; original finish evidence is immutable.
    if metadata_only:
        result = snapshot.get('result', {})
        dispatch, worker = result.get('dispatch', {}), result.get('worker', {})
        launch = worker.get('startOptions', {}).get('launch', {})
        snapshot = dict(ok=snapshot.get('ok'), result=dict(
            dispatch={k:dispatch[k] for k in ('id','taskId','runId','hostScope','processIncarnation','status') if k in dispatch},
            worker={**{k:worker[k] for k in ('dispatchId','runId','state') if k in worker},
                    'startOptions':dict(launch={stage:{k:values[k] for k in ('agent','model','effort') if k in values}
                                                for stage,values in launch.items() if stage in ('requested','effective') and isinstance(values,dict)})},
            observation={k:v for k,v in result.get('observation', {}).items() if k in ('exactWorker','status')}))
    fd, name = tempfile.mkstemp(prefix='native-check-', suffix='.json', dir=directory)
    os.close(fd)
    evidence = private_file(name, project)
    save(evidence, snapshot, project)
    validate_native(snapshot, operation)
    return evidence


def collect(manifest_file, directory, cli, *, approved_review_sha256=None):
    manifest_path, raw, m = load_manifest(manifest_file)
    v2 = m['schema_version'] == 2
    if v2 and (not isinstance(approved_review_sha256, str) or
               not re.fullmatch('[a-f0-9]{64}', approved_review_sha256)):
        raise ValueError('selected_review_changed')
    config = load_config(m['hook_config']); project = Path(config['project'])
    if os.environ.get('ORCA_AGENT_SESSION_ID') != config['coordinator']:
        raise ValueError('native_coordinator_environment_mismatch')
    _, config_raw, _ = load_binding(m['hook_config'])
    ledger = read_json(config['ledger']); bounded_json(ledger)
    if (not isinstance(ledger, dict) or type(ledger.get('version')) is not int or ledger.get('version') != 1 or ledger.get('coordinator') != config['coordinator'] or
            not isinstance(ledger.get('operations'), dict)):
        raise ValueError('ledger_scope_mismatch')
    directory = path(str(directory))
    inputs = [manifest_path, Path(m['hook_config']), Path(config['ledger']), Path(config['trace_db'])]
    inputs += [Path(t[k]) for t in m['coordinator_turns'] for k in ('session_file', 'binding_file')]
    inputs += [Path(w['session_file']) for w in m['worker_sources']]
    if any(directory == p.parent or directory.is_relative_to(p.parent) for p in inputs):
        raise ValueError('output_inside_input_root')
    journal_path = private_file(directory / (m['id'] + '.journal.json'), project)
    pin = dict(manifest_path=str(manifest_path), manifest_sha256=hashlib.sha256(raw).hexdigest(),
               config_sha256=hashlib.sha256(config_raw).hexdigest(), config=config, bindings=[], workers=[])
    bindings = []; operations = []; native = set(); selections = []
    selected_mode = any('selection_file' in w for w in m['worker_sources'])
    input_pins = {str(p): p.read_bytes() for p in (manifest_path, Path(m['hook_config']), Path(config['ledger']))}
    reviewed = initial = None
    if v2:
        import coordinator_collection_flow as flow
        import draft_coordinator_binding as draft
        t = m['coordinator_turns'][0]
        rp = draft.worker_path(t['review_file'], project)
        _, rr, reviewed = load_binding(rp, max_bytes=16 * 1024 * 1024)
        if (rr != flow.canonical(reviewed) or flow.sha(rr) != approved_review_sha256 or
                reviewed['schema_version'] != 2 or reviewed['manifest'] != m or
                raw != flow.canonical(m)):
            raise ValueError('selected_review_changed')
        initial_path = rp.parent / 'initial-observation.json'
        for p in (rp, initial_path, Path(reviewed['recipe_file']), rp.parent / 'draft-recipe.json'):
            draft.worker_path(str(p), project)
            input_pins[str(p)] = load_binding(p, max_bytes=16 * 1024 * 1024)[1]
        initial = read_json(initial_path)
        db_info = draft.worker_path(config['trace_db'], project).stat()
        db_identity = (db_info.st_dev, db_info.st_ino, db_info.st_uid)
        recipe_raw = input_pins[reviewed['recipe_file']]
        if (flow.sha(flow.canonical(initial)) != reviewed['initial_observation_sha256'] or
                flow.sha(recipe_raw) != reviewed['recipe_sha256'] or
                load_binding(reviewed['recipe_file'])[2] != reviewed['recipe']):
            raise ValueError('selected_review_changed')
        if (input_pins[str(initial_path)] != flow.canonical(initial) or
                input_pins[str(rp.parent / 'draft-recipe.json')] != flow.canonical(
                    {k:reviewed['recipe'][k] for k in draft.FIELDS | {'source_selection'}})):
            raise ValueError('selected_review_changed')
        def recheck_selected():
            sources.check()
            draft.worker_source(t['session_file'])
            info = draft.worker_path(config['trace_db'], project).stat()
            if (info.st_dev, info.st_ino, info.st_uid) != db_identity:
                raise ValueError('selected_owner_changed')
            for name, content in input_pins.items():
                draft.worker_path(name, project)
                if load_binding(name, max_bytes=16 * 1024 * 1024)[1] != content: raise ValueError('selected_review_changed')
            if (os.environ.get('ORCA_AGENT_SESSION_ID') != config['coordinator'] or
                    draft.root(reviewed['recipe']) != reviewed['root_actor']):
                raise ValueError('selected_owner_changed')
    for t in m['coordinator_turns']:
        bp, br, b = load_binding(t['binding_file']); bounded_json(b); validate_binding(b)
        if b['request_id'] != m['request_id'] or b['actor_id'] != m['coordinator_id']:
            raise ValueError('turn_request_root_mismatch')
        key = (t['session_id'], b['native_turn_id'])
        if key in native: raise ValueError('duplicate_native_turn')
        native.add(key); bindings.append(b)
        input_pins[str(bp)] = br
        pin['bindings'].append(dict(path=str(bp), sha256=hashlib.sha256(br).hexdigest()))
    for w in m['worker_sources']:
        op = ledger['operations'].get(w['operation_id'])
        if not isinstance(op, dict): raise ValueError('unregistered_worker')
        plan = op.get('plan')
        if not isinstance(plan, dict): raise ValueError('invalid_worker_plan')
        validate_collection(plan.get('usage_collection'))
        if (op.get('request_id') != m['request_id'] or op.get('state') not in ('bound', 'released') or
                plan.get('project') != str(project) or plan.get('agent') != 'codex'):
            raise ValueError('worker_registration_mismatch')
        for k in ('task_id', 'dispatch_id', 'run_id'): identifier(op.get(k))
        selection = None
        if 'selection_file' in w:
            sp, sr, selection = load_binding(w['selection_file']); bounded_json(selection)
            if sp.stat().st_uid != os.getuid() or sp.stat().st_mode & 0o077:
                raise ValueError('invalid_selection_file')
            input_pins[str(sp)] = sr
            if selection.get('kind') == 'original_interval':
                shape(selection, 'schema_version kind interval')
                from dispatch_usage import validate_selected_interval
                validate_selected_interval(selection['interval'])
                if type(selection['schema_version']) is not int or selection['schema_version'] != 1:
                    raise ValueError('invalid_selection')
                turn_id = selection['interval']['native_turn_id']
            else:
                validate_worker_followup_binding(selection)
                if selection['operation_id'] != w['operation_id']: raise ValueError('worker_followup_operation_changed')
                turn_id = selection['native_turn_id']
            key = (w['session_id'], turn_id)
            if key in native: raise ValueError('duplicate_native_turn')
            native.add(key)
            pin['bindings'].append(dict(path=str(sp), sha256=hashlib.sha256(sr).hexdigest()))
        selections.append(selection)
        operations.append(op); pin['workers'].append(operation_binding(op))
    # Root existence is checked read-only, before even asking the native runtime.
    live = Store(config['trace_db'], readonly=True)
    try:
        row = live.db.execute("SELECT body FROM records WHERE kind='actor' AND id=? AND request_id=?",
                              (m['coordinator_id'], m['request_id'])).fetchone()
        if not row or json.loads(row[0]).get('parent_id') is not None or json.loads(row[0]).get('role') != 'coordinator':
            raise ValueError('existing_request_root_required')
    finally: live.close()
    with locked(journal_path.with_suffix('.lock'), project):
        if journal_path.exists():
            journal = read_json(journal_path)
            if journal['pin'] != pin: raise ValueError('collection_rebinding_refused')
        else:
            journal = dict(version=1, pin=pin, time=now())
            save(journal_path, journal, project)
        selected = []
        selected_turns = {}
        sources = _SelectedSource()
        opened = {}
        turns = enumerate(zip(m['coordinator_turns'], bindings))
        for i, (t, b) in sorted(turns, key=lambda item: (item[1][0]['session_file'], item[1][0]['session_id'])):
            dest = private_file(directory / (m['id'] + '.turn.' + str(i) + '.json'), project)
            if v2:
                if b['schema_version'] != 2: raise ValueError('selected_review_changed')
                anchors = [dict(bytes=initial['bytes'], sha256=initial['sha256'])]
                if dest.exists():
                    old = read_json(dest)['source']
                    anchors.append(dict(bytes=old['bytes'], sha256=old['sha256']))
                data = sources.read_coordinator_turn(project, t['session_file'], t['session_id'], b['native_turn_id'],
                    t['source_selection']['scan_max_bytes'], anchors=anchors,
                    accounting_source=t['source_selection'].get('accounting_source'))
                rebuilt = flow.selected_review(reviewed['recipe'], recipe_raw, reviewed['recipe_file'],
                    config, config_raw, b, input_pins[t['binding_file']], m, data, initial)
                if rebuilt != reviewed: raise ValueError('selected_review_changed')
                recheck_selected()
            else:
                data = sources.read(project, t['session_file'], t['session_id'])
            opened[(str(data['path']), data['meta']['id'])] = data
            current = _inspect_parsed_turn(data, b)
            if v2:
                descriptor = current['source_selection']
                metadata_sha256 = flow.sha(flow.canonical(descriptor['metadata']))
                if metadata_sha256 != flow.sha(flow.canonical(reviewed['source_selection']['metadata'])):
                    raise ValueError('selected_review_changed')
                current['source_selection'] = dict({k:v for k,v in descriptor.items() if k != 'metadata'},
                    selected_metadata_sha256=metadata_sha256,
                    review_sha256=approved_review_sha256,
                    review_reference=dict(path=str(rp), sha256=flow.sha(rr)),
                    initial_observation_reference=dict(path=str(initial_path),
                        sha256=flow.sha(input_pins[str(initial_path)])),
                    initial_observation_sha256=reviewed['initial_observation_sha256'])
            current['binding_source'] = pin['bindings'][i]
            if data['sha256'] != current['source']['sha256']:
                raise ValueError('source_changed_between_inspections')
            interval = current['turn_usage'].get('interval')
            current['recovery_contexts'] = [c for c in data['contexts'] if interval and interval['start_line'] < c['line'] < interval['end_line']]
            if current['turn_usage']['status'] != 'measured': raise ValueError('coordinator_source_unavailable')
            saved = stable_record(dest, current, project, compact=v2)
            selected_turns[i] = (dest, m['coordinator_id'], t['task_title'], saved['turn_usage']['measurement_key'])
        selected.extend(selected_turns[i] for i in sorted(selected_turns))
        for i, (w, op) in enumerate(zip(m['worker_sources'], operations)):
            c = op['plan']['usage_collection']
            live_snapshot = fresh_native(cli, op, directory, project, metadata_only=selections[i] is not None)
            selection = selections[i]
            if selection is not None:
                data = sources.read(project, w['session_file'], w['session_id'])
                opened[(str(data['path']), data['meta']['id'])] = data
                targets = [a for a in data['assignments'] if a['task_id'] == op['task_id'] and a['dispatch_id'] == op['dispatch_id']]
                if len(targets) != 1: raise ValueError('worker_followup_assignment_mismatch')
                target = targets[0]
                if selection['kind'] == 'original_interval':
                    current = _inspect_parsed_session(data, op['task_id'], op['dispatch_id'], w['expected'], live_snapshot,
                        m['request_id'], c['role'], selected_interval=selection['interval'])
                else:
                    usage = collect_worker_followup(data, selection, op)
                    # Verify the actual selected context and original launch facts through the existing profile checker.
                    profile_data = dict(data)
                    before = [v for v in data['contexts'] if v['line'] <= usage['interval']['start_line']]
                    selected_contexts = before[-1:] + [v for v in data['contexts'] if usage['interval']['start_line'] < v['line'] < usage['interval']['end_line']]
                    if not selected_contexts: raise ValueError('worker_profile_unavailable')
                    profile_data['contexts'] = selected_contexts
                    current = _inspect_parsed_session(profile_data, op['task_id'], op['dispatch_id'], w['expected'], live_snapshot, m['request_id'], c['role'])
                    for stage in ('requested', 'launch_effective'):
                        # Observed requested null means no override; actual effective values remain required.
                        profile = current[stage]
                        if profile['status'] != 'observed' or any(
                                profile[k] != w['expected'][k]
                                for k in ('model', 'effort')
                                if stage == 'launch_effective' or profile[k] is not None):
                            raise ValueError('worker_profile_unavailable')
                    current.update(kind='orca_codex_worker_followup', worker_followup_binding=selection,
                                   assignment_provenance=usage['assignment_provenance'], dispatch_usage=usage)
                    for obsolete in ('binding','usage','request_context','archived_project'): current.pop(obsolete, None)
                    current['source'].pop('assignment_end_exclusive', None)
                if current['verification']['status'] != 'pass' or current['dispatch_usage']['status'] != 'measured':
                    raise ValueError('worker_source_unavailable_or_profile_failed')
                dest = private_file(directory / (m['id'] + '.worker.' + str(i) + '.json'), project)
                if dest.exists():
                    saved = read_json(dest)
                    if saved['source']['path'] != current['source']['path']: raise ValueError('selected_worker_source_changed')
                    fields = ('session', 'dispatch_usage', 'requested', 'launch_effective', 'expected', 'observed_contexts', 'verification') + (('assignment_provenance', 'worker_followup_binding') if selection['kind'] == 'worker_followup' else ('binding',))
                    for k in fields:
                        # Launch source metadata is a fresh snapshot reference, not identity.
                        left, right = saved[k], current[k]
                        if k in ('requested', 'launch_effective'):
                            left = {x:y for x,y in left.items() if x != 'source'}
                            right = {x:y for x,y in right.items() if x != 'source'}
                        if left != right: raise ValueError('selected_worker_measurement_changed')
                else:
                    save(dest, current, project); saved = current
                selected.append((dest, c['actor_id'], c['task_title'], saved['dispatch_usage']['measurement_key']))
                continue
            result = finish(cli, project, w['session_file'], w['session_id'], op['task_id'],
                op['dispatch_id'], directory / (m['id'] + '.workers'), w['expected'], m['request_id'], c['role'])
            # finish's replay deliberately caches; independently reread the source and profile.
            snapshot = Path(result['record_path']).with_name(op['dispatch_id'] + '.worker.json')
            validate_native(read_json(snapshot), op)
            data = sources.read(project, w['session_file'], w['session_id'])
            opened[(str(data['path']), data['meta']['id'])] = data
            current = _inspect_parsed_session(data, op['task_id'], op['dispatch_id'], w['expected'], live_snapshot, m['request_id'], c['role'])
            if current['verification']['status'] != 'pass' or current['dispatch_usage']['status'] != 'measured':
                raise ValueError('worker_source_unavailable_or_profile_failed')
            dest = Path(result['record_path'])
            saved = stable_record(dest, current, project, (config, w, op))
            selected.append((dest, c['actor_id'], c['task_title'], saved['dispatch_usage']['measurement_key']))
        gaps = gap_observation(m, pin, opened, selected, directory, project) if selected_mode else {}
        evidence = {str(dest): hashlib.sha256(dest.read_bytes()).hexdigest() for dest, _, _, _ in selected}
        if 'evidence' in journal and journal['evidence'] != evidence:
            raise ValueError('saved_evidence_changed')
        if 'evidence' not in journal:
            journal['evidence'] = evidence
            save(journal_path, journal, project)
        # The clone stages all imports, including overlap validation. Only deltas cross to live.
        with tempfile.TemporaryDirectory(prefix='stage-', dir=directory) as tmp:
            if v2: recheck_selected()
            clone_path = Path(tmp) / 'trace.sqlite3'
            live = Store(config['trace_db'], readonly=True)
            target = sqlite3.connect(clone_path)
            try: live.db.backup(target)
            finally: target.close(); live.close()
            clone_path.chmod(0o600)
            clone = Store(clone_path)
            try:
                before_events = {r[0] for r in clone.db.execute("SELECT id FROM records WHERE kind='event'")}
                before_collections = {r[0] for r in clone.db.execute('SELECT id FROM collections')}
                for dest, actor, title, _ in selected: import_usage(clone, dest, actor, title)
                event = dict(id='source-recovery-' + m['id'], request_id=m['request_id'], actor_id=m['coordinator_id'],
                    kind='explanation', source='trace.manual-source-recovery', source_id=m['id'],
                    time=journal['time'], completeness='partial', detail=dict(manifest_id=m['id'],
                    manifest_sha256=pin['manifest_sha256'], measurement_keys=[s[3] for s in selected],
                    stop_delivery_inferred=False, full_usage_complete=False))
                clone.import_bundle(dict(schema_version=1, requests=[], actors=[], events=[event], collections=[]))
                events = [json.loads(body) for key, body in clone.db.execute("SELECT id,body FROM records WHERE kind='event'") if key not in before_events]
                collections = [json.loads(body) for key, body in clone.db.execute('SELECT id,body FROM collections') if key not in before_collections]
            finally: clone.close()
            live = Store(config['trace_db'])
            def guard_commit(action, argument, _second, _database, _trigger):
                if action == sqlite3.SQLITE_TRANSACTION and argument == 'COMMIT':
                    try:
                        recheck_inputs()
                    except (OSError, ValueError):
                        return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            def recheck_inputs():
                sources.check()
                if v2: recheck_selected()
                if selected_mode:
                    for name, content in input_pins.items():
                        if Path(name).read_bytes() != content: raise ValueError('collection_input_changed')
                    for w, op in zip(m['worker_sources'], operations):
                        snapshot = fresh_native(cli, op, directory, project, metadata_only=True)
                        data = sources.read(project, w['session_file'], w['session_id'])
                        target = next(a for a in data['assignments'] if a['task_id'] == op['task_id'] and a['dispatch_id'] == op['dispatch_id'])
                        launch_requested(snapshot, target)
            try:
                recheck_inputs()
                live.db.set_authorizer(guard_commit)
                live.import_bundle(dict(schema_version=1, requests=[], actors=[], events=events, collections=collections))
            finally:
                live.db.set_authorizer(None)
                live.close()
        return dict(status='collected', manifest_id=m['id'], measurement_keys=[s[3] for s in selected],
                    stop_delivery_inferred=False, full_usage_complete=False,
                    **(dict(replay=len(events) == 0, current_source_observation=data['full_observation'],
                        imported_source_observation_is_historical=True,
                        historical_record_reference=dict(path=str(dest), sha256=evidence[str(dest)])) if v2 else {}), **gaps)


def gap_observation(m, pin, opened, selected, directory, project):
    keys = [s[3] for s in selected]; sources = []; rows = []
    for index, (_, data) in enumerate(sorted(opened.items())):
        if len(str(data['path'])) > 4096 or index >= 100: raise ValueError('gap_observation_limit_exceeded')
        sources.append(dict(source_path=str(data['path']), session_id=data['meta']['id'],
                            sha256=data['sha256'], bytes=data['size'], lines=data['lines']))
        boundaries = data['boundaries']
        for start in boundaries:
            if start['kind'] != 'task_started': continue
            turn = start['turn_id']
            try: identifier(turn)
            except ValueError: turn = None
            terminals = [b for b in boundaries if b['kind'] in ('task_complete', 'turn_aborted') and b['turn_id'] == turn and b['line'] > start['line']]
            unique = turn and sum(b['kind'] == 'task_started' and b['turn_id'] == turn for b in boundaries) == 1
            end = terminals[0] if unique and len(terminals) == 1 else None
            following = [b for b in boundaries if b['line'] > start['line']]
            first_terminal = next((b for b in following if b['kind'] in ('task_complete','turn_aborted')), None)
            next_start = next((b for b in following if b['kind'] == 'task_started'), None)
            ambiguous = (not unique or len(terminals) > 1 or
                         first_terminal is not None and (end is None or first_terminal != end) or
                         next_start is not None and (end is None or next_start['line'] < end['line']))
            if ambiguous: end = None
            if end and 'codex.session:' + data['meta']['id'] + ':turn:' + turn in keys: continue
            reason = ('ambiguous_turn_boundaries' if ambiguous else 'unselected_open_turn' if end is None else
                      'unselected_closed_turn' if end['kind'] == 'task_complete' else 'unselected_aborted_turn')
            rows.append(dict(source_index=index, native_turn_id=turn, start_line=start['line'],
                             end_line=end['line'] if end else None, reason=reason, task_attributed=False))
            if len(rows) > 1000: raise ValueError('gap_observation_limit_exceeded')
    record = dict(schema_version=1, kind='worker_turn_gap_observation', manifest_id=m['id'],
        manifest_sha256=pin['manifest_sha256'], request_id=m['request_id'], coverage_scope='explicitly_opened_sources_only',
        full_usage_complete=False, selected_measurement_keys=keys, sources=sources, unmeasured_turns=rows)
    raw = json.dumps(record, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()
    if len(raw) > 65536: raise ValueError('gap_observation_size_exceeded')
    digest = hashlib.sha256(raw).hexdigest()
    dest = private_file(directory / (m['id'] + '.gaps.' + digest + '.json'), project)
    if dest.exists():
        if dest.read_bytes() != raw: raise ValueError('gap_observation_changed')
    else:
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as stream: stream.write(raw)
    return dict(unmeasured_turns=rows, gap_sources=sources, gap_observation=dict(path=str(dest), sha256=digest),
                coverage_scope='explicitly_opened_sources_only')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True); parser.add_argument('--directory', required=True)
    parser.add_argument('--orca-cli', required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(collect(args.manifest, args.directory, args.orca_cli))); return 0
    except (OSError, ValueError, KeyError, TypeError, RecursionError, sqlite3.Error, subprocess.TimeoutExpired):
        print(json.dumps(dict(status='error', reason='request_usage_collection_failed')), file=sys.stderr); return 2


if __name__ == '__main__':
    raise SystemExit(main())
