"""Reject unsafe release archives before extracting any files."""
import importlib.util
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile


class SafeArchiveTests(unittest.TestCase):
    def load_helper(self):
        source = Path(__file__).with_name('ci_smoke.py')
        self.assertTrue(source.is_file(), 'Portable release smoke helper is missing')
        spec = importlib.util.spec_from_file_location('portable_ci_smoke', source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_valid_archive_extracts_under_chinese_space_directory(self):
        helper = self.load_helper()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / 'skill.zip'
            with zipfile.ZipFile(archive, 'w') as output:
                output.writestr('puzzle-calendar/SKILL.md', '中文'.encode())
            destination = root / '中文 sample'
            helper.safe_extract(archive, destination)
            self.assertEqual((destination / 'puzzle-calendar/SKILL.md').read_text(encoding='utf-8'), '中文')

    def test_unsafe_paths_are_rejected_before_any_extraction(self):
        helper = self.load_helper()
        for bad in ('../escape', '/escape', 'C:/escape', 'puzzle-calendar/../escape',
                    'puzzle-calendar/evil\\escape', 'puzzle-calendar/file:stream',
                    'puzzle-calendar/folder./escape', 'other-project/file'):
            with self.subTest(path=bad), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                archive = root / 'skill.zip'
                with zipfile.ZipFile(archive, 'w') as output:
                    output.writestr('puzzle-calendar/SKILL.md', 'first valid file')
                    output.writestr(bad, 'unsafe')
                destination = root / 'extracted'
                with self.assertRaises(ValueError):
                    helper.safe_extract(archive, destination)
                self.assertFalse(destination.exists())

    def test_symlinks_and_case_collisions_are_rejected(self):
        helper = self.load_helper()
        for kind in ('symlink', 'case_collision'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                archive = root / 'skill.zip'
                with zipfile.ZipFile(archive, 'w') as output:
                    output.writestr('puzzle-calendar/SKILL.md', 'valid')
                    if kind == 'symlink':
                        link = zipfile.ZipInfo('puzzle-calendar/alias')
                        link.create_system = 3
                        link.external_attr = (stat.S_IFLNK | 0o777) << 16
                        output.writestr(link, '../../escape')
                    else:
                        output.writestr('puzzle-calendar/skill.md', 'collision')
                with self.assertRaises(ValueError):
                    helper.safe_extract(archive, root / 'extracted')
                self.assertFalse((root / 'extracted').exists())


if __name__ == '__main__':
    unittest.main()
