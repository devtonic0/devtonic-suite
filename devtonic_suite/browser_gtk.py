"""Private WebKitGTK child for wxPython builds missing WebView.NewConfiguration."""
import ctypes as c

from .window_chrome import _function


_P, _I, _S = c.c_void_p, c.c_int, c.c_char_p


class GtkPage:
    """A dedicated ephemeral WebContext. Never share the workspace's content manager."""

    def __init__(self, surface, preview, allowed):
        self.lib = lib = c.CDLL('libwebkit2gtk-4.1.so.0')
        self._handlers = []
        self._awaiting_start = False
        self._destroy = _function(lib, 'gtk_widget_destroy', None, _P)
        self._disconnect = _function(lib, 'g_signal_handler_disconnect', None, _P, c.c_ulong)
        self._connect = _function(lib, 'g_signal_connect_data', c.c_ulong, _P, _S, _P, _P, _P, _I)
        self._unref = _function(lib, 'g_object_unref', None, _P)
        self.context = self._api('web_context_new_ephemeral', _P)()
        if not self.context:
            raise RuntimeError('Private WebKit context unavailable')
        self.widget = None
        try:
            self.widget = self._api('web_view_new_with_context', _P, _P)(self.context)
            if not self.widget:
                raise RuntimeError('WebKit view unavailable')
            _function(lib, 'g_object_ref_sink', _P, _P)(self.widget)
            if not self._api('web_view_is_ephemeral', _I, _P)(self.widget):
                raise RuntimeError('Expected an ephemeral browser')
            self._configure(surface, preview, allowed)
        except Exception:
            self.close()
            raise

    def _api(self, name, result, *args):
        return _function(self.lib, 'webkit_' + name, result, *args)

    def _signal(self, widget, name, callback, result, *args, after=False):
        # Disconnect before releasing the CFUNCTYPE references, including on
        # partial initialization. WebKit may retain its context after Stop.
        fn = c.CFUNCTYPE(result, _P, *args, _P)(callback)
        tag = self._connect(widget, name, fn, None, None, int(after))
        if not tag:
            raise RuntimeError('Required WebKit signal unavailable')
        self._handlers.append((widget, tag, fn))

    def _configure(self, surface, preview, allowed):
        view = self.widget
        settings = self._api('web_view_get_settings', _P, _P)(view)
        for option in ('enable_fullscreen', 'enable_developer_extras', 'allow_file_access_from_file_urls',
                       'allow_universal_access_from_file_urls', 'javascript_can_open_windows_automatically'):
            self._api('settings_set_' + option, None, _P, _I)(settings, 0)
        action = self._api('navigation_policy_decision_get_navigation_action', _P, _P)
        request = self._api('navigation_action_get_request', _P, _P)
        uri = self._api('uri_request_get_uri', _S, _P)
        supported = self._api('response_policy_decision_is_mime_type_supported', _I, _P)
        use = self._api('policy_decision_use', None, _P)
        ignore = self._api('policy_decision_ignore', None, _P)
        cancel = self._api('download_cancel', None, _P)
        is_loading = self._api('web_view_is_loading', _I, _P)
        history = self._api('web_view_get_back_forward_list', _P, _P)(view)
        if not history:
            raise RuntimeError('WebKit history unavailable')

        def decide(widget, decision, kind, data):
            # WebKitPolicyDecisionType: navigation, new window, response.
            ok = False
            try:
                if kind == 0:
                    target = uri(request(action(decision))) or b''
                    ok = allowed(target.decode('ascii', 'replace'))
                elif kind == 2:
                    ok = bool(supported(decision))
            finally:
                (use if ok else ignore)(decision)
            if not ok and not preview.closing:
                if kind == 2:
                    preview.finish('Downloads are disabled in previews.')
                elif not preview.loading:
                    preview.status.SetLabel('Only HTTP and HTTPS pages in this tab are allowed.')
            return 1

        def loading(widget, stage, data):
            if preview.closing:
                return
            if stage == 0:
                self._awaiting_start = False
                preview.start()
            elif stage == 2:
                preview.navigated(None)
            elif stage == 3:
                preview.loaded(None)

        def activity(widget, prop, data):
            if preview.closing or preview.view is not self:
                return
            # Back/Forward can publish a URL before load-changed. Fragment
            # jumps can go idle without ever starting a document load.
            if is_loading(widget):
                if not preview.loading:
                    self._awaiting_start = True
                    preview.start()
            elif self._awaiting_start:
                self._awaiting_start = False
                if preview.loading:
                    preview.loaded(None)

        def location(widget, prop, data):
            if not preview.closing and preview.view is self:
                preview.navigated(None)
                if not preview.loading:
                    preview.system.Enable(allowed(self.GetCurrentURL()))

        def history_changed(items, added, removed, data):
            if not preview.closing and preview.view is self:
                preview.back.Enable(self.CanGoBack())
                preview.forward.Enable(self.CanGoForward())

        def failed(widget, stage, url, error, data):
            # GError.code follows the domain. A cancelled navigation can belong
            # to a page the user has already replaced with another address.
            if not preview.closing and preview.loading and error[1] != 302:
                preview.finish('Could not load this page. Check the address and connection.')
            return 1

        def download(context, job, data):
            cancel(job)
            if not preview.closing:
                preview.finish('Downloads are disabled in previews.')

        def deny(name):
            reject = self._api(name, None, _P)

            def stop(widget, item, data):
                reject(item)
                return 1
            return stop

        self._signal(view, b'decide-policy', decide, _I, _P, _I)
        self._signal(view, b'load-changed', loading, None, _I)
        self._signal(view, b'load-failed', failed, _I, _I, _S, c.POINTER(_I))
        self._signal(view, b'notify::is-loading', activity, None, _P)
        # replaceState can change just the URI, pushState just the list.
        self._signal(view, b'notify::uri', location, None, _P)
        self._signal(history, b'changed', history_changed, None, _P, _P)
        self._signal(self.context, b'download-started', download, None, _P)
        self._signal(view, b'run-file-chooser', deny('file_chooser_request_cancel'), _I, _P)
        self._signal(view, b'permission-request', deny('permission_request_deny'), _I, _P)
        self._signal(view, b'authenticate', deny('authentication_request_cancel'), _I, _P)
        self._signal(view, b'context-menu', lambda *_: 1, _I, _P, _P, _P)
        self._signal(view, b'script-dialog', lambda *_: 1, _I, _P)
        _function(self.lib, 'gtk_drag_dest_unset', None, _P)(view)
        # Scope the window's GTK palette to the preview's native controls.
        _function(self.lib, 'gtk_widget_set_name', None, _P, _S)(int(preview.panel.GetGtkWidget()), b'suite-preview')
        # wx's GTK container only knows how to allocate its own wx children.
        # Size this native widget after the container's allocation on X11/Wayland.
        parent = int(surface.GetGtkWidget())
        allocate = _function(self.lib, 'gtk_widget_size_allocate', None, _P, _P)

        def fit(widget, bounds, data):
            allocate(view, (_I * 4)(0, 0, bounds[2], bounds[3]))

        self._signal(parent, b'size-allocate', fit, None, c.POINTER(_I), after=True)
        _function(self.lib, 'gtk_container_add', None, _P, _P)(parent, view)
        _function(self.lib, 'gtk_widget_show', None, _P)(view)

    def LoadURL(self, url):
        self._awaiting_start = True
        self._api('web_view_load_uri', None, _P, _S)(self.widget, url.encode('ascii'))

    def GetCurrentURL(self):
        return (self._api('web_view_get_uri', _S, _P)(self.widget) or b'').decode('ascii', 'replace')

    def GoBack(self):
        self._api('web_view_go_back', None, _P)(self.widget)

    def GoForward(self):
        self._api('web_view_go_forward', None, _P)(self.widget)

    def CanGoBack(self):
        return bool(self._api('web_view_can_go_back', _I, _P)(self.widget))

    def CanGoForward(self):
        return bool(self._api('web_view_can_go_forward', _I, _P)(self.widget))

    def Reload(self):
        self._api('web_view_reload', None, _P)(self.widget)

    def Stop(self):
        self._api('web_view_stop_loading', None, _P)(self.widget)

    def close(self):
        for widget, tag, fn in self._handlers:
            self._disconnect(widget, tag)
        self._handlers.clear()
        if self.widget:
            self.Stop()
            self._destroy(self.widget)
            self._unref(self.widget)
            self.widget = None
        if self.context:
            self._unref(self.context)
            self.context = None
