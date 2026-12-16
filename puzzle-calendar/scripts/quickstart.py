#!/usr/bin/env python3
"""Prepare an owned, isolated Python runtime and launch the local calendar runner.

Only the standard library is imported here. --doctor never installs or repairs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shlex
import subprocess
import sys
import tempfile


MARKER = ".puzzle-calendar-runtime.json"
OWNER = "puzzle-calendar-quickstart"
SCHEMA = 1


class QuickstartError(RuntimeError):
    pass


def child_environment() -> dict[str, str]:
    environment = os.environ.copy()
    for name in ("PYTHONPATH", "PYTHONHOME", "PIP_TARGET", "PIP_PREFIX", "PIP_ROOT",
                 "PIP_USER", "PIP_PYTHON"):
        environment.pop(name, None)
    environment.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
                       PYTHONUTF8="1", PYTHONIOENCODING="utf-8",
                       PIP_CONFIG_FILE=os.devnull, PIP_REQUIRE_VIRTUALENV="1",
                       PIP_DISABLE_PIP_VERSION_CHECK="1")
    return environment


def run_command(command, *, env, timeout=None, capture=False, stream_stderr=False):
    try:
        result = subprocess.run(
            [str(part) for part in command], env=env, text=True, encoding="utf-8",
            stdout=subprocess.PIPE if capture else (sys.stderr if stream_stderr else None),
            stderr=subprocess.PIPE if capture else (sys.stderr if stream_stderr else None), timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise QuickstartError(f"Command timed out after {timeout:g}s: {command[0]}") from exc
    except OSError as exc:
        raise QuickstartError(f"Cannot execute {command[0]}: {exc}") from exc
    if result.returncode:
        detail = ((result.stderr or "") + (result.stdout or ""))[-6000:].strip()
        raise QuickstartError(f"Command failed (exit {result.returncode}): {command[0]}"
                              + (f"\n{detail}" if detail else ""))
    return result


def canonical_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def requirements_at(skill: Path) -> tuple[dict[str, str], str]:
    path = skill / "requirements.txt"
    if not path.is_file():
        raise QuickstartError(f"Missing pinned requirements: {path}")
    data = path.read_bytes()
    requirements = {}
    for number, raw in enumerate(data.decode("utf-8").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)", line)
        if not match:
            raise QuickstartError(f"requirements.txt:{number}: expected an exact package==version pin")
        name = canonical_name(match[1])
        if name in requirements:
            raise QuickstartError(f"Duplicate requirement: {name}")
        requirements[name] = match[2]
    if not requirements:
        raise QuickstartError("requirements.txt contains no pinned dependencies")
    return requirements, hashlib.sha256(data).hexdigest()


def source_fingerprint(skill: Path) -> str:
    required_fonts = [skill / "assets" / "fonts" / f"PuzzleCalendar{family}-Regular.ttf"
                      for family in ("Sans", "Serif")]
    for path in required_fonts:
        if not path.is_file() or not path.stat().st_size:
            raise QuickstartError(f"Missing bundled font: {path}")
    paths = [skill / "requirements.txt"]
    for name in ("scripts", "assets", "vendor"):
        directory = skill / name
        if directory.exists():
            paths.extend(path for path in directory.rglob("*")
                         if path.is_file() and "__pycache__" not in path.parts
                         and path.suffix not in (".pyc", ".pyo"))
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(path.relative_to(skill).as_posix().encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def runtime_python(runtime: Path) -> Path:
    return runtime / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def validate_runtime_location(runtime: Path, skill: Path) -> None:
    """A venv must neither contain nor be included in fingerprinted source trees."""
    try:
        actual_runtime = runtime.resolve(strict=False)
        source_roots = [(skill / name).resolve(strict=False)
                        for name in ("scripts", "assets", "vendor")]
        # Resolve each traversed parent as well: a path may pass through assets
        # and then follow an outward symlink. Checking only its endpoint misses
        # that case, especially when /var itself aliases /private/var on macOS.
        traversed = [actual_runtime, *(parent.resolve(strict=False) for parent in runtime.parents)]
    except (OSError, RuntimeError) as exc:
        raise QuickstartError(f"Cannot resolve runtime/source paths safely: {exc}") from exc
    if actual_runtime.parent == actual_runtime:
        raise QuickstartError("Filesystem root cannot be a runtime directory; choose a new directory outside Skill source")
    for source_root in source_roots:
        if (source_root.is_relative_to(actual_runtime)
                or any(candidate.is_relative_to(source_root) for candidate in traversed)):
            raise QuickstartError(
                f"Runtime overlaps protected Skill source: {source_root}. "
                "Use SKILL_DIR/.runtime/venv or a separate new directory outside scripts/assets/vendor"
            )


def read_owned_marker(runtime: Path, skill: Path) -> dict:
    if runtime.is_symlink():
        raise QuickstartError("Runtime ownership cannot be verified for a symlink; choose a new --runtime-dir")
    if not runtime.exists():
        raise QuickstartError("Runtime is missing; run --setup-only to create it")
    marker = runtime / MARKER
    if not marker.is_file() or marker.is_symlink():
        raise QuickstartError("Runtime owner marker is missing; refusing to modify an existing directory. "
                              "Choose a new --runtime-dir")
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise QuickstartError(f"Runtime owner marker is unreadable: {exc}") from exc
    if not isinstance(data, dict) or data.get("owner") != OWNER or data.get("schema") != SCHEMA:
        raise QuickstartError("Runtime owner marker is not recognized; choose a new --runtime-dir")
    if data.get("skill_dir") != str(skill):
        raise QuickstartError("Runtime owner belongs to another Skill location; choose a new --runtime-dir")
    return data


def write_marker(runtime: Path, data: dict) -> None:
    target = runtime / MARKER
    temporary = runtime / (MARKER + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(target)


ISOLATION_PROBE = r'''
import pathlib, re, site, sys
runtime = pathlib.Path(sys.argv[2]).resolve()
if sys.version_info < (3, 11):
    raise RuntimeError("Python 3.11+ required")
if pathlib.Path(sys.prefix).resolve() != runtime or sys.prefix == sys.base_prefix:
    raise RuntimeError("Interpreter is not running in the requested isolated venv")
if site.ENABLE_USER_SITE:
    raise RuntimeError("User site-packages must be disabled")
cfg = (runtime / "pyvenv.cfg").read_text(encoding="utf-8").lower()
if re.search(r"include-system-site-packages\s*=\s*true", cfg):
    raise RuntimeError("System site-packages must be disabled")
'''

# Executed by the venv interpreter. Metadata versions and installed RECORD hashes
# are checked, then actual file digests are bound into the saved runtime manifest.
PROBE = ISOLATION_PROBE + r'''
import base64, csv, hashlib, importlib.metadata as metadata, io, json
expected = json.loads(sys.argv[1])
canonical = lambda value: re.sub(r"[-_.]+", "-", value).lower()
distributions = {}
for distribution in metadata.distributions():
    name = canonical(distribution.metadata["Name"])
    if name in distributions:
        raise RuntimeError("Duplicate installed distribution: " + name)
    if name in expected and distribution.version != expected[name]:
        raise RuntimeError(f"Version mismatch for {name}: expected {expected[name]}, got {distribution.version}")
    record = distribution.read_text("RECORD")
    if record is None:
        raise RuntimeError("Missing file hash RECORD for " + name)
    digest = hashlib.sha256(record.encode("utf-8"))
    checked = 0
    for filename, recorded_hash, size in sorted(csv.reader(io.StringIO(record))):
        if not recorded_hash:
            continue
        algorithm, encoded = recorded_hash.split("=", 1)
        path = distribution.locate_file(filename)
        if not path.is_file():
            raise RuntimeError(f"Missing installed file for hash check: {name}/{filename}")
        data = path.read_bytes()
        actual = base64.urlsafe_b64encode(hashlib.new(algorithm, data).digest()).rstrip(b"=").decode()
        if actual != encoded or (size and len(data) != int(size)):
            raise RuntimeError(f"Installed file hash mismatch: {name}/{filename}")
        digest.update(filename.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
        checked += 1
    if not checked:
        raise RuntimeError("No installed file hashes for " + name)
    distributions[name] = {"version": distribution.version, "sha256": digest.hexdigest(), "checked_files": checked}
missing = set(expected) - set(distributions)
if missing:
    raise RuntimeError("Missing dependencies: " + ", ".join(sorted(missing)))
print(json.dumps({"python": sys.version.split()[0], "distributions": distributions}, sort_keys=True))
'''


def inspect_runtime(runtime: Path, requirements: dict, environment: dict) -> dict:
    executable = runtime_python(runtime)
    if not executable.is_file():
        raise QuickstartError("Runtime interpreter is missing; run --setup-only")
    result = run_command([executable, "-I", "-X", "utf8", "-B", "-c", PROBE,
                          json.dumps(requirements), runtime],
                         env=environment, timeout=120, capture=True)
    try:
        return json.loads(result.stdout)
    except ValueError as exc:
        raise QuickstartError("Runtime verification did not return a valid report") from exc


def doctor(runtime: Path, skill: Path, requirements: dict, requirements_hash: str,
           source_hash: str, environment: dict) -> dict:
    marker = read_owned_marker(runtime, skill)
    if not marker.get("ready"):
        raise QuickstartError("Runtime setup is incomplete; run --setup-only")
    if marker.get("requirements_sha256") != requirements_hash:
        raise QuickstartError("Pinned requirements changed; run --setup-only")
    if marker.get("source_sha256") != source_hash:
        raise QuickstartError("Skill source hash changed; run --setup-only")
    report = inspect_runtime(runtime, requirements, environment)
    if report.get("distributions") != marker.get("distributions"):
        raise QuickstartError("Installed dependency versions or hashes changed; run --setup-only")
    return dict(report, ready=True, runtime_dir=str(runtime),
                requirements_sha256=requirements_hash, source_sha256=source_hash)


def official_fallback_allowed(environment: dict) -> bool:
    if any(key in environment for key in ("PIP_NO_INDEX", "PIP_FIND_LINKS", "PIP_EXTRA_INDEX_URL")):
        return False
    index = environment.get("PIP_INDEX_URL", "").strip().rstrip("/")
    return index in ("", "https://pypi.org/simple")


def offline_environment(environment: dict) -> dict:
    result = environment.copy()
    for key in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_FIND_LINKS", "PIP_NO_INDEX", "PIP_TRUSTED_HOST"):
        result.pop(key, None)
    return result


def verified_download_requirements(text: str, skill: Path, downloads: Path) -> str:
    """Bind pip's selection to the helper's verified bytes, not the whole cache."""
    expected, requirements_hash = requirements_at(skill)
    try:
        report = json.loads(text)
        if not isinstance(report, dict) or report.get("schema") != 1 or report.get("source") != "official-pypi":
            raise QuickstartError("Invalid official download manifest")
        if report.get("requirements_sha256") != requirements_hash:
            raise QuickstartError("Download manifest requirements hash does not match this Skill")
        for field, wanted in (("requirements", skill / "requirements.txt"), ("dest", downloads)):
            value = report.get(field)
            if not isinstance(value, str) or not Path(value).is_absolute() or Path(value).resolve() != wanted.resolve():
                raise QuickstartError(f"Download manifest {field} path does not match this request")
        wheels = report.get("wheels")
        if not isinstance(wheels, list) or len(wheels) != len(expected):
            raise QuickstartError("Download manifest must contain exactly every pinned dependency")
        verified = {}
        for wheel in wheels:
            if not isinstance(wheel, dict) or not isinstance(wheel.get("name"), str):
                raise QuickstartError("Invalid wheel entry in download manifest")
            name = canonical_name(wheel["name"])
            if name in verified or name not in expected or wheel.get("version") != expected[name]:
                raise QuickstartError("Download manifest names/versions do not match pinned requirements")
            sha = wheel.get("sha256")
            if not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", sha):
                raise QuickstartError(f"Invalid wheel SHA256 in download manifest: {name}")
            value = wheel.get("path")
            if not isinstance(value, str):
                raise QuickstartError(f"Missing verified wheel path: {name}")
            path = Path(value)
            if (not path.is_absolute() or path.is_symlink() or not path.is_file()
                    or path.suffix != ".whl" or path.parent.resolve() != downloads.resolve()):
                raise QuickstartError(f"Verified wheel must be a regular file inside the download cache: {name}")
            with path.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
            if actual != sha.lower():
                raise QuickstartError(f"Verified wheel hash changed after download: {name}")
            verified[name] = actual
        if set(verified) != set(expected):
            raise QuickstartError("Download manifest is missing pinned dependencies")
        return "".join(f"{name}=={expected[name]} --hash=sha256:{verified[name]}\n" for name in sorted(expected))
    except (OSError, ValueError, TypeError) as exc:
        raise QuickstartError(f"Cannot validate official download manifest: {exc}") from exc


def install_dependencies(runtime: Path, skill: Path, environment: dict, timeout: float,
                         wheelhouse: Path | None, download_timeout: float) -> None:
    base_command = [runtime_python(runtime), "-I", "-X", "utf8", "-B", "-m", "pip", "--require-virtualenv",
                    "install", "--no-input", "--no-user", "--disable-pip-version-check",
                    "--force-reinstall", "--only-binary=:all:", "--retries", "2", "--timeout", "15",
                    "-r", skill / "requirements.txt"]

    def install_offline(directory: Path, locked_requirements: Path | None = None) -> None:
        print(f"[setup] Installing compatible wheels offline from: {directory}", file=sys.stderr, flush=True)
        command = [*base_command, "--no-index", "--find-links", directory]
        if locked_requirements is not None:
            command[command.index("-r") + 1] = locked_requirements
            command.append("--require-hashes")
        run_command(command,
                    env=offline_environment(environment), timeout=timeout, stream_stderr=True)

    if wheelhouse is not None:
        install_offline(wheelhouse)
        return
    print("[setup] Installing pinned wheels inside the isolated environment…", file=sys.stderr, flush=True)
    try:
        run_command(base_command, env=environment, timeout=min(timeout, 90), stream_stderr=True)
        return
    except QuickstartError as first_error:
        if not official_fallback_allowed(environment):
            raise QuickstartError(f"{first_error}\nAutomatic PyPI fallback is disabled because an index "
                                  "or local-source override is configured.") from first_error
        print("[setup] Pip failed; downloading verified compatible wheels from official PyPI…",
              file=sys.stderr, flush=True)
        helper = skill / "scripts" / "download_wheels.py"
        if not helper.is_file():
            raise QuickstartError(f"{first_error}\nMissing download helper: {helper}") from first_error
        downloads = runtime.parent / "downloads"
        validate_runtime_location(downloads, skill)
        if downloads.is_symlink() or downloads.resolve() == runtime.resolve():
            raise QuickstartError("Download cache must be a separate directory, not a symlink or the venv itself")
        try:
            downloaded = run_command([runtime_python(runtime), "-I", "-X", "utf8", "-B", helper,
                                      "--requirements", skill / "requirements.txt", "--dest", downloads,
                                      "--timeout", str(download_timeout)],
                                     env=environment, timeout=download_timeout, capture=True)
            locked = verified_download_requirements(downloaded.stdout, skill, downloads)
            with tempfile.TemporaryDirectory(prefix=".verified-install-", dir=downloads) as temporary:
                requirements_file = Path(temporary) / "requirements.txt"
                requirements_file.write_text(locked, encoding="utf-8")
                install_offline(downloads, requirements_file)
        except QuickstartError as fallback_error:
            raise QuickstartError(f"{first_error}\nOfficial wheel fallback failed: {fallback_error}") from fallback_error


def offline_recovery(skill: Path, runtime: Path) -> str:
    command = [sys.executable, str(skill / "scripts" / "quickstart.py"), "--setup-only",
               "--runtime-dir", str(runtime), "--wheelhouse", "<wheel directory>"]
    rendered = subprocess.list2cmdline(command) if os.name == "nt" else shlex.join(command)
    return ("Offline recovery: provide wheels for every pinned dependency, compatible with "
            f"Python {sys.version_info.major}.{sys.version_info.minor}, {platform.system()} "
            f"{platform.machine()} ({64 if sys.maxsize > 2**32 else 32}-bit). "
            "A wheel built for another Python version, OS or architecture may not work.\n"
            f"Run: {rendered}")


def prepare(runtime: Path, skill: Path, requirements: dict, requirements_hash: str,
            source_hash: str, environment: dict, timeout: float,
            wheelhouse: Path | None = None, download_timeout: float = 180) -> dict:
    existed = runtime.exists() or runtime.is_symlink()
    if existed:
        marker = read_owned_marker(runtime, skill)
        if runtime_python(runtime).is_file():
            run_command([runtime_python(runtime), "-I", "-X", "utf8", "-B", "-c", ISOLATION_PROBE, "{}", runtime],
                        env=environment, timeout=30, capture=True)
        try:
            return doctor(runtime, skill, requirements, requirements_hash, source_hash, environment)
        except QuickstartError as exc:
            print(f"[setup] {exc}", file=sys.stderr, flush=True)
    else:
        runtime.mkdir(parents=True, exist_ok=False)
        marker = {"owner": OWNER, "schema": SCHEMA, "skill_dir": str(skill)}
    marker.update(ready=False, requirements_sha256=requirements_hash, source_sha256=source_hash)
    write_marker(runtime, marker)
    try:
        if not runtime_python(runtime).is_file():
            print(f"[setup] Creating isolated Python environment: {runtime}", file=sys.stderr, flush=True)
            run_command([sys.executable, "-I", "-X", "utf8", "-B", "-m", "venv", runtime],
                        env=environment, timeout=timeout, stream_stderr=True)
        install_dependencies(runtime, skill, environment, timeout, wheelhouse, download_timeout)
        print("[setup] Verifying installed versions and file hashes…", file=sys.stderr, flush=True)
        report = inspect_runtime(runtime, requirements, environment)
    except (QuickstartError, OSError) as exc:
        raise QuickstartError(f"{exc}\n{offline_recovery(skill, runtime)}") from exc
    marker.update(report, ready=True)
    write_marker(runtime, marker)
    return dict(report, ready=True, runtime_dir=str(runtime),
                requirements_sha256=requirements_hash, source_sha256=source_hash)


def positive_timeout(value: str) -> float:
    result = float(value)
    if not 0 < result < float("inf"):
        raise argparse.ArgumentTypeError("timeout must be a positive, finite number")
    return result


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(
        description="Prepare an isolated Puzzle Calendar runtime, then generate a calendar.",
        epilog="Other arguments are passed to run_calendar.py, e.g. --date 2027-07-01 "
               "--types sudoku:9 --output NEW_FOLDER. Generation arguments are validated before setup.",
        allow_abbrev=False,
    )
    parser.add_argument("--runtime-dir", type=Path, help="venv directory (default: SKILL_DIR/.runtime/venv)")
    parser.add_argument("--wheelhouse", type=Path, help="install offline from an existing directory of compatible wheels")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--doctor", action="store_true", help="read-only runtime verification; never installs or repairs")
    mode.add_argument("--setup-only", action="store_true", help="prepare and verify the isolated runtime without generating")
    parser.add_argument("--install-timeout", type=positive_timeout, default=600,
                        help="maximum seconds per setup command; first online pip attempt is capped at 90 (default: 600)")
    parser.add_argument("--download-timeout", type=positive_timeout, default=180,
                        help="total seconds allowed for the official wheel download fallback (default: 180)")
    args, forwarded = parser.parse_known_args(argv)
    if (args.doctor or args.setup_only) and forwarded:
        parser.error("--doctor / --setup-only cannot be combined with generation arguments")
    skill = Path(__file__).resolve().parents[1]
    # Keep the final component un-resolved so an existing symlink is rejected.
    raw_runtime = args.runtime_dir.expanduser() if args.runtime_dir else skill / ".runtime" / "venv"
    runtime = Path(os.path.abspath(raw_runtime))
    environment = child_environment()
    try:
        if sys.version_info < (3, 11):
            raise QuickstartError("Python 3.11 or newer is required")
        validate_runtime_location(runtime, skill)
        wheelhouse = args.wheelhouse.expanduser().absolute() if args.wheelhouse is not None else None
        if wheelhouse is not None and not wheelhouse.is_dir():
            raise QuickstartError(f"--wheelhouse must name an existing directory: {wheelhouse}")
        runner = skill / "scripts" / "run_calendar.py"
        if not (args.doctor or args.setup_only):
            if not runner.is_file():
                raise QuickstartError(f"Missing local runner: {runner}")
            run_command([sys.executable, "-X", "utf8", "-B", runner, "--validate-only", *forwarded],
                        env=environment, capture=True)
        requirements, requirements_hash = requirements_at(skill)
        source_hash = source_fingerprint(skill)
        if args.doctor:
            report = doctor(runtime, skill, requirements, requirements_hash, source_hash, environment)
        else:
            report = prepare(runtime, skill, requirements, requirements_hash, source_hash,
                             environment, args.install_timeout, wheelhouse, args.download_timeout)
        if args.doctor or args.setup_only:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print("[ready] Runtime verified; generating the calendar…", file=sys.stderr, flush=True)
            run_command([runtime_python(runtime), "-X", "utf8", "-B", runner, *forwarded], env=environment)
        return 0
    except (QuickstartError, OSError, UnicodeError) as exc:
        if args.doctor:
            print(json.dumps({"ready": False, "runtime_dir": str(runtime), "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"[error] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
