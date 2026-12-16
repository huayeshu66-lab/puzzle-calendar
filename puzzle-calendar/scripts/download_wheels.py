#!/usr/bin/env python3
"""Download verified, compatible wheels from official PyPI; never install them."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import http.client
import io
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

CHUNK = 128 * 1024
MAX_METADATA = 8 * 1024 * 1024
MAX_WHEEL = 512 * 1024 * 1024
HOSTS = {'pypi.org', 'files.pythonhosted.org'}


class DownloadError(RuntimeError):
    pass


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise DownloadError('Total wheel download timeout exceeded')
    return left


def _check_url(url):
    try:
        parsed = urllib.parse.urlsplit(url)
        valid = (parsed.scheme == 'https' and parsed.hostname in HOSTS
                 and parsed.port in (None, 443) and not parsed.username
                 and not parsed.password and not parsed.fragment
                 and not any(ord(c) < 33 or ord(c) == 127 for c in url))
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise DownloadError('Download URL must use HTTPS on pypi.org or files.pythonhosted.org without credentials')
    return url


class RestrictedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _tls_context():
    supplied = next((os.environ[name] for name in ('PIP_CERT', 'REQUESTS_CA_BUNDLE', 'CURL_CA_BUNDLE')
                     if os.environ.get(name)), None)
    try:
        if supplied:
            path = Path(supplied).expanduser()
            if path.is_dir():
                return ssl.create_default_context(capath=str(path))
            return ssl.create_default_context(cafile=str(path))
        context = ssl.create_default_context()
        # Some standalone Python installations lack a configured CA bundle.
        # pip already ships certifi; retain normal certificate/hostname checks.
        from pip._vendor import certifi
        context.load_verify_locations(cafile=certifi.where())
        return context
    except (OSError, ValueError, ImportError) as exc:
        raise DownloadError(f'Cannot prepare trusted TLS certificates: {exc}') from exc


def _make_opener(context):
    return urllib.request.build_opener(RestrictedRedirect(), urllib.request.HTTPSHandler(context=context))


def _compatible_tags():
    try:
        from pip._vendor.packaging.tags import sys_tags
        tags = list(sys_tags())
    except (ImportError, AttributeError) as exc:
        raise DownloadError('Current interpreter needs pip with vendored packaging wheel tag support') from exc
    if not tags:
        raise DownloadError('pip returned no compatible wheel tags; refusing to guess an ABI')
    return tags


def _pins(path):
    try:
        from pip._vendor.packaging.utils import canonicalize_name
        from pip._vendor.packaging.version import Version
        if path.stat().st_size > 1024 * 1024:
            raise DownloadError('requirements file exceeds 1 MiB')
        result = {}
        for number, raw in enumerate(path.read_text(encoding='utf-8-sig').splitlines(), 1):
            line = raw.split('#', 1)[0].strip()
            if not line:
                continue
            match = re.fullmatch(r'([A-Za-z0-9][A-Za-z0-9._-]*)==([A-Za-z0-9][A-Za-z0-9.!+_-]*)', line)
            if not match:
                raise DownloadError(f'requirements line {number}: exact name==version pins only')
            name, version = canonicalize_name(match[1]), str(Version(match[2]))
            if name in result:
                raise DownloadError('Duplicate requirement: ' + name)
            result[name] = version
        if not result:
            raise DownloadError('requirements contains no pinned packages')
        return result
    except (OSError, UnicodeError, ValueError, ImportError) as exc:
        raise DownloadError(f'Cannot read pinned requirements: {exc}') from exc


def _read_body(response, target, maximum, deadline):
    count = 0
    while True:
        remaining = _remaining(deadline)
        # HTTPResponse.read1 performs a single underlying read. Updating its
        # socket deadline prevents a slow trickle from restarting the budget.
        sock = getattr(getattr(getattr(response, 'fp', None), 'raw', None), '_sock', None)
        if sock is not None:
            sock.settimeout(min(15.0, remaining))
        block = response.read1(min(65536, maximum - count + 1))
        if not block:
            break
        count += len(block)
        if count > maximum:
            raise DownloadError('HTTP body exceeds its expected size')
        target.write(block)
    _remaining(deadline)
    declared = response.headers.get('Content-Length')
    if declared is not None and (not declared.isdigit() or int(declared) != count):
        raise DownloadError('HTTP body is truncated or Content-Length is incorrect')
    return count


def _open(opener, url, deadline, headers=None):
    request = urllib.request.Request(_check_url(url), headers={
        'User-Agent': 'PuzzleCalendar-wheel-download/1', 'Accept-Encoding': 'identity', **(headers or {})})
    response = opener.open(request, timeout=min(15.0, _remaining(deadline)))
    try:
        _check_url(response.geturl())
    except BaseException:
        response.close()
        raise
    return response


def _retry(operation, deadline):
    last = None
    for _ in range(3):
        _remaining(deadline)
        try:
            return operation()
        except (DownloadError, OSError, urllib.error.URLError, http.client.HTTPException) as exc:
            last = exc
    raise DownloadError(f'Download failed after bounded retries: {last}') from last


def _metadata(opener, name, version, deadline):
    url = 'https://pypi.org/pypi/' + urllib.parse.quote(name, safe='') + '/' + urllib.parse.quote(version, safe='') + '/json'

    def transfer():
        with _open(opener, url, deadline) as response:
            if response.status != 200:
                raise DownloadError('PyPI metadata did not return HTTP 200')
            body = io.BytesIO()
            _read_body(response, body, MAX_METADATA, deadline)
            return body.getvalue()

    try:
        data = json.loads(_retry(transfer, deadline))
        from pip._vendor.packaging.utils import canonicalize_name
        from pip._vendor.packaging.version import Version
        if canonicalize_name(data['info']['name']) != name or Version(data['info']['version']) != Version(version):
            raise DownloadError('PyPI metadata identifies a different package or version')
        if not isinstance(data['urls'], list):
            raise DownloadError('Invalid PyPI file list')
        return data['urls'], url
    except (KeyError, TypeError, ValueError, UnicodeError) as exc:
        raise DownloadError(f'Invalid PyPI metadata: {exc}') from exc


def _select(files, name, version, tags, metadata_url):
    from pip._vendor.packaging.utils import canonicalize_name, parse_wheel_filename
    from pip._vendor.packaging.version import Version
    from pip._vendor.packaging.specifiers import SpecifierSet
    priorities = {tag: index for index, tag in enumerate(tags)}
    candidates = []
    for entry in files:
        if not isinstance(entry, dict):
            raise DownloadError('Malformed PyPI artifact record')
        if entry.get('packagetype') != 'bdist_wheel' or entry.get('yanked', False):
            continue
        filename = entry.get('filename')
        if not isinstance(filename, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._+!-]*\.whl', filename):
            raise DownloadError('Unsafe wheel filename in PyPI metadata')
        try:
            distribution, wheel_version, _, wheel_tags = parse_wheel_filename(filename)
            if canonicalize_name(distribution) != name or wheel_version != Version(version):
                continue
            url = _check_url(entry['url'])
            if urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit('/', 1)[-1]) != filename:
                raise DownloadError('Wheel URL filename differs from PyPI filename')
            size, sha = entry['size'], entry['digests']['sha256']
            if type(size) is not int or not 0 < size <= MAX_WHEEL or not isinstance(sha, str) or not re.fullmatch(r'[a-fA-F0-9]{64}', sha):
                raise DownloadError('Invalid wheel size or SHA256 in PyPI metadata')
            python_spec = entry.get('requires_python')
            if python_spec and Version(platform.python_version()) not in SpecifierSet(python_spec):
                continue
        except (KeyError, TypeError, ValueError) as exc:
            raise DownloadError(f'Invalid wheel metadata: {exc}') from exc
        supported = wheel_tags & priorities.keys()
        if supported:
            candidates.append((min(priorities[tag] for tag in supported), filename,
                               {'name': name, 'version': version, 'filename': filename,
                                'url': url, 'metadata_url': metadata_url, 'bytes': size,
                                'sha256': sha.lower(), 'compatible_tags': sorted(str(tag) for tag in supported)}))
    if not candidates:
        raise DownloadError(f'No compatible, non-yanked wheel for {name}=={version}; source builds and ABI guesses are not allowed')
    return min(candidates, key=lambda row: (row[0], row[1]))[2]


def _hash(path, deadline):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            _remaining(deadline)
            result.update(block)
    return result.hexdigest()


def _verify(path, wheel, deadline):
    if path.is_symlink() or not path.is_file() or path.stat().st_size != wheel['bytes'] or _hash(path, deadline) != wheel['sha256']:
        raise DownloadError('Wheel length or SHA256 mismatch: ' + wheel['filename'])
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)) or sum(name.endswith('.dist-info/WHEEL') for name in names) != 1:
                raise DownloadError('Archive is not a valid wheel: ' + wheel['filename'])
            # Read entries in bounded blocks: ZipExtFile verifies CRC at EOF.
            for info in archive.infolist():
                with archive.open(info) as stream:
                    while stream.read(65536):
                        _remaining(deadline)
    except (zipfile.BadZipFile, RuntimeError, OSError) as exc:
        raise DownloadError(f'Wheel ZIP validation failed: {exc}') from exc
    _remaining(deadline)


def _range(opener, wheel, index, directory, deadline):
    start, end = index * CHUNK, min((index + 1) * CHUNK, wheel['bytes']) - 1
    path = directory / f'{index:06d}.part'

    def transfer():
        with _open(opener, wheel['url'], deadline, {'Range': f'bytes={start}-{end}'}) as response:
            full = response.status == 200
            if not full and (response.status != 206 or response.headers.get('Content-Range') != f'bytes {start}-{end}/{wheel["bytes"]}'):
                raise DownloadError('Incorrect HTTP status or Content-Range')
            expected = wheel['bytes'] if full else end - start + 1
            with path.open('wb') as output:
                actual = _read_body(response, output, expected, deadline)
            if actual != expected:
                raise DownloadError('Truncated wheel transfer')
            if full and _hash(path, deadline) != wheel['sha256']:
                raise DownloadError('HTTP 200 wheel SHA256 mismatch')
            return path, full

    return _retry(transfer, deadline)


def _download(opener, wheel, dest, deadline):
    target = dest / wheel['filename']
    if target.exists() or target.is_symlink():
        _verify(target, wheel, deadline)
        return dict(wheel, path=str(target), cached=True)
    with tempfile.TemporaryDirectory(prefix='.wheel-download-', dir=dest) as temporary:
        stage = Path(temporary)
        first = _range(opener, wheel, 0, stage, deadline)
        parts = {0: first}
        if not first[1]:
            with ThreadPoolExecutor(max_workers=4) as pool:
                pending = {pool.submit(_range, opener, wheel, i, stage, deadline): i
                           for i in range(1, (wheel['bytes'] + CHUNK - 1) // CHUNK)}
                try:
                    for future in as_completed(pending):
                        parts[pending[future]] = future.result()
                except BaseException:
                    for future in pending:
                        future.cancel()
                    raise
        complete = stage / 'verified.whl'
        full = next((path for path, entire in parts.values() if entire), None)
        if full:
            full.replace(complete)
        else:
            with complete.open('wb') as output:
                for index in sorted(parts):
                    _remaining(deadline)
                    with parts[index][0].open('rb') as source:
                        shutil.copyfileobj(source, output, CHUNK)
        _verify(complete, wheel, deadline)
        # Preserve a concurrently created or unknown existing file.
        if target.exists() or target.is_symlink():
            _verify(target, wheel, deadline)
            return dict(wheel, path=str(target), cached=True)
        try:
            # Same-directory hard links publish complete bytes without the
            # check/replace race; an existing target is never overwritten.
            os.link(complete, target)
        except FileExistsError:
            _verify(target, wheel, deadline)
            return dict(wheel, path=str(target), cached=True)
    return dict(wheel, path=str(target), cached=False)


def download_requirements(requirements_path, dest, timeout=180.0):
    """Return a provenance manifest after verifying each compatible wheel.

    Existing invalid cache files are preserved and rejected. Only this run's
    private temporary directory is cleaned up on failure.
    """
    if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
        raise DownloadError('timeout must be a positive finite number')
    started = time.monotonic()
    deadline = started + timeout
    try:
        tags = _compatible_tags()
        requirements = Path(requirements_path).expanduser().resolve()
        pins = _pins(requirements)
        dest = Path(dest).expanduser().absolute()
        if dest.is_symlink():
            raise DownloadError('Destination must not be a symlink')
        opener = _make_opener(_tls_context())
        selected = []
        for name, version in pins.items():
            files, url = _metadata(opener, name, version, deadline)
            selected.append(_select(files, name, version, tags, url))
        _remaining(deadline)
        dest.mkdir(parents=True, exist_ok=True)
        wheels = [_download(opener, wheel, dest, deadline) for wheel in selected]
        manifest = {'schema': 1, 'source': 'official-pypi', 'python': sys.version.split()[0],
                    'implementation': platform.python_implementation(), 'platform': platform.platform(),
                    'machine': platform.machine(), 'requirements': str(requirements),
                    'requirements_sha256': _hash(requirements, deadline), 'dest': str(dest),
                    'wheels': wheels, 'elapsed_seconds': time.monotonic() - started}
        path = dest / ('wheel-manifest-' + uuid.uuid4().hex + '.json')
        manifest['manifest'] = str(path)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', prefix='.wheel-manifest-', dir=dest, delete=False) as output:
            temporary = Path(output.name)
            json.dump(manifest, output, ensure_ascii=False, indent=2)
            output.write('\n')
        try:
            _remaining(deadline)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return manifest
    except DownloadError:
        raise
    except (OSError, ValueError, TypeError, ImportError, urllib.error.URLError, http.client.HTTPException) as exc:
        raise DownloadError(str(exc)) from exc


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--requirements', type=Path, required=True)
    parser.add_argument('--dest', type=Path, required=True)
    parser.add_argument('--timeout', type=float, default=180.0, help='total budget in seconds, including metadata and retries')
    args = parser.parse_args(argv)
    try:
        result = download_requirements(args.requirements, args.dest, args.timeout)
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except DownloadError as exc:
        print(json.dumps({'error': str(exc), 'error_type': 'DownloadError'}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
