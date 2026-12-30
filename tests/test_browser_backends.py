"""No live windows or external pages required for these platform contracts."""
from contextlib import contextmanager
from importlib import import_module
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import devtonic_suite
from devtonic_suite.browser import _Preview, _web_url


def _preview():
    preview = _Preview.__new__(_Preview)
    preview.closing = preview.loading = False
    preview.failure = ''
    preview.panel = Mock()
    preview.panel.IsBeingDeleted.return_value = False
    preview.bar, preview.back, preview.forward = Mock(), Mock(), Mock()
    preview.system, preview.status, preview.reload = Mock(), Mock(), Mock()
    return preview


class PreviewBackends(unittest.TestCase):
    def test_windows_host_is_parented_before_show_and_tracks_the_owning_process(self):
        from devtonic_suite import browser_windows
        parent = Mock()
        parent.GetHandle.return_value = 250
        parent.IsBeingDeleted.return_value = False
        wx = Mock(FRAME_NO_TASKBAR=2, BORDER_NONE=4, Frame=Mock(return_value=parent))
        child = Mock()
        child.resize.side_effect = [True, False]
        close = Mock()
        with patch.object(browser_windows, '_Child', return_value=child) as create, \
                patch.dict('os.environ', {'SUITE_PREVIEW_SLOT': '123', 'SUITE_PREVIEW_PID': '789'}):
            self.assertIs(browser_windows.child_frame(wx, close), parent)
        create.assert_called_once_with(250, 123, 789)
        parent.Show.assert_not_called()
        child.resize.assert_called_once_with()
        _, tick = parent.Bind.call_args.args[:2]
        tick(Mock())
        close.assert_called_once_with()

    def test_windows_child_refuses_a_stale_handle_without_showing_any_window(self):
        from devtonic_suite import browser_windows
        window = Mock()
        wx = Mock(FRAME_NO_TASKBAR=2, BORDER_NONE=4, Frame=Mock(return_value=window))
        with patch.object(browser_windows, '_Child', side_effect=OSError()), \
                patch.dict('os.environ', {'SUITE_PREVIEW_SLOT': '123', 'SUITE_PREVIEW_PID': '789'}):
            with self.assertRaises(OSError):
                browser_windows.child_frame(wx, Mock())
        window.Show.assert_not_called()
        window.Destroy.assert_called_once()

    def gtk_page(self):
        from devtonic_suite import browser_gtk
        preview = _preview()
        surface, lib = Mock(), Mock()
        preview.panel.GetGtkWidget.return_value = 5
        surface.GetGtkWidget.return_value = 1
        lib.webkit_web_context_new_ephemeral.return_value = 2
        lib.webkit_web_view_new_with_context.return_value = 3
        lib.webkit_web_view_get_back_forward_list.return_value = 4
        signals = {}

        def connect(sender, name, callback, *args):
            signals[sender, name] = callback
            return len(signals)

        lib.g_signal_connect_data.side_effect = connect
        with patch.object(browser_gtk.c, 'CDLL', return_value=lib):
            preview.view = browser_gtk.GtkPage(surface, preview, _web_url)
        self.addCleanup(preview.view.close)
        return preview, lib, signals

    def test_gtk_theme_targets_the_dock_controls_not_the_remote_page(self):
        _, lib, _ = self.gtk_page()
        lib.gtk_widget_set_name.assert_called_once_with(5, b'suite-preview')

    def test_gtk_uri_and_history_can_change_separately_without_a_load(self):
        preview, lib, signals = self.gtk_page()
        self.assertIn((3, b'notify::uri'), signals)
        self.assertIn((4, b'changed'), signals)
        lib.webkit_web_view_get_uri.return_value = b'https://example.test/replaced'
        signals[3, b'notify::uri'](3, None, None)
        preview.bar.ChangeValue.assert_called_once_with('https://example.test/replaced')
        preview.system.Enable.assert_called_with(True)
        lib.webkit_web_view_get_uri.return_value = b'file:///unavailable'
        signals[3, b'notify::uri'](3, None, None)
        preview.system.Enable.assert_called_with(False)
        # A pushState of the same URL or a history traversal needn't change the URI.
        lib.webkit_web_view_can_go_back.return_value = 1
        lib.webkit_web_view_can_go_forward.return_value = 0
        signals[4, b'changed'](4, None, None, None)
        preview.back.Enable.assert_called_with(True)
        preview.forward.Enable.assert_called_with(False)
        preview.start()
        lib.webkit_web_view_can_go_back.return_value = 0
        lib.webkit_web_view_can_go_forward.return_value = 1
        signals[4, b'changed'](4, None, None, None)
        preview.back.Enable.assert_called_with(False)
        preview.forward.Enable.assert_called_with(True)
        self.assertTrue(preview.loading)
        preview.closing = True
        lib.webkit_web_view_get_uri.return_value = b'https://example.test/late'
        signals[3, b'notify::uri'](3, None, None)
        preview.bar.ChangeValue.assert_called_once()
        preview.view.close()
        for tag, (sender, _) in enumerate(signals, 1):
            lib.g_signal_handler_disconnect.assert_any_call(sender, tag)

    def test_gtk_address_fragment_can_finish_without_a_document_load(self):
        preview, lib, signals = self.gtk_page()
        self.assertIn((3, b'notify::is-loading'), signals)
        notify_loading = signals[3, b'notify::is-loading']
        lib.webkit_web_view_is_loading.return_value = 0
        lib.webkit_web_view_get_uri.return_value = b'https://example.test/'
        preview.open('https://example.test/#demo')
        lib.webkit_web_view_get_uri.return_value = b'https://example.test/#demo'
        notify_loading(3, None, None)
        self.assertFalse(preview.loading)
        preview.reload.SetLabel.assert_called_with('Reload')
        # Back/Forward can change the active URI before load-changed(STARTED).
        lib.webkit_web_view_is_loading.return_value = 1
        notify_loading(3, None, None)
        self.assertTrue(preview.loading)
        signals[3, b'load-changed'](3, 0, None)
        lib.webkit_web_view_is_loading.return_value = 0
        notify_loading(3, None, None)  # A failure or completion callback is still due.
        self.assertTrue(preview.loading)

    @contextmanager
    def mac_backend(self):
        class Base:
            def __init_subclass__(cls, **kwargs):
                # PyObjC can cache just the protocol's opaque block type
                # instead of WebKit's callable metadata for these selectors.
                for name, method in vars(cls).items():
                    if name.endswith(('decisionHandler_', 'completionHandler_')):
                        block = {'type': b'@?'}
                        if not kwargs.get('protocols'):
                            argument = b'q' if name.endswith('decisionHandler_') else b'@'
                            block['callable'] = {'retval': {'type': b'v'},
                                                 'arguments': ({'type': b'^v'}, {'type': argument})}
                        method.__metadata__ = Mock(return_value={'arguments': (block,)})

            @classmethod
            def alloc(cls):
                return cls()

            def init(self):
                return self

        class WebView(Base):
            def initWithFrame_configuration_(self, frame, config):
                return self

            def __getattr__(self, name):
                return getattr(native, name)

        self.surface, self.parent = Mock(), Mock()
        self.native = native = Mock()
        self.surface.GetHandle.return_value = 123
        native.registeredDraggedTypes.return_value = ()
        kit = Mock(WKWebView=WebView, WKNavigationActionPolicyAllow=1, WKNavigationActionPolicyCancel=0,
                   WKNavigationResponsePolicyAllow=1, WKNavigationResponsePolicyCancel=0)
        config = kit.WKWebViewConfiguration.alloc.return_value.init.return_value
        config.websiteDataStore.return_value.isPersistent.return_value = False
        modules = dict(objc=Mock(objc_object=Mock(return_value=self.parent)), WebKit=kit,
                       Foundation=SimpleNamespace(NSObject=Base, NSURL=Mock(), NSURLRequest=Mock()),
                       AppKit=SimpleNamespace(NSViewWidthSizable=2, NSViewHeightSizable=16, NSDragOperationNone=0))
        # Never give a synthetic handle to a previously imported real Cocoa module.
        with patch.dict(sys.modules, modules), patch.object(devtonic_suite, 'browser_mac', create=True):
            sys.modules.pop('devtonic_suite.browser_mac', None)
            yield import_module('devtonic_suite.browser_mac')

    def test_mac_observes_url_and_each_history_control_until_close(self):
        with self.mac_backend() as mac:
            preview = _preview()
            page = preview.view = mac.MacPage(self.surface, preview, _web_url)
            observers = {c.args[1]: c.args[0] for c in self.native.addObserver_forKeyPath_options_context_.call_args_list}
            self.assertEqual(set(observers), {'URL', 'canGoBack', 'canGoForward', 'loading'})

            def notify(key):
                observers[key].observeValueForKeyPath_ofObject_change_context_(key, page.view, {}, None)

            self.native.URL.return_value.absoluteString.return_value = 'https://example.test/route'
            notify('URL')
            preview.bar.ChangeValue.assert_called_once_with('https://example.test/route')
            preview.system.Enable.assert_called_with(True)
            self.native.canGoBack.return_value = True
            notify('canGoBack')
            preview.back.Enable.assert_called_with(True)
            self.native.canGoForward.return_value = False
            notify('canGoForward')
            preview.forward.Enable.assert_called_with(False)
            self.native.URL.return_value.absoluteString.return_value = 'file:///unavailable'
            notify('URL')
            preview.system.Enable.assert_called_with(False)
            preview.closing = True
            self.native.URL.return_value.absoluteString.return_value = 'https://example.test/late'
            notify('URL')
            preview.bar.ChangeValue.assert_called_once()
            page.close()
            for key, observer in observers.items():
                self.native.removeObserver_forKeyPath_.assert_any_call(observer, key)

    def test_mac_address_fragment_can_finish_without_provisional_navigation(self):
        with self.mac_backend() as mac:
            preview = _preview()
            page = preview.view = mac.MacPage(self.surface, preview, _web_url)
            self.addCleanup(page.close)
            self.native.isLoading.return_value = False
            self.native.URL.return_value.absoluteString.return_value = 'https://example.test/'
            preview.open('https://example.test/#demo')
            self.native.URL.return_value.absoluteString.return_value = 'https://example.test/#demo'
            self.assertTrue(hasattr(page.delegate, 'observeValueForKeyPath_ofObject_change_context_'))
            notify = page.delegate.observeValueForKeyPath_ofObject_change_context_
            notify('loading', page.view, {}, None)
            self.assertFalse(preview.loading)
            preview.reload.SetLabel.assert_called_with('Reload')
            self.native.isLoading.return_value = True
            notify('loading', page.view, {}, None)
            self.assertTrue(preview.loading)
            page.delegate.webView_didStartProvisionalNavigation_(page.view, None)
            self.native.isLoading.return_value = False
            notify('loading', page.view, {}, None)
            self.assertTrue(preview.loading)

    def test_mac_partial_observation_failure_disconnects_before_attachment(self):
        with self.mac_backend() as mac:
            add = self.native.addObserver_forKeyPath_options_context_
            add.side_effect = [None, RuntimeError('unavailable')]
            with self.assertRaises(RuntimeError):
                mac.MacPage(self.surface, _preview(), _web_url)
            self.native.removeObserver_forKeyPath_.assert_called_once_with(*add.call_args_list[0].args[:2])
            self.parent.addSubview_.assert_not_called()

    def test_mac_preview_rejects_drag_events_without_reading_the_pasteboard(self):
        with self.mac_backend() as mac:
            page = mac.MacPage(self.surface, _preview(), _web_url)
            self.addCleanup(page.close)
            self.parent.addSubview_.assert_called_once_with(page.view)
            self.native.unregisterDraggedTypes.assert_called_once_with()
            drag = Mock()
            self.assertEqual(page.view.draggingEntered_(drag), 0)
            self.assertEqual(page.view.draggingUpdated_(drag), 0)
            self.assertIsNone(page.view.draggingExited_(drag))
            self.assertIs(page.view.prepareForDragOperation_(drag), False)
            self.assertIs(page.view.performDragOperation_(drag), False)
            drag.draggingPasteboard.assert_not_called()

    def test_mac_refuses_to_attach_if_file_drop_registration_remains(self):
        for types in (('public.file-url',), None):
            with self.subTest(types=types), self.mac_backend() as mac:
                self.native.registeredDraggedTypes.return_value = types
                with self.assertRaises(RuntimeError):
                    mac.MacPage(self.surface, _preview(), _web_url)
                self.parent.addSubview_.assert_not_called()

    def test_mac_refuses_missing_or_mismatched_block_signatures_before_attaching_webkit(self):
        for selector in ('webView_decidePolicyForNavigationAction_decisionHandler_',
                         'webView_decidePolicyForNavigationResponse_decisionHandler_',
                         'webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_'):
            with self.subTest(selector=selector), self.mac_backend() as mac:
                method = getattr(mac.PreviewDelegate, selector)
                block = method.__metadata__()['arguments'][-1]
                for signature in (None, {'retval': {'type': b'v'}, 'arguments': ({'type': b'^v'}, {'type': b'd'})}):
                    block.pop('callable', None)
                    if signature:
                        block['callable'] = signature
                    with self.assertRaisesRegex(RuntimeError, 'signature'):
                        mac.MacPage(self.surface, _preview(), _web_url)
                self.native.setNavigationDelegate_.assert_not_called()
                self.native.setUIDelegate_.assert_not_called()
                self.parent.addSubview_.assert_not_called()

    def test_mac_delegate_checks_navigation_and_response_separately(self):
        # Exercise Python policy callbacks with the same selectors as WKWebView.
        with self.mac_backend() as mac:
            delegate = mac.PreviewDelegate()
            delegate.preview = Mock(closing=False)
            delegate.allowed = _web_url
            action, response = Mock(), Mock()
            for dest, expected in [('https://example.test/', 1), ('file:///unavailable', 0), ('http://user@host/', 0)]:
                action.request.return_value.URL.return_value.absoluteString.return_value = dest
                action.targetFrame.return_value = Mock()
                action.shouldPerformDownload.return_value = False
                response.response.return_value.URL.return_value.absoluteString.return_value = dest
                response.canShowMIMEType.return_value = True
                result = []
                delegate.webView_decidePolicyForNavigationAction_decisionHandler_(None, action, result.append)
                delegate.webView_decidePolicyForNavigationResponse_decisionHandler_(None, response, result.append)
                self.assertEqual(result, [expected, expected])
            action.request.return_value.URL.return_value.absoluteString.return_value = 'https://example.test/'
            action.targetFrame.return_value = None
            response.canShowMIMEType.return_value = False
            result = []
            delegate.webView_decidePolicyForNavigationAction_decisionHandler_(None, action, result.append)
            delegate.webView_decidePolicyForNavigationResponse_decisionHandler_(None, response, result.append)
            self.assertEqual(result, [0, 0])
            delegate.webView_runOpenPanelWithParameters_initiatedByFrame_completionHandler_(None, None, None, result.append)
            self.assertIsNone(result[-1])
