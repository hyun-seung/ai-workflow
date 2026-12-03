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
        self.directory = Path(self.tmp.name).resolve()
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

    def saved_ref(self, name, **changes):
        data = copy.deepcopy(self.data)
        data.update(changes)
        path = self.directory / name
        ex.record(data, output=str(path), **self.kw)
        return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())

    def query(self, refs, limit=3):
        return dict(schema=1, authorized=True, query=dict(domain='fictional', task_type='review',
                                                        claim='tokens'), records=refs, limit=limit)

    def test_recall_order_counts_exact_and_duplicates(self):
        refs = [self.saved_ref('a.json'), self.saved_ref('excluded.json', domain='other'),
                self.saved_ref('b.json', outcome='hurt'),
                self.saved_ref('c.json', outcome='no_effect'),
                self.saved_ref('d.json', outcome='inconclusive')]
        duplicate = self.directory / 'duplicate.json'
        duplicate.write_bytes(Path(refs[0]['path']).read_bytes())
        duplicate.chmod(0o600)
        refs.extend([refs[0], dict(path=str(duplicate), sha256=refs[0]['sha256'])])
        result = ex.recall(self.query(refs, 2), **self.kw)
        self.assertEqual((result['matched'], result['returned'], result['omitted']), (4, 2, 2))
        self.assertEqual([r['outcome'] for r in result['records']], ['helped', 'hurt'])
        self.assertTrue(result['requires_review'])
        self.assertFalse(result['automation_allowed'])
        self.assertEqual(result['authenticity'], 'caller_declared_not_authenticated')
        self.assertEqual(result['causality'], 'not_established')
        self.assertNotIn('evidence', result['records'][0])
        self.assertEqual(result, ex.recall(self.query(refs, 2), **self.kw))
        for key in ('domain', 'task_type', 'claim'):
            q = self.query(refs)
            q['query'][key] = 'qualitative' if key == 'claim' else 'REVIEW'
            self.assertEqual(ex.recall(q, **self.kw)['matched'], 0)

    def test_recall_negative_missing_confounded(self):
        refs = [self.saved_ref('hurt.json', outcome='hurt'),
                self.saved_ref('zero.json', outcome='no_effect'),
                self.saved_ref('missing.json', outcome='inconclusive',
                               evidence=dict.fromkeys(ex.SLOTS))]
        result = ex.recall(self.query(refs), **self.kw)
        self.assertEqual([r['outcome'] for r in result['records']], ['hurt', 'no_effect', 'inconclusive'])
        self.assertIn('missing_evidence', result['records'][2]['reasons'])
        confounded = self.saved_ref('confounded.json', confounded=True)
        self.assertIn('confounded', ex.recall(self.query([confounded]), **self.kw)['records'][0]['reasons'])

    def test_recall_recompute_hash_and_isolation(self):
        ref = self.saved_ref('record.json')
        q = self.query([ref])
        with self.assertRaisesRegex(ex.ExperienceError, '^evidence_not_allowed$'):
            ex.recall(q, **dict(self.kw, allowed_files=[]))
        original = Path(ref['path']).read_bytes()
        for field, value in [('positive_candidate_eligible', False), ('reasons', []),
                              ('candidate_minus_baseline', 0), ('schema', True),
                              ('evidence_complete', 1)]:
            altered = json.loads(original)
            if field == 'reasons':
                value = ['forged']
            altered[field] = value
            Path(ref['path']).write_text(json.dumps(altered))
            ref['sha256'] = hashlib.sha256(Path(ref['path']).read_bytes()).hexdigest()
            with self.subTest(field=field), self.assertRaisesRegex(ex.ExperienceError, '^assessment_changed$'):
                ex.recall(q, **self.kw)
        Path(ref['path']).write_bytes(original)
        with self.assertRaisesRegex(ex.ExperienceError, '^record_changed$'):
            ex.recall(q, **self.kw)
        ref['sha256'] = hashlib.sha256(original).hexdigest()
        self.source.write_text('{}')
        with self.assertRaisesRegex(ex.ExperienceError, '^evidence_changed$'):
            ex.recall(q, **self.kw)

    def test_recall_limits_types_and_private_records(self):
        ref = self.saved_ref('record.json')
        q = self.query([ref])
        for key, value in [('schema', True), ('authorized', 1), ('limit', True), ('limit', 0),
                           ('limit', 4), ('records', []), ('records', [ref] * 11),
                           ('query', {'domain': 'fictional', 'task_type': 'review', 'claim': 'unknown'})]:
            bad = copy.deepcopy(q)
            bad[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ex.ExperienceError):
                ex.recall(bad, **self.kw)
        with self.assertRaises(ex.ExperienceError):
            ex.recall(q, **dict(self.kw, allowed_files=[str(self.source)] * 51))
        with self.assertRaises(ex.ExperienceError):
            ex.recall(q, **dict(self.kw, allowed_files=[str(self.source)] * 2))
        path = Path(ref['path'])
        original = path.read_bytes()
        for raw in (b'{', b'{"x":1,"x":2}', b'['*13+b']'*13, b'{"x":NaN}',
                    b' '* (ex.MAX_OUTPUT+1), b'\xff'):
            path.write_bytes(raw)
            ref['sha256'] = hashlib.sha256(raw).hexdigest()
            with self.subTest(raw_size=len(raw)), self.assertRaises(ex.ExperienceError):
                ex.recall(q, **self.kw)
        path.write_bytes(original)
        ref['sha256'] = hashlib.sha256(original).hexdigest()
        for mode in (0o644, 0o400):
            path.chmod(mode)
            with self.assertRaises(ex.ExperienceError):
                ex.recall(q, **self.kw)
        path.chmod(0o600)
        alias = self.directory / 'alias-record.json'
        os.link(path, alias)
        with self.assertRaises(ex.ExperienceError):
            ex.recall(q, **self.kw)
        alias.unlink()
        alias.symlink_to(path)
        with self.assertRaises(ex.ExperienceError):
            ex.recall(self.query([dict(path=str(alias), sha256=ref['sha256'])]), **self.kw)

    def test_recall_actual_cli_private_arguments_and_no_writes(self):
        ref = self.saved_ref('record.json')
        inp = self.directory / 'query.json'
        inp.write_text(json.dumps(self.query([ref])))
        inp.chmod(0o600)
        args = ['--input', str(inp), '--root', str(ROOT), '--project', str(ROOT), '--allow', str(self.source)]
        before = {p.name: p.read_bytes() for p in self.directory.iterdir()}
        result = self.cli('recall', *args)
        self.assertEqual((result.returncode, result.stderr), (0, b''))
        self.assertEqual(json.loads(result.stdout), ex.recall(self.query([ref]), **self.kw))
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.directory.iterdir()})
        for argv in [('--input=PRIVATE',), ('--inp', 'PRIVATE'), ('--unknown=PRIVATE',),
                     (*args, '--output=PRIVATE'), (*args, 'PRIVATE')]:
            result = self.cli('recall', *argv)
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (2, b'{"error": "invalid_arguments"}\n', b''))
        for raw in (b'{PRIVATE', b'{"x":1,"x":2}', b'['*13+b']'*13,
                    b' '*(ex.MAX_INPUT+1), b'{"x":NaN}'):
            inp.write_bytes(raw)
            result = self.cli('recall', *args)
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (2, b'{"error": "invalid_private_input"}\n', b''))

    def test_recall_fifty_allowed_summaries_and_output_bound(self):
        allowed, refs = [], []
        for i in range(10):
            data = copy.deepcopy(self.data)
            data['change'] = 'fictional-' + str(i)
            for slot in ex.SLOTS:
                path = self.directory / ('summary-%s-%s.json' % (i, slot))
                path.write_text(json.dumps({slot: self.payload[slot]}))
                path.chmod(0o600)
                allowed.append(str(path))
                data['evidence'][slot] = dict(path=str(path), pointer='/' + slot,
                                            sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            path = self.directory / ('record-%s.json' % i)
            ex.record(data, output=str(path), **dict(self.kw, allowed_files=allowed[-5:]))
            refs.append(dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        result = ex.recall(self.query(refs), **dict(self.kw, allowed_files=allowed))
        self.assertEqual((result['matched'], result['returned'], result['omitted']), (10, 3, 7))
        self.assertEqual(len(allowed), 50)
        large = [self.saved_ref('large-%s.json' % i, change='\U0001f600'*511+str(i),
                                applicability='\U0001f600'*512, limitations='\U0001f600'*512)
                 for i in range(3)]
        with self.assertRaisesRegex(ex.ExperienceError, '^size_limit$'):
            ex.recall(self.query(large), **self.kw)
        conflict = copy.deepcopy(refs[0])
        conflict['sha256'] = '0'*64
        with self.assertRaisesRegex(ex.ExperienceError, '^record_changed$'):
            ex.recall(self.query([refs[0], conflict]), **dict(self.kw, allowed_files=allowed))
