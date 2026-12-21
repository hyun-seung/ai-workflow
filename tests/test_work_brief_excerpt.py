import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import work_brief as wb


class TextExcerptTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'guide.md'

    def test_continuation_reconstructs_unicode_and_escaped_text_with_byte_cap(self):
        content = '# 가상 지침\n' + '긴 줄🙂\t"\\\x01' * 150 + '\n끝\n'
        self.path.write_text(content, encoding='utf-8')
        expected_hash = hashlib.sha256(self.path.read_bytes()).hexdigest()
        offset, parts = 0, []
        while True:
            encoded = wb.run('excerpt', self.path, offset=offset, sha256=expected_hash, output_bytes=512)
            self.assertLessEqual(len(encoded.encode('utf-8')), 512)
            row = json.loads(encoded)
            self.assertEqual(row['offset'], offset)
            self.assertEqual(row['source_sha256'], expected_hash)
            self.assertEqual(row['next_offset'], offset + len(row['text']))
            parts.append(row['text'])
            if not row['has_more']:
                break
            self.assertGreater(row['next_offset'], offset)
            offset = row['next_offset']
            self.assertLess(len(parts), len(content))
        self.assertEqual(''.join(parts), content)
        self.assertEqual(self.path.read_text(encoding='utf-8'), content)

    def test_empty_and_end_of_file_are_explicit(self):
        for content in ('', '끝'):
            self.path.write_text(content, encoding='utf-8')
            row = json.loads(wb.run('excerpt', self.path, offset=len(content)))
            self.assertEqual(row['text'], '')
            self.assertFalse(row['has_more'])
            self.assertEqual(row['next_offset'], len(content))

    def test_explicit_line_matches_lf_numbering_and_returns_absolute_offset(self):
        content = '앞🙂\r\n둘째\n목표 부분\n끝'
        self.path.write_bytes(content.encode('utf-8'))
        row = json.loads(wb.run('excerpt', self.path, line=3, characters=2))
        self.assertEqual(row['text'], '목표')
        self.assertEqual(row['offset'], content.index('목표'))
        following = json.loads(wb.run('excerpt', self.path, offset=row['next_offset'], sha256=row['source_sha256']))
        self.assertEqual(row['text'] + following['text'], content[content.index('목표'):])

    def test_changed_source_refuses_pinned_continuation(self):
        self.path.write_text('original text', encoding='utf-8')
        first = json.loads(wb.run('excerpt', self.path, characters=3))
        self.path.write_text('changed text', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '^' + wb.ERROR + '$'):
            wb.run('excerpt', self.path, offset=first['next_offset'], sha256=first['source_sha256'])
        self.assertEqual(self.path.read_text(), 'changed text')

    def test_invalid_ranges_and_cross_command_options_are_refused(self):
        self.path.write_text('{}', encoding='utf-8')
        for options in ({'offset': -1}, {'offset': 3}, {'offset': True}, {'characters': 0},
                        {'characters': 16385}, {'characters': True}, {'output_bytes': 511},
                        {'pointers': ['/text']}, {'sha256': 'not-a-digest'}, {'line': 0},
                        {'line': True}, {'line': 2}, {'line': 1, 'offset': 1}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                wb.run('excerpt', self.path, **options)
        with self.assertRaises(ValueError):
            wb.run('inspect', self.path, offset=1)

    def test_nonregular_invalid_utf8_and_oversize_inputs_are_refused(self):
        self.path.write_text('fixture', encoding='utf-8')
        link = self.path.with_suffix('.link')
        link.symlink_to(self.path)
        for path in (link, self.path.parent):
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                wb.run('excerpt', path)
        for content in (b'\xff', b'a' * (wb.MAX_BYTES + 1)):
            self.path.write_bytes(content)
            with self.assertRaises(ValueError):
                wb.run('excerpt', self.path)

    def test_cli_budget_continuation_and_private_errors(self):
        self.path.write_text('가상 업무 안내\n' * 1000, encoding='utf-8')
        command = [sys.executable, '-B', wb.__file__, 'excerpt', str(self.path)]
        first = subprocess.run(command, capture_output=True, timeout=10)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertLessEqual(len(first.stdout), 2048)
        row = json.loads(first.stdout)
        self.assertTrue(row['has_more'])
        second = subprocess.run(command + ['--offset', str(row['next_offset']), '--sha256', row['source_sha256']],
                                capture_output=True, timeout=10)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(second.stdout)['offset'], row['next_offset'])
        invalid = subprocess.run(command + ['--offset', '-1'], capture_output=True, timeout=10)
        self.assertEqual(invalid.returncode, 2)
        self.assertEqual(invalid.stdout, b'')
        self.assertEqual(invalid.stderr, b'work_brief: invalid_or_unsupported_input\n')


if __name__ == '__main__':
    unittest.main()
