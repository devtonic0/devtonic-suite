"""Suite update boundary. Only disposable homes, fake HTTPS peers and fake handoffs."""
from base64 import b64encode
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from threading import Barrier, Event, current_thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from devtonic_suite import desktop, updates


RELEASES = 'https://github.com/devtonic0/devtonic-suite/releases'
FEED = RELEASES + '/latest/download/update.json'
VERSION = '0.1.0a10'
NAME = 'devtonic-suite_0.1.0a10_amd64.deb'
ASSET = RELEASES + '/download/v' + VERSION + '/' + NAME
BODY = b'local fixture only'
DIGEST = sha256(BODY).hexdigest()
SIGNATURE = b's' * 64


def manifest(version=VERSION, name=NAME, **changes):
    return dict(schema=1, repo='devtonic0/devtonic-suite', version=version, commit='a' * 40,
                assets={name: dict(size=len(BODY), sha256=DIGEST)}) | changes


def envelope(data, signature=SIGNATURE):
    payload = data if isinstance(data, bytes) else json.dumps(data, indent=2).encode()
    return json.dumps(dict(payload=b64encode(payload).decode(), signature=b64encode(signature).decode())).encode()


def response(body=b'', status=200, **headers):
    stream = io.BytesIO(body)
    stream.status = status
    stream.getheader = headers.get
    return stream


def wait(predicate):
    deadline = monotonic() + 3
    while not predicate():
        if monotonic() > deadline:
            raise AssertionError('Background update did not finish')
        sleep(.005)


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.cache = self.user / '.devtonic' / 'updates'
        self.cache.parent.mkdir(mode=0o700)
        self.root = self.user / 'installed'
        self.root.mkdir()
        self.build = self.root / 'build.json'
        self.metadata = dict(suite='0.1.0a9', target='linux-x64', agent='1' * 40, python='3.14.9')
        self.build.write_text(json.dumps(self.metadata))
        self.installed = self.enterContext(patch.object(updates, 'agent_revision', return_value='1' * 40))
        self.target = self.enterContext(patch.object(updates, '_target', return_value='linux-x64'))
        self.urls = []
        self.replies = {FEED: envelope(manifest()), ASSET: BODY}
        self.verify = Mock(return_value=True)
        self.now = 0
        self.lease = Mock()
        self.install = Mock()

    def connect(self, host, timeout):
        def get():
            method, path = conn.request.call_args.args
            self.assertEqual(method, 'GET')
            self.assertFalse(conn.request.call_args.kwargs)
            self.assertTrue(0 < timeout <= 30)
            self.assertIsNot(current_thread(), self.gui)
            url = 'https://' + host + path
            self.urls.append(url)
            result = self.replies[url]
            return result() if callable(result) else response(result)
        conn = Mock()
        conn.getresponse.side_effect = get
        return conn

    def service(self, start=True):
        self.gui = current_thread()
        updater = updates.Updater(self.root, connect=self.connect, clock=lambda: self.now, verify=self.verify)
        if start:
            updater.start()
            self.addCleanup(self.stop, updater)
        return updater

    def stop(self, updater):
        updater.stop()
        if updater.supported:
            updater._thread.join(3)
            self.assertFalse(updater._thread.is_alive())

    def phase(self, updater, phase='ready'):
        wait(lambda: updater.action('status')['phase'] not in ('idle', 'checking', 'downloading'))
        status = updater.action('status')
        self.assertEqual(status['phase'], phase, status)
        return status

    def test_automatic_check_signed_bytes_public_snapshot_and_exit_only(self):
        updater = self.service()
        status = self.phase(updater)
        self.assertEqual(status, dict(current='0.1.0a9', enabled=True, version=VERSION, progress=100,
                                      phase='ready', message=status['message']))
        self.assertIn('quit', status['message'].lower())
        self.assertEqual(self.urls, [FEED, ASSET])
        self.verify.assert_called_once_with(json.dumps(manifest(), indent=2).encode(), SIGNATURE)
        status['enabled'] = False
        self.assertTrue(updater.action('status')['enabled'])
        self.install.assert_not_called()
        file = self.cache / NAME
        self.assertEqual(file.read_bytes(), BODY)
        if os.name == 'posix':
            for path in (file, self.cache):
                self.assertFalse(path.stat().st_mode & 0o077)
        updater.finish(self.lease, self.install)
        self.install.assert_called_once_with(self.root, file, DIGEST, VERSION, self.lease,
                                             '0.1.0a9', b64encode(self.replies[FEED]).decode())

    def test_supported_targets_exact_release_names_and_stable_after_alpha(self):
        for target, filename in [('win32-x64', 'Devtonic-Suite-0.1.0-win32-x64-Setup.exe'),
                                 ('darwin-arm64', 'Devtonic-Suite-0.1.0-darwin-arm64.dmg'),
                                 ('linux-x64', 'devtonic-suite_0.1.0_amd64.deb')]:
            with self.subTest(target=target):
                self.target.return_value = target
                self.build.write_text(json.dumps(self.metadata | {'target': target}))
                url = RELEASES + '/download/v0.1.0/' + filename
                self.replies = {FEED: envelope(manifest('0.1.0', filename)), url: BODY}
                self.phase(self.service())
                self.assertEqual(self.urls[-2:], [FEED, url])

    def test_no_source_or_wrong_arch_updates_even_on_request(self):
        for revision, build in [(None, self.metadata), ('1', {'suite': VERSION, 'target': 'win32-x64'}),
                                ('1', {'suite': '0.1.0rc1', 'target': 'linux-x64'})]:
            self.installed.return_value = revision
            self.build.write_text(json.dumps(build))
            updater = self.service()
            for action in ('status', 'enable', 'check'):
                self.assertEqual(updater.action(action)['phase'], 'unsupported')
            updater.finish(self.lease, self.install)
        self.assertEqual(updates.Updater().action('check')['phase'], 'unsupported')
        self.assertFalse(self.cache.exists())
        self.assertFalse(self.urls)
        self.install.assert_not_called()

    def test_numeric_versions_no_replays_or_downgrades(self):
        for current, offer, phase in [('0.1.0a10', '0.1.0a9', 'error'), ('0.1.0', '0.1.0a10', 'error'),
                                      ('0.10.0', '0.9.1', 'error'), ('0.1.0a9', '0.1.0a9', 'current')]:
            self.build.write_text(json.dumps(self.metadata | {'suite': current}))
            self.replies[FEED] = envelope(manifest(offer, 'devtonic-suite_' + offer + '_amd64.deb'))
            updater = self.service()
            self.assertFalse(self.phase(updater, phase)['version'])
            updater.finish(self.lease, self.install)
        self.assertEqual(self.urls, [FEED] * 4)
        self.install.assert_not_called()

    def test_update_discovery_is_not_tied_to_temp_directory_location(self):
        with patch.dict(os.environ, TMPDIR=str(self.user)):
            self.phase(self.service())

    def test_untrusted_envelope_rejected_before_payload_parse(self):
        self.verify.return_value = False
        self.replies[FEED] = envelope(b'not even JSON')
        self.phase(self.service(), 'error')
        self.verify.assert_called_once_with(b'not even JSON', SIGNATURE)
        self.verify.side_effect = ValueError('private local path')
        for raw in (envelope(manifest()), envelope(manifest(), b''), b'{}', b'[]', b'{' + b'x' * 100000,
                    b'{"payload":"!","signature":""}', b'{"payload":"",' + envelope(manifest())[1:]):
            self.replies[FEED] = raw
            status = self.phase(self.service(), 'error')
            self.assertNotIn('private', json.dumps(status))
        self.assertEqual(self.verify.call_count, 2)
        self.assertEqual(set(self.urls), {FEED})

    def test_malformed_cross_app_wrong_filename_or_unbounded_asset(self):
        bad = [manifest(repo='devtonic0/other'), manifest(schema=True), manifest(schema=2), manifest(commit='A' * 40),
               manifest(commit='x'), manifest(version='../2'), manifest(version='0.1.0a010'), manifest(assets=[]),
               manifest(name='devtonic-suite_0.1.0~a10_amd64.deb'), manifest(name='../' + NAME),
               manifest(name='Devtonic-Suite-0.1.0a10-win32-x64-Setup.exe'), b'{"schema":1,' + json.dumps(manifest()).encode()[1:]]
        for change in (dict(size=True), dict(size=0), dict(size=1.5), dict(size=512 * 1024**2 + 1),
                       dict(sha256=DIGEST.upper()), dict(sha256='a'), dict(url='https://example.invalid')):
            bad.append(manifest(assets={NAME: dict(size=len(BODY), sha256=DIGEST) | change}))
        for data in bad:
            with self.subTest(data=data):
                self.replies[FEED] = envelope(data)
                self.phase(self.service(), 'error')
        self.assertEqual(self.urls, [FEED] * len(bad))

    def test_https_redirect_scope_bound_and_no_cookies_or_auth(self):
        tag = RELEASES + '/download/v' + VERSION + '/update.json'
        cdn = 'https://release-assets.githubusercontent.com/file?query=123'
        other = 'https://objects.githubusercontent.com/file'
        self.replies.update({FEED: lambda: response(status=302, Location=tag),
                             tag: lambda: response(status=307, Location=cdn), cdn: envelope(manifest()),
                             ASSET: lambda: response(status=302, Location=other), other: BODY})
        self.phase(self.service())
        self.assertEqual(self.urls, [FEED, tag, cdn, ASSET, other])
        for url in ('http://github.com/devtonic0/devtonic-suite/releases/download/v1/update.json',
                    'https://github.com/devtonic0/other/releases/download/v1/update.json',
                    RELEASES + '/../../other', RELEASES + '/%2e%2e/elsewhere', 'https://github.com:444/foo',
                    'https://user@objects.githubusercontent.com/foo', 'https://objects.githubusercontent.com.bad/x',
                    'https://127.0.0.1/', 'file:///etc/example', cdn + '#fragment', ''):
            self.urls.clear()
            self.replies[FEED] = lambda: response(status=302, Location=url)
            self.phase(self.service(), 'error')
            self.assertEqual(self.urls, [FEED])
        self.replies[FEED] = lambda: response(status=302, Location=FEED)
        self.urls.clear()
        self.phase(self.service(), 'error')
        self.assertLessEqual(len(self.urls), 6)

    def test_partial_oversize_wrong_hash_http_error_or_timeout_leave_no_installer(self):
        for result in (BODY[:-1], BODY + b'!', b'x' * len(BODY), lambda: response(BODY, 206),
                       lambda: response(BODY, **{'Content-Length': '9999999999'}),
                       lambda: response(BODY, **{'Content-Encoding': 'gzip'}),
                       Mock(side_effect=TimeoutError('private path'))):
            self.replies[ASSET] = result
            updater = self.service()
            self.assertNotIn('private', json.dumps(self.phase(updater, 'error')))
            updater.finish(self.lease, self.install)
            self.assertFalse(list(self.cache.iterdir()))
        self.install.assert_not_called()

    def test_manual_check_while_disabled_persists_across_profiles_enable_rechecks_and_reuses(self):
        updater = self.service(False)
        self.assertFalse(updater.action('disable')['enabled'])
        with patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='other'):
            other = self.service()
            self.assertFalse(other.action('status')['enabled'])
            self.assertFalse(self.urls)
            other.action('check')
            status = self.phase(other)
            self.assertFalse(status['enabled'])
            self.assertIn('enable', status['message'].lower())
            other.finish(self.lease, self.install)
        self.install.assert_not_called()
        enabled = self.service()
        enabled.action('enable')
        self.assertTrue(self.phase(enabled)['enabled'])
        self.assertEqual(self.urls, [FEED, ASSET, FEED])
        updater.action('disable')
        enabled.finish(self.lease, self.install)
        self.install.assert_not_called()

    def test_disable_cancels_in_flight_work_without_blocking_or_rearming(self):
        started, release = Event(), Event()

        def blocked():
            started.set()
            release.wait(3)
            return response(BODY)

        self.replies[ASSET] = blocked
        updater = self.service()
        self.addCleanup(release.set)
        self.assertTrue(started.wait(3))
        self.assertEqual(updater.action('check')['phase'], 'downloading')
        self.assertFalse(updater.action('disable')['enabled'])
        release.set()
        self.stop(updater)
        self.assertEqual(updater.action('status')['phase'], 'idle')
        self.assertFalse((self.cache / NAME).exists())
        self.assertEqual(self.urls, [FEED, ASSET])

    def test_cancellation_stops_redirects_and_partial_files_are_never_public(self):
        started, release = Event(), Event()
        cdn = 'https://objects.githubusercontent.com/asset'

        def redirect():
            started.set()
            release.wait(3)
            return response(status=302, Location=cdn)

        self.replies.update({ASSET: redirect, cdn: BODY})
        updater = self.service()
        self.addCleanup(release.set)
        self.assertTrue(started.wait(3))
        self.assertFalse((self.cache / NAME).exists())
        updater.action('disable')
        release.set()
        self.stop(updater)
        self.assertEqual(self.urls, [FEED, ASSET])
        self.assertFalse(list(self.cache.glob('.download-*')))

    def test_startup_reclaims_only_obsolete_native_files_and_abandoned_partials(self):
        self.cache.mkdir(mode=0o700)
        obsolete = self.cache / 'devtonic-suite_0.1.0a9_amd64.deb'
        abandoned = self.cache / ('.download-' + 'a' * 32)
        keep = [self.cache / name for name in ('.download-' + 'b' * 32, 'other.deb', 'devtonic-suite_0.2.0_amd64.deb',
                                               'devtonic-suite_unknown_amd64.deb', 'Devtonic-Suite-0.1.0a9-darwin-arm64.dmg')]
        for file in (obsolete, abandoned, *keep):
            file.touch(mode=0o600)
        os.utime(abandoned, (1, 1))
        self.phase(self.service())
        self.assertFalse(obsolete.exists() or abandoned.exists())
        self.assertTrue(all(file.exists() for file in keep))

    def test_preferences_are_not_followed_through_links(self):
        self.cache.mkdir(mode=0o700)
        target = self.user / 'unrelated'
        target.write_text('on')
        try:
            (self.cache / 'automatic').symlink_to(target)
        except OSError:
            self.skipTest('symlinks unavailable')
        updater = self.service()
        self.phase(updater, 'error')
        self.assertEqual(updater.action('disable')['phase'], 'error')
        self.assertEqual(target.read_text(), 'on')
        self.assertFalse(self.urls)

    def test_six_hour_refresh_keeps_verified_offer_on_temporary_outage(self):
        updater = self.service()
        self.phase(updater)
        self.replies[FEED] = lambda: response(status=503)
        self.now = 6 * 60 * 60
        updater._wake.set()
        wait(lambda: len(self.urls) == 3 and updater.action('status')['phase'] == 'ready')
        self.assertEqual(self.urls, [FEED, ASSET, FEED])
        updater.finish(self.lease, self.install)
        self.install.assert_called_once()

    def test_parallel_windows_do_not_share_partial_files_and_exit_rehashes(self):
        barrier = Barrier(2, timeout=3)

        def parallel():
            barrier.wait()
            return response(BODY)

        self.replies[ASSET] = parallel
        first, second = self.service(), self.service()
        for updater in (first, second):
            self.phase(updater)
        self.assertEqual(list(self.cache.iterdir()), [self.cache / NAME])
        (self.cache / NAME).write_bytes(b'x' * len(BODY))
        first.finish(self.lease, self.install)
        second.finish(None, self.install)
        self.install.assert_not_called()

    def test_linked_cache_file_and_exit_rejected(self):
        outside = self.user / 'outside'
        outside.mkdir()
        try:
            self.cache.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')
        self.phase(self.service(), 'error')
        self.assertFalse(list(outside.iterdir()))
        self.cache.unlink()
        self.cache.mkdir(mode=0o700)
        target = outside / NAME
        target.write_bytes(BODY)
        file = self.cache / NAME
        file.symlink_to(target)
        self.phase(self.service(), 'error')
        self.assertTrue(file.is_symlink())
        file.unlink()
        updater = self.service()
        self.phase(updater)
        file.unlink()
        file.symlink_to(target)
        updater.finish(self.lease, self.install)
        self.install.assert_not_called()
        self.assertEqual(target.read_bytes(), BODY)


class HostTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.root))
        self.window = desktop.Desktop.__new__(desktop.Desktop)
        self.window.__dict__.update(closed=False, ready=True, entry=self.root / 'index.html', token='window',
                                    pending=set(), signing_in=None, dirty=False, writing=False, modal=False,
                                    view=Mock(), updates=Mock(), reply=Mock(), worker=Mock(), frame=Mock(),
                                    normal_close=False, state=dict(epoch=1, chat=dict(busy=False, pending=[]),
                                                                  review=dict(locked=False)))
        self.window.view.GetCurrentURL.return_value = self.window.entry.as_uri()

    def message(self, **changes):
        data = dict(token='window', epoch=1, id=7, name='app.updates', args=dict(action='status')) | changes
        self.window.message(SimpleNamespace(GetString=lambda: json.dumps(data)))

    def test_only_trusted_action_envelope_status_does_not_block_close(self):
        window = self.window
        for args in ({}, {'action': 'quit'}, {'action': ['check']}, {'action': 'enable', 'path': '/tmp'},
                     {'action': 'check', 'url': 'https://example.invalid/'}):
            self.message(args=args)
        for changes in (dict(token='wrong'), dict(extra=True), dict(epoch=0), dict(id=True), dict(name='app.quit')):
            self.message(**changes)
        window.view.GetCurrentURL.return_value = 'https://example.invalid/'
        self.message()
        window.updates.action.assert_not_called()
        window.worker.jobs.put.assert_not_called()
        window.view.GetCurrentURL.return_value = window.entry.as_uri()
        self.message()
        window.updates.action.assert_called_once_with('status')
        window.reply.assert_called_with(id=7, data=window.updates.action.return_value)
        self.assertFalse(window.pending)

    def test_update_controls_use_worker_not_project_handlers(self):
        window = self.window
        studio, deliver = Mock(), Mock()
        studio.chat.workspace.busy = False
        window.worker = desktop.Worker(studio, deliver, window.updates)
        for i, action in enumerate(('enable', 'check', 'disable')):
            self.message(id=i, args={'action': action})
        window.worker.jobs.put(None)
        window.worker.thread.join(3)
        self.assertEqual(window.updates.action.call_args_list, [call('enable'), call('check'), call('disable')])
        self.assertEqual(deliver.call_args_list, [call(id=i, data=window.updates.action.return_value) for i in range(3)])
        studio.handle.assert_not_called()

    def test_veto_and_forced_close_are_not_ordinary_exits(self):
        window, event = self.window, Mock()
        event.CanVeto.return_value = True
        window.pending.add(1)
        window.close(event)
        event.Veto.assert_called_once()
        self.assertFalse(window.closed or window.normal_close)
        event.CanVeto.return_value = False
        window.close(event)
        self.assertTrue(window.closed)
        self.assertFalse(window.normal_close)
        window.updates.finish.assert_not_called()

    def test_launch_during_exclusive_install_does_not_open_an_untracked_editor(self):
        wx, installer = Mock(), Mock()
        wx.OK, wx.ICON_INFORMATION = 1, 2
        installer.register.return_value.file = None
        self.enterContext(patch.dict(sys.modules, wx=wx, **{'devtonic_suite.update_install': installer}))
        window = self.enterContext(patch.object(desktop, 'Desktop'))
        self.enterContext(patch.object(desktop, 'Updater'))
        desktop.launch(self.root)
        window.assert_not_called()
        wx.MessageBox.assert_called_once()

    def test_launch_leases_once_and_hands_off_only_after_ordinary_mainloop_exit(self):
        wx, installer = Mock(), Mock()
        lease = installer.register.return_value
        self.enterContext(patch.dict(sys.modules, wx=wx, **{'devtonic_suite.update_install': installer}))
        self.enterContext(patch.object(desktop, 'Desktop', return_value=self.window))
        updater = self.enterContext(patch.object(desktop, 'Updater')).return_value
        order = []

        def run():
            event = Mock()
            event.CanVeto.return_value = True
            self.window.close(event)
            order.append('loop ended')

        wx.App.return_value.MainLoop.side_effect = run
        updater.finish.side_effect = lambda _: order.append('finish')
        lease.close.side_effect = lambda: order.append('release')
        desktop.launch(self.root)
        installer.register.assert_called_once_with(self.root)
        updater.start.assert_called_once()
        updater.finish.assert_called_once_with(lease)
        self.assertEqual(order, ['loop ended', 'finish', 'release'])
        updater.finish.reset_mock()
        self.window.normal_close = False
        wx.App.return_value.MainLoop.side_effect = RuntimeError('failed startup')
        with self.assertRaises(RuntimeError):
            desktop.launch(self.root)
        updater.finish.assert_not_called()
        self.assertEqual(lease.close.call_count, 2)
