import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import workflow_experience as ex

ROOT = Path(__file__).resolve().parents[1]


class ExperienceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.source = self.directory / 'summary.json'
        self.payload = {'quality': {'status': 'pass', 'reviewer': 'independent'},
                        'conditions': {'verified': True}, 'source': {'verified': True}}
        for key, tokens in (('baseline', 100), ('candidate', 80)):
            self.payload[key] = dict(id=key, completion='AC1', scope='whole task',
                                     outcome='pass', tokens=tokens, time_ms=tokens)
        self.data = dict(schema=1, authorized=True, domain='fictional', task_type='review',
                         change='smaller brief', applicability='same criteria',
                         limitations='synthetic only', outcome='helped', claim='tokens',
                         confounded=False, evidence={})
        self.sync()
        self.kw = dict(root=str(ROOT), project=str(ROOT), allowed_files=[str(self.source)])

    def sync(self, raw=None):
        self.source.write_bytes(raw if raw is not None else json.dumps(self.payload).encode())
        self.source.chmod(0o600)
        sha = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.data['evidence'] = {s: dict(path=str(self.source), sha256=sha, pointer='/' + s) for s in ex.SLOTS}

    def assess(self):
        return ex.assess(self.data, **self.kw)

    def test_positive(self):
        result = self.assess()
        self.assertTrue(result['evidence_complete'])
        self.assertTrue(result['positive_candidate_eligible'])
        self.assertEqual(result['candidate_minus_baseline'], -20)
        self.assertFalse(result['automation_allowed'])

    def test_negative_outcomes_preserved(self):
        for outcome in ('hurt', 'no_effect', 'inconclusive'):
            with self.subTest(outcome=outcome):
                self.data['outcome'] = outcome
                r = self.assess()
                self.assertTrue(r['evidence_complete'])
                self.assertFalse(r['positive_candidate_eligible'])
                self.assertEqual(r['declaration']['outcome'], outcome)

    def test_quality_and_verification_gates(self):
        original = copy.deepcopy(self.payload)
        for slot, key, value in [('quality', 'status', 'fail'), ('quality', 'status', 'unknown'),
                                 ('quality', 'reviewer', 'self'), ('source', 'verified', False),
                                 ('conditions', 'verified', False), ('candidate', 'outcome', 'fail')]:
            with self.subTest(slot=slot, value=value):
                self.payload = copy.deepcopy(original)
                self.payload[slot][key] = value
                self.sync()
                self.assertFalse(self.assess()['positive_candidate_eligible'])

    def test_missing_and_confounded(self):
        self.data['confounded'] = True
        self.assertTrue(self.assess()['evidence_complete'])
        self.assertFalse(self.assess()['positive_candidate_eligible'])
        self.data['evidence']['quality'] = None
        self.assertFalse(self.assess()['evidence_complete'])

    def test_comparison_and_unknown_counters(self):
        original = copy.deepcopy(self.payload)
        for key, value in [('id', 'baseline'), ('scope', 'partial'), ('completion', 'different'),
                           ('tokens', None), ('tokens', 100), ('tokens', 120), ('outcome', 'unknown')]:
            with self.subTest(key=key, value=value):
                self.payload = copy.deepcopy(original)
                self.payload['candidate'][key] = value
                self.sync()
                self.assertFalse(self.assess()['positive_candidate_eligible'])
                if value is None:
                    self.assertIsNone(self.assess()['candidate_minus_baseline'])

    def test_bad_shapes(self):
        for key, value in [('schema', True), ('authorized', False), ('change', ''),
                           ('claim', 'bytes'), ('confounded', 1)]:
            original = copy.deepcopy(self.data)
            self.data[key] = value
            with self.subTest(key=key), self.assertRaises(ex.ExperienceError):
                self.assess()
            self.data = original
        self.payload['candidate']['tokens'] = True
        self.sync()
        with self.assertRaises(ex.ExperienceError):
            self.assess()

    def test_duplicate_and_pointer(self):
        self.data['evidence']['candidate'] = self.data['evidence']['baseline']
        with self.assertRaisesRegex(ex.ExperienceError, '^duplicate_evidence$'):
            self.assess()
        self.sync()
        self.data['evidence']['candidate']['pointer'] = '/missing'
        with self.assertRaisesRegex(ex.ExperienceError, '^invalid_evidence_pointer$'):
            self.assess()

    def test_drift_missing_and_permission(self):
        self.source.write_text('{}')
        with self.assertRaisesRegex(ex.ExperienceError, '^evidence_changed$'):
            self.assess()
        self.source.unlink()
        with self.assertRaises(ex.ExperienceError):
            self.assess()
        self.sync()
        self.source.chmod(0o644)
        with self.assertRaises(ex.ExperienceError):
            self.assess()

    def test_malformed_depth_size(self):
        for raw in (b'{', b'{"a":1,"a":2}', b'[' * 13 + b']' * 13,
                    b' ' * (ex.MAX_EVIDENCE + 1), b'{"a":NaN}', b'\xff'):
            with self.subTest(size=len(raw)):
                self.sync(raw)
                with self.assertRaises(ex.ExperienceError):
                    self.assess()

    def test_exclusive_record(self):
        path = self.directory / 'record.json'
        ex.record(self.data, output=str(path), **self.kw)
        original = path.read_bytes()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(ex.ExperienceError, '^record_exists$'):
            ex.record(self.data, output=str(path), **self.kw)
        self.assertEqual(path.read_bytes(), original)

    def test_paths(self):
        with self.assertRaises(ex.ExperienceError):
            ex.record(self.data, output=str(ROOT / 'unwanted.json'), **self.kw)
        link = self.directory / 'link.json'
        link.symlink_to(self.source)
        with self.assertRaises(ex.ExperienceError):
            ex.assess(self.data, **dict(self.kw, allowed_files=[str(link)]))
        with self.assertRaises(ex.ExperienceError):
            ex.assess(self.data, **dict(self.kw, allowed_files=[]))

    def cli(self, *args):
        return subprocess.run([sys.executable, '-B', str(ROOT / 'scripts/workflow_experience.py'), *args],
                              capture_output=True, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))

    def test_actual_cli_and_private_errors(self):
        inp = self.directory / 'input.json'
        inp.write_text(json.dumps(self.data))
        inp.chmod(0o600)
        args = ['--input', str(inp), '--root', str(ROOT), '--project', str(ROOT), '--allow', str(self.source)]
        result = self.cli('assess', *args)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertTrue(json.loads(result.stdout)['positive_candidate_eligible'])
        out = self.directory / 'cli-record.json'
        self.assertEqual(self.cli('record', *args, '--output', str(out)).returncode, 0)
        self.assertEqual(self.cli('record', *args, '--output', str(out)).stdout, b'{"error": "record_exists"}\n')
        inp.write_text('{private secret')
        for argv in [('assess', *args), ('secret-private-value',), ('assess', '--secret', str(inp))]:
            result = self.cli(*argv)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stderr, b'')
            self.assertNotIn(b'private', result.stdout.replace(b'invalid_private_input', b''))

    def test_import_help_side_effect_free(self):
        before = sorted(self.directory.iterdir())
        self.assertEqual(self.cli('--help').returncode, 0)
        result = subprocess.run([sys.executable, '-B', '-c', 'import workflow_experience'],
                                cwd=self.directory, env=dict(os.environ, PYTHONPATH=str(ROOT / 'scripts')),
                                capture_output=True)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b'', b''))
        self.assertEqual(sorted(self.directory.iterdir()), before)

    def test_empty_evidence_record_preserves_unknown(self):
        self.data['evidence'] = dict.fromkeys(ex.SLOTS)
        self.data['outcome'] = 'inconclusive'
        result = ex.record(self.data, output=str(self.directory / 'unknown.json'), **self.kw)
        self.assertFalse(result['evidence_complete'])
        self.assertFalse(result['positive_candidate_eligible'])
        self.assertIsNone(result['candidate_minus_baseline'])

    def test_hardlink_and_noncanonical_paths(self):
        alias = self.directory / 'alias.json'
        os.link(self.source, alias)
        with self.assertRaises(ex.ExperienceError):
            self.assess()
        alias.unlink()
        with self.assertRaises(ex.ExperienceError):
            ex.assess(self.data, **dict(self.kw, allowed_files=[str(self.directory) + '/../x']))

    def test_size_and_read_only(self):
        original = self.source.read_bytes()
        self.assess()
        self.assertEqual(self.source.read_bytes(), original)
        self.data['change'] = 'x' * (ex.MAX_INPUT + 1)
        with self.assertRaisesRegex(ex.ExperienceError, '^size_limit$'):
            self.assess()
        with self.assertRaisesRegex(ex.ExperienceError, '^size_limit$'):
            ex.encoded({'value': 'x' * ex.MAX_OUTPUT}, ex.MAX_OUTPUT)

    def test_strict_evidence_shapes_and_both_null_counters(self):
        self.payload['baseline']['tokens'] = None
        self.payload['candidate']['tokens'] = None
        self.sync()
        self.assertIsNone(self.assess()['candidate_minus_baseline'])
        self.assertFalse(self.assess()['positive_candidate_eligible'])
        self.payload['quality']['unexpected'] = 'ignored?'
        self.sync()
        with self.assertRaises(ex.ExperienceError):
            self.assess()

    def test_numeric_successful_completion_api(self):
        for metric in ('tokens', 'time_ms'):
            for baseline in ('pass', 'fail', 'unknown'):
                for candidate in ('pass', 'fail', 'unknown'):
                    with self.subTest(metric=metric, baseline=baseline, candidate=candidate):
                        self.data['claim'] = metric
                        self.payload['baseline']['outcome'] = baseline
                        self.payload['candidate']['outcome'] = candidate
                        self.sync()
                        result = self.assess()
                        self.assertEqual(result['positive_candidate_eligible'],
                                         baseline == candidate == 'pass')
                        self.assertEqual('baseline_not_passed' in result['reasons'], baseline != 'pass')
                        self.assertEqual('candidate_not_passed' in result['reasons'], candidate != 'pass')
                        self.assertEqual(result['evidence_complete'], 'unknown' not in (baseline, candidate))
                        self.assertEqual(result['candidate_minus_baseline'],
                                         None if 'unknown' in (baseline, candidate) else -20)

    def test_numeric_successful_completion_actual_cli(self):
        inp = self.directory / 'numeric-input.json'
        for metric in ('tokens', 'time_ms'):
            for baseline in ('pass', 'fail', 'unknown'):
                for candidate in ('pass', 'fail', 'unknown'):
                    with self.subTest(metric=metric, baseline=baseline, candidate=candidate):
                        self.data['claim'] = metric
                        self.payload['baseline']['outcome'] = baseline
                        self.payload['candidate']['outcome'] = candidate
                        self.sync()
                        inp.write_text(json.dumps(self.data))
                        inp.chmod(0o600)
                        cli = self.cli('assess', '--input', str(inp), '--root', str(ROOT),
                                       '--project', str(ROOT), '--allow', str(self.source))
                        self.assertEqual((cli.returncode, cli.stderr), (0, b''))
                        result = json.loads(cli.stdout)
                        self.assertEqual(result, self.assess())
                        self.assertEqual(result['positive_candidate_eligible'],
                                         baseline == candidate == 'pass')
                        self.assertEqual('baseline_not_passed' in result['reasons'], baseline != 'pass')

    def test_failed_observation_recording_and_qualitative_transition(self):
        self.payload['baseline']['outcome'] = 'fail'
        self.sync()
        self.data['claim'] = 'qualitative'
        result = self.assess()
        self.assertTrue(result['positive_candidate_eligible'])
        self.assertIsNone(result['candidate_minus_baseline'])
        for outcome in ('helped', 'hurt', 'no_effect', 'inconclusive'):
            with self.subTest(outcome=outcome):
                self.data['outcome'] = outcome
                self.data['claim'] = 'tokens'
                path = self.directory / (outcome + '-record.json')
                result = ex.record(self.data, output=str(path), **self.kw)
                self.assertFalse(result['positive_candidate_eligible'])
                self.assertIn('baseline_not_passed', result['reasons'])
                self.assertEqual(json.loads(path.read_bytes())['declaration']['outcome'], outcome)
                original = path.read_bytes()
                with self.assertRaisesRegex(ex.ExperienceError, '^record_exists$'):
                    ex.record(self.data, output=str(path), **self.kw)
                self.assertEqual(path.read_bytes(), original)
