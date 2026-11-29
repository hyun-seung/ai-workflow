"""Synthetic evidence-binding recovery, never claims actual UI/native verification."""
import copy
import hashlib
import json
import unittest
from unittest.mock import patch
import test_development_plan as p
import test_development_workflow as f
import development_workflow as dw
from dispatch_guard import Ledger


class EvidenceCorrectionTests(unittest.TestCase):
    setUp = f.DevelopmentWorkflowTests.setUp
    write_policy = f.DevelopmentWorkflowTests.write_policy
    unchanged_failure = f.DevelopmentWorkflowTests.unchanged_failure
    launch = p.PlanTests.launch
    entry = p.PlanTests.entry
    strict_receipt = p.PlanTests.strict_receipt
    frontend_receipt = p.PlanTests.frontend_receipt
    visual_receipt = p.PlanTests.visual_receipt
    current_capture = p.PlanTests.current_capture

    def blocked(self, rounds=0):
        self.p.update(max_dispatches=7, max_fix_rounds=rounds); self.write_policy()
        v = self.c.complete(self.frontend_receipt(self.launch(self.entry(p.strict_plan()))))
        if rounds:
            r = self.strict_receipt(self.launch(v))
            r['result']['outcome'] = 'changes_requested'
            v = self.c.complete(r)
            v = self.c.complete(self.frontend_receipt(self.launch(v)))
        v = self.launch(v)
        original = self.strict_receipt(v)
        original['result']['visual_quality']['observations']['hierarchy']['implementation_ref'] = 'detail-image'
        self.assertEqual(self.c.complete(original)['phase'], 'exhausted')
        n = v['native']; ledger = Ledger(n['guard_directory'], self.project, 'coordinator-example')
        data = ledger.read(); op = data['operations'][n['guard_operation_id']]
        op.update(state='released', outcome='succeeded', exit_evidence=dict(exact_worker=True, dispatch_id=n['dispatch_id']))
        ledger.write(data)
        fixed = copy.deepcopy(original); fixed['id'] += '-correction'
        fixed['source_tool'] += '; explicit binding correction'
        fixed['result']['visual_evidence'].append(dict(self.current_capture(), source_ref='detail-image'))
        self.original_bytes = self.state.read_bytes(); self.original = original
        self.args_fix = dict(correction_id='correction-1', instruction_ref='explicit-user-repair',
            expected_state_sha256=hashlib.sha256(self.original_bytes).hexdigest(), prior_receipt_id=original['id'], receipt=fixed)
        self.ledger = ledger
        return v

    def test_recovery_preserves_original_bytes_budget_round_and_entry_requires_final_review(self):
        self.blocked(rounds=1)
        before = self.c._read(); ledger = self.ledger.path.read_bytes()
        v = self.c.correct_evidence(**self.args_fix)
        after = self.c._read()
        self.assertEqual((v['role'], v['phase']), ('reviewer', 'ready'))
        self.assertEqual(after['round'], 1); self.assertEqual(before['policy'], after['policy'])
        self.assertEqual(after['evidence_correction']['prior_state_json'].encode(), self.original_bytes)
        self.assertEqual(self.ledger.path.read_bytes(), ledger)
        self.assertFalse(self.e.report()['workflow_complete'])
        r = self.visual_receipt(self.launch(v), [])
        self.c.complete(r)
        self.assertTrue(self.e.report()['workflow_complete'])
        raw = self.state.read_bytes()
        self.c.correct_evidence(**self.args_fix)
        self.assertEqual(raw, self.state.read_bytes())

    def test_replay_identical_is_noop_conflict_rejected(self):
        self.blocked(); self.c.correct_evidence(**self.args_fix)
        raw = self.state.read_bytes(); self.c.correct_evidence(**self.args_fix)
        self.assertEqual(raw, self.state.read_bytes())
        self.unchanged_failure(lambda:self.c.correct_evidence(**dict(self.args_fix, instruction_ref='changed')))

    def test_invalid_binding_outcomes_observations_evidence_and_hash_leave_state_unchanged(self):
        self.blocked()
        mutations = [
            lambda a:a.update(expected_state_sha256='0'*64),
            lambda a:a.update(prior_receipt_id='missing'),
            lambda a:a['receipt'].update(stage_id='0'*32),
            lambda a:a['receipt']['binding'].update(request_id='other'),
            lambda a:a['receipt']['native'].update(dispatch_id='other'),
            lambda a:a['receipt'].update(observer='other'),
            lambda a:a['receipt'].update(terminal='failed'),
            lambda a:a['receipt']['result'].update(outcome='fail'),
            lambda a:a['receipt']['result']['acceptance'].update(AC1='fail'),
            lambda a:a['receipt']['result'].update(findings=[dict(required=False)]),
            lambda a:a['receipt']['result']['visual_quality']['observations']['hierarchy'].update(detail='new observation'),
            lambda a:a['receipt']['result']['visual_evidence'].pop(0),
            lambda a:a['receipt']['result']['visual_evidence'][-1].update(source_ref='unreported'),
            lambda a:a['receipt']['result']['visual_evidence'][-1].update(snapshot='0'*64),
            lambda a:a['receipt']['result']['visual_evidence'][-1].update(implementation_stage_id='0'*32),
            lambda a:a['receipt']['result']['visual_evidence'][-1].update(observer='other'),
        ]
        for mutate in mutations:
            a = copy.deepcopy(self.args_fix); mutate(a)
            self.unchanged_failure(lambda:self.c.correct_evidence(**a))

    def test_freshness_and_exact_release_required(self):
        self.blocked()
        (self.project/'app.py').write_text('changed')
        self.unchanged_failure(lambda:self.c.correct_evidence(**self.args_fix))
        (self.project/'app.py').write_text('value = 1\n')
        base = self.ledger.read()
        op_id = self.original['native']['guard_operation_id']
        for change in (dict(state='bound'), dict(outcome='failed'), dict(exit_evidence={}),
                       dict(exit_evidence=dict(exact_worker=True, dispatch_id='other'))):
            data = copy.deepcopy(base); data['operations'][op_id].update(change); self.ledger.write(data)
            self.unchanged_failure(lambda:self.c.correct_evidence(**self.args_fix))

    def test_incomplete_references_or_other_gates_cannot_advance(self):
        self.blocked()
        a = copy.deepcopy(self.args_fix)
        a['receipt']['result']['visual_evidence'][-1]['source_ref'] = 'synthetic-reference-image'
        a['receipt']['result']['visual_evidence'][-1].update(subject='design_reference', provenance='design_reference', implementation_stage_id=None)
        self.unchanged_failure(lambda:self.c.correct_evidence(**a))
        with patch.object(self.c, '_design_ready', return_value=False):
            self.unchanged_failure(lambda:self.c.correct_evidence(**self.args_fix))
        with patch.object(self.c, '_review_collision', return_value=True):
            self.unchanged_failure(lambda:self.c.correct_evidence(**self.args_fix))

    def test_active_and_later_stage_rejected_and_atomic_write_failure_preserves_original(self):
        self.blocked()
        with patch.object(self.c, '_save', side_effect=OSError('simulated failed persistence')):
            self.unchanged_failure(lambda:self.c.correct_evidence(**self.args_fix))
        before = self.c._read()
        for phase in ('running', 'cancel_pending', 'failed', 'cancelled'):
            s = copy.deepcopy(before); s['phase'] = phase; self.c._save(s)
            a = dict(self.args_fix, expected_state_sha256=hashlib.sha256(self.state.read_bytes()).hexdigest())
            self.unchanged_failure(lambda:self.c.correct_evidence(**a))
        self.state.write_bytes(self.original_bytes)
        v = self.c.correct_evidence(**self.args_fix); self.launch(v)
        self.unchanged_failure(lambda:self.c.correct_evidence(**dict(self.args_fix, correction_id='second')))

    def test_audit_tamper_rejected_even_with_recomputed_outer_integrity(self):
        self.blocked(); self.c.correct_evidence(**self.args_fix)
        s = self.c._read(); s['evidence_correction']['prior_state_json'] += ' '
        self.c._save(s)
        with self.assertRaisesRegex(ValueError, 'original_hash'): self.c._read()


if __name__ == '__main__': unittest.main()
