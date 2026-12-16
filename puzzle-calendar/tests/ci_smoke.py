"""Exercise the shipped ZIP in a fresh runtime; keep PDF and JSON evidence."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import traceback
import unittest
import zipfile


def save(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def snapshot(root):
    """Include empty directories and file mtimes, not only file contents."""
    return {p.relative_to(root).as_posix():
            ('directory',) if p.is_dir() else
            ('file', p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in root.rglob('*')}


def safe_extract(archive_path, destination):
    """Validate the whole archive before writing; reject Windows aliases too."""
    reserved = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)),
                *(f'LPT{i}' for i in range(1, 10))}
    with zipfile.ZipFile(archive_path) as archive:
        seen = set()
        for item in archive.infolist():
            name = item.filename.rstrip('/')
            parts = name.split('/')
            invalid = (not name or PurePosixPath(name).is_absolute()
                       or parts[0] != 'puzzle-calendar'
                       or any(part in ('', '.', '..') or part.endswith((' ', '.'))
                              or part.split('.')[0].upper() in reserved
                              or any(ord(c) < 32 or c in '\\<>:"|?*' for c in part)
                              for part in parts))
            if invalid or name.casefold() in seen or stat.S_ISLNK(item.external_attr >> 16):
                raise ValueError(f'Unsafe or duplicate ZIP entry: {item.filename!r}')
            seen.add(name.casefold())
        destination.mkdir(parents=True, exist_ok=False)
        for item in archive.infolist():
            target = destination.joinpath(*PurePosixPath(item.filename).parts)
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as source, target.open('xb') as output:
                    shutil.copyfileobj(source, output)


def verify_package_source(package, skill):
    """Do not let CI test an obsolete ZIP after source or tests change."""
    files = {p.relative_to(skill.parent).as_posix(): p for p in skill.rglob('*')
             if p.is_file() and not any(part in ('.runtime', '__pycache__', '.DS_Store')
                                       for part in p.relative_to(skill).parts)
             and p.suffix not in ('.pyc', '.pyo')}
    with zipfile.ZipFile(package) as archive:
        names = {item.filename for item in archive.infolist() if not item.is_dir()}
        if names != set(files):
            raise AssertionError(f'ZIP/source file set differs: {sorted(names ^ set(files))}')
        for name, path in files.items():
            if archive.read(name) != path.read_bytes():
                raise AssertionError(f'ZIP is stale; rebuild it after changing {name}')
    return len(files)


def verify_output(skill, output, untitled):
    from pypdf import PdfReader
    expected = [('2027-07-01', '星期四', 'sudoku', '数独'),
                ('2027-07-02', '星期五', 'nonogram', '数织'),
                ('2027-07-03', '星期六', 'maze', '迷宫')]
    records = json.loads((output / 'production-private/records.json').read_text(encoding='utf-8'))
    assert records['state'] == 'complete' and len(records['records']) == 3
    for record, (date, _, type_id, _) in zip(records['records'], expected):
        assert record['date'] == date and record['puzzle']['type_id'] == type_id
        assert record['validation']['status'].lower() == 'unique'
        assert record['validation']['proof_complete'] is True
        assert record['validation']['answer_check']['valid'] is True
    for pdf in ('publication.pdf', 'answers.pdf'):
        pages = PdfReader(untitled / pdf).pages
        assert len(pages) == len(expected)
        for page, (_, _, _, title) in zip(pages, expected):
            content = page.extract_text()
            assert not any(row[3] in content for row in expected) and ('答案' in content) == (pdf == 'answers.pdf'), content
    for folder in (output, untitled):
        guide_text = ''.join(page.extract_text() for page in PdfReader(folder / 'guide.pdf').pages)
        assert all(row[3] in guide_text for row in expected), guide_text
    pdf_reports = {}
    for name in ('publication.pdf', 'answers.pdf'):
        reader = PdfReader(output / name)
        assert len(reader.pages) == 3, (name, len(reader.pages))
        pages = []
        for page, (date, weekday, _, title) in zip(reader.pages, expected):
            size = [round(float(v) * 25.4 / 72, 3)
                    for v in (page.mediabox.width, page.mediabox.height)]
            assert size == [148.0, 210.0], size
            text = page.extract_text()
            assert all(value in text for value in (date, weekday)), text
            assert [row[3] for row in expected if row[3] in text] == [title], text
            assert ('答案' in text) == (name == 'answers.pdf'), text
            embedded = []
            for reference in page['/Resources']['/Font'].values():
                font = reference.get_object()
                faces = font.get('/DescendantFonts', [font])
                for face in faces:
                    descriptor = face.get_object().get('/FontDescriptor')
                    assert descriptor is not None, f'Font has no embedded descriptor: {font}'
                    assert any(key in descriptor.get_object()
                               for key in ('/FontFile', '/FontFile2', '/FontFile3'))
                embedded.append(str(font['/BaseFont']))
            assert any('PuzzleCalendarSans' in name for name in embedded)
            pages.append({'date': date, 'weekday': weekday, 'puzzle_type': title, 'title_visible': True,
                          'paper_mm': size, 'embedded_fonts': embedded})
        pdf_reports[name] = pages
    manifest = json.loads((output / 'manifest.json').read_text(encoding='utf-8'))
    vendor = (skill / 'vendor/puzzle-publisher').resolve()
    assert Path(manifest['publisher_dir']).resolve() == vendor
    sys.path.insert(0, str(skill / 'scripts'))
    from content_records import _engine
    from render_calendar import publisher_path
    api, common, difficulty = _engine(str(vendor))
    from puzzle_publisher import render
    assert publisher_path() == vendor
    module_paths = {module.__name__: str(Path(module.__file__).resolve())
                    for module in (api, common, difficulty, render)}
    assert all(Path(path).is_relative_to(vendor / 'runtime') for path in module_paths.values())
    assert Path(sys.prefix).resolve() == (skill / '.runtime/venv').resolve()
    assert sys.prefix != sys.base_prefix
    import site
    assert site.ENABLE_USER_SITE is False
    return {'status': 'passed', 'pdfs': pdf_reports, 'native_modules': module_paths,
            'publisher_dir': str(vendor), 'runtime': sys.prefix,
            'visual_review': 'not_performed', 'physical_print': 'not_performed',
            'client_integration': 'not_tested'}


def run_tests(skill):
    loader = unittest.TestLoader()
    suite = loader.discover(str(skill / 'tests'), pattern='test_*.py')
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    report = {'tests_run': result.testsRun, 'failures': [(t.id(), text) for t, text in result.failures],
              'errors': [(t.id(), text) for t, text in result.errors],
              'skipped': [(t.id(), reason) for t, reason in result.skipped],
              'successful': result.wasSuccessful()}
    # A lost suite or a missing rendering dependency must not silently turn green.
    report['unexpected_skips'] = [(test.id(), reason) for test, reason in result.skipped
                                 if 'symlink' not in reason.lower() and 'symbolic link' not in reason.lower()]
    report['successful'] = result.wasSuccessful() and result.testsRun >= 70 and not report['unexpected_skips']
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--package', type=Path)
    parser.add_argument('--wheelhouse', type=Path, help='Optional verified wheels for offline local checks')
    parser.add_argument('--artifact-dir', type=Path, default=Path('portable-check-artifacts'))
    parser.add_argument('--untitled-output', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--verify-output', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--run-tests', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--skill', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--result-json', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.verify_output or args.run_tests:
        result = (verify_output(args.skill, args.verify_output, args.untitled_output) if args.verify_output
                  else run_tests(args.skill))
        save(args.result_json, result)
        return 0 if result.get('successful', True) else 1
    skill_source = Path(__file__).resolve().parents[1]
    package = (args.package or skill_source.parent / 'puzzle-calendar-skill.zip').resolve()
    artifacts = args.artifact_dir.resolve()
    artifacts.mkdir(parents=True, exist_ok=False)
    report = {'status': 'running', 'platform': platform.platform(), 'python': sys.version,
              'dependency_source': 'local_verified_wheels' if args.wheelhouse else 'official_pypi',
              'steps': [], 'scope': 'Command-line package checks; no assistant client or physical-print test'}
    environment = os.environ.copy()
    for name in ('PYTHONHOME', 'PYTHONPATH', 'PYTHONUTF8', 'PYTHONIOENCODING', 'PIP_NO_INDEX',
                 'PIP_FIND_LINKS', 'PIP_EXTRA_INDEX_URL', 'PIP_TARGET', 'PIP_PREFIX', 'PIP_USER'):
        environment.pop(name, None)
    environment.update(PIP_INDEX_URL='https://pypi.org/simple', PIP_CONFIG_FILE=os.devnull,
                       PIP_NO_CACHE_DIR='1', PIP_DISABLE_PIP_VERSION_CHECK='1')

    def command(label, arguments, cwd, expected=0, timeout=900):
        print(f'[{label}]', flush=True)
        result = subprocess.run([str(part) for part in arguments], cwd=cwd, env=environment,
                                capture_output=True, text=True, encoding='utf-8', timeout=timeout)
        (artifacts / f'{label}.stdout.txt').write_text(result.stdout, encoding='utf-8')
        (artifacts / f'{label}.stderr.txt').write_text(result.stderr, encoding='utf-8')
        report['steps'].append({'name': label, 'exit_code': result.returncode})
        if result.returncode != expected:
            raise AssertionError(f'{label}: expected exit {expected}, got {result.returncode}\n'
                                 + (result.stderr + result.stdout)[-6000:])
        return result

    try:
        report['package_sha256'] = hashlib.sha256(package.read_bytes()).hexdigest()
        report['source_files_verified'] = verify_package_source(package, skill_source)
        with tempfile.TemporaryDirectory(prefix='谜题 CI ') as temp:
            root = Path(temp)
            extracted = root / '全新 用户目录'
            safe_extract(package, extracted)
            skill = extracted / 'puzzle-calendar'
            quickstart = skill / 'scripts/quickstart.py'
            # Ordinary user invocation: no -X utf8 or PYTHONUTF8 to mask entry-point bugs.
            cli = [sys.executable, quickstart]
            before = snapshot(extracted)
            first = command('doctor-before', [*cli, '--doctor'], root, expected=1)
            assert json.loads(first.stdout)['ready'] is False
            assert snapshot(extracted) == before, 'Initial doctor modified the extracted package'
            setup = [*cli, '--setup-only']
            if args.wheelhouse:
                setup += ['--wheelhouse', args.wheelhouse.resolve()]
            assert json.loads(command('setup', setup, root).stdout)['ready'] is True
            output = root / '中文 三日样页'
            generation = [*cli, '--start', '2027-07-01', '--end', '2027-07-03', '--types',
                          'sudoku:9,nonogram:5,maze:10', '--seed', 'portable-ci-2027', '--output', output]
            generated = json.loads(command('generate', generation, root).stdout)
            assert generated['pages'] == 3
            untitled = root / '题型名隐藏'
            explicit = [*generation[:-1], untitled, '--hide-puzzle-title', '--style', 'warm-editorial']
            command('generate-without-titles', explicit, root)
            # Solver timings vary. Compare puzzle data, answers and dates directly.
            def frozen_pages(folder):
                data = json.loads((folder / 'production-private/records.json').read_text(encoding='utf-8'))
                return [(r['date'], r['canonical_hash'], r['puzzle'], r['solution']) for r in data['records']]
            assert frozen_pages(untitled) == frozen_pages(output), 'Style changed a puzzle or answer'
            samples = artifacts / 'samples'
            samples.mkdir()
            for name in ('publication.pdf', 'answers.pdf', 'guide.pdf', 'calibration.pdf',
                         'manifest.json', 'layout-report.json', '先读我.txt'):
                shutil.copy2(output / name, samples / name)
            before_output = snapshot(output)
            command('existing-output-rejected', generation, root, expected=1)
            assert snapshot(output) == before_output, 'Existing calendar was modified'
            before = snapshot(extracted)
            final = command('doctor-after', [*cli, '--doctor'], root)
            assert json.loads(final.stdout)['ready'] is True
            assert snapshot(extracted) == before, 'Final doctor modified the installed package'
            python = skill / '.runtime/venv' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
            checker = skill / 'tests/ci_smoke.py'
            child = [python, '-I', '-B', '-X', 'utf8', checker, '--skill', skill]
            command('verify-pdfs', [*child, '--verify-output', output, '--untitled-output', untitled,
                                   '--result-json', artifacts / 'pdf-checks.json'], root)
            command('regression-tests', [*child, '--run-tests',
                                        '--result-json', artifacts / 'regression-tests.json'], root, timeout=1200)
            report['status'] = 'passed'
    except Exception:
        report['status'] = 'failed'
        report['error'] = traceback.format_exc()
        print(report['error'], file=sys.stderr)
    finally:
        save(artifacts / 'report.json', report)
    print(json.dumps({'status': report['status'], 'artifacts': str(artifacts)}, ensure_ascii=False))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    raise SystemExit(main())
