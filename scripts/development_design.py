"""Explicit technical design v1. Declarations are not design truth or a launcher."""
import copy
import json
import os
import re
import stat
from pathlib import Path
from contextlib import contextmanager

from lifecycle_io import digest, locked

TRIGGERS = {'structure', 'authorization', 'data_integrity', 'external_contract', 'failure_recovery'}
ROLES = {'design_author': 'architect', 'design_reviewer': 'verifier', 'developer': 'backend', 'reviewer': 'verifier'}


def guard_controller(binding, ledger):
    d = api()
    d.exact(binding, 'version controller entry entry_digest binding stage_id intent selection_hash design source')
    if type(binding['version']) is not int or binding['version'] != 1:
        raise ValueError('technical_design_invalid_launch_binding')
    for k in ('controller', 'entry'):
        d.text(binding[k])
        p = Path(binding[k])
        if not p.is_absolute() or str(p) != str(p.resolve(strict=True)):
            raise ValueError('technical_design_canonical_control_path_required')
    d.exact(binding['binding'], 'project request_id coordinator coordinator_actor')
    b = binding['binding']
    if b['project'] != str(ledger.project) or b['coordinator'] != ledger.coordinator:
        raise ValueError('technical_design_guard_scope_mismatch')
    return d.Controller(ledger.project, b['request_id'], b['coordinator'], binding['controller'], b['coordinator_actor'])


def guard_validate(ledger, request_id, operation_id, plan, limits, *, fresh, data=None):
    """Exact metadata is mandatory for supported technical-design dispatches."""
    binding = plan['technical_launch']; c = guard_controller(binding, ledger); s = c._read()
    stage = next((x for x in s['stages'] if x['id'] == binding['stage_id']), None)
    if (stage is None or stage.get('technical_launch') != binding or binding['binding'] != c.binding or
            request_id != c.binding['request_id'] or binding['intent'] != stage['intent'] or
            stage['intent']['guard_directory'] != str(ledger.path.parent) or stage['intent']['guard_operation_id'] != operation_id or
            plan.get('project') != str(c.project) or plan.get('usage_collection', {}).get('actor_id') != stage['intent']['usage_actor_id'] or
            plan.get('usage_collection', {}).get('role') != ROLES[stage['role']] or
            limits != dict(max_active_workers=1,max_dispatches_per_request=s['policy']['max_dispatches'])):
        raise ValueError('technical_design_guard_binding_mismatch')
    if (plan.get('action') != 'start' or plan.get('agent') != 'codex' or plan.get('worktree') != 'current' or
            any(plan.get(k) is not None for k in ('model','effort','development_profile','routing_choice','dispatch_brief','access_mode'))):
        raise ValueError('technical_design_guard_unsupported_combination')
    if fresh:
        if stage is not s['stages'][-1] or s['phase'] != 'ready' or stage['native'] is not None:
            raise ValueError('technical_design_launch_stage_not_ready')
        c._td_admit(s, stage, check_guard=False)
        if c._td_launch_binding(s,stage,stage['intent'],binding['entry']) != binding:
            raise ValueError('technical_design_launch_binding_stale')
        if data is not None: c._reserve_guard(s,stage,stage['intent'],data)
    return c


@contextmanager
def guard_invoke(ledger, request_id, operation_id, plan, limits):
    """Controller then ledger order matches reservation; hold through transport.

    Cooperative snapshots are not a hostile same-user filesystem boundary.
    """
    c = guard_controller(plan['technical_launch'], ledger)
    with locked(c.path.with_suffix('.lock'), c.project):
        with ledger.lock():
            data = ledger.read(); op = data['operations'].get(operation_id)
            if op is None or op['state'] != 'launching' or op['plan'] != plan:
                raise ValueError('technical_design_launch_custody_changed')
            guard_validate(ledger,request_id,operation_id,plan,limits,fresh=True,data=data)
            if any(key != operation_id and row['state'] in ('launching','unknown','not_started','bound')
                   for key,row in data['operations'].items()):
                raise ValueError('technical_design_serial_custody_required')
            for dependency in plan['depends_on']:
                dep=data['operations'].get(dependency,{})
                if dep.get('state')!='released' or dep.get('outcome')!='succeeded':
                    raise ValueError('technical_design_dependency_release_changed')
            yield


def api():
    import development_workflow
    return development_workflow


def validate_selection(value, acceptance):
    d = api()
    d.exact(value, 'version mode reason triggers user_control artifact readiness')
    if type(value['version']) is not int or value['version'] != 1 or value['mode'] not in ('required', 'low_risk'):
        raise ValueError('technical_design_invalid_selection')
    d.text(value['reason']); d.text(value['user_control'])
    ts = value['triggers']
    if not isinstance(ts, list) or len(ts) > 5 or any(t not in TRIGGERS for t in ts) or len(set(ts)) != len(ts):
        raise ValueError('technical_design_invalid_triggers')
    if ts and value['mode'] != 'required': raise ValueError('technical_design_risk_requires_review')
    if value['mode'] == 'required':
        d.paths(Path('/'), [value['artifact']], check_files=False)
    elif value['artifact'] is not None:
        raise ValueError('technical_design_low_risk_has_no_artifact')
    ready = value['readiness']
    if not isinstance(ready, dict) or set(ready) != set(acceptance):
        raise ValueError('technical_design_readiness_coverage_required')
    for row in ready.values():
        d.exact(row, 'method role prepared_input')
        for v in row.values(): d.text(v)
        if row['role'] not in ('backend', 'verifier', 'architect'):
            raise ValueError('technical_design_invalid_readiness_role')
        if any(v.strip().lower() in ('unknown', 'unverified', 'pending', 'none') for v in row.values()):
            raise ValueError('technical_design_readiness_setup_missing')
    return value


class DesignMixin:
    def begin(self, *, technical_design=None, **kwargs):
        if technical_design is not None and any(kwargs.get(k) is not None for k in ('plan', 'execution_profiles', 'verification_only', 'review_entry')):
            raise ValueError('technical_design_unsupported_combination')
        if kwargs.get('verification_only') is not None:
            from development_review import load, validate_link
            link = validate_link(kwargs['verification_only'])
            original, _ = load(link['controller'], self.project, link['controller_sha256'])
            if 'technical_design' in original: raise ValueError('technical_design_unsupported_combination')
        if technical_design is not None:
            validate_selection(technical_design, kwargs['acceptance'])
            if technical_design['artifact'] in kwargs['files']:
                raise ValueError('technical_design_artifact_must_be_separate')
        return super().begin(**kwargs, **({'technical_design': technical_design} if technical_design is not None else {}))

    def _read(self):
        s = super()._read()
        if 'technical_design' not in s: return s
        validate_selection(s['technical_design'], s['acceptance'])
        if s['version'] != 2 or 'execution_profiles' in s:
            raise ValueError('technical_design_unsupported_combination')
        expected = 'design_author' if s['technical_design']['mode'] == 'required' else 'developer'
        for stage in s['stages']:
            if stage['role'] != expected: raise ValueError('technical_design_invalid_stage_sequence')
            if stage['result'] is not None:
                self._td_result(s, stage, stage['result'])
                rs = [r for r in s['receipts'].values() if r['stage_id'] == stage['id']]
                if (stage['native'] is None or len(rs) != 1 or rs[0]['native'] != stage['native'] or
                        rs[0]['result'] != stage['result'] or rs[0]['observer'] != self.binding['coordinator'] or
                        rs[0]['terminal'] not in ('succeeded', 'failed', 'cancelled', 'stopped')):
                    raise ValueError('technical_design_receipt_binding_required')
                expected = {'design_author': 'design_reviewer', 'design_reviewer': 'developer',
                            'developer': 'reviewer', 'reviewer': 'developer'}[stage['role']]
                if not self._td_pass(stage['result']) or (stage['role'] == 'developer' and stage['result']['self_test'] != 'pass'):
                    expected = 'design_author' if stage['role'].startswith('design_') else 'developer'
        if len(s['receipts']) != sum(x['result'] is not None for x in s['stages']):
            raise ValueError('technical_design_orphan_receipt')
        return s

    def _td_artifact(self, s, binding=None):
        d = api(); path = s['technical_design']['artifact']
        # Bounded no-follow snapshot before/after the JSON read. Artifact is a
        # separate declared file, never inferred from an arbitrary filename.
        before = d.snapshot(self.project, [path])
        fd = os.open(self.project / path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode): raise ValueError('technical_design_artifact_not_regular')
            raw = stream.read(65537)
        if len(raw) > 65536: raise ValueError('technical_design_artifact_too_large')
        from native_record import unique_object, reject_constant
        a = json.loads(raw, object_pairs_hook=unique_object, parse_constant=reject_constant)
        if d.snapshot(self.project, [path]) != before: raise ValueError('technical_design_artifact_changed')
        d.exact(a, 'version requirements source implementation verification decisions questions')
        if type(a['version']) is not int or a['version'] < 1 or a['requirements'] != s['acceptance']:
            raise ValueError('technical_design_original_requirements_required')
        if a['verification'] != s['technical_design']['readiness']:
            raise ValueError('technical_design_readiness_binding_required')
        d.text(a['implementation'])
        if not isinstance(a['decisions'], list) or not 1 <= len(a['decisions']) <= 32:
            raise ValueError('technical_design_decisions_required')
        for row in a['decisions']:
            d.exact(row, 'dimension decision alternative evidence')
            for v in row.values(): d.text(v)
        if not isinstance(a['questions'], list) or len(a['questions']) > 32:
            raise ValueError('technical_design_questions_required')
        for q in a['questions']:
            d.exact(q, 'owner blocking resolved detail')
            if q['owner'] not in ('user', 'coordinator') or type(q['blocking']) is not bool or type(q['resolved']) is not bool:
                raise ValueError('technical_design_invalid_question')
            d.text(q['detail'])
        result = dict(version=a['version'], artifact_hash=before, source=a['source'],
                      requirements=digest(s['acceptance']), readiness=digest(a['verification']))
        if binding is not None and result != binding: raise ValueError('technical_design_stale_binding')
        return result, a

    def _td_independent(self, s, role, n):
        if n is None: return
        d = api()
        from development_review import canonical_actor
        who = canonical_actor(*d.actor(n))
        coordinator = canonical_actor(*d.actor_from_coordinator(self.binding['coordinator_actor']))
        excluded = ('design_author',) if role == 'design_reviewer' else ('design_author', 'developer') if role == 'reviewer' else ()
        if (role.startswith('design_') or role == 'reviewer') and (who == coordinator or any(
                x['native'] and x['role'] in excluded and canonical_actor(*d.actor(x['native'])) == who for x in s['stages'])):
            raise ValueError('technical_design_independent_session_required')

    def _td_pass(self, r):
        return r['outcome'] == 'pass' and r['self_test'] in ('pass', 'not_applicable') and all(v == 'pass' for v in r['acceptance'].values()) and not any(f['required'] and not f['resolved'] for f in r['findings'])

    def _guard(self, n, role):
        super()._guard(n, role)
        s = self._read()
        if 'technical_design' not in s: return
        from dispatch_guard import Ledger
        ledger = Ledger(n['guard_directory'],self.project,self.binding['coordinator'])
        with ledger.lock():
            data=ledger.read();plan=data['operations'][n['guard_operation_id']]['plan']
            stage=next(x for x in s['stages'] if x['intent']==api().intent_for(n))
            if stage.get('technical_launch') is None or plan.get('technical_launch')!=stage['technical_launch']:
                raise ValueError('technical_design_launch_binding_required')

    def _td_launch_binding(self, s, stage, intent, entry):
        from development_entry import Entry
        if entry is None: raise ValueError('technical_design_owning_entry_required')
        path = Path(entry)
        if not path.is_absolute() or str(path) != str(path.resolve(strict=True)):
            raise ValueError('technical_design_canonical_entry_required')
        journal = Entry(self, path)._read()
        if (journal['observation'] != 'before_controller' or journal['choice']['mode'] != 'workflow' or
                journal['request'].get('technical_design') != s['technical_design'] or
                journal['request']['acceptance'] != s['acceptance'] or journal['request']['files'] != s['files'] or
                journal['policy_acceptance'] is None or journal['policy_acceptance']['limits'] != s['policy'] or
                journal['policy_acceptance']['sha256'] != s['policy_source']['sha256']):
            raise ValueError('technical_design_owning_entry_mismatch')
        design = None
        if s['technical_design']['mode'] == 'required' and stage['role'] != 'design_author':
            design = self._td_artifact(s)[0]
        return dict(version=1, controller=str(self.path.absolute()), entry=str(path),
                    entry_digest=digest({k:journal[k] for k in ('binding','controller','request','choice','policy_acceptance','observation')}),
                    binding=self.binding, stage_id=stage['id'], intent=copy.deepcopy(intent),
                    selection_hash=digest(s['technical_design']), design=design,
                    source=api().snapshot(self.project, s['files']))

    def _td_result(self, s, stage, r):
        d = api(); d.exact(r, 'outcome self_test snapshot acceptance findings design')
        if r['outcome'] not in ('pass', 'fail', 'unverified', 'changes_requested') or r['self_test'] not in ('pass', 'fail', 'unverified', 'not_applicable'):
            raise ValueError('technical_design_invalid_result')
        if not isinstance(r['snapshot'], str) or not re.fullmatch('[a-f0-9]{64}', r['snapshot']): raise ValueError('technical_design_snapshot_required')
        if not isinstance(r['acceptance'], dict) or set(r['acceptance']) != set(s['acceptance']) or any(v not in ('pass', 'fail', 'unverified') for v in r['acceptance'].values()):
            raise ValueError('technical_design_ac_coverage_required')
        if not isinstance(r['findings'], list) or len(r['findings']) > 128: raise ValueError('technical_design_findings_required')
        for f in r['findings']:
            d.exact(f, 'ac_id required resolved detail')
            if f['ac_id'] not in s['acceptance'] or type(f['required']) is not bool or type(f['resolved']) is not bool: raise ValueError('technical_design_invalid_finding')
            d.text(f['detail'])
        # A new pass must explicitly carry forward and resolve earlier blockers;
        # dropping a failed review's finding cannot manufacture a clean result.
        if self._td_pass(r):
            old = {(f['ac_id'], f['detail']) for x in s['stages'] if x['attempt'] < stage['attempt'] and x['result']
                   for f in x['result']['findings'] if f['required'] and not f['resolved']}
            resolved = {(f['ac_id'], f['detail']) for f in r['findings'] if f['resolved']}
            if old - resolved: raise ValueError('technical_design_prior_blockers_not_rechecked')
        if s['technical_design']['mode'] == 'low_risk':
            if r['design'] is not None: raise ValueError('technical_design_unexpected_binding')
        else:
            d.exact(r['design'], 'version artifact_hash source requirements readiness')
            if type(r['design']['version']) is not int or r['design']['version'] < 1: raise ValueError('technical_design_invalid_version')
            for k in ('artifact_hash', 'source', 'requirements', 'readiness'):
                if not isinstance(r['design'][k], str) or not re.fullmatch('[a-f0-9]{64}', r['design'][k]): raise ValueError('technical_design_invalid_hash')

    def _td_gate(self, s, *, source=False, check_guard=True):
        if s['technical_design']['mode'] == 'low_risk': return []
        try:
            authors = [x for x in s['stages'] if x['role'] == 'design_author' and x['result']]
            reviews = [x for x in s['stages'] if x['role'] == 'design_reviewer' and x['result']]
            if not authors or not reviews: return ['technical_design_review_missing']
            a, r = authors[-1], reviews[-1]
            if r['attempt'] <= a['attempt']: return ['technical_design_review_missing']
            for x in (a, r):
                self._td_independent(s, x['role'], x['native'])
                if x['native'] is None or not self._td_pass(x['result']): return ['technical_design_review_unverified']
                rs = [v for v in s['receipts'].values() if v['stage_id'] == x['id']]
                if len(rs) != 1 or rs[0]['terminal'] != 'succeeded': return ['technical_design_review_unverified']
                if check_guard: self._guard(x['native'], x['role'])
            binding, artifact = self._td_artifact(s, r['result']['design'])
            if a['result']['design'] != binding or a['snapshot'] != binding['source'] or r['snapshot'] != binding['source']:
                return ['technical_design_stale_binding']
            if source and api().snapshot(self.project, s['files']) != binding['source']: return ['technical_design_source_changed']
            if any(q['blocking'] and not q['resolved'] for q in artifact['questions']): return ['technical_design_unresolved_question']
            return []
        except (ValueError, OSError, TypeError, KeyError):
            return ['technical_design_stale_or_unverified']

    def _pre_reserve(self, s, stage):
        if 'technical_design' not in s: return super()._pre_reserve(s, stage)
        self._td_admit(s, stage)

    def _td_admit(self, s, stage, *, check_guard=True):
        if stage['role'] in ('developer', 'reviewer'):
            first = not any(x['role'] == 'developer' and x['intent'] for x in s['stages'])
            missing = self._td_gate(s, source=first, check_guard=check_guard)
            if missing: raise ValueError(missing[0])
        if stage['role'] in ('design_author', 'design_reviewer'):
            if api().snapshot(self.project, s['files']) != stage['snapshot']: raise ValueError('technical_design_source_changed')
            if stage['role'] == 'design_reviewer': self._td_artifact(s, s['stages'][-2]['result']['design'])

    def _reserve_guard(self, s, stage, intent, data):
        if 'technical_design' not in s: return super()._reserve_guard(s, stage, intent, data)
        # Recheck under both controller and guard synchronization, immediately
        # before durable admission. Already-owned intent keeps unknown custody.
        self._td_admit(s, stage, check_guard=False)
        prior = [x['intent'] for x in s['stages'] if x['intent'] and x['id'] != stage['id']]
        if prior and any(x['guard_directory'] != intent['guard_directory'] for x in prior):
            raise ValueError('technical_design_original_guard_required')
        operations = data['operations']
        for x in prior:
            if operations.get(x['guard_operation_id'], {}).get('request_id') != self.binding['request_id']:
                raise ValueError('technical_design_original_quota_required')
        for x in s['stages']:
            n = x['native']
            if n is None: continue
            op = operations.get(n['guard_operation_id'], {})
            plan = op.get('plan', {}); usage = plan.get('usage_collection', {})
            limits = data['requests'].get(self.binding['request_id'], {})
            if (op.get('state') not in ('bound', 'released') or op.get('task_id') != n['task_id'] or
                    op.get('dispatch_id') != n['dispatch_id'] or plan.get('project') != str(self.project) or
                    usage.get('actor_id') != n['usage_actor_id'] or usage.get('role') != ROLES[x['role']] or
                    not usage.get('task_title') or plan.get('model') is not None or plan.get('effort') is not None or
                    plan.get('development_profile') is not None or limits.get('max_active_workers') != 1 or
                    limits.get('max_dispatches_per_request') != s['policy']['max_dispatches']):
                raise ValueError('technical_design_guard_binding_changed')

    def attach(self, stage_id, execution):
        s = self._read()
        if 'technical_design' not in s: return super().attach(stage_id, execution)
        d = api(); execution = copy.deepcopy(d.native(execution))
        with locked(self.path.with_suffix('.lock'), self.project):
            s = self._read(); stage = s['stages'][-1]
            if stage['id'] != stage_id or s['phase'] not in ('ready', 'running', 'cancel_pending'): raise ValueError('stale_stage')
            if stage['intent'] != d.intent_for(execution): raise ValueError('matching_prelaunch_intent_required')
            if stage['native'] is not None:
                if stage['native'] != execution: raise ValueError('worker_binding_conflict')
                return self._view(s)
            self._td_independent(s, stage['role'], execution)
            self._guard(execution, stage['role'])
            # Attach preserves custody even if approval drifted after reserve.
            stage['native'] = execution
            if s['phase'] != 'cancel_pending': s['phase'] = 'running'
            self._save(s); return self._view(s)

    def complete(self, receipt):
        s = self._read()
        if 'technical_design' not in s: return super().complete(receipt)
        d = api(); receipt = copy.deepcopy(receipt)
        d.exact(receipt, 'id binding stage_id native observer source_tool terminal result')
        d.text(receipt['id']); d.text(receipt['source_tool']); d.native(receipt['native'])
        if receipt['binding'] != self.binding or receipt['observer'] != self.binding['coordinator'] or receipt['terminal'] not in ('succeeded', 'failed', 'cancelled', 'stopped'): raise ValueError('receipt_binding_mismatch')
        with locked(self.path.with_suffix('.lock'), self.project):
            s = self._read()
            if receipt['id'] in s['receipts']:
                if s['receipts'][receipt['id']] != receipt: raise ValueError('conflicting_receipt_replay')
                return self._view(s)
            stage = s['stages'][-1]; r = receipt['result']
            if s['phase'] not in ('running', 'cancel_pending') or stage['id'] != receipt['stage_id'] or stage['native'] != receipt['native']: raise ValueError('stale_or_wrong_worker')
            self._guard(stage['native'], stage['role']); self._td_independent(s, stage['role'], stage['native']); self._td_result(s, stage, r)
            current = d.snapshot(self.project, s['files'])
            if r['snapshot'] != current or (stage['role'] != 'developer' and stage['snapshot'] != current): raise ValueError('technical_design_snapshot_changed')
            if s['technical_design']['mode'] == 'required':
                binding, artifact = self._td_artifact(s, r['design'])
                if stage['role'].startswith('design_') and binding['source'] != current: raise ValueError('technical_design_source_changed')
                if stage['role'] == 'design_reviewer' and s['stages'][-2]['result']['design'] != binding: raise ValueError('technical_design_stale_binding')
                if stage['role'] in ('developer', 'reviewer') and self._td_gate(s): raise ValueError('technical_design_review_not_ready')
                if self._td_pass(r) and any(q['blocking'] and not q['resolved'] for q in artifact['questions']): raise ValueError('technical_design_unresolved_question')
            stage['snapshot'] = current; stage['result'] = r; s['receipts'][receipt['id']] = receipt
            if s['phase'] == 'cancel_pending': s['phase'] = 'cancelled'
            elif receipt['terminal'] != 'succeeded': s['phase'] = 'failed'
            elif not self._td_pass(r) or (stage['role'] == 'developer' and r['self_test'] != 'pass'):
                needed = 4 if stage['role'].startswith('design_') else 2
                if s['round'] >= s['policy']['max_fix_rounds'] or len(s['stages']) + needed > s['policy']['max_dispatches']:
                    s['phase'] = 'exhausted'
                else:
                    s['round'] += 1; self._stage(s, 'design_author' if needed == 4 else 'developer')
            elif stage['role'] == 'reviewer': s['phase'] = 'completed'
            else: self._stage(s, {'design_author': 'design_reviewer', 'design_reviewer': 'developer', 'developer': 'reviewer'}[stage['role']])
            self._save(s); return self._view(s)

    def _stage(self, s, role):
        super()._stage(s, role)
        if 'technical_design' in s and s['phase'] == 'ready':
            s['stages'][-1]['snapshot'] = api().snapshot(self.project, s['files'])

    def _view(self, s):
        view = super()._view(s)
        if 'technical_design' not in s: return view
        stage = s['stages'][-1]; mapped = ROLES[stage['role']]
        view.update(technical_design=copy.deepcopy(s['technical_design']),
                    technical_launch=copy.deepcopy(stage.get('technical_launch')),
                    guard_arguments=['--development-state',str(self.path.absolute()),'--development-stage-id',stage['id']],
                    technical_design_omissions=self._td_gate(s), usage_role=mapped,
                    design_executions=[copy.deepcopy(x) for x in s['stages'] if x['role'].startswith('design_')],
                    instructions=[str(api().ROOT / 'roles' / ('backend-developer.md' if mapped == 'backend' else mapped + '.md')),
                                  str(api().ROOT / '.agents/skills' / ('ai-role-' + mapped) / 'SKILL.md')])
        return view

    def technical_report(self, output, s, j):
        omissions = self._td_gate(s)
        for x in s['stages']:
            if x['native']:
                self._guard(x['native'], x['role']); self._td_independent(s, x['role'], x['native'])
                output['executions'].append(dict(role=x['role'], stage_id=x['id'], native=x['native']))
        last = s['stages'][-1]
        complete = (s['phase'] == 'completed' and last['role'] == 'reviewer' and last['result'] and
                    self._td_pass(last['result']) and api().snapshot(self.project, s['files']) == last['snapshot'])
        if not complete: omissions.append('technical_design_functional_review_missing_or_stale')
        output['omissions'].extend(omissions)
        tests = [x['result']['self_test'] for x in s['stages'] if x['role'] == 'developer' and x['result']]
        output.update(technical_design=copy.deepcopy(s['technical_design']),
                      self_tests='pass' if tests and tests[-1] == 'pass' else 'unverified',
                      functionality='pass' if complete else 'unverified', reviewed_snapshot=last['snapshot'] if complete else None,
                      design_executions=[copy.deepcopy(x) for x in s['stages'] if x['role'].startswith('design_')],
                      technical_design_review='pass' if not self._td_gate(s) and s['technical_design']['mode'] == 'required' else 'not_performed' if s['technical_design']['mode'] == 'low_risk' else 'unverified',
                      independent_review='pass' if complete else 'unverified',
                      workflow_complete=bool(j and not output['omissions'] and complete),
                      execution_mode='native' if output['executions'] else 'solo')
        return output
