"""Bounded synthetic completion and real CLI regressions, without providers."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_development_workflow as fixtures
from test_development_workflow import execution
import development_workflow as dw
import development_result as dr


def report_for(receipt, role, verdict='pass'):
    return dict(version=1, verdict=verdict, basis='Synthetic targeted check', role=role,
                receipt_id=receipt['id'], **{k: copy.deepcopy(receipt[k]) for k in
                ('binding', 'stage_id', 'native', 'source_tool', 'terminal', 'result')})


class ResultTests(unittest.TestCase):
    setUp = fixtures.DevelopmentWorkflowTests.setUp
    write_policy = fixtures.DevelopmentWorkflowTests.write_policy
    begin = fixtures.DevelopmentWorkflowTests.begin
    receipt = fixtures.DevelopmentWorkflowTests.receipt
    prepare = fixtures.DevelopmentWorkflowTests.prepare
    attach = fixtures.DevelopmentWorkflowTests.attach

    def start(self):
        v = self.attach(self.begin(), execution())
        self.r = self.receipt(v)
        self.report = report_for(self.r, v['role'])
        self.file = self.root / 'report.json'
        self.write_report()
        return v

    def write_report(self):
        self.file.write_text(json.dumps(self.report))

    def unchanged(self, operation):
        before = {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file() and
                  p not in (self.file, self.root / 'receipt.json')}
        with self.assertRaises(ValueError): operation()
        for p, raw in before.items(): self.assertEqual(raw, p.read_bytes(), str(p))

    def submit(self):
        return self.c.complete_report(self.r, result_report=self.file)

    def cli(self, *extra, omit_report=False):
        f = self.root / 'receipt.json'; f.write_text(json.dumps(self.r))
        return subprocess.run([sys.executable, str(dw.ROOT / 'scripts/development_workflow.py'),
            'complete', '--project', str(self.project), '--request-id', 'request-example',
            '--coordinator', 'coordinator-example', '--coordinator-actor', 'example/coordinator',
            '--state', str(self.state), '--input', str(f),
            *([] if omit_report else ['--result-report', str(self.file)]), *extra],
            capture_output=True, text=True, timeout=10)

    def test_typed_success_restart_replay_and_single_read(self):
        self.start()
        with patch.object(dr, 'read_report', wraps=dr.read_report) as read:
            v = self.submit(); self.assertEqual(read.call_count, 1)
        self.assertEqual(v['role'], 'reviewer')
        before = self.state.read_bytes()
        self.c = dw.Controller(self.project, 'request-example', 'coordinator-example', self.state, 'example/coordinator')
        self.submit(); self.assertEqual(before, self.state.read_bytes())
        v = self.attach(v, execution('review'))
        self.r = self.receipt(v); self.report = report_for(self.r, 'reviewer'); self.write_report()
        self.assertEqual(self.submit()['phase'], 'completed')

    def test_sentence_verdict_and_parent_translation_rejected(self):
        self.start()
        self.report['verdict'] = 'pass for a/b: targeted checks'
        self.write_report(); self.unchanged(self.submit)
        self.report['verdict'] = 'pass'; self.write_report()
        for wrong in ('unverified', 'fail'):
            self.r['result']['acceptance']['AC1'] = wrong
            self.unchanged(self.submit)

    def test_missing_types_identity_stage_source_and_basis(self):
        self.start(); original = copy.deepcopy(self.report)
        mutations = [dict(version=True), dict(verdict=True), dict(verdict=None), dict(basis=''),
                     dict(role='reviewer'), dict(stage_id='stale'), dict(receipt_id='other'),
                     dict(source_tool='other'), dict(binding={}), dict(native=execution('wrong'))]
        for change in mutations:
            with self.subTest(change=change):
                self.report = dict(original, **change); self.write_report(); self.unchanged(self.submit)
        for key in original:
            self.report = copy.deepcopy(original); del self.report[key]
            self.write_report(); self.unchanged(self.submit)

    def test_criteria_self_test_and_findings_cannot_pass(self):
        self.start(); original = copy.deepcopy(self.report)
        for result_change in (dict(acceptance={}), dict(self_test='fail'), dict(self_test='unverified'),
                dict(findings=[dict(ac_id='AC1', required=True, resolved=False, detail='Required failure')]),
                dict(acceptance={'AC1': 'pass for tests', 'AC2': 'pass'})):
            with self.subTest(change=result_change):
                self.report = copy.deepcopy(original); self.report['result'].update(result_change)
                self.r['result'] = copy.deepcopy(self.report['result'])
                self.write_report(); self.unchanged(self.submit)

    def test_stale_snapshot_unchanged(self):
        self.start(); (self.project / 'app.py').write_text('value = 2\n')
        self.unchanged(self.submit)

    def test_proper_failure_and_required_finding(self):
        self.start()
        self.r['result'].update(outcome='fail', self_test='fail', acceptance={k:'fail' for k in self.ac},
            findings=[dict(ac_id='AC1', required=True, resolved=False, detail='Failure')])
        self.report = report_for(self.r, 'developer', 'fail'); self.write_report()
        self.assertEqual(self.submit()['phase'], 'failed')

    def test_legitimate_unverified_retained(self):
        self.start(); v = self.submit(); v = self.attach(v, execution('review'))
        self.r = self.receipt(v, outcome='changes_requested', acceptance={k:'unverified' for k in self.ac})
        self.report = report_for(self.r, 'reviewer', 'unverified'); self.write_report()
        self.assertEqual(self.submit()['role'], 'developer')
        stored = self.c._read()
        self.assertEqual(stored['round'], 1)
        self.assertEqual(stored['receipts'][self.r['id']]['result']['acceptance']['AC1'], 'unverified')

    def test_report_read_value_is_used_without_reopen(self):
        self.start(); original = dr.read_report(self.file)
        def read(path):
            self.file.write_text('{invalid')
            return original
        with patch.object(dr, 'read_report', side_effect=read) as mocked:
            self.assertEqual(self.submit()['role'], 'reviewer'); mocked.assert_called_once()

    def test_cli_success_and_private_errors(self):
        self.start(); self.report['verdict'] = 'pass for a/b'; self.write_report()
        before = self.state.read_bytes(); result = self.cli()
        self.assertEqual(result.returncode, 2); self.assertEqual(json.loads(result.stdout), {'error':'result_verdict_enum_required'})
        self.assertEqual(before, self.state.read_bytes())
        self.report['verdict'] = 'pass'; self.write_report()
        self.r['result']['acceptance']['AC1'] = 'unverified'
        result = self.cli(); self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {'error':'result_receipt_conflict'})
        self.assertEqual(before, self.state.read_bytes())
        self.r['result']['acceptance']['AC1'] = 'pass'
        result = self.cli(); self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)['role'], 'reviewer')

    def test_cli_hostile_inputs_and_arguments_unchanged(self):
        self.start(); before = self.state.read_bytes()
        for raw in ('{', '[]', '{"a":1,"a":2}', '['*1000 + '0' + ']'*1000,
                    '{"x":'+ '['*25+'0'+']'*25+'}', ' '*65537, '{"version": NaN}'):
            self.file.write_text(raw); result = self.cli()
            self.assertEqual(result.returncode, 2)
            self.assertEqual(set(json.loads(result.stdout)), {'error'})
            self.assertLess(len(result.stdout), 200); self.assertEqual(result.stderr, '')
            self.assertEqual(before, self.state.read_bytes())
        self.file.unlink()
        for linked in (False, True):
            if linked: self.file.symlink_to(self.root / 'receipt.json')
            result = self.cli(); self.assertEqual(result.returncode, 2)
            self.assertEqual(set(json.loads(result.stdout)), {'error'})
            self.assertEqual(before, self.state.read_bytes())
        for raw in ('[]', '{"id":0,"id":1}', ' '*65537):
            hostile = self.root / 'hostile-receipt.json'; hostile.write_text(raw)
            result = self.cli('--input', str(hostile))
            self.assertEqual(result.returncode, 2)
            self.assertEqual(set(json.loads(result.stdout)), {'error'})
            self.assertEqual(before, self.state.read_bytes())
        result = self.cli('--input', str(self.root / 'missing-receipt.json'))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(set(json.loads(result.stdout)), {'error'})
        result = self.cli('--capture-manifest', 'private-must-not-echo')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stderr), {'error':'development_invalid_arguments'})
        result = self.cli('--private-secret-arg')
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stderr), {'error':'development_invalid_arguments'})

    def test_extended_state_rejected_before_completion(self):
        self.start(); state = self.c._read()
        for extension in ('plan', 'technical_design', 'execution_profiles'):
            with patch.object(self.c, '_read', return_value=dict(state, **{extension:{}})):
                self.unchanged(self.submit)


    def durable_bytes(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob('*')
                if p.is_file() and p.name not in ('report.json', 'receipt.json')}

    def test_developer_future_review_criterion_api(self):
        self.ac['AC2'] = 'Later independent reviewer verifies acceptance'
        self.start(); self.r['result']['acceptance']['AC2'] = 'unverified'
        self.report = report_for(self.r, 'developer'); self.write_report()
        v = self.submit()
        self.assertEqual((v['phase'], v['role']), ('ready', 'reviewer'))
        s = self.c._read()
        self.assertEqual(s['round'], 0)
        self.assertEqual(s['receipts'][self.r['id']]['result']['acceptance']['AC2'], 'unverified')
        before = self.durable_bytes(); self.submit(); self.assertEqual(before, self.durable_bytes())
        v = self.attach(v, execution('review'))
        self.r = self.receipt(v, acceptance={'AC1': 'pass', 'AC2': 'unverified'})
        self.report = report_for(self.r, 'reviewer'); self.write_report()
        self.unchanged(self.submit)
        # New explicit reviewer evidence, never a fabricated developer pass.
        self.r['result']['acceptance']['AC2'] = 'pass'
        self.report = report_for(self.r, 'reviewer'); self.write_report()
        self.assertEqual(self.submit()['phase'], 'completed')

    def test_future_review_criterion_actual_cli_and_guards(self):
        self.ac['AC2'] = 'Later independent reviewer verifies acceptance'
        self.start(); self.r['result']['acceptance']['AC2'] = 'unverified'
        original = copy.deepcopy(self.r)
        for changes in (dict(self_test='fail'), dict(self_test='unverified'),
                        dict(findings=[dict(ac_id='AC1', required=True, resolved=False, detail='Actual defect')]),
                        dict(acceptance={'AC1': 'fail', 'AC2': 'unverified'})):
            self.r = copy.deepcopy(original); self.r['result'].update(changes)
            self.report = report_for(self.r, 'developer'); self.write_report()
            before = self.durable_bytes(); result = self.cli()
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertEqual(before, self.durable_bytes())
        self.r = copy.deepcopy(original); self.report = report_for(self.r, 'developer'); self.write_report()
        self.r['result']['acceptance']['AC2'] = 'pass'
        before = self.durable_bytes(); result = self.cli()
        self.assertEqual(json.loads(result.stdout), {'error':'result_receipt_conflict'})
        self.assertEqual(result.returncode, 2); self.assertEqual(before, self.durable_bytes())
        self.r = original; result = self.cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        v = json.loads(result.stdout)
        self.assertEqual((v['phase'], v['role']), ('ready', 'reviewer'))
        self.assertEqual(self.c._read()['receipts'][self.r['id']]['result']['acceptance']['AC2'], 'unverified')
        v = self.attach(v, execution('review'))
        self.r = self.receipt(v, acceptance={'AC1':'pass', 'AC2':'unverified'})
        self.report = report_for(self.r, 'reviewer'); self.write_report()
        before = self.durable_bytes(); result = self.cli()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout), {'error':'result_pass_conflict'})
        self.assertEqual(before, self.durable_bytes())

    def test_unplanned_batch_future_review_criterion_and_guards(self):
        import test_development_parallel as parallel_fixtures
        t = parallel_fixtures.ParallelTests(); t.setUp(); self.addCleanup(t.doCleanups)
        t.args['plan']['acceptance']['ACfuture'] = 'Later independent review'
        t.units[0]['acceptance_ids'].append('ACfuture')
        t.enter(); v = t.launch('a')
        r = dict(id='future-a', binding=v['binding'], stage_id=v['stage_id'], native=v['native'],
                 observer='coordinator-example', source_tool='synthetic-worker-show', terminal='succeeded',
                 result=dict(outcome='pass', self_test='pass', snapshot=dw.snapshot(t.project,v['files']),
                             acceptance={'ACa':'pass','ACfuture':'unverified'},findings=[]))
        p = t.root / 'report.json'
        def save(role): p.write_text(json.dumps(report_for(r, role)))
        def snap():
            return {str(f.relative_to(t.root)):f.read_bytes() for f in t.root.rglob('*')
                    if f.is_file() and f != p}
        def reject():
            before = snap()
            with self.assertRaises(ValueError): t.batch.complete(unit_id='a',receipt=r,result_report=p)
            self.assertEqual(before,snap())
        save('developer'); original=copy.deepcopy(r)
        for change in (dict(self_test='fail'),dict(self_test='unverified'),
                       dict(findings=[dict(ac_id='ACa',required=True,resolved=False,detail='Actual defect')])):
            r=copy.deepcopy(original);r['result'].update(change);save('developer');reject()
        r=copy.deepcopy(original);save('developer')
        r['result']['acceptance']['ACfuture']='pass';reject()
        r=original
        out=t.batch.complete(unit_id='a',receipt=r,result_report=p)
        self.assertEqual((out['phase'],out['role']),('ready','reviewer'))
        c=t.batch.controller(t.batch._read(),t.batch._unit(t.batch._read(),'a'))
        self.assertEqual(c._read()['receipts'][r['id']]['result']['acceptance']['ACfuture'],'unverified')
        self.assertEqual(c._read()['round'],0)
        t.release(v['native']['guard_operation_id']);v=t.launch('a')
        r.update(id='future-review-a',stage_id=v['stage_id'],native=v['native']);save('reviewer');reject()
        r['result']['acceptance']['ACfuture']='pass';save('reviewer')
        self.assertEqual(t.batch.complete(unit_id='a',receipt=r,result_report=p)['phase'],'completed')

    def test_required_api_cli_replay_and_corrupt_proof(self):
        self.args['result_requirement'] = 'required'
        v = self.start()
        self.unchanged(lambda: self.c.complete(self.r))
        self.unchanged(lambda: self.c._complete(self.r))
        before = self.state.read_bytes()
        denied = self.cli(omit_report=True)
        self.assertEqual(denied.returncode, 2)
        self.assertEqual(json.loads(denied.stdout)['error'], 'result_report_required')
        self.assertEqual(before, self.state.read_bytes())
        self.assertEqual(self.cli('--result-report', str(self.file)).returncode, 0)
        saved = self.state.read_bytes()
        self.assertEqual(self.cli('--result-report', str(self.file)).returncode, 0)
        self.assertEqual(saved, self.state.read_bytes())
        self.assertEqual(self.c.next()['checked_results'][0]['status'], 'checked')
        self.unchanged(lambda: self.c.complete(self.r))
        self.report['basis'] = 'Different assertion'; self.write_report()
        self.unchanged(self.submit)
        state = self.c._read()
        state['result_proofs'][self.r['id']]['canonical_report_sha256'] = '0' * 64
        self.c._save(state)
        self.assertEqual(self.c.next()['phase'], 'result_proof_required')
        self.unchanged(self.submit)

    def test_required_selection_types_and_unsupported_before_state(self):
        for bad in (True, False, 1, {}, [], 'optional', ''):
            with self.assertRaises(ValueError): self.c.begin(**self.args, result_requirement=bad)
            self.assertFalse(self.state.exists())
        for extra in ('plan', 'technical_design', 'execution_profiles', 'verification_only'):
            with self.assertRaises(ValueError):
                self.c.begin(**self.args, result_requirement='required', **{extra: {}})
            self.assertFalse(self.state.exists())

    def test_required_future_review_handoff_and_missing_map(self):
        self.args['result_requirement'] = 'required'; self.start()
        self.r['result']['acceptance']['AC2'] = 'unverified'
        self.report = report_for(self.r, 'developer'); self.write_report()
        self.assertEqual(self.submit()['role'], 'reviewer')
        state = self.c._read(); del state['result_proofs']; self.c._save(state)
        self.assertTrue(self.c.next()['result_omissions'])
        self.unchanged(lambda: self.c.reserve(state['stages'][-1]['id'], dw.intent_for(execution('reviewer'))))

    def test_required_actual_cli_admission_bounded_and_frozen(self):
        source = self.root / 'admission.json'
        command = [sys.executable, str(dw.ROOT / 'scripts/development_workflow.py'),
            'begin', '--project', str(self.project), '--request-id', 'request-example',
            '--coordinator', 'coordinator-example', '--coordinator-actor', 'example/coordinator',
            '--state', str(self.state), '--input', str(source), '--result-requirement', 'required']
        for raw in ('{"kind":"development","kind":"small_change"}', '[' * 80 + '0' + ']' * 80, 'x' * 65537):
            source.write_text(raw)
            denied = subprocess.run(command, capture_output=True, text=True, timeout=10)
            self.assertEqual(denied.returncode, 2); self.assertFalse(self.state.exists())
            self.assertEqual(json.loads(denied.stdout)['error'], 'result_invalid_or_unavailable_input')
        source.write_text(json.dumps(self.args))
        accepted = subprocess.run(command, capture_output=True, text=True, timeout=10)
        self.assertEqual(accepted.returncode, 0, accepted.stdout)
        self.assertEqual(json.loads(accepted.stdout)['result_requirement'], 'required')
        before = self.state.read_bytes()
        again = subprocess.run(command, capture_output=True, text=True, timeout=10)
        self.assertEqual(again.returncode, 0); self.assertEqual(before, self.state.read_bytes())
