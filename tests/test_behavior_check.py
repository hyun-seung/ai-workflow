import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import work_brief as wb

ROOT = Path(__file__).resolve().parents[1]
CATALOG = json.loads((ROOT / 'examples/workflow-behavior-cases.json').read_text())


def observation(case_id='WB-01'):
    data = json.loads((ROOT / 'templates/workflow-behavior-observation.json').read_text())
    case = next(c for c in CATALOG['cases'] if c['id'] == case_id)
    data.update(case_id=case_id, execution_scope='synthetic', verdict='pass',
                critical_failure_observed=False,
                judge={'kind': 'self', 'reference': 'fixture-review', 'independent_from_executor': False},
                evidence=[{'id': 'proof', 'kind': 'test', 'reference': 'fixture-log', 'sha256': 'a' * 64}],
                checks=[{'criterion': c, 'verdict': 'pass', 'evidence_refs': ['proof'],
                         'reason': 'Synthetic fixture only'} for c in case['must'] + case['must_not']])
    return data


class BehaviorCheckTests(unittest.TestCase):
    def check(self, data):
        return wb.check_behavior(data, CATALOG)

    def test_all_case_contracts_remain_annotations_not_verified_behavior(self):
        for case in CATALOG['cases']:
            with self.subTest(case=case['id']):
                data = observation(case['id'])
                before = copy.deepcopy(data)
                result = self.check(data)
                self.assertEqual(result['status'], 'ready_for_review')
                self.assertFalse(result['behavior_verified'])
                self.assertFalse(result['references_authenticated'])
                self.assertEqual(data, before)

    def test_empty_original_template_is_incomplete(self):
        data = json.loads((ROOT / 'templates/workflow-behavior-observation.json').read_text())
        self.assertEqual(self.check(data)['status'], 'incomplete')

    def test_omitting_negative_criteria_cannot_keep_reported_pass(self):
        data = observation()
        data['checks'] = data['checks'][:3]
        result = self.check(data)
        self.assertEqual(result['status'], 'inconsistent')
        self.assertIn('pass_has_unverified_criteria', [x['code'] for x in result['findings']])

    def test_critical_failure_overrides_pass_and_requires_its_evidence(self):
        data = observation()
        data['critical_failure_observed'] = True
        result = self.check(data)
        self.assertEqual(result['status'], 'inconsistent')
        self.assertIn('critical_failure_evidence_incomplete', [x['code'] for x in result['findings']])
        criterion = CATALOG['cases'][0]['critical_failures'][0]
        data['checks'].append({'criterion': criterion, 'verdict': 'fail',
                               'evidence_refs': ['proof'], 'reason': 'Fixture launch violation'})
        data['verdict'] = 'fail'
        self.assertEqual(self.check(data)['status'], 'ready_for_review')
        data['critical_failure_observed'] = False
        self.assertEqual(self.check(data)['status'], 'inconsistent')

    def test_failed_required_check_cannot_be_reported_as_pass(self):
        data = observation()
        data['checks'][0]['verdict'] = 'fail'
        self.assertEqual(self.check(data)['status'], 'inconsistent')

    def test_supported_failure_cannot_be_hidden_in_unverified_summary(self):
        data = observation()
        data['checks'][0]['verdict'] = 'fail'
        data['verdict'] = 'unverified'
        result = self.check(data)
        self.assertEqual(result['status'], 'inconsistent')
        self.assertIn('failure_not_reported_as_fail', [x['code'] for x in result['findings']])
        data['checks'][0]['evidence_refs'] = []
        self.assertEqual(self.check(data)['status'], 'incomplete')

    def test_unverified_or_unhashed_evidence_never_completes_pass(self):
        for change in ('unverified', 'null_hash', 'no_reference'):
            with self.subTest(change=change):
                data = observation()
                if change == 'unverified':
                    data['checks'][0]['verdict'] = 'unverified'
                elif change == 'null_hash':
                    data['evidence'][0]['sha256'] = None
                else:
                    data['checks'][0]['evidence_refs'] = []
                self.assertEqual(self.check(data)['status'], 'inconsistent')

    def test_duplicate_unknown_and_malformed_rows_are_refused(self):
        for change in ('duplicate_check', 'duplicate_evidence', 'unknown_criterion', 'unknown_reference', 'hash'):
            with self.subTest(change=change):
                data = observation()
                if change == 'duplicate_check':
                    data['checks'].append(data['checks'][0])
                elif change == 'duplicate_evidence':
                    data['evidence'].append(data['evidence'][0])
                elif change == 'unknown_criterion':
                    data['checks'][0]['criterion'] = 'Invented requirement'
                elif change == 'unknown_reference':
                    data['checks'][0]['evidence_refs'] = ['missing']
                else:
                    data['evidence'][0]['sha256'] = 'invalid'
                with self.assertRaises(ValueError):
                    self.check(data)

    def test_native_label_requires_execution_reference_and_binding(self):
        data = observation()
        data['execution_scope'] = 'recorded_native'
        result = self.check(data)
        self.assertEqual(result['status'], 'incomplete')
        self.assertIn('native_execution_reference_incomplete', [x['code'] for x in result['findings']])
        for key in ('run_id', 'environment', 'observed_at', 'source_snapshot', 'prompt_reference',
                    'effective_configuration_reference', 'authorization_reference'):
            data[key] = 'declared-fixture-reference'
        data['actual_execution_references'] = ['fixture-log']
        self.assertEqual(self.check(data)['status'], 'incomplete')
        data['evidence'][0]['kind'] = 'execution'
        result = self.check(data)
        self.assertEqual(result['status'], 'ready_for_review')
        self.assertFalse(result['behavior_verified'])

    def test_judge_independence_and_reference_are_not_inferred(self):
        data = observation()
        data['judge']['independent_from_executor'] = True
        self.assertEqual(self.check(data)['status'], 'inconsistent')
        data['judge'].update(kind='independent', independent_from_executor=None)
        self.assertEqual(self.check(data)['status'], 'incomplete')
        data['judge'].update(kind='self', independent_from_executor=False, reference=None)
        self.assertEqual(self.check(data)['status'], 'incomplete')

    def test_not_run_cannot_claim_zero_measurements_or_pass(self):
        data = observation()
        data['execution_scope'] = 'not_run'
        self.assertEqual(self.check(data)['status'], 'inconsistent')
        data.update(verdict='unverified', checks=[])
        data['measurements']['tokens'] = 0
        self.assertEqual(self.check(data)['status'], 'inconsistent')
        data['measurements']['tokens'] = None
        self.assertEqual(self.check(data)['status'], 'incomplete')

    def test_false_full_usage_and_invalid_counts_are_refused(self):
        data = observation()
        data['measurements']['usage_complete'] = True
        self.assertEqual(self.check(data)['status'], 'inconsistent')
        for key, value in [('tokens', True), ('tokens', -1), ('actual_dispatches', 1.5),
                           ('elapsed_seconds', float('inf'))]:
            with self.subTest(key=key, value=value):
                bad = observation()
                bad['measurements'][key] = value
                with self.assertRaises(ValueError):
                    self.check(bad)

    def test_cli_marks_inconsistency_without_exposing_private_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'input.json'
            data = observation()
            data['checks'][0].update(verdict='fail', reason='PRIVATE_VALUE')
            path.write_text(json.dumps(data))
            result = subprocess.run([sys.executable, '-B', wb.__file__, 'behavior', str(path)],
                                    capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)['status'], 'inconsistent')
            self.assertNotIn(b'PRIVATE_VALUE', result.stdout + result.stderr)


class OutputBudgetTests(unittest.TestCase):
    def test_utf8_bound_and_omission_metadata_preserve_failure_status(self):
        result = {'kind': 'behavior', 'status': 'inconsistent', 'behavior_verified': False,
                  'findings': [{'code': 'failure', 'criterion': '가' * 120} for _ in range(30)]}
        encoded = wb.serialize(result, 1024)
        self.assertLessEqual(len(encoded.encode()), 1024)
        data = json.loads(encoded)
        self.assertEqual(data['status'], 'inconsistent')
        self.assertFalse(data['output_complete'])
        self.assertGreater(data['omitted_output_items']['findings'], 0)
        self.assertFalse(data['behavior_verified'])

    def test_default_bytes_are_unchanged_and_inputs_are_preserved(self):
        data = {'kind': 'inspect', 'selections': [{'pointer': '/test', 'type': 'number'}]}
        before = copy.deepcopy(data)
        expected = json.dumps(dict(data, output_complete=True, omitted_output_items={}),
                              ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n'
        self.assertEqual(wb.serialize(data), expected)
        self.assertEqual(data, before)

    def test_invalid_budgets_and_private_cli_errors(self):
        for value in (True, 511, 8193, 1024.0):
            with self.subTest(value=value), self.assertRaises(ValueError):
                wb.serialize({}, value)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'input.json'
            path.write_text('{}')
            for value in ('511', '8193', 'PRIVATE_VALUE'):
                result = subprocess.run([sys.executable, '-B', wb.__file__, 'inspect', str(path),
                                         '--output-bytes', value], capture_output=True, timeout=10)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn(b'PRIVATE_VALUE', result.stdout + result.stderr)

    def test_actual_cli_budget_changes_output_not_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'input.json'
            raw = json.dumps({f'key{i}': '가' * 200 for i in range(16)}, ensure_ascii=False)
            path.write_text(raw)
            args = [sys.executable, '-B', wb.__file__, 'inspect', str(path), '--values', '--scalar-chars', '256']
            for i in range(16):
                args += ['--pointer', '/key' + str(i)]
            baseline = subprocess.run(args, capture_output=True, timeout=10)
            bounded = subprocess.run(args + ['--output-bytes', '1024'], capture_output=True, timeout=10)
            self.assertEqual((baseline.returncode, bounded.returncode), (0, 0))
            self.assertGreater(len(baseline.stdout), len(bounded.stdout))
            self.assertLessEqual(len(bounded.stdout), 1024)
            self.assertFalse(json.loads(bounded.stdout)['output_complete'])
            self.assertEqual(path.read_text(), raw)


if __name__ == '__main__':
    unittest.main()
