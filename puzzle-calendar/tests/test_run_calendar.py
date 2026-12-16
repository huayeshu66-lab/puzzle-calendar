"""CLI boundary checks without third-party dependencies or installed Skills."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/run_calendar.py'


class RunnerTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, '-I', '-X', 'utf8', str(SCRIPT), *args],
                              capture_output=True, text=True, encoding='utf-8', timeout=20)

    def test_valid_leap_day_needs_no_dependencies_or_output_write(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / '中文 sample'
            result = self.run_cli('--date', '2028-02-29', '--output', str(output), '--validate-only')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['pages'], 1)
            self.assertFalse(output.exists())

    def test_invalid_requests_fail_before_output_creation(self):
        cases = [(['--date', '2027-02-29'], 'date'),
                 (['--start', '2027-07-03', '--end', '2027-07-01'], 'date'),
                 (['--date', '2027-07-01', '--types', 'bridges:7'], 'unsupported'),
                 (['--date', '2027-07-01', '--types', 'sudoku:4', '--difficulty', 'normal'], 'sudoku:4'),
                 (['--date', '2027-07-01', '--font', '/not/a/font.ttf'], 'font'),
                 (['--date', '2027-07-01', '--timeout', 'nan'], 'timeout')]
        for args, error in cases:
            with self.subTest(args=args), tempfile.TemporaryDirectory() as temp:
                output = Path(temp) / 'absent'
                result = self.run_cli(*args, '--output', str(output), '--validate-only')
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(error, result.stderr.lower())
                self.assertFalse(output.exists())

    def test_existing_directory_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'existing'
            output.mkdir()
            sentinel = output / 'keep.txt'
            sentinel.write_text('user work')
            result = self.run_cli('--date', '2027-07-01', '--output', str(output), '--validate-only')
            self.assertEqual(result.returncode, 2)
            self.assertIn('exists', result.stderr)
            self.assertEqual(sentinel.read_text(), 'user work')

    def test_broken_symlink_is_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temp:
            link = Path(temp) / 'broken'
            try:
                link.symlink_to(Path(temp) / 'missing')
            except OSError as error:
                if os.name == 'nt' and getattr(error, 'winerror', None) == 1314:
                    self.skipTest('Windows lacks permission to create a symlink (winerror 1314)')
                raise
            result = self.run_cli('--date', '2027-07-01', '--output', str(link), '--validate-only')
            self.assertEqual(result.returncode, 2)
            self.assertIn('exists', result.stderr)
            self.assertTrue(link.is_symlink())

    def test_completed_puzzles_survive_rendering_failure(self):
        try:
            import reportlab
            import pypdf
        except ImportError:
            self.skipTest('Rendering integration requires requirements.txt')
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'failed-render'
            latin_font = SCRIPT.parents[1] / 'assets/WorkSans-Regular.ttf'
            result = self.run_cli('--date', '2027-07-01', '--types', 'sudoku:4',
                                  '--seed', 'render-failure-proof', '--font', str(latin_font),
                                  '--output', str(output))
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertTrue((output / 'production-private/records.json').is_file(), result.stderr)
            records = json.loads((output / 'production-private/records.json').read_text())
            self.assertEqual(records['state'], 'complete')
            status = json.loads((output / 'status.json').read_text())
            self.assertFalse(status['printable'])
            self.assertEqual(status['status'], 'render_failed')
            self.assertFalse((output / 'publication.pdf').exists())

    def test_budget_exhaustion_is_saved_and_not_reported_as_printable(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / 'incomplete'
            result = self.run_cli('--date', '2027-07-01', '--types', 'sudoku:9',
                                  '--timeout', '0.000000001', '--output', str(output))
            self.assertEqual(result.returncode, 5, result.stderr)
            status = json.loads((output / 'status.json').read_text())
            self.assertFalse(status['printable'])
            self.assertFalse((output / 'publication.pdf').exists())


if __name__ == '__main__':
    unittest.main()
