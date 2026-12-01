import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import work_brief as wb


def plan():
    return {'version': 1, 'snapshot': 'revision-b', 'criteria': ['AC-01'],
            'changed_paths': ['src/example.py'], 'ui': False,
            'checks': [{'id': 'focused', 'criteria': ['AC-01'], 'paths': ['src/example.py'],
                        'scope': 'input boundary', 'mode': 'fresh', 'reason': 'changed parser',
                        'evidence': [{'ref': 'checks.json#/focused', 'snapshot': 'revision-b'}]}]}


def manifest(count):
    return [{'path': f'src/item-{i:05d}.py', 'sha256': 'a' * 64} for i in range(count)]


class WorkBriefTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / 'artifact.json'

    def write(self, data):
        self.source.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')

    def cli(self, *args):
        return subprocess.run([sys.executable, '-B', wb.__file__, *map(str, args)],
                              capture_output=True, timeout=10)

    def assert_refused(self, result):
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, b'')
        self.assertEqual(result.stderr, b'work_brief: invalid_or_unsupported_input\n')

    def result(self, command='inspect', **kwargs):
        return json.loads(wb.run(command, self.source, **kwargs))

    def test_default_structure_and_explicit_scalar_preview(self):
        self.write({'secret': 'PRIVATE_VALUE', 'rows': [1, 2], 'long': '한글🙂' * 20})
        default = self.result()
        self.assertNotIn('PRIVATE_VALUE', json.dumps(default))
        self.assertEqual(default['selections'][0]['count'], 3)
        self.assertEqual(default['selections'][0]['omitted_child_values'], 3)
        selected = self.result(pointers=['/long', '/rows'], values=True, scalar_chars=4)
        self.assertEqual(selected['selections'][0]['value'], {'text': '한글🙂한', 'omitted_characters': 56})
        self.assertEqual(selected['selections'][1]['omitted_child_values'], 2)
        self.assertNotIn('value', self.result(pointers=['/secret'])['selections'][0])

    def test_rfc6901_escaped_empty_and_array_pointers(self):
        self.write({'': {'a/b': {'~': [None, True, 123]}}})
        rows = self.result(pointers=['//a~1b/~0/0', '//a~1b/~0/1', '//a~1b/~0/2'], values=True)['selections']
        self.assertEqual([r['type'] for r in rows], ['null', 'boolean', 'number'])
        self.assertEqual([r['value']['text'] for r in rows], ['null', 'true', '123'])
        for pointer in ('missing', '/absent', '//a~1b/~0/-', '//a~1b/~0/01', '//a~1b/~0/3', '/~2', '#/x'):
            with self.subTest(pointer=pointer):
                self.assert_refused(self.cli('inspect', self.source, '--pointer', pointer))

    def test_options_and_api_limits_never_silently_ignore(self):
        self.write({})
        for args in (('--values',), ('--keys', '17'), ('--keys', '-1'), ('--scalar-chars', '257'),
                     ('--keys', 'PRIVATE_BAD_VALUE'), ('--unknown', 'PRIVATE'),
                     tuple(['--pointer', ''] * 17), ('--pointer', '', '--pointer', '')):
            with self.subTest(args=args):
                self.assert_refused(self.cli('inspect', self.source, *args))
        for kwargs in ({'command': 'plan', 'values': True}, {'prior_pointer': '/x'},
                       {'command': 'inspect', 'keys': True}, {'command': 'unknown'}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, '^' + wb.ERROR + '$'):
                wb.run(path=self.source, **dict({'command': 'inspect'}, **kwargs))

    def test_missing_nonregular_and_symlink_files(self):
        self.assert_refused(self.cli('inspect', self.source))
        self.assert_refused(self.cli('inspect', self.root))
        self.write({})
        link = self.root / 'link.json'
        link.symlink_to(self.source)
        self.assert_refused(self.cli('inspect', link))
        fifo = self.root / 'pipe.json'
        os.mkfifo(fifo)
        self.assert_refused(self.cli('inspect', fifo))

    def test_invalid_duplicates_nonfinite_and_unicode(self):
        for raw in (b'', b'{', b'{} {}', b'{"x":1,"x":2}', b'{"x":{"y":1,"y":2}}',
                    b'NaN', b'Infinity', b'-Infinity', b'1e999', b'"\xff"', b'"\\ud800"', b'\xef\xbb\xbf{}'):
            with self.subTest(raw=raw):
                self.source.write_bytes(raw)
                self.assert_refused(self.cli('inspect', self.source))

    def test_fixed_size_depth_and_node_boundaries(self):
        self.source.write_bytes(b' ' * (wb.MAX_BYTES - 2) + b'{}')
        self.assertEqual(self.cli('inspect', self.source).returncode, 0)
        self.source.write_bytes(b' ' * (wb.MAX_BYTES - 1) + b'{}')
        self.assert_refused(self.cli('inspect', self.source))
        self.source.write_text('[' * 32 + '0' + ']' * 32)
        self.assertEqual(self.cli('inspect', self.source).returncode, 0)
        self.source.write_text('[' * 33 + '0' + ']' * 33)
        self.assert_refused(self.cli('inspect', self.source))
        self.source.write_text('[' + ','.join(['0'] * wb.MAX_NODES) + ']')
        self.assert_refused(self.cli('inspect', self.source))

    def test_brackets_and_escapes_in_strings_are_not_depth(self):
        self.write({'x': ('[\\"{}]' * 100)})
        self.assertEqual(self.result()['selections'][0]['count'], 1)

    def test_unicode_output_and_all_omissions_fit_byte_budget(self):
        self.write({str(i): {'🙂' * 80 + str(j): 'hidden' for j in range(20)} for i in range(16)})
        result = self.cli('inspect', self.source, *sum((['--pointer', '/' + str(i)] for i in range(16)), []), '--keys', '16')
        self.assertEqual(result.returncode, 0)
        self.assertLessEqual(len(result.stdout), 8192)
        data = json.loads(result.stdout)
        self.assertFalse(data['output_complete'])
        self.assertEqual(len(data['selections']) + data['omitted_output_items']['selections'], 16)
        row = data['selections'][0]
        self.assertEqual(row['omitted_keys'], 4)
        self.assertGreater(row['keys'][0]['omitted_characters'], 0)
        self.assertNotIn('hidden', result.stdout.decode())

    def test_non_ui_plan_is_advisory_and_does_not_echo_paths(self):
        self.write(plan())
        result = self.cli('plan', self.source)
        self.assertEqual(result.returncode, 0)
        data = json.loads(result.stdout)
        self.assertEqual(data['status'], 'no_declaration_gaps')
        self.assertTrue(data['advisory'])
        self.assertEqual(data['workflow_completion'], 'not_assessed')
        self.assertEqual(data['semantic_impact'], 'not_assessed')
        self.assertNotIn('src/example.py', result.stdout.decode())

    def test_missing_mappings_and_unverified_are_not_coverage(self):
        data = plan()
        data['criteria'].append('AC-02')
        data['changed_paths'].append('src/other.py')
        data['checks'][0]['mode'] = 'unverified'
        self.write(data)
        result = self.result('plan')
        codes = [f['code'] for f in result['findings']]
        self.assertEqual(codes.count('missing_supported_criterion_coverage'), 2)
        self.assertEqual(codes.count('missing_supported_change_coverage'), 2)
        self.assertIn('unverified_check', codes)
        self.assertEqual(result['checks'][0]['classification'], 'unverified')

    def test_reuse_requires_reason_exact_refs_and_historical_applicability(self):
        original = plan()
        original['checks'][0].update(mode='reuse')
        mutations = ({'reason': ''}, {'evidence': []}, {'evidence': [{'ref': 'checks.json', 'snapshot': 'revision-b'}]},
                     {'evidence': [{'ref': '*.json#/x', 'snapshot': 'revision-b'}]},
                     {'evidence': [{'ref': 'checks.json#/x', 'snapshot': 'revision-a'}]})
        for mutation in mutations:
            data = copy.deepcopy(original)
            data['checks'][0].update(mutation)
            self.write(data)
            with self.subTest(mutation=mutation):
                self.assertEqual(self.result('plan')['status'], 'gaps')
                self.assertFalse(self.result('plan')['checks'][0]['declaration_supported'])
        original['checks'][0].update(evidence=[{'ref': 'checks.json#/x', 'snapshot': 'revision-a'}],
                                     applicability='Unchanged boundary; limited to AC-01')
        self.write(original)
        result = self.result('plan')
        self.assertEqual(result['status'], 'no_declaration_gaps')
        self.assertEqual(result['checks'][0]['classification'], 'historical_qualified_reuse_declared')
        original['checks'][0]['claims_current'] = True
        self.write(original)
        self.assertIn('contradictory_snapshot_claim', [f['code'] for f in self.result('plan')['findings']])

    def test_fresh_claim_cannot_relabel_old_snapshot(self):
        data = plan()
        data['checks'][0]['evidence'][0]['snapshot'] = 'revision-a'
        self.write(data)
        self.assertIn('contradictory_snapshot_claim', [f['code'] for f in self.result('plan')['findings']])

    def test_ui_readiness_and_current_independent_whole_screen_review(self):
        data = plan()
        data['ui'] = True
        self.write(data)
        self.assertEqual(self.result('plan')['counts']['findings'], 3)
        data['ui_readiness'] = {
            'baseline': {'ref': 'baseline.json#/image', 'snapshot': 'design-a'},
            'data_contract': {'status': 'ready', 'evidence': {'ref': 'contract.json#/states', 'snapshot': 'revision-b'}},
            'whole_screen': {'check_id': 'focused', 'independent': True, 'after_corrections': True,
                             'normal_screen': True, 'capture_mode': 'view_existing'}}
        self.write(data)
        self.assertEqual(self.result('plan')['status'], 'no_declaration_gaps')
        for field, value in (('independent', False), ('after_corrections', False), ('normal_screen', False),
                             ('capture_mode', 'unknown'), ('check_id', 'absent')):
            broken = copy.deepcopy(data)
            broken['ui_readiness']['whole_screen'][field] = value
            self.write(broken)
            with self.subTest(field=field):
                self.assertEqual(self.result('plan')['status'], 'gaps')
        data['checks'][0]['mode'] = 'reuse'
        self.write(data)
        self.assertEqual(self.result('plan')['status'], 'gaps')
        data['checks'][0]['mode'] = 'fresh'
        data['ui_readiness']['data_contract']['evidence']['snapshot'] = 'revision-a'
        self.write(data)
        self.assertIn('ui_data_contract_unverified', [f['code'] for f in self.result('plan')['findings']])

    def test_plan_schema_errors_and_unknown_fields_are_not_passes(self):
        for changed in ({'version': True}, {'ui': 'false'}, {'criteria': []}, {'unexpected': True},
                        {'checks': [plan()['checks'][0]] * 2}):
            data = dict(plan(), **changed)
            self.write(data)
            with self.subTest(changed=changed):
                self.assert_refused(self.cli('plan', self.source))
        data = plan()
        data['checks'][0]['criteria'] = ['AC-UNKNOWN']
        self.write(data)
        self.assertIn('missing_or_unknown_criterion_mapping', [f['code'] for f in self.result('plan')['findings']])

    def test_plan_findings_counts_survive_output_omissions(self):
        data = plan()
        data['checks'] = [dict(data['checks'][0], id=str(i), mode='unverified', reason='', scope='') for i in range(128)]
        self.write(data)
        raw = wb.run('plan', self.source)
        self.assertLessEqual(len(raw.encode('utf-8')), wb.MAX_OUTPUT)
        result = json.loads(raw)
        self.assertFalse(result['output_complete'])
        self.assertEqual(result['counts']['findings'], len(result['findings']) + result['omitted_output_items']['findings'])
        self.assertEqual(result['status'], 'gaps')

    def test_manifest_metadata_only_and_comparison(self):
        before = self.root / 'prior.json'
        before.write_text(json.dumps([{'path': 'src/main.py', 'sha256': 'a' * 64}]))
        self.write({'preserve': [{'path': 'src/main.py', 'sha256': 'b' * 64},
                                 {'path': '/does-not-exist/evidence/screen.png', 'sha256': 'c' * 64}]})
        result = self.cli('manifest', self.source, '--pointer', '/preserve', '--prior', before)
        self.assertEqual(result.returncode, 0)
        data = json.loads(result.stdout)
        self.assertEqual(data['current']['total_entries'], 2)
        self.assertEqual(data['current']['categories']['generated_evidence'], 1)
        self.assertEqual(data['delta']['changed_digest_declarations'], 1)
        self.assertEqual(data['delta']['added_paths'], 1)
        self.assertIn('generated_evidence_growth_review_obligations', data['advisories'])
        self.assertFalse(data['files_verified'])
        self.assertEqual(data['immutability'], 'not_established')
        self.assertNotIn('/does-not-exist', result.stdout.decode())

    def assert_complete_manifest(self, result, count):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b'')
        self.assertLessEqual(len(result.stdout), 8192)
        data = json.loads(result.stdout)
        self.assertTrue(data['output_complete'])
        self.assertEqual(data['omitted_output_items'], {})
        self.assertEqual(data['current']['total_entries'], count)
        self.assertEqual(sum(data['current']['categories'].values()), count)
        self.assertEqual(data['classification'], 'path_name_heuristic')
        self.assertFalse(data['files_verified'])
        return data

    def test_manifest_representative_and_advertised_capacity_file_api_and_cli(self):
        for count in (13239, 20000):
            with self.subTest(count=count):
                raw = json.dumps(manifest(count), separators=(',', ':')).encode('utf-8')
                if count == 13239:
                    self.assertLess(len(raw), 2360728)
                    raw += b' ' * (2360728 - len(raw))
                    self.assertEqual(len(raw), 2360728)
                self.assertLess(len(raw), 4 * 1024 * 1024)
                self.source.write_bytes(raw)
                data = self.assert_complete_manifest(self.cli('manifest', self.source), count)
                self.assertEqual(data['current']['categories']['source'], count)
                self.assertEqual(self.result('manifest'), data)

    def test_manifest_capacity_wrappers_and_prior_use_full_lists(self):
        prior = self.root / 'prior.json'
        prior.write_text(json.dumps({'artifact': {'kept': manifest(13239)}}))
        self.assertLess(prior.stat().st_size, 4 * 1024 * 1024)
        self.assert_complete_manifest(self.cli('manifest', prior, '--pointer', '/artifact/kept'), 13239)
        self.write({'artifact': {'kept': manifest(20000)}})
        self.assertLess(self.source.stat().st_size, 4 * 1024 * 1024)
        data = self.assert_complete_manifest(self.cli('manifest', self.source, '--pointer', '/artifact/kept',
                                                     '--prior', prior, '--prior-pointer', '/artifact/kept'), 20000)
        self.assertEqual(data['prior']['total_entries'], 13239)
        self.assertEqual(sum(data['prior']['categories'].values()), 13239)
        self.assertEqual(data['delta']['total_entries'], 6761)
        self.assertEqual(data['delta']['added_paths'], 6761)
        self.assertEqual(data['delta']['removed_paths'], 0)
        self.assertEqual(self.result('manifest', pointer='/artifact/kept', prior=prior, prior_pointer='/artifact/kept'), data)

    def test_manifest_joint_row_and_whole_artifact_token_limits(self):
        self.write(manifest(20001))  # 100,006 tokens: only the row bound is exceeded.
        self.assertLess(self.source.stat().st_size, 4 * 1024 * 1024)
        self.assert_refused(self.cli('manifest', self.source))
        # 100,001 list tokens + 4 wrapper tokens + 49,995 zeros = 150,000.
        data = {'kept': manifest(20000), 'padding': [0] * 49995}
        self.write(data)
        self.assertLess(self.source.stat().st_size, 4 * 1024 * 1024)
        self.assert_complete_manifest(self.cli('manifest', self.source, '--pointer', '/kept'), 20000)
        data['padding'].append(0)
        self.write(data)
        self.assert_refused(self.cli('manifest', self.source, '--pointer', '/kept'))
        # The second explicit input must enforce the same row/token limits.
        prior = self.root / 'prior.json'
        self.source.rename(prior)
        self.write([])
        self.assert_refused(self.cli('manifest', self.source, '--prior', prior, '--prior-pointer', '/kept'))
        prior.write_text(json.dumps(manifest(20001)))
        self.assert_refused(self.cli('manifest', self.source, '--prior', prior))

    def test_named_metadata_growth_and_receipt_folder_variants(self):
        prior = self.root / 'prior.json'
        original = [{'path': 'src/example.py', 'sha256': 'a' * 64}]
        prior.write_text(json.dumps(original))
        paths = ['receipts/run.json', 'receipts/run-00001.json', 'inspection/snapshot.json',
                 'inspection/snapshot-00001.json', 'backend/report.json', 'review/report.json',
                 'guard-receipts/dispatch.json', 'receipts-v2/native.json', 'stop_receipts/exit.json',
                 'backend-fix/report.json', 'review-final/report.json', r'INSPECTIONS\SNAPSHOT_02.JSON']
        self.write(original + [{'path': p, 'sha256': 'b' * 64} for p in paths])
        data = self.assert_complete_manifest(self.cli('manifest', self.source, '--prior', prior), 13)
        self.assertEqual(data['current']['categories']['generated_evidence'], 12)
        self.assertEqual(data['current']['categories']['source'], 1)
        self.assertEqual(data['delta']['categories']['generated_evidence'], 12)
        self.assertEqual(data['delta']['added_paths'], 12)
        self.assertEqual(data['delta']['removed_paths'], 0)
        self.assertIn('generated_evidence_growth_review_obligations', data['advisories'])
        self.assertIn('large_generated_evidence_share_review_obligations', data['advisories'])
        self.assertEqual(data['immutability'], 'not_established')
        self.assertNotIn('backend/report.json', json.dumps(data))

    def test_ordinary_json_growth_is_not_generated_evidence(self):
        prior = self.root / 'prior.json'
        prior.write_text('[]')
        paths = ['app/settings.json', 'backend/config.json', 'review/schema.json', 'product/report.json',
                 'inspection/config.json', 'inspection/snapshotter.json', 'receipts-config.json',
                 'prereceipts/run.json', 'backendish/report.json', 'src/example.py']
        self.write([{'path': p, 'sha256': 'a' * 64} for p in paths])
        data = self.assert_complete_manifest(self.cli('manifest', self.source, '--prior', prior), 10)
        self.assertEqual(data['current']['categories']['generated_evidence'], 0)
        self.assertEqual(data['current']['categories']['other'], 9)
        self.assertEqual(data['delta']['total_entries'], 10)
        self.assertEqual(data['advisories'], [])

    def test_manifest_duplicates_invalid_rows_and_explicit_null_prior(self):
        row = {'path': 'x', 'sha256': 'a' * 64}
        for data in ([row, row], [{'path': 'x', 'sha256': 'invalid'}], [{'path': 1, 'sha256': 'a' * 64}],
                     {'rows': []}, [dict(row, extra=True)], None):
            self.write(data)
            with self.subTest(data=data):
                self.assert_refused(self.cli('manifest', self.source))
        self.write([])
        prior = self.root / 'prior.json'
        prior.write_text('{"rows":null}')
        self.assert_refused(self.cli('manifest', self.source, '--prior', prior, '--prior-pointer', '/rows'))
        self.assert_refused(self.cli('manifest', self.source, '--prior-pointer', '/rows'))

    def test_read_only_open_flags_and_no_reference_io(self):
        opened, real_open = [], os.open

        def record(path, flags, *args, **kwargs):
            opened.append((Path(path), flags))
            self.assertFalse(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
            return real_open(path, flags, *args, **kwargs)

        for command, data in (('inspect', {'x': 'private'}), ('plan', plan()),
                              ('manifest', [{'path': 'private/evidence/database.db', 'sha256': '0' * 64}])):
            self.write(data)
            before = self.source.read_bytes(), self.source.stat().st_mtime_ns, sorted(self.root.iterdir())
            with self.subTest(command=command), patch.object(wb.os, 'open', record), \
                    patch.object(wb.os, 'scandir', side_effect=AssertionError('scan')), \
                    patch.object(subprocess, 'Popen', side_effect=AssertionError('process')):
                self.result(command)
            self.assertEqual(before, (self.source.read_bytes(), self.source.stat().st_mtime_ns, sorted(self.root.iterdir())))
        self.assertEqual([p for p, _ in opened], [self.source] * 3)

    def test_second_manifest_pointer_and_references_are_not_followed(self):
        prior = self.root / 'prior.json'
        prior.write_text('{"kept":[{"path":"missing.db","sha256":"' + '0' * 64 + '"}]}')
        self.write({'kept': []})
        opened, real_open = [], os.open

        def record(path, flags):
            opened.append(Path(path))
            return real_open(path, flags)

        with patch.object(wb.os, 'open', record):
            result = self.result('manifest', pointer='/kept', prior=prior, prior_pointer='/kept')
        self.assertEqual(opened, [self.source, prior])
        self.assertEqual(result['delta']['removed_paths'], 1)
        self.assertEqual(result['current']['total_entries'], 0)

    def test_import_does_not_load_collectors_or_write_bytecode(self):
        code = ('import sys; sys.path.insert(0, sys.argv[1]); import work_brief; '
                'assert not any(n in sys.modules for n in ("native_record", "lifecycle_io", "dispatch_usage", "subprocess"))')
        result = subprocess.run([sys.executable, '-B', '-c', code, str(Path(wb.__file__).parent)], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)


def ui_fixture(action='fresh'):
    context = dict(zip(wb.CONTEXT, ('revision-b', 'baseline.json#/normal', 'design-a', '800x600',
                                  'light', 'fixture-v1', 'normal', 'browser-v1', 'lock-v1')))
    case = {'id': 'normal', 'criteria': ['AC-01'], 'paths': ['src/card.css'], 'components': [],
            'screen': 'catalog', 'context': context, 'action': action, 'reason': 'card spacing',
            'navigation': 'open catalog with fixture-v1', 'readiness': 'catalog visible; fonts ready',
            'timeout_ms': 5000, 'automation': 'supported'}
    if action == 'reuse':
        case['capture'] = {'evidence': {'ref': 'capture.json#/normal', 'snapshot': 'revision-b'},
                           'context': copy.deepcopy(context)}
    return {'version': 1, 'id': 'catalog-plan', 'snapshot': 'revision-b',
            'baseline': {'ref': 'baseline.json#/normal', 'snapshot': 'design-a'}, 'owner': 'implementer',
            'criteria': ['AC-01'], 'changed_paths': ['src/card.css'], 'shared_components': [],
            'required_cases': ['normal'], 'scope': 'local', 'reason': 'local spacing only',
            'whole_screen': 'normal', 'cases': [case]}


def ui_observations(plan):
    reused = plan['cases'][0]['action'] == 'reuse'
    return {'plan': plan, 'plan_hash': wb.plan_hash(plan), 'observations': [
        {'case_id': 'normal', 'status': 'observed', 'metrics': {'screenshots': 0 if reused else 1,
          'reused_captures': 1 if reused else 0, 'navigation_ms': 0, 'review_ms': 20},
         'capture_mode': 'reused' if reused else 'current',
         'evidence': {'ref': 'capture.json#/normal', 'snapshot': 'revision-b'},
         'review': {'actor': 'reviewer', 'independent': True, 'after_corrections': True,
                    'normal_screen': True, 'judgment': 'pass'}}]}


class UIWorkBriefTests(unittest.TestCase):
    setUp = WorkBriefTests.setUp
    tearDown = WorkBriefTests.tearDown
    write = WorkBriefTests.write
    cli = WorkBriefTests.cli
    assert_refused = WorkBriefTests.assert_refused
    result = WorkBriefTests.result
    def test_ui_local_cli_and_bound_report(self):
        data = ui_fixture()
        self.write(data)
        self.assertEqual(self.result('ui-plan')['status'], 'no_declaration_gaps')
        self.assertEqual(self.cli('ui-plan', self.source).returncode, 0)
        self.write(ui_observations(data))
        result = self.result('ui-report')
        self.assertEqual(result['status'], 'no_declaration_gaps')
        self.assertEqual(result['checks'][0]['metrics']['navigation_ms'], 0)
        self.assertIsNone(result['checks'][0]['metrics']['wait_ms'])
        self.assertEqual(result['model_calls'], 'unknown')
        self.assertEqual(self.cli('ui-report', self.source).returncode, 0)

    def test_ui_shared_scope_expansion(self):
        data = ui_fixture()
        data['shared_components'] = ['theme']
        self.write(data)
        self.assertEqual(self.result('ui-plan')['status'], 'gaps')
        data.update(scope='shared', expansion_reason='shared theme affects catalog and checkout')
        data['cases'][0]['components'] = ['theme']
        data['required_cases'].append('checkout')
        self.write(data)
        self.assertIn('missing_required_case', str(self.result('ui-plan')))
        other = copy.deepcopy(data['cases'][0])
        other.update(id='checkout', screen='checkout')
        data['cases'].append(other)
        self.write(data)
        self.assertEqual(self.result('ui-plan')['status'], 'no_declaration_gaps')

    def test_ui_valid_reuse_and_each_comparison_mismatch(self):
        data = ui_fixture('reuse')
        self.write(ui_observations(data))
        self.assertEqual(self.result('ui-report')['status'], 'no_declaration_gaps')
        for key in wb.CONTEXT:
            for missing in (False, True):
                changed = copy.deepcopy(data)
                old = changed['cases'][0]['capture']['context']
                if missing:
                    del old[key]
                else:
                    old[key] = 'different'
                self.write(changed)
                with self.subTest(key=key, missing=missing):
                    result = self.result('ui-plan')
                    self.assertEqual(result['checks'][0]['action'], 'unverified')
                    self.assertIn('capture_comparison_' + key, str(result))

    def test_ui_missing_evidence_historical_and_coverage(self):
        for mutation in ('evidence', 'historical', 'criteria', 'paths', 'required', 'unknown', 'context'):
            data = ui_fixture('reuse')
            case = data['cases'][0]
            if mutation == 'evidence': del case['capture']['evidence']
            if mutation == 'historical': case['capture']['evidence']['snapshot'] = 'revision-a'
            if mutation == 'criteria': case['criteria'] = []
            if mutation == 'paths': case['paths'] = []
            if mutation == 'required': data['required_cases'].append('missing')
            if mutation == 'unknown': case['paths'] = ['unknown.css']
            if mutation == 'context': del case['context']['environment']
            self.write(data)
            with self.subTest(mutation=mutation):
                self.assertEqual(self.result('ui-plan')['status'], 'gaps')

    def test_ui_whole_screen_independent_judgment(self):
        for key in ('independent', 'after_corrections', 'normal_screen', 'judgment', 'actor'):
            data = ui_observations(ui_fixture('reuse'))
            del data['observations'][0]['review'][key]
            self.write(data)
            with self.subTest(key=key):
                self.assertEqual(self.result('ui-report')['status'], 'gaps')
        data = ui_observations(ui_fixture())
        data['observations'][0]['review']['actor'] = 'implementer'
        self.write(data)
        self.assert_refused(self.cli('ui-report', self.source))

    def test_ui_partial_and_functional(self):
        data = ui_observations(ui_fixture())
        data['observations'] = []
        self.write(data)
        self.assertIn('missing_observation', str(self.result('ui-report')))
        data = ui_fixture()
        case = copy.deepcopy(data['cases'][0])
        case.update(id='interaction', action='functional')
        data['cases'].append(case)
        data['required_cases'].append('interaction')
        report = ui_observations(data)
        report['observations'].append({'case_id': 'interaction', 'status': 'observed', 'metrics': {},
           'test_result': 'pass', 'evidence': {'ref': 'test.json#/interaction', 'snapshot': 'revision-b'}})
        self.write(report)
        self.assertEqual(self.result('ui-report')['status'], 'no_declaration_gaps')

    def test_ui_invalid_metrics_binding_duplicates_and_contradictions(self):
        for value in (-1, True, '1', 1e100, [], {}):
            data = ui_observations(ui_fixture())
            data['observations'][0]['metrics']['calls'] = value
            self.write(data)
            with self.subTest(value=value):
                self.assert_refused(self.cli('ui-report', self.source))
        for mutation in ('hash', 'duplicate', 'unknown', 'contradiction', 'claim', 'zero_reuse', 'zero_capture'):
            data = ui_observations(ui_fixture('reuse'))
            row = data['observations'][0]
            if mutation == 'hash': data['plan_hash'] = 'wrong'
            if mutation == 'duplicate': data['observations'].append(copy.deepcopy(row))
            if mutation == 'unknown': row['case_id'] = 'other'
            if mutation == 'contradiction': row['metrics']['screenshots'] = 1
            if mutation == 'claim': row['status'] = 'unverified'
            if mutation == 'zero_reuse': row['metrics']['reused_captures'] = 0
            if mutation == 'zero_capture':
                data = ui_observations(ui_fixture())
                data['observations'][0]['metrics']['screenshots'] = 0
            self.write(data)
            with self.subTest(mutation=mutation):
                self.assert_refused(self.cli('ui-report', self.source))

    def test_ui_bounded_invalid_inputs(self):
        for command in ('ui-plan', 'ui-report'):
            for raw in ('[ '*33 + '0' + ' ]'*33, '{"id":"a","id":"b"}',
                        '{"x":NaN}', '{"x":1e999}', '"' + 'a'*wb.MAX_BYTES + '"'):
                self.source.write_text(raw)
                self.assert_refused(self.cli(command, self.source))
        data = ui_fixture()
        data['reason'] = 'bad\x00reason'
        self.write(data)
        self.assert_refused(self.cli('ui-plan', self.source))

    def test_ui_output_budget_and_no_evidence_io(self):
        data = ui_fixture('reuse')
        for i in range(1, 128):
            case = copy.deepcopy(data['cases'][0])
            case['id'] = 'case-' + str(i)
            data['required_cases'].append(case['id'])
            data['cases'].append(case)
        self.write(data)
        opened, real_open = [], os.open

        def record(path, flags):
            opened.append(Path(path))
            return real_open(path, flags)

        with patch.object(wb.os, 'open', record), patch.object(subprocess, 'Popen', side_effect=AssertionError('execute')):
            raw = wb.run('ui-plan', self.source)
        self.assertEqual(opened, [self.source])
        self.assertLessEqual(len(raw.encode()), wb.MAX_OUTPUT)
        self.assertFalse(json.loads(raw)['output_complete'])

    def test_ui_unknown_zero_null_and_mapping_rejections(self):
        report = ui_observations(ui_fixture())
        report['observations'][0]['metrics'] = {'calls': 0, 'review_ms': None}
        self.write(report)
        result = self.result('ui-report')['checks'][0]['metrics']
        self.assertEqual(result['calls'], 0)
        self.assertIsNone(result['review_ms'])
        for key in ('criteria', 'paths', 'components'):
            data = ui_fixture()
            data['cases'][0][key] = ['duplicate', 'duplicate']
            self.write(data)
            self.assert_refused(self.cli('ui-plan', self.source))
        for value in (0, -1, True, 300001):
            data = ui_fixture()
            data['cases'][0]['timeout_ms'] = value
            self.write(data)
            self.assert_refused(self.cli('ui-plan', self.source))
        data = ui_fixture()
        data['cases'].append(copy.deepcopy(data['cases'][0]))
        self.write(data)
        self.assert_refused(self.cli('ui-plan', self.source))


if __name__ == '__main__':
    unittest.main()
