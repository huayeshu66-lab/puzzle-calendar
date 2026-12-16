"""Exercise the portable bootstrap offline, using real venvs and a tiny wheel."""
from __future__ import annotations

import base64
import contextlib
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
from unittest.mock import patch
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

DOWNLOAD_HELPER = '''import argparse, hashlib, json, os, shutil, sys, time
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--requirements", required=True)
p.add_argument("--dest", required=True)
p.add_argument("--timeout", type=float, required=True)
a = p.parse_args()
time.sleep(float(os.environ.get("FIXTURE_HELPER_SLEEP", "0")))
dest = Path(a.dest)
dest.mkdir(parents=True, exist_ok=True)
(dest / "helper-call.json").write_text(json.dumps({"requirements": a.requirements, "timeout": a.timeout,
                                               "python": sys.executable}))
if os.environ.get("FIXTURE_HELPER_FAIL"):
    raise SystemExit("simulated official download failure")
requirements = Path(a.requirements)
wheels = []
for line in requirements.read_text(encoding="utf-8").splitlines():
    name, version = line.split("==")
    wheel = Path(os.environ["FIXTURE_WHEELHOUSE"]) / f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
    target = dest / wheel.name
    shutil.copy2(wheel, target)
    wheels.append({"name": name, "version": version, "path": str(target), "filename": target.name,
                   "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
manifest = {"schema": 1, "source": "official-pypi", "requirements": str(requirements),
            "requirements_sha256": hashlib.sha256(requirements.read_bytes()).hexdigest(),
            "dest": str(dest), "wheels": wheels}
fault = os.environ.get("FIXTURE_MANIFEST_FAULT")
if fault == "missing":
    manifest["wheels"] = []
elif fault == "version":
    wheels[0]["version"] = "2.0.0"
elif fault == "hash":
    wheels[0]["sha256"] = "0" * 64
elif fault == "outside":
    wheels[0]["path"] = str(wheel)
print(json.dumps(manifest))
'''


def make_wheel(destination: Path, version: str, *, build=None, value=None) -> None:
    """Build a known local wheel; pip must not contact an index in these tests."""
    info = f"calendar_test_dep-{version}.dist-info"
    files = {
        "calendar_test_dep/__init__.py": f'VALUE = "{version if value is None else value}"\n'.encode(),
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
    build_part = f"-{build}" if build is not None else ""
    with zipfile.ZipFile(destination / f"calendar_test_dep-{version}{build_part}-py3-none-any.whl", "w") as archive:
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
        (self.skill / "scripts" / "download_wheels.py").write_text(DOWNLOAD_HELPER)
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

    def invoke(self, *args, inject_python_env=False, ascii_io=False):
        self.assertTrue(self.script.is_file(), "portable quickstart entry point is missing")
        env = os.environ.copy()
        env.pop("PYTHONHOME", None)
        env.pop("PYTHONPATH", None)
        env.update(PIP_NO_INDEX="1", PIP_FIND_LINKS=str(self.wheels),
                   PIP_CONFIG_FILE=os.devnull, PIP_NO_CACHE_DIR="1", PYTHONDONTWRITEBYTECODE="1")
        if ascii_io:
            env.update(PYTHONUTF8="0", PYTHONIOENCODING="ascii")
        if inject_python_env:
            env["PIP_TARGET"] = str(self.base / "escaped-global")
            code = ('import os,runpy,sys; '
                    'os.environ.update(PYTHONHOME="/missing-python-home", PYTHONPATH="/injected-path"); '
                    'sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name="__main__")')
            command = [sys.executable, "-c", code, str(self.script), *args]
        else:
            command = [sys.executable, str(self.script), *args]
        return subprocess.run(command, env=env, text=True, encoding="utf-8", capture_output=True, timeout=90)

    def generate(self, **kwargs):
        return self.invoke("--date", "2027-07-01", "--types", "sudoku:9", "--output", str(self.output), **kwargs)

    def setup_runtime(self):
        result = self.invoke("--setup-only")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def invoke_with_network_failure(self, *args, environment=None):
        """Only the network pip call is replaced; helper, venv and offline pip are real."""
        spec = importlib.util.spec_from_file_location("quickstart_fallback_test", self.script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        real_run = module.run_command
        calls = []
        online_timeouts, offline_timeouts = [], []

        def guarded_run(command, **kwargs):
            command = [str(part) for part in command]
            calls.append(command)
            if "pip" in command and "install" in command and "--no-index" not in command:
                online_timeouts.append(kwargs.get("timeout"))
                # This branch never starts a subprocess, even if a regression
                # accidentally removes the intended offline environment flags.
                raise module.QuickstartError("simulated bounded PyPI connection failure")
            if "pip" in command and "install" in command:
                offline_timeouts.append(kwargs.get("timeout"))
            return real_run(command, **kwargs)

        env = {key: value for key, value in os.environ.items()
               if not key.startswith("PIP_") and key not in ("PYTHONHOME", "PYTHONPATH")}
        env.update(PYTHONDONTWRITEBYTECODE="1", PIP_NO_CACHE_DIR="1", FIXTURE_WHEELHOUSE=str(self.wheels))
        env.update(environment or {})
        output = io.StringIO()
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as errors, patch.dict(os.environ, env, clear=True), \
                patch.object(module, "run_command", side_effect=guarded_run), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            try:
                code = module.main(list(args))
            except SystemExit as exc:
                code = exc.code
            errors.seek(0)
            result = subprocess.CompletedProcess(args, code, output.getvalue(), errors.read())
            result.online_timeouts = online_timeouts
            result.offline_timeouts = offline_timeouts
        return result, calls

    def test_online_budget_caps_at_90_seconds_without_shortening_offline_install(self):
        for limit, expected in ((600, 90), (20, 20)):
            with self.subTest(install_timeout=limit):
                runtime = self.base / f"budget-runtime-{limit}"
                result, calls = self.invoke_with_network_failure(
                    "--setup-only", "--runtime-dir", str(runtime), "--install-timeout", str(limit))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(result.online_timeouts, [expected])
                self.assertEqual(result.offline_timeouts, [limit])

    def test_default_pypi_failure_downloads_then_installs_offline(self):
        result, calls = self.invoke_with_network_failure("--setup-only", "--download-timeout", "12")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["ready"])
        self.assertEqual(report["distributions"]["calendar-test-dep"]["version"], "1.2.3")
        installs = [call for call in calls if "pip" in call and "install" in call]
        self.assertEqual(len(installs), 2)
        self.assertIn("--retries", installs[0])
        self.assertEqual(installs[0][installs[0].index("--retries") + 1], "2")
        self.assertEqual(installs[0][installs[0].index("--timeout") + 1], "15")
        self.assertIn("--no-index", installs[1])
        cache = self.runtime.parent / "downloads"
        self.assertEqual(Path(installs[1][installs[1].index("--find-links") + 1]).resolve(), cache.resolve())
        invocation = json.loads((cache / "helper-call.json").read_text())
        self.assertEqual(invocation["timeout"], 12)
        self.assertEqual(Path(invocation["requirements"]).resolve(), (self.skill / "requirements.txt").resolve())
        self.assertEqual(Path(invocation["python"]).parent.parent.resolve(), self.runtime.resolve())
        self.assertEqual(self.invoke("--doctor").returncode, 0)

    def test_fallback_never_installs_unverified_higher_build_in_persistent_cache(self):
        cache = self.runtime.parent / "downloads"
        cache.mkdir(parents=True)
        make_wheel(cache, "1.2.3", build="99", value="UNVERIFIED")
        unknown = cache / "calendar_test_dep-1.2.3-99-py3-none-any.whl"
        before = (unknown.stat().st_mtime_ns, unknown.read_bytes())
        result, calls = self.invoke_with_network_failure("--setup-only")
        if result.returncode:
            self.assertIn("hash", result.stderr.lower())
            self.assertFalse(json.loads((self.runtime / ".puzzle-calendar-runtime.json").read_text())["ready"])
        else:
            # Some pip versions may discard the unapproved candidate earlier.
            # Success is valid only when the approved wheel's bytes were used.
            installed = next(self.runtime.rglob("calendar_test_dep/__init__.py"))
            self.assertEqual(installed.read_text(encoding="utf-8"), 'VALUE = "1.2.3"\n')
        self.assertEqual((unknown.stat().st_mtime_ns, unknown.read_bytes()), before)

    def test_fallback_manifest_must_match_requirements_and_verified_cache_bytes(self):
        for fault in ("missing", "version", "hash", "outside"):
            with self.subTest(manifest_fault=fault):
                runtime = self.base / f"manifest-runtime-{fault}"
                result, calls = self.invoke_with_network_failure(
                    "--setup-only", "--runtime-dir", str(runtime),
                    environment={"FIXTURE_MANIFEST_FAULT": fault})
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(any("pip" in call and "--no-index" in call for call in calls))
                self.assertFalse(json.loads((runtime / ".puzzle-calendar-runtime.json").read_text())["ready"])

    def test_source_overrides_disable_automatic_download_fallback(self):
        overrides = ({"PIP_NO_INDEX": "1"}, {"PIP_NO_INDEX": "0"},
                     {"PIP_FIND_LINKS": str(self.wheels)},
                     {"PIP_INDEX_URL": "https://example.invalid/simple"},
                     {"PIP_EXTRA_INDEX_URL": "https://example.invalid/simple"})
        for index, override in enumerate(overrides):
            with self.subTest(override=override):
                runtime = self.base / f"override-runtime-{index}"
                result, calls = self.invoke_with_network_failure("--setup-only", "--runtime-dir", str(runtime),
                                                                  environment=override)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(any(Path(part).name == "download_wheels.py" for call in calls for part in call))
                self.assertIn("--wheelhouse", result.stderr)
                self.assertIn("Python", result.stderr)
                self.assertFalse(json.loads((runtime / ".puzzle-calendar-runtime.json").read_text())["ready"])

    def test_explicit_wheelhouse_with_spaces_overrides_index_environment(self):
        wheelhouse = self.base / "offline wheels"
        shutil.copytree(self.wheels, wheelhouse)
        before = snapshot(wheelhouse)
        result, calls = self.invoke_with_network_failure(
            "--setup-only", "--wheelhouse", str(wheelhouse),
            environment={"PIP_NO_INDEX": "0", "PIP_INDEX_URL": "https://example.invalid/simple",
                         "PIP_EXTRA_INDEX_URL": "https://extra.invalid/simple", "PIP_FIND_LINKS": "https://other.invalid"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)["ready"])
        installs = [call for call in calls if "pip" in call and "install" in call]
        self.assertEqual(len(installs), 1)
        self.assertIn("--no-index", installs[0])
        self.assertFalse(any(Path(part).name == "download_wheels.py" for call in calls for part in call))
        self.assertEqual(snapshot(wheelhouse), before)

    def test_missing_wheelhouse_is_rejected_before_runtime_creation(self):
        result = self.invoke("--setup-only", "--wheelhouse", str(self.base / "missing wheels"))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.runtime.parent.exists())
        self.assertIn("wheelhouse", result.stderr)

    def test_incomplete_wheelhouse_does_not_trigger_network_fallback(self):
        (self.wheels / "calendar_test_dep-1.2.3-py3-none-any.whl").unlink()
        result, calls = self.invoke_with_network_failure("--setup-only", "--wheelhouse", str(self.wheels))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--wheelhouse", result.stderr)
        self.assertFalse(any(Path(part).name == "download_wheels.py" for call in calls for part in call))
        self.assertFalse(json.loads((self.runtime / ".puzzle-calendar-runtime.json").read_text())["ready"])

    def test_failed_fallback_preserves_not_ready_and_gives_offline_recovery(self):
        result, calls = self.invoke_with_network_failure("--setup-only", environment={"FIXTURE_HELPER_FAIL": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("--wheelhouse", result.stderr)
        self.assertIn("Python", result.stderr)
        self.assertFalse(json.loads((self.runtime / ".puzzle-calendar-runtime.json").read_text())["ready"])
        self.assertNotEqual(self.invoke("--doctor").returncode, 0)
        self.assertTrue(any(Path(part).name == "download_wheels.py" for call in calls for part in call))

    def test_download_timeout_does_not_report_ready(self):
        result, calls = self.invoke_with_network_failure("--setup-only", "--download-timeout", "0.05",
                                                         environment={"FIXTURE_HELPER_SLEEP": "2"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("timed out", result.stderr)
        self.assertIn("--wheelhouse", result.stderr)
        self.assertFalse(json.loads((self.runtime / ".puzzle-calendar-runtime.json").read_text())["ready"])

    def test_doctor_never_uses_download_fallback(self):
        self.setup_runtime()
        before = snapshot(self.runtime)
        result, calls = self.invoke_with_network_failure("--doctor")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(any("pip" in call or any(Path(part).name == "download_wheels.py" for part in call)
                             for call in calls))
        self.assertEqual(snapshot(self.runtime), before)

    def test_non_utf8_launch_preserves_chinese_paths_in_output(self):
        runtime = self.base / "中文运行环境"
        result = self.invoke("--setup-only", "--runtime-dir", str(runtime), ascii_io=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["runtime_dir"], str(runtime))
        self.assertEqual(self.invoke("--doctor", "--runtime-dir", str(runtime), ascii_io=True).returncode, 0)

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
