"""Exercise the real runner when a host starts with non-UTF-8 text streams."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class RunnerEncodingTests(unittest.TestCase):
    def test_chinese_output_path_survives_ascii_host_streams(self):
        script = Path(__file__).resolve().parents[1] / 'scripts/run_calendar.py'
        code = ('import runpy,sys; sys.stdout.reconfigure(encoding="ascii"); '
                'sys.stderr.reconfigure(encoding="ascii"); sys.argv=sys.argv[1:]; '
                'runpy.run_path(sys.argv[0],run_name="__main__")')
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / '中文 样页'
            result = subprocess.run([sys.executable, '-c', code, str(script), '--date', '2027-07-01',
                                     '--output', str(output), '--validate-only'], capture_output=True,
                                    text=True, encoding='utf-8', timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)['output_dir'], str(output.absolute()))
            self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()
