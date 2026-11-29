"""Explicit, append-only evidence binding repair; never alters a review verdict.

One repair per strict controller, only at its final exhausted visual stage.
The original state bytes and receipt remain embedded in the atomic state journal.
Assertions about evidence are not source authentication or security approval.
"""
import copy
import hashlib
import json

from lifecycle_io import locked
from native_record import unique_object, reject_constant


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _delta(c, before, original, receipt):
    import development_workflow as d
    d.exact(receipt, 'id binding stage_id native observer source_tool terminal result')
    d.text(receipt['id']); d.text(receipt['source_tool'])
    if receipt['id'] == original['id'] or not receipt['source_tool'].startswith(original['source_tool']):
        raise ValueError('correction_requires_new_receipt_and_retained_source')
    for key in ('binding', 'stage_id', 'native', 'observer', 'terminal'):
        if receipt[key] != original[key]: raise ValueError('correction_binding_changed')
    old, new = original['result'], receipt['result']
    if not isinstance(new, dict) or {k:v for k,v in old.items() if k != 'visual_evidence'} != {
            k:v for k,v in new.items() if k != 'visual_evidence'}:
        raise ValueError('correction_verdict_or_observation_changed')
    old_e, new_e = old['visual_evidence'], new.get('visual_evidence')
    if not isinstance(new_e, list) or new_e[:len(old_e)] != old_e or len(new_e) <= len(old_e):
        raise ValueError('correction_must_only_append_evidence')
    c._result(before, before['stages'][-1], new)
    q = old['visual_quality']
    references = {r['reference_ref'] for r in q['observations'].values()} - {None}
    captures = ({r['implementation_ref'] for r in q['observations'].values()} |
                {r['source_ref'] for r in q['inspections'].values()}) - {None}
    implementation = [s for s in before['stages'] if s['role'] in ('frontend', 'backend')][-1]
    for e in new_e[len(old_e):]:
        reference = e['subject'] == 'design_reference'
        if (e in old_e or e['kind'] != 'image' or e['snapshot'] != old['snapshot'] or
                e['observer'] != original['observer'] or
                e['source_ref'] not in (references if reference else captures) or
                e['provenance'] != ('design_reference' if reference else 'implementation_capture') or
                e['implementation_stage_id'] != (None if reference else implementation['id'])):
            raise ValueError('correction_evidence_not_bound_to_original_observation')
    if len({json.dumps(e, sort_keys=True) for e in new_e}) != len(new_e):
        raise ValueError('correction_duplicate_evidence')


def validate_journal(c, state):
    """Validate both the retained original and its exact relation to current state."""
    import development_workflow as d
    j = state.get('evidence_correction')
    if j is None: return
    d.exact(j, 'version id instruction_ref prior_state_json prior_state_sha256 prior_receipt_id receipt')
    if type(j['version']) is not int or j['version'] != 1: raise ValueError('invalid_correction_version')
    d.text(j['id']); d.text(j['instruction_ref'])
    if not isinstance(j['prior_state_json'], str) or len(j['prior_state_json']) > 4 * 1024 * 1024:
        raise ValueError('invalid_correction_original')
    raw = j['prior_state_json'].encode()
    if _hash(raw) != j['prior_state_sha256']: raise ValueError('correction_original_hash_mismatch')
    before = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
    if not isinstance(before, dict) or 'evidence_correction' in before:
        raise ValueError('nested_correction_not_supported')
    c._validate_plan_state(before)
    old = before['receipts'].get(j['prior_receipt_id'])
    _eligible(c, before, old)
    _delta(c, before, old, j['receipt'])
    for key in ('version', 'binding', 'policy', 'policy_source', 'acceptance', 'files', 'round', 'plan', 'plan_hash', 'design_decisions'):
        if state[key] != before[key]: raise ValueError('correction_scope_changed')
    index = len(before['stages']) - 1
    expected = copy.deepcopy(before['stages'])
    expected[-1]['result'] = j['receipt']['result']
    if state['stages'][:index + 1] != expected or len(state['stages']) != len(expected) + 1:
        raise ValueError('correction_history_changed')
    if state['stages'][-1]['role'] != 'reviewer': raise ValueError('correction_next_role_changed')
    active = state['receipts'].get(j['receipt']['id'])
    if active != j['receipt'] or old['id'] in state['receipts']:
        raise ValueError('correction_active_receipt_mismatch')
    for key, value in before['receipts'].items():
        if key != old['id'] and state['receipts'].get(key) != value:
            raise ValueError('correction_prior_receipt_changed')
    if not c._passed(state, state['stages'][index], active['result']):
        raise ValueError('correction_gates_not_passed')


def _eligible(c, s, old):
    if (s['version'] != 3 or s['plan']['version'] not in (2, 3) or
            s['phase'] != 'exhausted' or s['round'] != s['policy']['max_fix_rounds']):
        raise ValueError('correction_requires_exhausted_strict_visual_stage')
    stage = s['stages'][-1]
    if (stage['role'] != 'visual_review' or not old or old['stage_id'] != stage['id'] or
            old['native'] != stage['native'] or old['terminal'] != 'succeeded' or
            old['result'] != stage['result'] or old['result']['outcome'] != 'pass' or
            not c._quality_omissions(s, stage, old['result']) or
            c._review_collision(s, stage['role'], stage['native'])):
        raise ValueError('correction_requires_original_independent_pass_claim')


def correct(c, *, correction_id, instruction_ref, expected_state_sha256, prior_receipt_id, receipt):
    import development_workflow as d
    from dispatch_guard import Ledger
    for value in (correction_id, instruction_ref, expected_state_sha256, prior_receipt_id): d.text(value)
    receipt = copy.deepcopy(receipt)
    with locked(c.path.with_suffix('.lock'), c.project):
        s = c._read()
        existing = s.get('evidence_correction')
        if existing:
            if (existing['id'], existing['instruction_ref'], existing['prior_state_sha256'],
                    existing['prior_receipt_id'], existing['receipt']) != (
                    correction_id, instruction_ref, expected_state_sha256, prior_receipt_id, receipt):
                raise ValueError('conflicting_evidence_correction_replay')
            return c._view(s)
        raw = c.path.read_bytes()
        if _hash(raw) != expected_state_sha256: raise ValueError('correction_state_changed')
        old = s['receipts'].get(prior_receipt_id)
        _eligible(c, s, old)
        stage = s['stages'][-1]
        _delta(c, s, old, receipt)
        if receipt['id'] in s['receipts']: raise ValueError('correction_receipt_id_conflict')
        if d.snapshot(c.project, s['files']) != stage['snapshot']: raise ValueError('review_snapshot_changed')
        if not c._design_ready(s): raise ValueError('correction_design_not_ready')
        proposal = c._proposal(s)
        if proposal: c._artifact(proposal)
        c._guard(stage['native'], stage['role'])
        n = stage['native']
        ledger = Ledger(n['guard_directory'], c.project, c.binding['coordinator'])
        with ledger.lock():
            op = ledger.read()['operations'][n['guard_operation_id']]
            evidence = op.get('exit_evidence', {})
            if (op.get('state') != 'released' or op.get('outcome') != 'succeeded' or
                    evidence.get('exact_worker') is not True or evidence.get('dispatch_id') != n['dispatch_id']):
                raise ValueError('correction_requires_exact_native_release')
        if len(s['stages']) >= s['policy']['max_dispatches']:
            raise ValueError('correction_no_remaining_review_budget')
        candidate = copy.deepcopy(s)
        candidate['stages'][-1]['result'] = receipt['result']
        del candidate['receipts'][old['id']]
        candidate['receipts'][receipt['id']] = receipt
        gates = c._gates(candidate)
        if gates['omissions'] or any(gates['statuses'].get(role) != 'pass'
                for role in s['plan']['implementation'] + ['visual_review']):
            raise ValueError('correction_required_gates_unmet')
        candidate['evidence_correction'] = dict(version=1, id=correction_id, instruction_ref=instruction_ref,
            prior_state_json=raw.decode(), prior_state_sha256=expected_state_sha256,
            prior_receipt_id=prior_receipt_id, receipt=receipt)
        c._stage(candidate, 'reviewer')
        candidate['integrity'] = d.digest({k:v for k,v in candidate.items() if k != 'integrity'})
        c._validate_plan_state(candidate)
        view = c._view(candidate)
        c._save(candidate)
        return view
