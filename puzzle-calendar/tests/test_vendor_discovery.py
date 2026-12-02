"""Exercise actual core discovery in relocated, isolated child processes."""
from pathlib import Path
import json
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1]
CHILD = r'''
from pathlib import Path
import importlib.util, json, sys
from unittest.mock import patch

scripts, fake_home, explicit, expected, invalid = sys.argv[1:]
def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(scripts)/filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

records = load('relocated_records', 'content_records.py')
renderer = load('relocated_renderer', 'render_calendar.py')
with patch.object(Path, 'home', return_value=Path(fake_home)):
    value = explicit or None
    if invalid == 'yes':
        for resolve in [records._engine, renderer.publisher_path]:
            try:
                resolve(value)
            except ValueError:
                pass
            else:
                raise AssertionError('Invalid explicit path silently fell back')
        print(json.dumps({'invalid_explicit_rejected': True}))
    else:
        api, common, difficulty = records._engine(value)
        actual = Path(api.__file__).resolve().parent.parent
        wanted = (Path(expected)/'runtime').resolve()
        assert actual == wanted, (actual, wanted)
        assert renderer.publisher_path(value) == Path(expected).resolve()
        assert set(api.capabilities()['puzzle_types']) == {'sudoku', 'nonogram', 'maze'}
        assert Path(common.__file__).resolve().parent.parent == wanted
        assert Path(difficulty.__file__).resolve().parent.parent == wanted
        print(json.dumps({'native_types': sorted(api.capabilities()['puzzle_types']),
                          'both_entries_selected_expected_core': True}))
'''


class CoreDiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='puzzle-core-discovery-')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.skill = root/'workspace'/'puzzle-calendar'
        self.scripts = self.skill/'scripts'
        self.scripts.mkdir(parents=True)
        for name in ['content_records.py', 'render_calendar.py']:
            shutil.copyfile(SKILL/'scripts'/name, self.scripts/name)
        self.vendor = self.skill/'vendor'/'puzzle-publisher'
        self.sibling = self.skill.parent/'puzzle-publisher'
        self.fake_home = root/'unused-user-home'
        self.legacy = self.fake_home/'.codex'/'skills'/'puzzle-publisher'
        self.explicit = root/'explicit-core'
        for destination in [self.vendor, self.sibling, self.legacy, self.explicit]:
            shutil.copytree(SKILL/'vendor'/'puzzle-publisher'/'runtime',
                            destination/'runtime', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))

    def probe(self, expected, explicit=None, invalid=False):
        result = subprocess.run(
            [sys.executable, '-I', '-B', '-c', CHILD, str(self.scripts), str(self.fake_home),
             str(explicit) if explicit else '', str(expected), 'yes' if invalid else 'no'],
            capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report.get('invalid_explicit_rejected') if invalid else
                        report.get('both_entries_selected_expected_core'))

    def test_bundled_core_wins_over_sibling_and_legacy(self):
        self.probe(self.vendor)

    def test_explicit_core_wins_over_bundle(self):
        self.probe(self.explicit, explicit=self.explicit)

    def test_invalid_explicit_core_never_silently_falls_back(self):
        self.probe(self.vendor, explicit=self.explicit/'missing', invalid=True)

    def test_sibling_remains_available_without_bundle(self):
        shutil.rmtree(self.vendor)
        self.probe(self.sibling)

    def test_legacy_location_remains_available_without_bundle_or_sibling(self):
        shutil.rmtree(self.vendor)
        shutil.rmtree(self.sibling)
        self.probe(self.legacy)


if __name__ == '__main__':
    unittest.main()
