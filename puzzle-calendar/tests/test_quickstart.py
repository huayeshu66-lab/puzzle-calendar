"""Exercise the portable bootstrap offline, using real venvs and a tiny wheel."""
from __future__ import annotations

import base64
import csv
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "quickstart.py"
RUNNER = '''import argparse, json, os
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--validate-only", action="store_true")
p.add_argument("--date", required=True)
p.add_argument("--types", required=True)
p.add_argument("--output", required=True)
a = p.parse_args()
if a.date != "2027-07-01":
    p.error("invalid calendar date")
if Path(a.output).exists():
    p.error("output already exists")
if not a.validate_only:
    Path(a.output).mkdir()
    Path(a.output, "result.json").write_text(json.dumps({
        "date": a.date, "types": a.types,
        "PYTHONPATH": os.environ.get("PYTHONPATH"),
        "PYTHONHOME": os.environ.get("PYTHONHOME"),
        "PYTHONNOUSERSITE": os.environ.get("PYTHONNOUSERSITE"),
    }))
'''


def make_wheel(destination: Path, version: str) -> None:
    """Build a known local wheel; pip must not contact an index in these tests."""
    info = f"calendar_test_dep-{version}.dist-info"
    files = {
        "calendar_test_dep/__init__.py": f'VALUE = "{version}"\n'.encode(),
        f"{info}/METADATA": f"Metadata-Version: 2.1\nName: calendar-test-dep\nVersion: {version}\n".encode(),
        f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    rows = []
    for name, data in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        rows.append([name, f"sha256={digest}", str(len(data))])
    rows.append([f"{info}/RECORD", "", ""])
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    files[f"{info}/RECORD"] = buffer.getvalue().encode()
    with zipfile.ZipFile(destination / f"calendar_test_dep-{version}-py3-none-any.whl", "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)


def snapshot(path: Path) -> dict:
    return {str(p.relative_to(path)): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in path.rglob("*") if p.is_file()}


class QuickstartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.skill = self.base / "puzzle-calendar"
        (self.skill / "scripts").mkdir(parents=True)
        self.script = self.skill / "scripts" / "quickstart.py"
        if SCRIPT.exists():
            shutil.copy2(SCRIPT, self.script)
        (self.skill / "scripts" / "run_calendar.py").write_text(RUNNER)
        (self.skill / "requirements.txt").write_text("calendar-test-dep==1.2.3\n")
        fonts = self.skill / "assets" / "fonts"
        fonts.mkdir(parents=True)
        for family in ("Sans", "Serif"):
            (fonts / f"PuzzleCalendar{family}-Regular.ttf").write_bytes(b"fixture-font")
        self.wheels = self.base / "wheels"
        self.wheels.mkdir()
        make_wheel(self.wheels, "1.2.3")
        make_wheel(self.wheels, "2.0.0")
        self.runtime = self.skill / ".runtime" / "venv"
        self.output = self.base / "new calendar"

    def invoke(self, *args, inject_python_env=False):
        self.assertTrue(self.script.is_file(), "portable quickstart entry point is missing")
        env = os.environ.copy()
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        env.update(PIP_NO_INDEX="1", PIP_FIND_LINKS=str(self.wheels),
                   PIP_CONFIG_FILE=os.devnull, PYTHONDONTWRITEBYTECODE="1")
        if inject_python_env:
            env["PIP_TARGET"] = str(self.base / "escaped-global")
            code = ('import os,runpy,sys; '
                    'os.environ.update(PYTHONHOME="/missing-python-home", PYTHONPATH="/injected-path"); '
                    'sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name="__main__")')
            command = [sys.executable, "-c", code, str(self.script), *args]
        else:
            command = [sys.executable, str(self.script), *args]
        return subprocess.run(command, env=env, text=True, capture_output=True, timeout=90)

    def generate(self, **kwargs):
        return self.invoke("--date", "2027-07-01", "--types", "sudoku:9", "--output", str(self.output), **kwargs)

    def setup_runtime(self):
        result = self.invoke("--setup-only")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_help_needs_no_environment_or_dependencies(self):
        (self.skill / "requirements.txt").unlink()
        result = self.invoke("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--doctor", result.stdout)
        self.assertFalse(self.runtime.parent.exists())

    def test_doctor_missing_environment_is_nonzero_and_read_only(self):
        before = snapshot(self.skill)
        result = self.invoke("--doctor")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("setup", result.stdout + result.stderr)
        self.assertEqual(snapshot(self.skill), before)

    def test_invalid_generation_rejected_before_setup(self):
        result = self.invoke("--date", "bad-date", "--types", "sudoku:9", "--output", str(self.output))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid calendar date", result.stdout + result.stderr)
        self.assertFalse(self.runtime.parent.exists())
        self.assertFalse(self.output.exists())

    def test_existing_output_is_preserved_before_setup(self):
        self.output.mkdir()
        (self.output / "keep.txt").write_text("existing work")
        before = snapshot(self.output)
        result = self.generate()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(snapshot(self.output), before)
        self.assertFalse(self.runtime.parent.exists())

    def test_unknown_runner_option_rejected_before_setup(self):
        result = self.invoke("--unknown-calendar-option")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.runtime.parent.exists())

    def test_foreign_runtime_is_never_modified(self):
        self.runtime.mkdir(parents=True)
        (self.runtime / "keep.txt").write_text("foreign environment")
        before = snapshot(self.runtime)
        result = self.invoke("--setup-only")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("owner", (result.stdout + result.stderr).lower())
        self.assertEqual(snapshot(self.runtime), before)

    def test_setup_and_read_only_doctor_verify_real_installed_wheel(self):
        self.setup_runtime()
        before = snapshot(self.runtime)
        result = self.invoke("--doctor")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["ready"])
        self.assertEqual(report["distributions"]["calendar-test-dep"]["version"], "1.2.3")
        self.assertEqual(len(report["distributions"]["calendar-test-dep"]["sha256"]), 64)
        self.assertEqual(snapshot(self.runtime), before)

    def test_runner_receives_arguments_and_sanitized_environment(self):
        result = self.generate(inject_python_env=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        generated = json.loads((self.output / "result.json").read_text())
        self.assertEqual(generated, {"date": "2027-07-01", "types": "sudoku:9",
                                    "PYTHONPATH": None, "PYTHONHOME": None, "PYTHONNOUSERSITE": "1"})
        self.assertFalse((self.base / "escaped-global").exists())

    def test_custom_runtime_directory_is_the_venv_itself(self):
        custom = self.base / "custom runtime"
        result = self.invoke("--runtime-dir", str(custom), "--setup-only")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((custom / "pyvenv.cfg").is_file())
        self.assertFalse(self.runtime.parent.exists())
        result = self.invoke("--runtime-dir", str(custom), "--doctor")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_new_runtime_under_source_is_rejected_before_creation(self):
        before = snapshot(self.skill)
        custom = self.skill / "assets" / "custom-runtime"
        result = self.invoke("--runtime-dir", str(custom), "--setup-only")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(custom.exists())
        self.assertEqual(snapshot(self.skill), before)

    def test_source_roots_and_their_ancestors_cannot_be_runtime_directories(self):
        before = snapshot(self.base)
        for custom in (self.skill / "scripts", self.skill / "assets", self.skill / "vendor",
                       self.skill / "scripts" / "custom-runtime", self.skill / "vendor" / "custom-runtime",
                       self.skill, self.skill.parent, Path(self.skill.anchor)):
            with self.subTest(runtime=custom):
                result = self.invoke("--runtime-dir", str(custom), "--setup-only")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("source", (result.stdout + result.stderr).lower())
                self.assertEqual(snapshot(self.base), before)

    @unittest.skipIf(os.name == "nt", "Windows symlink creation may require additional privileges")
    def test_parent_symlink_cannot_hide_source_overlap(self):
        alias = self.base / "assets-alias"
        alias.symlink_to(self.skill / "assets", target_is_directory=True)
        before = snapshot(self.skill)
        result = self.invoke("--runtime-dir", str(alias / "nested-runtime"), "--setup-only")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.skill / "assets" / "nested-runtime").exists())
        self.assertEqual(snapshot(self.skill), before)

    @unittest.skipIf(os.name == "nt", "Windows symlink creation may require additional privileges")
    def test_source_symlink_outside_does_not_allow_runtime_under_assets(self):
        external = self.base / "external"
        external.mkdir()
        alias = self.skill / "assets" / "external-alias"
        alias.symlink_to(external, target_is_directory=True)
        before = snapshot(self.skill)
        result = self.invoke("--runtime-dir", str(alias / "nested-runtime"), "--setup-only")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((external / "nested-runtime").exists())
        self.assertEqual(snapshot(self.skill), before)

    def test_relocated_skill_without_venv_can_create_new_runtime(self):
        self.setup_runtime()
        old_skill = self.skill
        before = snapshot(old_skill)
        self.skill = self.base / "relocated" / "puzzle-calendar"
        shutil.copytree(old_skill, self.skill, ignore=shutil.ignore_patterns(".runtime", "__pycache__"))
        self.script = self.skill / "scripts" / "quickstart.py"
        self.runtime = self.skill / ".runtime" / "venv"
        self.setup_runtime()
        result = self.invoke("--doctor")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(snapshot(old_skill), before)

    def test_relocated_existing_venv_is_rejected_without_modification(self):
        self.setup_runtime()
        moved = self.base / "moved-skill"
        shutil.move(self.skill, moved)
        self.skill = moved
        self.script = moved / "scripts" / "quickstart.py"
        before = snapshot(moved)
        result = self.invoke("--setup-only")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("another Skill location", result.stdout + result.stderr)
        self.assertEqual(snapshot(moved), before)

    def test_changed_dependency_bytes_are_detected_without_repair_by_doctor(self):
        self.setup_runtime()
        package = next(self.runtime.rglob("calendar_test_dep/__init__.py"))
        package.write_text("VALUE = 'tampered'\n")
        before = snapshot(self.runtime)
        result = self.invoke("--doctor")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("hash", (result.stdout + result.stderr).lower())
        self.assertEqual(snapshot(self.runtime), before)

    def test_changed_requirements_need_setup_then_upgrade_owned_environment(self):
        self.setup_runtime()
        (self.skill / "requirements.txt").write_text("calendar-test-dep==2.0.0\n")
        before = snapshot(self.runtime)
        result = self.invoke("--doctor")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(snapshot(self.runtime), before)
        self.setup_runtime()
        result = self.invoke("--doctor")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["distributions"]["calendar-test-dep"]["version"], "2.0.0")

    def test_failed_install_never_reports_ready(self):
        (self.skill / "requirements.txt").write_text("calendar-test-dep==9.9.9\n")
        result = self.invoke("--setup-only")
        self.assertNotEqual(result.returncode, 0)
        result = self.invoke("--doctor")
        self.assertNotEqual(result.returncode, 0)

    def test_existing_nonisolated_venv_is_rejected_before_installation(self):
        self.setup_runtime()
        config = self.runtime / "pyvenv.cfg"
        config.write_text(config.read_text().replace("include-system-site-packages = false",
                                                      "include-system-site-packages = true"))
        before = snapshot(self.runtime)
        result = self.invoke("--setup-only")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("site-packages", result.stdout + result.stderr)
        self.assertEqual(snapshot(self.runtime), before)

    def test_missing_font_is_rejected_without_creating_runtime(self):
        (self.skill / "assets/fonts/PuzzleCalendarSans-Regular.ttf").unlink()
        result = self.invoke("--setup-only")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("font", (result.stdout + result.stderr).lower())
        self.assertFalse(self.runtime.parent.exists())

    def test_subprocess_timeout_is_reported_as_failure(self):
        self.assertTrue(SCRIPT.is_file(), "portable quickstart entry point is missing")
        spec = importlib.util.spec_from_file_location("calendar_quickstart_test", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with self.assertRaises(module.QuickstartError):
            module.run_command([sys.executable, "-c", "import time;time.sleep(5)"],
                               env=module.child_environment(), timeout=0.05, capture=True)


if __name__ == "__main__":
    unittest.main()
