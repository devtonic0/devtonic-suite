"""The preview accepts a destination, never page content or workspace capabilities."""
from concurrent.futures import Future
from contextlib import nullcontext
from functools import partial
from importlib.util import find_spec
import json
import os
from pathlib import Path
from queue import Queue
from runpy import run_path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread, current_thread
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, call, patch

from devtonic_suite import browser, desktop
from devtonic_suite.project import ProjectError


class BrowserTests(unittest.TestCase):
    def test_preview_layout_accepts_only_a_contained_css_box_or_hide_and_close(self):
        box = [400, 90, 980, 710, 1000, 730]
        self.assertTrue(browser.valid_request('browser.place', {'box': box}))
        self.assertTrue(browser.valid_request('browser.place', {'box': None}))
        self.assertTrue(browser.valid_request('browser.close', {}))
        for invalid in [[], {}, True, 1, [True, *box[1:]], [-1, *box[1:]], [*box[:-1], 700],
                        [1, 2, 3, 2, 8, 8], [1, 2, 9, 3, 8, 8], [0, 0, 1, 1, 1, 9999999]]:
            self.assertFalse(browser.valid_request('browser.place', {'box': invalid}), invalid)
        self.assertFalse(browser.valid_request('browser.place', {'box': box, 'html': 'forbidden'}))

    def test_child_stays_inside_the_requested_box_at_non_default_ui_scale(self):
        parent = Mock()
        parent.GetClientSize.return_value = (1250, 900)
        preview = browser.Browser(parent)
        preview.slot = Mock()
        preview.place([400, 91, 981, 711, 1000, 720])
        preview.slot.SetSize.assert_called_once_with(500, 114, 726, 774)
        preview.slot.Show.assert_called_once_with()
        preview.place(None)
        preview.slot.Hide.assert_called_once_with()
        slot = preview.slot
        preview.close()
        slot.Destroy.assert_called_once()
        preview.place([400, 91, 981, 711, 1000, 720])
        slot.Show.assert_called_once_with()

    def test_only_explicit_http_destinations_cross_the_bridge(self):
        for url in ('https://example.org/docs?q=one%20two#section', 'http://localhost:3000/',
                    'http://127.0.0.1:8000', 'http://[::1]:5173/app', 'https://app.test:444/a@b'):
            with self.subTest(url=url):
                self.assertIs(browser.valid_request('browser.open', {'url': url}), True)
        for args in (None, {}, [], {'url': 'https://example.org', 'script': '1'}, {'html': 'document'}):
            self.assertIs(browser.valid_request('browser.open', args), False)
        for name in ('browser.script', 'browser.openExternal', 'ui.link', 'browser.close'):
            self.assertIs(browser.valid_request(name, {'url': 'https://example.org'}), False)

    def test_invalid_urls_cannot_reach_a_webview_even_on_direct_open(self):
        preview = browser.Browser(None)
        for url in (None, {}, [], 'example.org', 'localhost:3000', 'file:///a', 'about:blank',
                    'javascript:1', 'data:text/html,hi', 'mailto:user@example.org', '//example.org',
                    'https:///missing', 'https://@example.org', 'http://user:p@host/', 'http://a%40b',
                    'https://example.org\\@host', 'http://[::1', 'http://[::1]other', 'https://a:0',
                    'http://a:', 'https://x:65536', 'http://a:bad', 'http://a\n', 'https://a b',
                    'https://a/%0d', 'http://a/%0A', 'https://a/%00', 'https://a/%5c',
                    'https://a/\u202e', 'http://a/' + 'x' * 2048):
            with self.subTest(url=url):
                self.assertIs(browser.valid_request('browser.open', {'url': url}), False)
                with self.assertRaises(ProjectError):
                    preview.open(url)
        preview.close()
        preview.close()

    def test_native_address_bar_uses_http_for_local_servers_only(self):
        for raw, url in [(' localhost:3000 ', 'http://localhost:3000'), ('127.0.0.1:8000/p', 'http://127.0.0.1:8000/p'),
                         ('[::1]:5173', 'http://[::1]:5173'), ('example.org/a', 'https://example.org/a'),
                         ('https://localhost/test', 'https://localhost/test'), ('localhost.example.org', 'https://localhost.example.org')]:
            with self.subTest(raw=raw):
                self.assertEqual(browser.address(raw), url)
        for raw in ('', 'file:///a', 'javascript:1', 'javascript:alert(1)', 'data:foo', 'user@site.test',
                    'mailto:a@b.test', 'http:/host', '//host', '/tmp/local', 'C:\\file', 'ftp://a'):
            with self.subTest(raw=raw):
                self.assertFalse(browser.address(raw))

    def test_configuration_disables_storage_before_creating_the_control(self):
        html = Mock()
        config = html.WebView.NewConfiguration.return_value
        config.EnablePersistentStorage.return_value = False
        with self.assertRaises(ProjectError):
            browser._private_view(html, 'backend')
        html.WebView.New.assert_not_called()
        config.EnablePersistentStorage.assert_called_once_with(False)
        config.EnablePersistentStorage.return_value = True
        self.assertIs(browser._private_view(html, 'backend'), html.WebView.New.return_value)
        html.WebView.New.assert_called_once_with(config)

    def test_private_factory_attaches_only_to_the_preview_slot(self):
        for platform in ('linux', 'win32', 'darwin'):
            with self.subTest(platform=platform), patch.object(sys, 'platform', platform):
                wx = MagicMock()
                slot = MagicMock()
                slot.FromDIP.side_effect = lambda value: value
                with patch.dict(sys.modules, {'wx': wx, 'wx.html2': wx.html2}), patch.object(browser, '_block_gtk_files'):
                    preview = browser._Preview(slot, Mock(), 'https://example.test/')
                wx.Frame.assert_not_called()
                preview.view.Create.assert_called_once_with(slot, url='https://example.test/')
                preview.view.AddScriptMessageHandler.assert_not_called()
                preview.view.EnableAccessToDevTools.assert_called_once_with(False)
                preview.view.EnableContextMenu.assert_called_once_with(False)
                slot.SetSizer.assert_called_once()

    def test_navigation_and_external_handoff_validate_the_actual_page(self):
        window = browser._Preview.__new__(browser._Preview)
        window.view = Mock()
        window.status = Mock()
        window.wx = Mock()
        event = Mock()
        for bad in ('file:///fixture', 'data:text/plain,test', 'mailto:a@b.net', 'javascript:1', 'http://user@host'):
            event.GetURL.return_value = bad
            window.navigating(event)
            event.Veto.assert_called_once_with()
            event.reset_mock()
            window.view.GetCurrentURL.return_value = bad
            window.external()
        window.wx.LaunchDefaultBrowser.assert_not_called()
        window.view.GetCurrentURL.return_value = 'https://example.org/actual'
        window.external()
        window.wx.LaunchDefaultBrowser.assert_called_once_with('https://example.org/actual')

    def test_fallback_profile_does_not_inherit_workspace_or_provider_state(self):
        with patch.dict('os.environ', {'DISPLAY': ':42', 'HERMES_HOME': 'fixture', 'OPENAI_API_KEY': 'test',
                                       'WEBVIEW2_USER_DATA_FOLDER': 'shared', 'LD_PRELOAD': 'test'}, clear=True):
            env = browser._environment()
        self.assertEqual(env, {'DISPLAY': ':42'})

    def test_popup_veto_keeps_main_page_loading_and_stoppable(self):
        window = browser._Preview.__new__(browser._Preview)
        window.status, window.view, window.reload, window.system = Mock(), Mock(), Mock(), Mock()
        window.back, window.forward = Mock(), Mock()
        window.start()
        event = Mock()
        window.block(event)
        event.Veto.assert_called_once_with()
        self.assertTrue(window.loading)
        self.assertEqual(window.failure, '')
        window.status.SetLabel.assert_called_once_with('Loading…')
        window.reload.SetLabel.assert_called_once_with('Stop')
        window.system.Enable.assert_not_called()
        window.reload_or_stop()
        window.view.Stop.assert_called_once_with()

    def test_backends_that_load_an_error_page_do_not_erase_failure_or_stop(self):
        window = browser._Preview.__new__(browser._Preview)
        window.view = Mock()
        window.status = Mock()
        window.bar = Mock()
        window.back = window.forward = window.reload = window.system = Mock()
        window.html = Mock(WEBVIEW_NAV_ERR_USER_CANCELLED=6)
        event = Mock()
        event.GetURL.return_value = window.view.GetCurrentURL.return_value = 'https://example.org/test'
        event.GetInt.return_value = 7
        window.start()
        window.failed(event)
        window.navigated(event)
        window.loaded(event)
        self.assertIn('Could not load', window.status.SetLabel.call_args.args[0])
        window.start()
        window.reload_or_stop()
        window.failed(event)
        window.loaded(event)
        window.status.SetLabel.assert_called_with('Stopped')

    def test_close_after_preview_process_exits_is_idempotent(self):
        preview = browser.Browser(None)
        proc = preview.process = Mock()
        closed = Event()
        proc.stdout.close.side_effect = closed.set
        proc.stdin.close.side_effect = BrokenPipeError()
        preview.close()
        preview.close()
        self.assertIsNone(preview.process)
        self.assertTrue(closed.wait(2))
        proc.stdin.close.assert_called_once_with()

    @unittest.skipUnless(sys.platform == 'linux' and os.environ.get('SUITE_TEST_GUI') == '1'
                         and find_spec('wx') is not None, 'requires isolated Linux wx GUI tests')
    def test_live_loopback_session_has_no_bridge_and_is_fresh_after_close(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from time import monotonic, sleep

        import wx

        reports = Queue()

        class Page(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.startswith('/seen/'):
                    reports.put(self.path)
                    self.send_response(204)
                    self.end_headers()
                    return
                if self.path == '/download':
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/octet-stream')
                    self.send_header('Content-Disposition', 'attachment; filename=fixture.bin')
                    self.end_headers()
                    self.wfile.write(b'fixture')
                    return
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.end_headers()
                self.wfile.write(b'''<script>
                    const bridge = !!(window.opener || window.suite || window.receiveStudio ||
                                      window.startStudio || window.webkit?.messageHandlers?.suite);
                    const old = !!localStorage.getItem('fixture');
                    localStorage.setItem('fixture', 'seen');
                    fetch(`/seen/${bridge}/${old}${location.pathname}`);
                </script>''')

        server = self.enterContext(ThreadingHTTPServer(('127.0.0.1', 0), Page))
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        app = wx.GetApp() or wx.App(False)
        # Keep wx.App alive until after all child controls have been destroyed.
        self.addCleanup(app.Yield)
        owner = wx.Frame(None)
        self.addCleanup(owner.Destroy)
        container = wx.Panel(owner)
        owner.SetClientSize((960, 640))
        owner.Show()
        app.Yield()
        preview = browser.Browser(container)
        self.addCleanup(preview.close)

        def until(condition):
            deadline = monotonic() + 12
            while not condition() and monotonic() < deadline:
                app.Yield()
                sleep(.02)
            self.assertTrue(condition(), 'The isolated preview did not reach the expected state')

        for path, seen in [('first', 'false'), ('again', 'true'), ('fresh', 'false')]:
            if path == 'fresh':
                preview.close()
            accepted = preview.open(f'http://127.0.0.1:{server.server_port}/{path}')
            self.assertIsNone(preview.process, 'a Linux dock preview must not launch a separate helper window')
            preview.place([310, 86, 920, 610, 960, 640])
            until(lambda: accepted.done() and not reports.empty() and not preview.window.loading)
            self.assertIs(accepted.result(timeout=0), True)
            self.assertFalse(reports.empty(), 'No report from the loopback preview')
            self.assertEqual(reports.get_nowait(), f'/seen/false/{seen}/{path}')
            self.assertEqual(preview.slot.GetParent(), container)
            self.assertTrue(preview.slot.IsShownOnScreen())
            self.assertFalse([w for w in wx.GetTopLevelWindows() if w != owner and w.IsShown()])
            preview.suspend(True)
            preview.place([310, 86, 930, 625, 960, 640])
            self.assertFalse(preview.slot.IsShownOnScreen(), 'never overlay a native review')
            preview.suspend(False)
            self.assertTrue(preview.slot.IsShownOnScreen())
            preview.place(None)
            self.assertFalse(preview.slot.IsShownOnScreen())
            preview.place([30, 90, 900, 630, 960, 640])
            self.assertTrue(preview.slot.IsShownOnScreen())
            if path == 'again':
                page = preview.window
                self.assertTrue(page.view.CanGoBack())
                page.view.GoBack()
                until(lambda: not page.loading and page.bar.GetValue().endswith('/first'))
                self.assertTrue(page.view.CanGoForward())
                page.view.GoForward()
                until(lambda: not page.loading and page.bar.GetValue().endswith('/again'))
                page.reload_or_stop()
                until(lambda: not page.loading and page.bar.GetValue().endswith('/again'))
                page.bar.ChangeValue(f'http://127.0.0.1:{server.server_port}/download')
                page.go()
                until(lambda: not page.loading and 'ownload' in page.status.GetLabel())
                while not reports.empty():
                    self.assertIn(reports.get_nowait(), ('/seen/false/true/first', '/seen/false/true/again'))


class BrowserDispatchTests(unittest.TestCase):
    def setUp(self):
        host = self.host = desktop.Desktop.__new__(desktop.Desktop)
        host.__dict__.update(ready=True, closed=False, modal=False, state={'epoch': 1}, pending=set(),
                             signing_in=None, token='ui', entry=Path(__file__).resolve(), view=Mock(),
                             browser=Mock(), send=Mock(), worker=Mock(), frame=Mock())
        host.view.GetCurrentURL.return_value = host.entry.as_uri()
        self.result = host.browser.open.return_value = Future()
        raw = json.dumps(dict(token='ui', epoch=1, name='browser.open', id=4,
                              args={'url': 'https://example.test/?private=fixture'}))
        self.event = Mock()
        self.event.GetString.return_value = raw
        host.message(self.event)

    def test_panel_layout_and_close_stay_on_gui_and_cannot_open_or_steer_a_page(self):
        self.result.set_result(True)
        host = self.host
        for i, (name, args) in enumerate([('browser.place', {'box': [50, 90, 710, 590, 900, 600]}),
                                          ('browser.place', {'box': None}), ('browser.close', {})], 5):
            self.event.GetString.return_value = json.dumps(dict(token='ui', epoch=1, id=i, name=name, args=args))
            host.message(self.event)
            host.send.assert_called_with('receiveStudio', {'id': i, 'data': True})
        self.assertEqual(host.browser.place.call_args_list, [call([50, 90, 710, 590, 900, 600]), call(None)])
        host.browser.close.assert_called_once_with()
        host.browser.open.assert_called_once()
        host.worker.jobs.put.assert_not_called()

    def test_success_is_deferred_until_ack_and_duplicate_ids_do_not_reopen(self):
        self.host.send.assert_not_called()
        self.host.message(self.event)
        self.host.browser.open.assert_called_once()
        self.result.set_result(True)
        self.host.send.assert_called_once_with('receiveStudio', {'id': 4, 'data': True})
        self.assertFalse(self.host.pending)

    def test_helper_errors_never_report_success_or_leak_diagnostics(self):
        self.result.set_exception(OSError('private=fixture'))
        self.host.send.assert_called_once()
        reply = self.host.send.call_args.args[1]
        self.assertEqual(set(reply), {'id', 'error'})
        self.assertNotIn('private', reply['error'])
        self.assertFalse(self.host.pending)

    def test_ack_cannot_succeed_after_project_switch(self):
        self.host.reply(state={'epoch': 2})
        self.host.browser.close.assert_called_once_with()
        self.result.set_result(True)
        self.assertIn('error', self.host.send.call_args.args[1])
        self.assertFalse(self.host.pending)

    def test_ack_after_forced_close_is_ignored(self):
        self.host.close(Mock(CanVeto=lambda: False))
        self.result.set_result(True)
        self.host.browser.close.assert_called_once_with()
        self.host.send.assert_not_called()


class PreviewPipeTests(unittest.TestCase):
    url = 'http://localhost:3000/?private=fixture'

    def setUp(self):
        self.gui = Queue()
        self.wx = Mock(html2=SimpleNamespace(WebView=object))
        self.wx.CallAfter.side_effect = lambda action, *args: self.gui.put((action, args))
        self.enterContext(patch.dict(sys.modules, {'wx': self.wx, 'wx.html2': self.wx.html2}))
        self.enterContext(patch.object(browser.sys, 'platform', 'win32'))
        self.wx.Panel.return_value.GetHandle.return_value = 1234
        self.spawn = self.enterContext(patch.object(browser.subprocess, 'Popen'))
        self.proc = self.spawn.return_value
        self.proc.poll.return_value = None
        self.proc.stdin.write.side_effect = len
        self.preview = browser.Browser(None)
        self.addCleanup(self.preview.close)

    def pump(self):
        action, args = self.gui.get(timeout=2)
        action(*args)

    def launch_env(self):
        _, owner = browser._launch(1234)
        self.addCleanup(owner.cleanup)
        return self.spawn.call_args.kwargs['env'].copy()

    def run_helper(self, *commands, env=None, orphan=False):
        if env is None:
            env = self.launch_env()
        io = self.enterContext(patch.object(browser, 'os', Mock(environ=env)))
        io.getppid.return_value = 1 if orphan else os.getpid()
        pipe = Mock()
        pipe.readline.side_effect = [*commands, OSError('pipe failed')]
        io.fdopen.return_value = nullcontext(pipe)
        io.write.side_effect = lambda fd, data: len(data)
        preview = self.enterContext(patch.object(browser, '_Preview'))
        preview.return_value.closing = False
        thread = self.enterContext(patch.object(browser, 'Thread'))
        thread.return_value.start.side_effect = lambda: thread.call_args.kwargs['target']()
        with patch.object(browser.sys, 'platform', 'linux'):
            browser._run()
        return preview, io.write

    def test_helper_discards_site_data_on_owner_eof(self):
        env = self.launch_env()
        outer = Path(env['HOME'])
        startup = {}
        stores = ('XDG_CACHE_HOME', 'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'WEBVIEW2_USER_DATA_FOLDER')

        def start(_):
            startup.update(env)
            for key in stores:
                storage = Path(env[key])
                self.assertTrue(storage.is_relative_to(outer))
                storage.mkdir(parents=True, exist_ok=True)
                (storage / 'site-data').write_bytes(b'fixture')
            return self.wx.App.return_value

        self.wx.App.side_effect = start
        self.wx.App.return_value.MainLoop.side_effect = lambda: (self.pump(), self.pump())
        preview, _ = self.run_helper(b'0123456789abcdef http://localhost/\n', b'', env=env, orphan=True)
        preview.return_value.close.assert_called_once_with()
        self.assertFalse((Path(startup['XDG_DATA_HOME']) / 'site-data').exists())
        home = Path(startup['HOME'])
        self.assertEqual(home.parent, outer)
        self.assertEqual(Path(startup['USERPROFILE']), home)
        for key in stores:
            self.assertEqual(Path(startup[key]).parent, home)
        self.assertEqual(startup['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'], '--inprivate')
        self.assertFalse(outer.exists())

    def test_receiver_closes_on_read_error_and_removes_only_its_own_profile(self):
        env = self.launch_env()
        outer = Path(env['HOME'])
        keep = outer / 'unrelated'
        keep.write_bytes(b'keep')
        other = Path(self.enterContext(TemporaryDirectory()))

        def browse():
            (Path(env['HOME']) / 'site-data').write_bytes(b'fixture')
            env['HOME'] = str(other)
            self.pump()
            self.pump()

        self.wx.App.return_value.MainLoop.side_effect = browse
        preview, _ = self.run_helper(b'0123456789abcdef http://localhost/\n', env=env, orphan=True)
        preview.return_value.close.assert_called_once_with()
        self.assertEqual(list(outer.iterdir()), [keep])
        self.assertTrue(other.is_dir())

    def test_helper_never_removes_a_substituted_empty_home(self):
        env = self.launch_env()
        other = self.enterContext(TemporaryDirectory(prefix='suite-preview-'))
        env['HOME'] = other
        self.run_helper(b'', env=env, orphan=True)
        self.assertTrue(Path(other).is_dir())

    def test_normal_eof_leaves_only_the_empty_directory_for_the_live_owner(self):
        env = self.launch_env()
        outer = Path(env['HOME'])
        self.run_helper(b'0123456789abcdef http://localhost/\n', b'', env=env)
        self.assertEqual(list(outer.iterdir()), [])

    def test_helper_acknowledges_only_on_the_ui_thread_after_accepting_each_url(self):
        preview, write = self.run_helper(b'0123456789abcdef http://localhost/one\n',
                                         b'fedcba9876543210 http://localhost/two\n')
        preview.assert_called_once()
        self.assertEqual(preview.call_args.args[2], 'http://localhost/one')
        write.assert_not_called()
        self.pump()
        write.assert_called_once_with(1, b'0123456789abcdef')
        preview.return_value.open.assert_not_called()
        self.pump()
        preview.return_value.open.assert_called_once_with('http://localhost/two')
        self.assertEqual(write.call_args_list, [call(1, b'0123456789abcdef'), call(1, b'fedcba9876543210')])
        self.pump()
        preview.return_value.close.assert_called_once_with()

    def test_closing_window_does_not_accept_a_queued_url(self):
        preview, write = self.run_helper(b'0123456789abcdef http://localhost/one\n',
                                         b'fedcba9876543210 http://localhost/two\n')
        preview.assert_called_once()
        self.pump()
        preview.return_value.closing = True
        self.pump()
        preview.return_value.open.assert_not_called()
        write.assert_called_once_with(1, b'0123456789abcdef')

    def test_each_command_waits_off_the_gui_thread_for_its_own_receipt(self):
        main = current_thread()
        threads = []
        tags = []

        def ack(size):
            threads.append(current_thread())
            tag, _ = self.proc.stdin.write.call_args.args[0].split(b' ', 1)
            tags.append(tag)
            return tag[:size] if len(tags) == 1 else tags[0]

        self.proc.stdout.read.side_effect = ack
        first = self.preview.open(self.url)
        self.assertFalse(first.done())
        with self.assertRaises(ProjectError):
            self.preview.open(self.url)
        self.pump()
        self.assertIs(first.result(timeout=0), True)
        second = self.preview.open(self.url)
        self.assertFalse(second.done())
        self.pump()
        with self.assertRaises(ProjectError):
            second.result(timeout=0)
        self.assertIsNone(self.preview.process)
        self.assertNotEqual(tags[0], tags[1])
        self.assertNotIn(main, threads)
        self.spawn.assert_called_once()
        self.assertNotIn('private=fixture', repr(self.spawn.call_args))
        self.assertEqual(self.spawn.call_args.kwargs['stderr'], subprocess.DEVNULL)

    def test_user_closed_helper_is_reaped_off_gui_without_another_open(self):
        closed, threads = Event(), []
        self.proc.stdin.close.side_effect = lambda: threads.append(current_thread())
        self.proc.stdout.close.side_effect = closed.set
        self.proc.stdout.read.side_effect = lambda n: self.proc.stdin.write.call_args.args[0][:n]
        ready = self.preview.open(self.url)
        self.pump()
        self.assertTrue(ready.result(timeout=0))
        self.proc.poll.return_value = 0
        _, check, *args = self.wx.CallLater.call_args.args
        check(*args)
        self.assertIsNone(self.preview.process)
        self.assertTrue(closed.wait(2))
        self.assertNotIn(current_thread(), threads)

    def test_pipe_write_with_eof_or_an_exited_helper_is_not_success(self):
        self.proc.stdout.read.return_value = b''
        first = self.preview.open(self.url)
        self.assertFalse(first.done())
        self.pump()
        with self.assertRaises(ProjectError):
            first.result(timeout=0)
        self.assertIsNone(self.preview.process)
        self.proc.stdout.read.side_effect = lambda n: self.proc.stdin.write.call_args.args[0][:n]
        second = self.preview.open(self.url)
        self.proc.poll.return_value = 1
        self.pump()
        with self.assertRaises(ProjectError):
            second.result(timeout=0)
        self.assertEqual(self.spawn.call_count, 2)

    def test_windows_pipe_error_fails_closed_without_forwarding_diagnostics(self):
        self.proc.stdout.read.side_effect = OSError('private=fixture')
        with patch.object(browser.sys, 'platform', 'win32'), \
                patch.object(subprocess, 'CREATE_NO_WINDOW', 0x08000000, create=True):
            ready = self.preview.open(self.url)
            self.pump()
        self.assertEqual(self.spawn.call_args.kwargs['creationflags'], 0x08000000)
        self.assertIsNone(self.preview.process)
        with self.assertRaises(ProjectError) as fault:
            ready.result(timeout=0)
        self.assertNotIn('private=fixture', str(fault.exception))

    def test_timeout_retires_hung_helper_and_ignores_late_ack(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(browser, 'TemporaryDirectory', partial(TemporaryDirectory, dir=root)))
        killed = Queue()
        self.proc.kill.side_effect = lambda: killed.put(current_thread())
        self.proc.stdout.read.side_effect = lambda n: self.proc.stdin.write.call_args.args[0][:n]
        first = self.preview.open(self.url)
        self.wx.CallLater.assert_called_once()
        delay, expire, *args = self.wx.CallLater.call_args.args
        self.assertTrue(0 < delay <= 15000)
        late, late_args = self.gui.get(timeout=2)
        env = self.spawn.call_args.kwargs['env']
        self.assertIn('HOME', env)
        profile = Path(env['HOME'])
        self.assertEqual(profile.parent, root)
        self.assertEqual(Path(env['WEBVIEW2_USER_DATA_FOLDER']).parent, profile)
        marker = profile / 'profile-abandoned' / 'site-data'
        marker.parent.mkdir()
        marker.write_bytes(b'fixture')
        other = root / 'unrelated'
        other.mkdir()
        env['HOME'] = str(other)  # Cleanup must use the owned handle, not an environment path.
        waits = []

        def wait(timeout=None):
            waits.append((timeout, marker.is_file()))
            if len(waits) == 1:
                raise subprocess.TimeoutExpired('helper', timeout)
            return 0

        self.proc.wait.side_effect = wait
        expire(*args)
        with self.assertRaises(ProjectError):
            first.result(timeout=0)
        reaper = killed.get(timeout=2)
        self.assertFalse(reaper.daemon)
        reaper.join(2)
        self.assertFalse(reaper.is_alive())
        self.assertEqual(len(waits), 2)
        self.assertTrue(all(timeout and 0 < timeout <= 5 and present for timeout, present in waits))
        self.assertFalse(profile.exists())
        self.assertTrue(other.is_dir())
        self.assertIsNone(self.preview.process)
        late(*late_args)
        self.assertIsNone(self.preview.process)

    def test_failed_spawn_removes_only_its_disposable_profile(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(browser, 'TemporaryDirectory', partial(TemporaryDirectory, dir=root)))
        self.spawn.side_effect = OSError('cannot launch')
        result = self.preview.open(self.url)
        self.pump()
        with self.assertRaises(ProjectError):
            result.result(timeout=0)
        env = self.spawn.call_args.kwargs['env']
        self.assertIn('HOME', env)
        self.assertEqual(Path(env['HOME']).parent, root)
        self.assertEqual(list(root.iterdir()), [])

    def test_close_during_spawn_prevents_any_command_and_reaps_child(self):
        launched, release, retired = Event(), Event(), Event()

        def slow_launch(*args, **kwargs):
            launched.set()
            release.wait(2)
            return self.proc

        self.spawn.side_effect = slow_launch
        self.proc.wait.side_effect = lambda **kwargs: retired.set()
        result = self.preview.open(self.url)
        self.assertTrue(launched.wait(2))
        self.preview.close()
        release.set()
        self.assertTrue(retired.wait(2))
        self.proc.stdin.write.assert_not_called()
        with self.assertRaises(ProjectError):
            result.result(timeout=0)
        self.assertIsNone(self.preview.process)


class StudioFixtureTests(unittest.TestCase):
    def test_history_fixture_never_replaces_an_existing_file_or_follows_a_link(self):
        smoke = run_path(str(Path(__file__).resolve().parents[1] / 'scripts' / 'smoke_studio.py'))
        home = Path(self.enterContext(TemporaryDirectory()))
        project = home / 'project'
        path, fixture = smoke['_create_history_fixture'](home, project)
        self.assertEqual(path, home / '.hermes-mission-control.json')
        self.assertEqual(path.read_text(encoding='utf-8'), fixture)
        path.write_text('existing', encoding='utf-8')
        with self.assertRaises(FileExistsError):
            smoke['_create_history_fixture'](home, project)
        self.assertEqual(path.read_text(encoding='utf-8'), 'existing')
        target = home / 'target'
        path.rename(target)
        try:
            path.symlink_to(target)
        except OSError:
            self.skipTest('symlinks unavailable')
        with self.assertRaises(FileExistsError):
            smoke['_create_history_fixture'](home, project)
        self.assertTrue(path.is_symlink())
        self.assertEqual(target.read_text(encoding='utf-8'), 'existing')
        target.unlink()

        # Windows can follow a dangling symlink even on exclusive creation.
        # Exercise those semantics on POSIX too, within the temporary home.
        original = Path.open

        def open_file(file, *args, **kwargs):
            return original(target if file == path and file.is_symlink() else file, *args, **kwargs)

        with patch.object(Path, 'open', open_file), self.assertRaises(FileExistsError):
            smoke['_create_history_fixture'](home, project)
        self.assertTrue(path.is_symlink())
        self.assertFalse(target.exists())
        self.assertEqual(list(home.iterdir()), [path])
