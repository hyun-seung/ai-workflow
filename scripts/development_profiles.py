"""Opt-in frozen development profiles. Assertions are not security approvals.

No launcher, model catalog, classifier or implicit defaults live here. The current
AI supplies source-bound choices and supported-tool observations before admission.
"""
import copy
import hashlib
import json
from pathlib import Path
import re

from lifecycle_io import digest, locked, private_file

ROLE = dict(developer='backend', backend='backend', frontend='frontend',
            reviewer='verifier', pre_design='designer', visual_review='designer')


def exact(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields.split()):
        raise ValueError('invalid_development_profile_schema')
    return value


def bounded(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError('bounded_profile_reason_or_source_required')
    return value


def pair(value):
    exact(value, 'model effort')
    for v in value.values():
        if not isinstance(v, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}', v):
            raise ValueError('explicit_profile_pair_required')
    return value


def pairs(values):
    if not isinstance(values, list) or not 1 <= len(values) <= 16:
        raise ValueError('bounded_profile_pairs_required')
    for value in values: pair(value)
    if len({digest(v) for v in values}) != len(values):
        raise ValueError('duplicate_profile_pair')


def required_roles(plan):
    if plan is None: return {'backend', 'verifier'}
    from development_plan import sequence, validate_plan
    return {ROLE[r] for r in sequence(validate_plan(plan))}


def validate(selection, binding, plan=None):
    exact(selection, 'version binding roles authority capability')
    if type(selection['version']) is not int or selection['version'] != 1 or selection['binding'] != binding:
        raise ValueError('profile_selection_binding_mismatch')
    roles = required_roles(plan)
    if not isinstance(selection['roles'], dict) or set(selection['roles']) != roles:
        raise ValueError('profile_roles_must_match_plan')
    authority = exact(selection['authority'], 'mode source_ref binding allowed native_acceptance')
    if authority['mode'] not in ('explicit', 'bounded_coordinator') or authority['binding'] != binding:
        raise ValueError('profile_selection_authority_required')
    bounded(authority['source_ref'])
    for field in ('allowed', 'native_acceptance'):
        if not isinstance(authority[field], dict) or set(authority[field]) != roles:
            raise ValueError('profile_authority_role_scope_required')
    capability = exact(selection['capability'], 'client status observer source_ref actions pairs')
    if capability['client'] != 'orca' or capability['status'] not in ('unknown', 'unavailable', 'available'):
        raise ValueError('invalid_profile_capability')
    if not isinstance(capability['pairs'], list):
        raise ValueError('profile_capability_pairs_required')
    if capability['status'] == 'unknown':
        if any(capability[k] is not None for k in ('observer', 'source_ref')) or capability['actions'] or capability['pairs']:
            raise ValueError('unknown_profile_capability_has_no_observation')
    else:
        bounded(capability['source_ref'])
        if capability['observer'] != binding['coordinator']:
            raise ValueError('profile_capability_coordinator_observation_required')
    if (not isinstance(capability['actions'], list) or len(set(capability['actions'])) != len(capability['actions']) or
            any(a not in ('start', 'followup') for a in capability['actions'])):
        raise ValueError('invalid_profile_capability_actions')
    if capability['status'] == 'available':
        pairs(capability['pairs'])
        if 'start' not in capability['actions']: raise ValueError('profile_start_capability_required')
    elif capability['pairs'] or capability['actions']:
        raise ValueError('unavailable_profile_capability_has_no_pairs')
    for role, selected in selection['roles'].items():
        exact(selected, 'model effort reason'); bounded(selected['reason'])
        wanted = pair({k: selected[k] for k in ('model', 'effort')})
        allowed = authority['allowed'][role]; pairs(allowed)
        if wanted not in allowed or (authority['mode'] == 'explicit' and allowed != [wanted]):
            raise ValueError('profile_outside_authorized_role_pairs')
        # Installed Orca guide: --model only when the user named it. Bounded
        # coordinator authority cannot manufacture that specific acceptance.
        accepted = exact(authority['native_acceptance'][role], 'model effort source_ref')
        bounded(accepted['source_ref'])
        if {k: accepted[k] for k in ('model', 'effort')} != wanted:
            raise ValueError('specific_native_profile_acceptance_required')
        if capability['status'] == 'available' and wanted not in capability['pairs']:
            raise ValueError('unsupported_role_profile_pair')
    return copy.deepcopy(selection)


def availability(selection):
    return {'unknown': 'native_check_required', 'unavailable': 'unavailable', 'available': 'workflow'}[selection['capability']['status']]


def entry_binding(c, s, selection, path):
    """Read the owning Entry's immutable admission fields, without reacquiring its lock."""
    from development_entry import Entry
    path = private_file(path, c.project)
    journal = Entry(c, path)._read()
    request = journal['request']; accepted = journal['policy_acceptance']
    if (journal['observation'] != 'before_controller' or journal['choice']['mode'] != 'workflow' or
            request['kind'] != 'development' or request.get('execution_profiles') != selection or
            request['acceptance'] != s['acceptance'] or request['files'] != s['files'] or
            request.get('plan') != s.get('plan') or accepted is None or
            accepted['limits'] != s['policy'] or accepted['sha256'] != s['policy_source']['sha256']):
        raise ValueError('entry_controller_profile_admission_mismatch')
    return dict(path=str(path), request_digest=digest(request), choice_digest=digest(journal['choice']),
                policy_acceptance_digest=digest(accepted))


def check_entry_binding(c, s, expected_path=None):
    profiles = s.get('execution_profiles')
    if profiles is None: return
    owner = profiles.get('entry')
    if expected_path is not None and (owner is None or owner['path'] != str(Path(expected_path).absolute())):
        raise ValueError('profile_entry_ownership_conflict_no_adoption')
    if owner is not None:
        exact(owner, 'path request_digest choice_digest policy_acceptance_digest')
        if owner != entry_binding(c, s, profiles['selection'], owner['path']):
            raise ValueError('profile_entry_ownership_changed')


def admit(c, s, selection, entry_path=None, *, new):
    """Called only inside the original v2/v3 controller admission lock.

    Selection validation, competing-state comparison and initial persistence share
    that lock. No pre-lock existence check or instance-local pending selection is
    used as admission authority.
    """
    if selection is not None:
        selection = validate(selection, c.binding, s.get('plan'))
    if not new:
        current = s.get('execution_profiles')
        if ((current['selection'] if current else None) != selection or
                current is not None and current['digest'] != digest(selection)):
            raise ValueError('frozen_execution_profiles_conflict_no_mid_request_replacement')
    if selection is None:
        if entry_path is not None: raise ValueError('profile_entry_requires_explicit_selection')
        return None
    status = availability(selection)
    if status != 'workflow': return dict(decision=status, profile_status=status)
    if new:
        profiles = dict(version=1, selection=selection, digest=digest(selection), reservations={}, evidence={})
        if entry_path is not None:
            profiles['entry'] = entry_binding(c, s, selection, entry_path)
        s['execution_profiles'] = profiles
    else:
        check_entry_binding(c, s, entry_path)
    return None


def selected(s, stage):
    row = s['execution_profiles']['selection']['roles'][ROLE[stage['role']]]
    return {k: row[k] for k in ('model', 'effort')}


def launch_choice(value):
    value = dict(action='start', previous=None) if value is None else copy.deepcopy(value)
    exact(value, 'action previous')
    if value['action'] not in ('start', 'followup'):
        raise ValueError('profile_retry_requires_separately_admitted_start')
    if value['action'] == 'start':
        if value['previous'] is not None: raise ValueError('fresh_profile_start_has_no_predecessor')
    else:
        from native_record import identifier
        identifier(value['previous'])
    return value


def evidence_status(s, stage):
    rows = s['execution_profiles']['evidence'].get(stage['id'], [])
    statuses = [r['comparison']['status'] for r in rows]
    # Supplementation may resolve missing observations; never erase a mismatch.
    return 'fail' if 'fail' in statuses else 'pass' if 'pass' in statuses else 'unverified'


def predecessor(s, stage, intent, choice, operations):
    if choice['action'] == 'start': return None
    previous = operations.get(choice['previous'])
    matches = [x for x in s['stages'] if x['native'] and
               x['native']['guard_directory'] == intent['guard_directory'] and
               x['native']['guard_operation_id'] == choice['previous']]
    if (len(matches) != 1 or not previous or previous['request_id'] != s['binding']['request_id'] or
            previous['state'] != 'released'):
        raise ValueError('profile_predecessor_release_and_lineage_required')
    old = matches[0]; n = old['native']; profiles = s['execution_profiles']
    frozen = profiles['reservations'][old['id']]
    if (previous.get('task_id') != n['task_id'] or previous.get('dispatch_id') != n['dispatch_id'] or
            previous.get('plan', {}).get('development_profile') != frozen or
            frozen['selected'] != selected(s, stage) or evidence_status(s, old) != 'pass'):
        raise ValueError('followup_requires_original_actual_profile_no_switch')
    root = frozen['predecessor']['origin'] if frozen['predecessor'] else old['id']
    origin = next(x for x in s['stages'] if x['id'] == root)
    if (evidence_status(s, origin) != 'pass' or selected(s, origin) != selected(s, stage) or
            (origin['native']['provider'], origin['native']['provider_session_id']) !=
            (n['provider'], n['provider_session_id'])):
        raise ValueError('followup_original_native_lineage_mismatch')
    # Inspect the registered operations for every retained native incarnation,
    # including the original start; a copied selection blob is not enough.
    cursor = old
    while True:
        cn = cursor['native']; cr = profiles['reservations'][cursor['id']]
        op = operations.get(cn['guard_operation_id'], {})
        cp = op.get('plan', {}); usage = cp.get('usage_collection', {})
        wanted = cr['selected'] if cr['launch']['action'] == 'start' else dict(model=None, effort=None)
        if (op.get('state') != 'released' or op.get('request_id') != s['binding']['request_id'] or
                op.get('task_id') != cn['task_id'] or op.get('dispatch_id') != cn['dispatch_id'] or
                cp.get('development_profile') != cr or cp.get('action') != cr['launch']['action'] or
                cp.get('previous') != cr['launch']['previous'] or cp.get('agent') != 'codex' or
                cp.get('worktree') != 'current' or cp.get('project') != s['binding']['project'] or
                usage.get('actor_id') != cn['usage_actor_id'] or usage.get('role') != cr['role'] or
                any(cp.get(k) != v for k, v in wanted.items()) or
                (cn['provider'], cn['provider_session_id']) != (n['provider'], n['provider_session_id']) or
                cr['selected'] != selected(s, stage) or evidence_status(s, cursor) != 'pass'):
            raise ValueError('followup_registered_native_lineage_mismatch')
        if cr['predecessor'] is None: break
        if cp.get('previous_dispatch') != cr['predecessor']['native']['dispatch_id']:
            raise ValueError('followup_registered_native_lineage_mismatch')
        cursor = next(x for x in s['stages'] if x['id'] == cr['predecessor']['stage_id'])
    return dict(stage_id=old['id'], origin=root, native=copy.deepcopy(n),
                reservation_digest=frozen['digest'], evidence_digest=digest(profiles['evidence'][old['id']]),
                origin_evidence_digest=digest(profiles['evidence'][root]))


def reserve(c, s, stage, intent, choice, operations):
    profiles = s.get('execution_profiles')
    if profiles is None:
        if choice is not None: raise ValueError('profile_selection_not_activated')
        return
    choice = launch_choice(choice)
    old = profiles['reservations'].get(stage['id'])
    if old is not None:
        if old['launch'] != choice: raise ValueError('frozen_profile_launch_conflict')
        return
    if intent['client'] != 'orca': raise ValueError('profile_requires_orca_adapter')
    if choice['action'] not in profiles['selection']['capability']['actions']:
        raise ValueError('profile_native_action_not_supported')
    from development_workflow import snapshot
    pre = predecessor(s, stage, intent, choice, operations)
    reservation = dict(version=1, controller=str(c.path.absolute()), binding=c.binding,
                       stage_id=stage['id'], role=ROLE[stage['role']], intent=copy.deepcopy(intent),
                       source_snapshot=snapshot(c.project, s['files']), selection_digest=profiles['digest'],
                       selected=selected(s, stage), launch=choice, predecessor=pre)
    reservation['digest'] = digest(reservation)
    profiles['reservations'][stage['id']] = reservation


def validate_state(c, s):
    profiles = s.get('execution_profiles')
    if profiles is None: return
    exact(profiles, 'version selection digest reservations evidence' + (' entry' if 'entry' in profiles else ''))
    if type(profiles['version']) is not int or profiles['version'] != 1:
        raise ValueError('unsupported_development_profile_version')
    validate(profiles['selection'], c.binding, s.get('plan'))
    if profiles['digest'] != digest(profiles['selection']) or availability(profiles['selection']) != 'workflow':
        raise ValueError('frozen_profile_digest_or_capability_mismatch')
    check_entry_binding(c, s)
    if not isinstance(profiles['reservations'], dict) or not isinstance(profiles['evidence'], dict):
        raise ValueError('invalid_profile_journal')
    stages = {x['id']: x for x in s['stages']}
    if set(profiles['reservations']) != {x['id'] for x in s['stages'] if x['intent']} or set(profiles['evidence']) - set(profiles['reservations']):
        raise ValueError('profile_reservation_stage_mismatch')
    for sid, r in profiles['reservations'].items():
        exact(r, 'version controller binding stage_id role intent source_snapshot selection_digest selected launch predecessor digest')
        stage = stages[sid]
        if (r['version'] != 1 or r['controller'] != str(c.path.absolute()) or r['binding'] != c.binding or
                r['stage_id'] != sid or r['role'] != ROLE[stage['role']] or r['intent'] != stage['intent'] or
                r['selection_digest'] != profiles['digest'] or r['selected'] != selected(s, stage) or
                r['digest'] != digest({k: v for k, v in r.items() if k != 'digest'}) or
                not isinstance(r['source_snapshot'], str) or not re.fullmatch('[a-f0-9]{64}', r['source_snapshot'])):
            raise ValueError('invalid_frozen_profile_reservation')
        launch_choice(r['launch'])
        if r['launch']['action'] == 'start' and r['predecessor'] is not None:
            raise ValueError('invalid_profile_predecessor')
        if r['launch']['action'] == 'followup':
            p = exact(r['predecessor'], 'stage_id origin native reservation_digest evidence_digest origin_evidence_digest')
            old, origin = stages.get(p['stage_id']), stages.get(p['origin'])
            if (old is None or origin is None or old['attempt'] >= stage['attempt'] or origin['attempt'] > old['attempt'] or
                    old['native'] != p['native'] or old['intent']['guard_operation_id'] != r['launch']['previous'] or
                    profiles['reservations'][old['id']]['digest'] != p['reservation_digest'] or
                    digest(profiles['evidence'].get(old['id'])) != p['evidence_digest'] or
                    digest(profiles['evidence'].get(origin['id'])) != p['origin_evidence_digest']):
                raise ValueError('frozen_profile_predecessor_changed')
    for sid, rows in profiles['evidence'].items():
        if not isinstance(rows, list) or not 1 <= len(rows) <= 16:
            raise ValueError('bounded_profile_evidence_required')
        for row in rows:
            validate_evidence(s, stages[sid], row)
    if 'evidence_correction' in s:
        prior = json.loads(s['evidence_correction']['prior_state_json'])
        validate_state(c, prior)
        original = prior.get('execution_profiles')
        if (original is None or original['selection'] != profiles['selection'] or original['digest'] != profiles['digest'] or
                original.get('entry') != profiles.get('entry') or
                any(profiles['reservations'].get(k) != v for k, v in original['reservations'].items()) or
                any(profiles['evidence'].get(k, [])[:len(v)] != v for k, v in original['evidence'].items())):
            raise ValueError('evidence_correction_profile_history_changed')


def guard_plan(c, s, stage, plan, operations, *, before_start):
    profiles = s.get('execution_profiles')
    if profiles is None:
        if plan.get('development_profile') is not None or plan.get('model') is not None or plan.get('effort') is not None:
            raise ValueError('legacy_native_default_required')
        return
    r = profiles['reservations'].get(stage['id'])
    if (r is None or plan.get('development_profile') != r or plan.get('action') != r['launch']['action'] or
            plan.get('agent') != 'codex' or plan.get('worktree') != 'current' or
            plan.get('previous') != r['launch']['previous'] or plan.get('routing_choice') is not None):
        raise ValueError('exact_development_profile_guard_binding_required')
    wanted = r['selected'] if r['launch']['action'] == 'start' else dict(model=None, effort=None)
    if any(plan.get(k) != v for k, v in wanted.items()):
        raise ValueError('development_guard_profile_pair_mismatch')
    if r['launch']['action'] == 'followup':
        p = predecessor(s, stage, r['intent'], r['launch'], operations)
        if p != r['predecessor'] or plan.get('previous_dispatch') != p['native']['dispatch_id']:
            raise ValueError('development_guard_predecessor_changed')
    if before_start:
        from development_workflow import snapshot
        if s['phase'] != 'ready' or s['stages'][-1]['id'] != stage['id'] or stage['native'] is not None:
            raise ValueError('profile_stage_not_launchable')
        if snapshot(c.project, s['files']) != r['source_snapshot']:
            raise ValueError('profile_source_changed_before_launch')


def guard_admission(ledger, request_id, operation_id, plan, limits, operations, *, before_start):
    r = plan.get('development_profile')
    if r is None: return
    from development_workflow import Controller
    binding = r['binding']
    c = Controller(ledger.project, request_id, ledger.coordinator, r['controller'], binding['coordinator_actor'])
    s = c._read()
    stage = next((x for x in s['stages'] if x['id'] == r['stage_id']), None)
    if (stage is None or r['intent']['guard_directory'] != str(ledger.path.parent) or
            r['intent']['guard_operation_id'] != operation_id or binding != c.binding or
            plan.get('project') != str(c.project) or
            plan.get('usage_collection', {}).get('actor_id') != r['intent']['usage_actor_id'] or
            plan.get('usage_collection', {}).get('role') != r['role'] or
            limits != dict(max_active_workers=1, max_dispatches_per_request=s['policy']['max_dispatches'])):
        raise ValueError('development_profile_request_actor_limits_mismatch')
    guard_plan(c, s, stage, plan, operations, before_start=before_start)


def comparison(wanted, record):
    from routing_dispatch import compare_profiles
    return compare_profiles({'plan': {'routing_choice': {'target': wanted}}}, record)


def physical_evidence(row):
    detail = row['event']['detail']
    return dict(session_id=row['native']['provider_session_id'], dispatch_id=row['native']['dispatch_id'],
                measurement_key=detail['measurement_key'], interval=detail['interval'])


def check_physical_ownership(s, stage, row):
    """A physical native turn/span may be supplemented only by its own stage."""
    from trace_usage import reject_physical_conflict
    current = physical_evidence(row)
    for stage_id, rows in s['execution_profiles']['evidence'].items():
        if stage_id != stage['id']:
            for previous in rows:
                reject_physical_conflict(current, physical_evidence(previous))


def validate_evidence(s, stage, row):
    exact(row, 'version stage_id native snapshot reservation_digest metadata_path metadata_sha256 event comparison')
    from trace_profiles import validate_event
    validate_event(row['event'])
    r = s['execution_profiles']['reservations'][stage['id']]
    event = row['event']; d = event['detail']
    interval = exact(d['interval'], 'native_turn_id start_line assignment_line end_line started_at finished_at')
    from native_record import identifier
    from trace_store import stamp
    identifier(interval['native_turn_id'])
    start, end = stamp(interval['started_at']), stamp(interval['finished_at'])
    if (type(interval['assignment_line']) is not int or
            not interval['start_line'] < interval['assignment_line'] < interval['end_line'] or
            (start is not None and end is not None and start > end) or
            d['measurement_key'] != 'codex.session:' + stage['native']['provider_session_id'] + ':turn:' + interval['native_turn_id']):
        raise ValueError('profile_physical_interval_mismatch')
    record = dict(requested=d['requested'], launch_effective=d['effective'],
                  observed_contexts=[{'values': {k: x[k] for k in ('model', 'effort')}} for x in d['contexts']])
    if (row['version'] != 1 or row['stage_id'] != stage['id'] or row['native'] != stage['native'] or
            row['snapshot'] != stage['snapshot'] or row['reservation_digest'] != r['digest'] or
            event['request_id'] != s['binding']['request_id'] or event['actor_id'] != r['intent']['usage_actor_id'] or
            row['comparison'] != comparison(r['selected'], record) or
            not isinstance(row['metadata_path'], str) or not Path(row['metadata_path']).is_absolute() or
            not isinstance(row['metadata_sha256'], str) or not re.fullmatch('[a-f0-9]{64}', row['metadata_sha256'])):
        raise ValueError('profile_evidence_binding_mismatch')
    # Called on both newly supplied rows and every row read from persisted state.
    # Native lineage does not authorize reusing a predecessor's physical turn.
    check_physical_ownership(s, stage, row)


class ProfileMixin:
    def _read(self):
        s = super()._read()
        validate_state(self, s)
        return s

    def _view(self, s):
        view = super()._view(s)
        if 'execution_profiles' in s:
            stage = s['stages'][-1]
            view.update(profile='explicit-development-v1', selected_profile=selected(s, stage),
                        execution_profiles_digest=s['execution_profiles']['digest'],
                        profile_reservation=copy.deepcopy(s['execution_profiles']['reservations'].get(stage['id'])),
                        profile_verification=evidence_status(s, stage))
        return view

    def record_profile(self, *, stage_id, metadata_path, source_snapshot):
        """Attach exact existing native metadata after completion; never scan sources."""
        from trace_usage import event_id
        from trace_profiles import build
        with locked(self.path.with_suffix('.lock'), self.project):
            s = self._read()
            stage = next((x for x in s['stages'] if x['id'] == stage_id), None)
            if 'execution_profiles' not in s or stage is None or stage['result'] is None or not stage['native']:
                raise ValueError('completed_profile_stage_required')
            if source_snapshot != stage['snapshot']: raise ValueError('profile_evidence_snapshot_mismatch')
            # A followed lineage is immutable, including the exact original proof.
            frozen = any(r['predecessor'] and stage_id in (r['predecessor']['stage_id'], r['predecessor']['origin'])
                         for r in s['execution_profiles']['reservations'].values())
            self._guard(stage['native'], stage['role'])
            path = private_file(metadata_path, self.project)
            from native_record import unique_object, reject_constant
            with path.open('rb') as stream:
                raw = stream.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024: raise ValueError('profile_metadata_too_large')
            record = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
            if not isinstance(record, dict):
                raise ValueError('native_profile_metadata_object_required')
            u = record.get('dispatch_usage')
            n = stage['native']; r = s['execution_profiles']['reservations'][stage_id]
            if (type(record.get('schema_version')) is not int or record['schema_version'] != 1 or
                    record.get('project') != str(self.project) or record.get('provider') != n['provider'] or
                    record.get('request_context') != dict(request_id=self.binding['request_id'], role=r['role'], source='explicit_coordinator_input') or
                    not isinstance(u, dict) or not isinstance(u.get('interval'), dict) or
                    any(u.get(k) != v for k, v in dict(request_id=self.binding['request_id'], role=r['role'],
                        task_id=n['task_id'], dispatch_id=n['dispatch_id'], session_id=n['provider_session_id'], scope='dispatch').items())):
                raise ValueError('native_profile_metadata_scope_mismatch')
            from trace_usage import SOURCE
            # The collector actor is the native dispatch, not the logical usage
            # actor to which the validated event is mapped below. Missing-token
            # records can lack request_binding and task_attributed=True.
            if (type(u.get('version')) is not int or u['version'] != 1 or u.get('source') != SOURCE or
                    u.get('actor_id') != n['dispatch_id'] or
                    'request_binding' in u and u['request_binding'] != 'explicit'):
                raise ValueError('native_profile_metadata_attribution_mismatch')
            usage_event = dict(id=event_id(u['measurement_key']), request_id=self.binding['request_id'],
                               actor_id=n['usage_actor_id'], time=u['interval']['finished_at'], detail={'usage': u})
            built = build(record, usage_event, path, raw)
            if built is None: raise ValueError('native_profile_observations_required')
            event, _ = built; detail = event['detail']
            observed = dict(requested=detail['requested'], launch_effective=detail['effective'],
                            observed_contexts=[{'values': {k: x[k] for k in ('model', 'effort')}} for x in detail['contexts']])
            row = dict(version=1, stage_id=stage_id, native=copy.deepcopy(n), snapshot=source_snapshot,
                       reservation_digest=r['digest'], metadata_path=str(path), metadata_sha256=hashlib.sha256(raw).hexdigest(),
                       event=event, comparison=comparison(r['selected'], observed))
            validate_evidence(s, stage, row)
            rows = s['execution_profiles']['evidence'].setdefault(stage_id, [])
            if row not in rows:
                if frozen: raise ValueError('followed_profile_evidence_frozen')
                if len(rows) >= 16: raise ValueError('profile_evidence_limit')
                rows.append(row); self._save(s)
            return dict(stage_id=stage_id, profile_verification=evidence_status(s, stage), evidence=row,
                        usage_status='unmeasured', usage_complete=False)


def report(output, s):
    profiles = s.get('execution_profiles')
    if profiles is None: return
    rows = [dict(stage_id=x['id'], role=x['role'], selected=selected(s, x),
                 status=evidence_status(s, x), evidence=copy.deepcopy(profiles['evidence'].get(x['id'], [])))
            for x in s['stages']]
    status = 'fail' if any(x['status'] == 'fail' for x in rows) else 'pass' if all(x['status'] == 'pass' for x in rows) else 'unverified'
    output.update(execution_profiles_digest=profiles['digest'], profiles=rows, profile_verification=status,
                  code_quality_complete=output['workflow_complete'], usage_complete=False, usage_status='unmeasured')
    if status != 'pass':
        output['omissions'].append('required_execution_profile_' + status)
        output['workflow_complete'] = False
