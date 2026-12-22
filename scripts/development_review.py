"""One opt-in verification continuation; source history is read-only, never migrated.

Hashes and canonical identities are coordinator assertions, not authentication.
Only standalone v2/v3, native-default, fully released source executions are supported.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import uuid

from lifecycle_io import digest, locked, private_file
from native_record import unique_object, reject_constant

MAX_INPUT = 1024 * 1024


def api():
    import development_workflow
    return development_workflow


def load(path, project, expected=None):
    """Bounded, private, no-follow reads; do not provision missing source directories."""
    p = Path(path)
    if not p.is_absolute() or str(p) != str(p.resolve(strict=True)):
        raise ValueError('review_canonical_private_path_required')
    private_file(p, project)
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or
                before.st_uid != os.getuid() or stat.S_IMODE(before.st_mode) != 0o600):
            raise ValueError('review_owner_private_regular_file_required')
        raw = stream.read(MAX_INPUT + 1)
        after = os.fstat(stream.fileno())
    def identity(s):
        return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns
    if len(raw) > MAX_INPUT or identity(before) != identity(after) or identity(after) != identity(p.lstat()):
        raise ValueError('review_source_changed_or_too_large')
    sha = hashlib.sha256(raw).hexdigest()
    if expected is not None and sha != expected:
        raise ValueError('review_source_hash_mismatch')
    value = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
    if not isinstance(value, dict):
        raise ValueError('review_object_required')
    return value, sha


def validate_link(link):
    d = api()
    d.exact(link, 'version controller controller_sha256 entry entry_sha256')
    if type(link['version']) is not int or link['version'] != 1:
        raise ValueError('unsupported_review_link_version')
    for key in ('controller', 'entry'):
        d.text(link[key])
        if not isinstance(link[key + '_sha256'], str) or not re.fullmatch('[a-f0-9]{64}', link[key + '_sha256']):
            raise ValueError('review_exact_source_hash_required')
    if link['controller'] == link['entry']:
        raise ValueError('review_distinct_source_files_required')
    return copy.deepcopy(link)


def locations(link):
    p = Path(link['controller'])
    return p.with_name(p.stem + '.review.json'), p.with_name(p.stem + '.review-entry.json')


def canonical_actor(provider, session):
    if (not isinstance(provider, str) or not re.fullmatch('[a-z][a-z0-9_-]{0,63}', provider) or
            not isinstance(session, str) or not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}', session)):
        raise ValueError('review_canonical_provider_session_required')
    return [provider, session]


def receipt_for(c, s, stage):
    rows = [r for r in s['receipts'].values() if r['stage_id'] == stage['id']]
    if len(rows) != 1:
        raise ValueError('review_exact_source_receipt_required')
    r = rows[0]
    if (r['binding'] != c.binding or r['native'] != stage['native'] or r['result'] != stage['result'] or
            r['observer'] != c.binding['coordinator'] or not r['source_tool']):
        raise ValueError('review_source_receipt_mismatch')
    return r


def result_valid(s, result):
    d = api()
    d.exact(result, 'outcome self_test snapshot acceptance findings')
    if result['outcome'] not in ('pass', 'changes_requested', 'fail', 'unverified') or result['self_test'] not in ('pass', 'fail', 'not_applicable', 'unverified'):
        raise ValueError('review_invalid_result')
    if not isinstance(result['acceptance'], dict) or result['acceptance'].keys() != s['acceptance'].keys() or any(v not in ('pass', 'fail', 'unverified') for v in result['acceptance'].values()):
        raise ValueError('review_original_ac_results_required')
    if not isinstance(result['snapshot'], str) or not re.fullmatch('[a-f0-9]{64}', result['snapshot']):
        raise ValueError('review_snapshot_required')
    if not isinstance(result['findings'], list) or len(result['findings']) > 128:
        raise ValueError('review_findings_required')
    for f in result['findings']:
        d.exact(f, 'ac_id required resolved detail')
        if f['ac_id'] not in s['acceptance'] or type(f['required']) is not bool or type(f['resolved']) is not bool:
            raise ValueError('review_invalid_finding')
        d.text(f['detail'])


def review_boundary(state):
    """An unreserved retry is not implementation when only review evidence is missing."""
    last = state['stages'][-1]
    if last['role'] == 'reviewer':
        return last, state
    if (state['phase'] != 'ready' or len(state['stages']) < 2 or
            last['role'] not in ('developer', 'frontend', 'backend') or
            any(last.get(k) is not None for k in ('intent', 'native', 'result'))):
        raise ValueError('review_source_not_quiescent_review_boundary')
    reviewed = state['stages'][-2]
    result = reviewed.get('result') or {}
    acceptance = result.get('acceptance', {})
    missing = {key for key, value in acceptance.items() if value == 'unverified'}
    if (reviewed['role'] != 'reviewer' or reviewed.get('native') is None or not missing or
            last['snapshot'] != (reviewed['snapshot'] if state['version'] == 3 else None) or
            acceptance.keys() != state['acceptance'].keys() or
            any(value not in ('pass', 'unverified') for value in acceptance.values()) or
            result.get('self_test') not in ('pass', 'not_applicable') or
            any(f['required'] and not f['resolved'] and f['ac_id'] not in missing
                for f in result.get('findings', []))):
        raise ValueError('review_source_not_quiescent_review_boundary')
    # The saved source and all its stages remain bound and are never rewritten.
    gates_state = dict(state, stages=state['stages'][:-1])
    return reviewed, gates_state


def source(c, link, acceptance, files):
    """Validate original gates without writing or importing historical executions."""
    d = api()
    from development_entry import Entry
    link = validate_link(link)
    if re.fullmatch(r'unit-[a-f0-9]{24}\.json', Path(link['controller']).name):
        raise ValueError('review_batch_source_unsupported')
    state, _ = load(link['controller'], c.project, link['controller_sha256'])
    journal, _ = load(link['entry'], c.project, link['entry_sha256'])
    if (state.get('version') not in (2, 3) or 'execution_profiles' in state or
            'evidence_correction' in state or journal.get('request', {}).get('verification_only') is not None):
        raise ValueError('review_unsupported_source_form')
    old = d.Controller(c.project, c.binding['request_id'], c.binding['coordinator'],
                       link['controller'], c.binding['coordinator_actor'])
    if old._read() != state or Entry(old, link['entry'])._read() != journal:
        raise ValueError('review_source_changed_during_validation')
    request, accepted = journal['request'], journal['policy_acceptance']
    if (journal['observation'] != 'before_controller' or journal['choice']['mode'] != 'workflow' or
            request['kind'] != 'development' or not request['review_required'] or
            request.get('execution_profiles') is not None or request.get('plan') != state.get('plan') or
            request['acceptance'] != acceptance or state['acceptance'] != acceptance or
            request['files'] != files or state['files'] != files or accepted is None or
            accepted['limits'] != state['policy'] or accepted['sha256'] != state['policy_source']['sha256']):
        raise ValueError('review_original_scope_or_admission_mismatch')
    if journal['native']['status'] != 'available':
        raise ValueError('review_source_native_not_available')
    canonical_actor(*d.actor_from_coordinator(c.binding['coordinator_actor']))
    last, gates_state = review_boundary(state)
    if (last['role'] != 'reviewer' or state['phase'] not in ('ready', 'completed', 'failed', 'exhausted') or
            (last['result'] is None and (last['intent'] is not None or last['native'] is not None))):
        raise ValueError('review_source_not_quiescent_review_boundary')
    snapshot = d.snapshot(c.project, files)
    authors, implemented = [], []
    for stage in state['stages']:
        n, r = stage['native'], stage['result']
        if n is None:
            if stage is not state['stages'][-1] or r is not None or stage['intent'] is not None:
                raise ValueError('review_incomplete_source_execution')
            continue
        d.native(n)
        if n['client'] != 'orca' or stage['intent'] != d.intent_for(n) or r is None:
            raise ValueError('review_incomplete_source_execution')
        canonical_actor(*d.actor(n))
        receipt_for(c, state, stage)
        if state['version'] == 2: result_valid(state, r)
        if stage['role'] in ('developer', 'frontend', 'backend', 'pre_design'):
            author = canonical_actor(*d.actor(n))
            if author not in authors: authors.append(author)
        if stage['role'] in ('developer', 'frontend', 'backend'):
            implemented.append(stage)
    required = state.get('plan', {}).get('implementation', ['developer'])
    selected = []
    for role in required:
        rows = [x for x in implemented if x['role'] == role]
        if not rows: raise ValueError('review_successful_implementation_required')
        stage = rows[-1]; r = stage['result']
        if (r['outcome'] != 'pass' or r['self_test'] != 'pass' or
                r['acceptance'] != {k: 'pass' for k in acceptance} or
                any(f['required'] and not f['resolved'] for f in r['findings']) or
                receipt_for(c, state, stage)['terminal'] != 'succeeded'):
            raise ValueError('review_successful_implementation_required')
        selected.append(stage['id'])
    if (not implemented or implemented[-1]['snapshot'] != snapshot or
            implemented[-1]['result']['snapshot'] != snapshot or last['snapshot'] != snapshot):
        raise ValueError('review_source_snapshot_changed')
    if state['version'] == 3:
        from development_plan import sequence
        gates = old._gates(gates_state)
        if gates['omissions'] or any(gates['statuses'].get(k) != 'pass' for k in sequence(state['plan'])[:-1]) or not old._design_ready(state):
            raise ValueError('review_required_prior_gates_not_passed')
    directories = {x['native']['guard_directory'] for x in state['stages'] if x['native']}
    if len(directories) != 1: raise ValueError('review_one_original_guard_required')
    # Recheck raw hashes after validation; no successful read is cached across calls.
    load(link['controller'], c.project, link['controller_sha256'])
    load(link['entry'], c.project, link['entry_sha256'])
    return old, state, journal, dict(snapshot=snapshot, authors=authors,
        implementation_stage_ids=selected, guard_directory=directories.pop())


def guard_source(c, prior, data, expected=None, current=None, fresh=False):
    """Use existing ledger data under its existing lock; never reset or replan it."""
    limits = dict(max_active_workers=1, max_dispatches_per_request=prior['policy']['max_dispatches'])
    if data['requests'].get(c.binding['request_id']) != limits:
        raise ValueError('review_original_guard_limits_required')
    ops = {k: v for k, v in data['operations'].items() if v['request_id'] == c.binding['request_id']}
    if not ops: raise ValueError('review_original_allocations_required')
    if expected is not None and (set(ops) - ({current} if current else set()) != set(expected) or
            any(k not in ops or digest(ops[k]) != h for k, h in expected.items())):
        raise ValueError('review_original_allocations_changed')
    for stage in prior['stages']:
        n = stage['native']
        if n is None: continue
        op = ops.get(n['guard_operation_id'], {})
        plan = op.get('plan', {}); usage = plan.get('usage_collection', {})
        evidence = op.get('exit_evidence', {})
        role = {'developer':'backend', 'reviewer':'verifier', 'pre_design':'designer',
                'visual_review':'designer', 'backend':'backend', 'frontend':'frontend'}[stage['role']]
        if (op.get('state') != 'released' or op.get('task_id') != n['task_id'] or
                op.get('dispatch_id') != n['dispatch_id'] or plan.get('project') != str(c.project) or
                usage.get('actor_id') != n['usage_actor_id'] or usage.get('role') != role or
                plan.get('model') is not None or plan.get('effort') is not None or
                plan.get('development_profile') is not None or evidence.get('exact_worker') is not True or
                evidence.get('dispatch_id') != n['dispatch_id'] or
                (receipt_for(c, prior, stage)['terminal'] == 'succeeded' and op.get('outcome') != 'succeeded')):
            raise ValueError('review_exact_prior_release_required')
    if any(op.get('state') != 'released' for k, op in ops.items() if k != current):
        raise ValueError('review_original_request_not_released')
    if fresh and len(ops) >= limits['max_dispatches_per_request']:
        raise ValueError('review_original_budget_exhausted')
    return {k: digest(v) for k, v in ops.items() if k != current}


def preflight(c, link, acceptance, files, entry_path, *, fresh=True):
    link = validate_link(link)
    destination, journal = locations(link)
    if c.path.absolute() != destination or Path(entry_path).absolute() != journal:
        raise ValueError('review_fixed_continuation_paths_required')
    old, prior, j, derived = source(c, link, acceptance, files)
    from dispatch_guard import Ledger
    ledger = Ledger(derived['guard_directory'], c.project, c.binding['coordinator'])
    with ledger.lock():
        operations = guard_source(c, prior, ledger.read(), fresh=fresh)
    return old, prior, j, dict(version=1, source=link, entry=str(journal),
                              **derived, prior_operations=operations)


class ReviewMixin:
    def begin(self, *, verification_only=None, review_entry=None, **kwargs):
        if verification_only is None:
            if review_entry is not None: raise ValueError('review_link_required')
            if api().direct_request(kwargs['kind'], kwargs['direct'], kwargs['native_available']):
                return super().begin(**kwargs)
            if self.path.exists():
                from lifecycle_io import read_json
                private_file(self.path, self.project)
                if read_json(self.path).get('version') == 4:
                    raise ValueError('review_link_required_on_resume')
            return super().begin(**kwargs)
        d = api()
        allowed = {'kind', 'direct', 'native_available', 'acceptance', 'files', 'expected_policy',
                   'plan', 'execution_profiles', 'profile_entry'}
        if set(kwargs) - allowed:
            raise ValueError('review_unsupported_combination')
        if (d.direct_request(kwargs['kind'], kwargs['direct'], kwargs['native_available']) or
                kwargs.get('plan') is not None or kwargs.get('execution_profiles') is not None or
                kwargs.get('profile_entry') is not None):
            raise ValueError('review_unsupported_combination')
        if kwargs['native_available'] is not True:
            return dict(decision='native_check_required' if kwargs['native_available'] is None else 'unavailable')
        files = d.paths(self.project, kwargs['files'])
        if self.path.exists():
            s = self._read()
            if s['review']['source'] != verification_only or s['review']['entry'] != str(Path(review_entry).absolute()) or s['acceptance'] != kwargs['acceptance'] or s['files'] != files:
                raise ValueError('review_resume_scope_conflict')
            return self.next()
        _, prior, j, binding = preflight(self, verification_only, kwargs['acceptance'], files, review_entry)
        expected = dict(sha256=prior['policy_source']['sha256'], limits=prior['policy'])
        candidate = d.policy_snapshot(self.project)
        if kwargs.get('expected_policy') != expected or candidate is None or dict(sha256=candidate['sha256'], limits=candidate['value']) != expected:
            raise ValueError('review_original_policy_required')
        with locked(self.path.with_suffix('.lock'), self.project):
            if self.path.exists(): return self._view(self._read())
            # Only new admissions re-open policy under the commit lock. Frozen
            # resumes above retain their accepted policy and native custody.
            actual = d.policy_snapshot(self.project)
            if actual != candidate:
                raise ValueError('policy_changed_during_admission')
            if kwargs.get('expected_policy') != expected or actual is None or dict(sha256=actual['sha256'], limits=actual['value']) != expected:
                raise ValueError('review_original_policy_required')
            stage = dict(id=uuid.uuid4().hex, role='reviewer', attempt=1, intent=None,
                         native=None, snapshot=binding['snapshot'], result=None)
            s = dict(version=4, binding=self.binding, policy=copy.deepcopy(prior['policy']),
                     policy_source=copy.deepcopy(prior['policy_source']), acceptance=copy.deepcopy(prior['acceptance']),
                     files=files, phase='ready', round=0, stages=[stage], receipts={}, integrity=None, review=binding)
            self._review_entry(s)
            self._save(s)
            return self._view(s)

    def _review_entry(self, s):
        from development_entry import Entry
        load(s['review']['entry'], self.project)
        j = Entry(self, s['review']['entry'])._read()
        _, prior, original, _ = source(self, s['review']['source'], s['acceptance'], s['files'])
        if (j['observation'] != 'before_controller' or j['choice']['mode'] != 'workflow' or
                j['request'] != dict(kind='development', acceptance=s['acceptance'], files=s['files'],
                                     review_required=True, verification_only=s['review']['source']) or
                j['native'] != original['native'] or j['policy_acceptance'] != original['policy_acceptance'] or
                s['policy'] != prior['policy'] or s['policy_source'] != prior['policy_source']):
            raise ValueError('review_entry_original_admission_required')
        return j

    def _read(self):
        # Preserve ordinary readers and their limits; only inspect the version here.
        from lifecycle_io import read_json
        private_file(self.path, self.project)
        raw = read_json(self.path)
        if raw.get('version') != 4: return super()._read()
        s, _ = load(self.path, self.project)
        d = api()
        d.exact(s, 'version binding policy policy_source acceptance files phase round stages receipts integrity review')
        if (type(s['version']) is not int or s['binding'] != self.binding or
                s['integrity'] != digest({k:v for k,v in s.items() if k != 'integrity'}) or
                s['round'] != 0 or s['phase'] not in ('ready','running','completed','failed','cancel_pending','cancelled') or
                not isinstance(s['stages'], list) or len(s['stages']) != 1):
            raise ValueError('review_state_invalid')
        b = d.exact(s['review'], 'version source entry snapshot authors implementation_stage_ids guard_directory prior_operations')
        if b['version'] != 1 or (self.path.absolute(), Path(b['entry'])) != locations(b['source']):
            raise ValueError('review_binding_invalid')
        _, prior, _, derived = source(self, b['source'], s['acceptance'], s['files'])
        if any(b[k] != v for k, v in derived.items()) or not isinstance(b['prior_operations'], dict):
            raise ValueError('review_source_binding_changed')
        self._review_entry(s)
        stage = d.exact(s['stages'][0], 'id role attempt intent native snapshot result')
        if stage['role'] != 'reviewer' or stage['attempt'] != 1 or not re.fullmatch('[a-f0-9]{32}', stage['id']) or stage['snapshot'] != b['snapshot']:
            raise ValueError('review_stage_invalid')
        if stage['intent'] is not None:
            d.validate_intent(stage['intent'])
            if stage['intent']['client'] != 'orca' or stage['intent']['guard_directory'] != b['guard_directory'] or stage['intent']['guard_operation_id'] in b['prior_operations']:
                raise ValueError('review_fresh_original_guard_intent_required')
        if stage['native'] is not None:
            d.native(stage['native'])
            if d.intent_for(stage['native']) != stage['intent']: raise ValueError('review_intent_mismatch')
            self._review_independent(s, stage['native'])
        if stage['result'] is not None:
            result_valid(s, stage['result'])
            if stage['native'] is None or stage['result']['snapshot'] != stage['snapshot']:
                raise ValueError('review_result_snapshot_or_native_mismatch')
            receipt_for(self, s, stage)
        if len(s['receipts']) != int(stage['result'] is not None): raise ValueError('review_orphan_receipts')
        return s

    def _review_independent(self, s, n):
        actor = canonical_actor(*api().actor(n))
        if actor in s['review']['authors'] or actor == canonical_actor(*api().actor_from_coordinator(self.binding['coordinator_actor'])):
            raise ValueError('independent_provider_session_required')

    def _reserve_guard(self, s, stage, intent, data):
        if s['version'] != 4: return
        b = s['review']
        if intent['guard_directory'] != b['guard_directory'] or intent['guard_operation_id'] in b['prior_operations']:
            raise ValueError('review_fresh_original_guard_intent_required')
        _, prior, _, _ = source(self, b['source'], s['acceptance'], s['files'])
        guard_source(self, prior, data, b['prior_operations'], fresh=True)

    def _pre_reserve(self, s, stage):
        if s['version'] != 4: return super()._pre_reserve(s, stage)
        self._review_entry(s)

    def _review_guard(self, s, *, released=False, terminal=None):
        from dispatch_guard import Ledger
        b = s['review']; stage = s['stages'][0]
        _, prior, _, _ = source(self, b['source'], s['acceptance'], s['files'])
        ledger = Ledger(b['guard_directory'], self.project, self.binding['coordinator'])
        with ledger.lock():
            data = ledger.read()
            current = stage['intent']['guard_operation_id'] if stage['intent'] else None
            guard_source(self, prior, data, b['prior_operations'], current=current)
            if released:
                op = data['operations'].get(current, {})
                evidence = op.get('exit_evidence', {})
                if op.get('state') != 'released' or evidence.get('exact_worker') is not True or evidence.get('dispatch_id') != stage['native']['dispatch_id']:
                    raise ValueError('review_exact_release_required')
                terminal = terminal or receipt_for(self, s, stage)['terminal']
                if terminal == 'succeeded' and op.get('outcome') != 'succeeded':
                    raise ValueError('review_native_terminal_mismatch')

    def attach(self, stage_id, execution):
        s = self._read()
        if s['version'] != 4: return super().attach(stage_id, execution)
        d = api(); execution = copy.deepcopy(d.native(execution))
        with locked(self.path.with_suffix('.lock'), self.project):
            s = self._read(); stage = s['stages'][0]
            if stage['id'] != stage_id or s['phase'] not in ('ready','running','cancel_pending') or stage['intent'] != d.intent_for(execution):
                raise ValueError('review_matching_prelaunch_intent_required')
            self._review_independent(s, execution)
            self._review_guard(s); self._guard(execution, 'reviewer')
            if stage['native'] is not None:
                if stage['native'] != execution: raise ValueError('worker_binding_conflict')
                return self._view(s)
            stage['native'] = execution
            if s['phase'] != 'cancel_pending': s['phase'] = 'running'
            self._save(s)
            return self._view(s)

    def _review_passed(self, s):
        stage = s['stages'][0]; r = stage['result']
        if not r: return False
        _, prior, _, _ = source(self, s['review']['source'], s['acceptance'], s['files'])
        previous = [f for x in prior['stages'] if x['role'] == 'reviewer' and x['result']
                    for f in x['result']['findings'] if f['required'] and not f['resolved']]
        return (r['outcome'] == 'pass' and r['self_test'] in ('pass','not_applicable') and
                r['acceptance'] == {k:'pass' for k in s['acceptance']} and
                not any(f['required'] and not f['resolved'] for f in r['findings']) and
                all(dict(f, resolved=True) in r['findings'] for f in previous) and
                receipt_for(self, s, stage)['terminal'] == 'succeeded')

    def complete(self, receipt):
        s = self._read()
        if s['version'] != 4: return super().complete(receipt)
        d = api(); receipt = copy.deepcopy(receipt)
        d.exact(receipt, 'id binding stage_id native observer source_tool terminal result')
        d.text(receipt['id']); d.text(receipt['source_tool']); d.native(receipt['native'])
        if receipt['binding'] != self.binding or receipt['observer'] != self.binding['coordinator'] or receipt['terminal'] not in ('succeeded','failed','cancelled','stopped'):
            raise ValueError('receipt_binding_mismatch')
        with locked(self.path.with_suffix('.lock'), self.project):
            s = self._read(); stage = s['stages'][0]
            if stage['native'] is None or receipt['native'] != stage['native']:
                raise ValueError('stale_or_wrong_worker')
            self._review_guard(s, released=True, terminal=receipt['terminal'])
            self._guard(receipt['native'], 'reviewer')
            if receipt['id'] in s['receipts']:
                if receipt != s['receipts'][receipt['id']]: raise ValueError('conflicting_receipt_replay')
                return self._view(s)
            if s['phase'] not in ('running','cancel_pending') or receipt['stage_id'] != stage['id'] or receipt['native'] != stage['native']:
                raise ValueError('stale_or_wrong_worker')
            result_valid(s, receipt['result'])
            if receipt['result']['snapshot'] != stage['snapshot']: raise ValueError('review_snapshot_changed')
            stage['result'] = receipt['result']; s['receipts'][receipt['id']] = receipt
            s['phase'] = ('cancelled' if s['phase'] == 'cancel_pending' else
                          'completed' if self._review_passed(s) else 'failed')
            self._save(s)
            return self._view(s)

    def _view(self, s):
        if s['version'] != 4: return super()._view(s)
        view = api().LegacyController._view(self, s)
        view.update(version=4, scope='verification_only', prior_evidence=copy.deepcopy(s['review']['source']),
                    reused_implementation=dict(stage_ids=s['review']['implementation_stage_ids'],
                        authors=s['review']['authors'], self_tests='pass', attribution='reused'),
                    historical_workflow_complete=False)
        return view

    def review_report(self, output, s):
        self._review_guard(s, released=s['stages'][0]['result'] is not None)
        old, prior, _, _ = source(self, s['review']['source'], s['acceptance'], s['files'])
        stage = s['stages'][0]; r = stage['result']
        if stage['native']:
            self._guard(stage['native'], 'reviewer')
            output['executions'] = [dict(role='reviewer', stage_id=stage['id'], native=stage['native'])]
        passed = s['phase'] == 'completed' and self._review_passed(s) and not output['omissions']
        status = 'pass' if passed else ('not_performed' if stage['native'] is None else 'pending' if r is None else
                  'failed' if r['outcome'] == 'fail' else 'changes_requested' if r['outcome'] == 'changes_requested' else 'unverified')
        output.update(version=3, scope='verification_only', workflow_complete=False,
                      verification_scope_complete=bool(passed), historical_phase=prior['phase'],
                      historical_workflow_complete=False, prior_evidence=copy.deepcopy(s['review']['source']),
                      reused_implementation=dict(stage_ids=s['review']['implementation_stage_ids'],
                                                 authors=s['review']['authors'], self_tests='pass', attribution='reused'),
                      self_tests='not_performed', execution_mode='native' if stage['native'] else 'solo',
                      independent_review=status, functionality=status, acceptance=r['acceptance'] if r else
                      {k:'unverified' for k in s['acceptance']}, reviewed_snapshot=stage['snapshot'] if passed else None)
        output['prior_required_findings'] = [copy.deepcopy(f) for x in prior['stages']
            if x['role'] == 'reviewer' and x['result'] for f in x['result']['findings']
            if f['required'] and not f['resolved']]
        output['unresolved_required_findings'] = [f for f in output['prior_required_findings']
            if r is None or dict(f, resolved=True) not in r['findings']]
        if r:
            output['unresolved_required_findings'].extend(f for f in r['findings'] if f['required'] and not f['resolved'])
        if prior['version'] == 3:
            _, gates_state = review_boundary(prior)
            output.update(old._quality_coverage(gates_state))
            output['functionality'] = status
            output['reused_gates'] = old._gates(gates_state)['statuses']
        if r and not passed: output['omissions'].append('review_failed_or_unverified_original_obligations')
        return output
