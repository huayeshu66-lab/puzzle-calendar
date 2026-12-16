"""Offline HTTP fault tests; use paired sockets without listening on a TCP port."""
from __future__ import annotations

from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request
import zipfile

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/download_wheels.py'


def wheel_bytes(tag='py3-none-any'):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_STORED) as archive:
        archive.writestr('calendar_test_dep/payload.bin', b'fixture payload\n' + os.urandom(390000))
        archive.writestr('calendar_test_dep-1.2.3.dist-info/METADATA',
                         'Metadata-Version: 2.1\nName: calendar-test-dep\nVersion: 1.2.3\n')
        archive.writestr('calendar_test_dep-1.2.3.dist-info/WHEEL',
                         'Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: ' + tag + '\n')
    return buffer.getvalue()


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(SCRIPT.is_file(), 'Verified wheel downloader is not implemented')
        spec = importlib.util.spec_from_file_location('calendar_download_test', SCRIPT)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.dest = self.root / 'wheelhouse'
        self.requirements = self.root / 'requirements.txt'
        self.requirements.write_text('calendar-test-dep==1.2.3\n')
        self.payload = wheel_bytes()
        self.filename = 'calendar_test_dep-1.2.3-py3-none-any.whl'
        self.artifacts = {self.filename: self.payload}
        self.entries = [self.entry(self.filename, self.payload)]
        self.mode = 'range'
        self.redirect = None
        self.requests = []
        self.counts = {}
        self.lock = threading.Lock()
        self.active = self.maximum_active = 0

    def entry(self, filename, data):
        return {'filename': filename, 'packagetype': 'bdist_wheel', 'yanked': False,
                'url': 'https://files.pythonhosted.org/packages/' + filename,
                'size': len(data), 'digests': {'sha256': hashlib.sha256(data).hexdigest()},
                'requires_python': '>=3.11'}

    @contextmanager
    def server(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                try:
                    self.respond()
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def respond(self):
                with owner.lock:
                    key = (self.path, self.headers.get('Range'))
                    owner.requests.append((self.path, dict(self.headers)))
                    owner.counts[key] = owner.counts.get(key, 0) + 1
                    attempt = owner.counts[key]
                if self.path.startswith('/pypi/'):
                    if owner.mode == 'slow-metadata':
                        time.sleep(.4)
                    body = json.dumps({'info': {'name': 'calendar-test-dep', 'version': '1.2.3'},
                                       'urls': owner.entries}).encode()
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if owner.redirect:
                    self.send_response(302)
                    self.send_header('Location', owner.redirect)
                    self.end_headers()
                    return
                filename = self.path.rsplit('/', 1)[-1]
                data = owner.artifacts[filename]
                start, end = map(int, self.headers['Range'].removeprefix('bytes=').split('-'))
                body = data[start:end + 1]
                full = owner.mode in ('full', 'truncated-full')
                self.send_response(200 if full else 206)
                self.send_header('Content-Length', str(len(data) if full else len(body)))
                if not full:
                    reported_start = start + 1 if owner.mode == 'wrong-range' else start
                    self.send_header('Content-Range', f'bytes {reported_start}-{end}/{len(data)}')
                self.end_headers()
                with owner.lock:
                    owner.active += 1
                    owner.maximum_active = max(owner.maximum_active, owner.active)
                try:
                    if full:
                        body = data
                    if (owner.mode == 'interrupt-once' and attempt == 1) or owner.mode == 'truncated-full':
                        self.wfile.write(body[:len(body) // 2])
                        self.wfile.flush()
                        self.close_connection = True
                        return
                    if owner.mode == 'drip':
                        for offset in range(0, len(body), 1024):
                            self.wfile.write(body[offset:offset + 1024])
                            self.wfile.flush()
                            time.sleep(.025)
                    else:
                        time.sleep(.005)
                        self.wfile.write(body)
                finally:
                    with owner.lock:
                        owner.active -= 1

        # Run the real HTTP handler on the peer of each connection. This works
        # in offline environments that forbid binding even to loopback.
        workers = []
        def respond(peer):
            with peer:
                Handler(peer, ('127.0.0.1', 0), None)

        class PairedConnection(HTTPConnection):
            def connect(self):
                self.sock, peer = socket.socketpair()
                self.sock.settimeout(self.timeout)
                thread = threading.Thread(target=respond, args=(peer,), daemon=True)
                workers.append(thread)
                thread.start()

        class LocalHTTPS(urllib.request.HTTPSHandler):
            def https_open(self, request):
                return self.do_open(PairedConnection, request)

        # Real HTTP responses, including reads, redirects, truncations and delays.
        # Production URL validation remains enabled; only the socket destination changes.
        factory = lambda context: urllib.request.build_opener(
            urllib.request.ProxyHandler({}), self.module.RestrictedRedirect(), LocalHTTPS())
        try:
            with patch.object(self.module, '_make_opener', factory):
                yield
        finally:
            for worker in workers:
                worker.join(timeout=1)
                self.assertFalse(worker.is_alive(), "Test response thread did not stop")

    def download(self, timeout=3):
        return self.module.download_requirements(self.requirements, self.dest, timeout=timeout)

    def assert_no_wheel(self):
        self.assertFalse(list(self.dest.glob('*.whl')))

    def test_interrupted_ranges_retry_to_verified_atomic_wheel(self):
        self.mode = 'interrupt-once'
        self.dest.mkdir()
        (self.dest / 'unrelated.txt').write_text('keep me')
        with self.server():
            result = self.download()
        self.assertEqual((self.dest / self.filename).read_bytes(), self.payload)
        self.assertEqual((self.dest / 'unrelated.txt').read_text(), 'keep me')
        self.assertEqual(result['wheels'][0]['sha256'], hashlib.sha256(self.payload).hexdigest())
        self.assertTrue(Path(result['manifest']).is_file())
        self.assertLessEqual(self.maximum_active, 4)
        self.assertFalse(any('Authorization' in headers for _, headers in self.requests))

    def test_complete_200_response_is_accepted(self):
        self.mode = 'full'
        with self.server():
            self.download()
        self.assertEqual((self.dest / self.filename).read_bytes(), self.payload)

    def test_truncated_200_response_is_not_published(self):
        self.mode = 'truncated-full'
        with self.server(), self.assertRaises(self.module.DownloadError):
            self.download()
        self.assert_no_wheel()
        self.assertLessEqual(sum(self.counts.values()), 4)

    def test_wrong_content_range_is_not_published(self):
        self.mode = 'wrong-range'
        with self.server(), self.assertRaises(self.module.DownloadError):
            self.download()
        self.assert_no_wheel()

    def test_wrong_sha256_is_not_published(self):
        self.entries[0]['digests']['sha256'] = '0' * 64
        with self.server(), self.assertRaises(self.module.DownloadError):
            self.download()
        self.assert_no_wheel()

    def test_matching_sha_with_bad_zip_crc_is_not_published(self):
        data = bytearray(self.payload)
        data[data.index(b'fixture payload')] ^= 1
        self.artifacts[self.filename] = bytes(data)
        self.entries = [self.entry(self.filename, data)]
        with self.server(), self.assertRaises(self.module.DownloadError):
            self.download()
        self.assert_no_wheel()

    def test_cache_is_rehashed_and_reused_without_wheel_transfer(self):
        with self.server():
            self.download()
            self.requests.clear()
            result = self.download()
        self.assertTrue(result['wheels'][0]['cached'])
        self.assertFalse(any(path.startswith('/packages/') for path, _ in self.requests))
        self.assertEqual((self.dest / self.filename).read_bytes(), self.payload)

    def test_corrupt_existing_cache_is_rejected_and_preserved(self):
        self.dest.mkdir()
        cached = self.dest / self.filename
        cached.write_bytes(b'existing invalid file')
        with self.server(), self.assertRaises(self.module.DownloadError):
            self.download()
        self.assertEqual(cached.read_bytes(), b'existing invalid file')

    def test_concurrent_unknown_target_cannot_be_overwritten_at_publish(self):
        target = self.dest / self.filename
        original_exists = Path.exists
        checked = 0

        def concurrent_creation(path):
            nonlocal checked
            if path == target:
                checked += 1
                if checked == 2:
                    path.write_bytes(b'concurrent user file')
                    return False
            return original_exists(path)

        with self.server(), patch.object(Path, 'exists', concurrent_creation):
            with self.assertRaises(self.module.DownloadError):
                self.download()
        self.assertEqual(target.read_bytes(), b'concurrent user file')

    def test_platform_tags_select_windows_or_macos_not_foreign_wheel(self):
        from pip._vendor.packaging.tags import Tag
        tags = ['cp312-cp312-win_amd64', 'cp312-cp312-macosx_11_0_arm64']
        for tag in tags:
            filename = 'calendar_test_dep-1.2.3-' + tag + '.whl'
            self.artifacts[filename] = wheel_bytes(tag)
            self.entries.append(self.entry(filename, self.artifacts[filename]))
        for tag in tags:
            with self.subTest(tag=tag), self.server(), patch.object(
                    self.module, '_compatible_tags', return_value=[Tag(*tag.split('-')), Tag('py3', 'none', 'any')]):
                result = self.download()
                self.assertEqual(result['wheels'][0]['filename'], 'calendar_test_dep-1.2.3-' + tag + '.whl')

    def test_no_compatible_or_unyanked_wheel_never_uses_sdist(self):
        from pip._vendor.packaging.tags import Tag
        for reason in ['incompatible', 'yanked', 'sdist', 'python-version']:
            with self.subTest(reason=reason):
                self.entries = [self.entry(self.filename, self.payload)]
                if reason == 'yanked': self.entries[0]['yanked'] = True
                if reason == 'sdist': self.entries[0]['packagetype'] = 'sdist'
                if reason == 'python-version': self.entries[0]['requires_python'] = '>99'
                selected = [Tag('cp311', 'cp311', 'win_amd64')] if reason == 'incompatible' else [Tag('py3', 'none', 'any')]
                with self.server(), patch.object(self.module, '_compatible_tags', return_value=selected), self.assertRaises(self.module.DownloadError):
                    self.download()
                self.assert_no_wheel()

    def test_metadata_and_body_waits_share_total_budget(self):
        for mode in ['slow-metadata', 'drip']:
            self.mode = mode
            with self.subTest(mode=mode), self.server():
                started = time.monotonic()
                with self.assertRaises(self.module.DownloadError):
                    self.download(timeout=.12)
                self.assertLess(time.monotonic() - started, .7)
            self.assert_no_wheel()

    def test_malicious_metadata_urls_and_filenames_are_rejected(self):
        cases = [('url', 'http://files.pythonhosted.org/evil.whl'),
                 ('url', 'https://files.pythonhosted.org.evil.example/a.whl'),
                 ('url', 'https://user:password@files.pythonhosted.org/a.whl'),
                 ('url', 'https://files.pythonhosted.org:8443/a.whl'),
                 ('filename', '../outside.whl'), ('filename', 'C:\\outside.whl'),
                 ('filename', '/outside.whl')]
        for field, value in cases:
            self.entries = [self.entry(self.filename, self.payload)]
            self.entries[0][field] = value
            with self.subTest(value=value), self.server(), self.assertRaises(self.module.DownloadError):
                self.download()
            self.assert_no_wheel()
        self.assertFalse((self.root / 'outside.whl').exists())

    def test_redirect_cannot_escape_https_official_hosts(self):
        for target in ['http://files.pythonhosted.org/other', 'https://example.com/other']:
            self.redirect = target
            with self.subTest(target=target), self.server(), self.assertRaises(self.module.DownloadError):
                self.download()
            self.assert_no_wheel()

    def test_requirements_must_be_exact_pins_and_timeout_positive(self):
        for text in ['calendar-test-dep>=1', '-r elsewhere.txt', 'x @ https://example.com/a.whl',
                     'x==1\nx==2\n', '']:
            self.requirements.write_text(text)
            with self.subTest(text=text), self.assertRaises(self.module.DownloadError):
                self.download()
        self.requirements.write_text('calendar-test-dep==1.2.3\n')
        for timeout in [0, -1, float('nan'), float('inf')]:
            with self.subTest(timeout=timeout), self.assertRaises(self.module.DownloadError):
                self.download(timeout)

    def test_missing_pip_tag_support_fails_clearly_without_guessing(self):
        with patch.object(self.module, '_compatible_tags', side_effect=self.module.DownloadError('pip wheel tag support unavailable')):
            with self.assertRaisesRegex(self.module.DownloadError, 'pip'):
                self.download()
        self.assertFalse(self.dest.exists())

    def test_explicit_ca_bundle_is_loaded_and_bad_path_fails(self):
        from pip._vendor import certifi
        with patch.dict(os.environ, {'PIP_CERT': certifi.where()}):
            context = self.module._tls_context()
            self.assertTrue(context.check_hostname)
        with patch.dict(os.environ, {'PIP_CERT': str(self.root / 'missing-ca.pem')}):
            with self.assertRaises(self.module.DownloadError):
                self.module._tls_context()

    def test_cli_help_has_no_network_bypass_options(self):
        result = subprocess.run([sys.executable, '-B', str(SCRIPT), '--help'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        rejected = subprocess.run([sys.executable, '-B', str(SCRIPT), '--insecure'], capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0)

    def test_cli_error_json_remains_utf8_with_ascii_environment(self):
        env = dict(os.environ, PYTHONIOENCODING='ascii')
        result = subprocess.run([sys.executable, '-B', str(SCRIPT), '--requirements',
                                 str(self.root / '缺失清单.txt'), '--dest', str(self.root / '下载缓存')],
                                env=env, capture_output=True, encoding='utf-8')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(result.stderr.startswith('{'), result.stderr)
        self.assertIn('缺失清单', result.stderr)
        self.assertIn('缺失清单', json.loads(result.stderr)['error'])


if __name__ == '__main__':
    unittest.main()
