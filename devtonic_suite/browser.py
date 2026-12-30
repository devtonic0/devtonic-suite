"""Intentional web previews, never navigation of the workspace's privileged page."""
from concurrent.futures import Future
from contextlib import suppress
from math import ceil
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from tempfile import TemporaryDirectory, gettempdir
from threading import Lock, Thread
from time import monotonic
from urllib.parse import urlsplit

from .desktop_actions import public_link
from .project import ProjectError
from .window_chrome import create_app


_INVALID = 'Enter an HTTP or HTTPS address without a username or password.'
_UNAVAILABLE = 'An isolated web preview is not available on this system.'
_ACK_TIMEOUT = 10
_PREVIEW_PREFIX = 'suite-preview-'


def _web_url(url):
    if not public_link(url):
        return False
    parts = urlsplit(url)
    return (parts.scheme in ('http', 'https')
            and bool(re.fullmatch(r'(?:[a-zA-Z0-9._-]+|\[[a-fA-F0-9.:]+\])(?::\d+)?', parts.netloc)))


def valid_request(name, args):
    if not isinstance(args, dict):
        return False
    if name == 'browser.close':
        return not args
    if name == 'browser.place' and args.keys() == {'box'}:
        box = args['box']
        return box is None or (isinstance(box, list) and len(box) == 6
                               and all(type(n) is int and 0 <= n <= 65536 for n in box)
                               and box[0] < box[2] <= box[4] and box[1] < box[3] <= box[5])
    return name == 'browser.open' and args.keys() == {'url'} and _web_url(args['url'])


def address(raw):
    url = raw.strip()
    if not re.match('https?://', url, re.I):
        local = re.match(r'(?:localhost|127\.0\.0\.1|\[::1\])(?=[:/?#]|$)', url, re.I)
        if (not local and re.match(r'[a-z][\w+.-]*:', url, re.I)
                and not re.match(r'[\w-]+(?:\.[\w-]+)+:\d+(?:[/?#]|$)', url)):
            return ''
        url = ('http://' if local else 'https://') + url
    return url if _web_url(url) else ''


def _private_view(html, backend):
    config = html.WebView.NewConfiguration(backend)
    if not config.EnablePersistentStorage(False):
        raise ProjectError(_UNAVAILABLE)
    return html.WebView.New(config)


def _block_gtk_files(view, status):
    # File inputs and drag/drop aren't navigations, so wx's URL veto never sees
    # them. Use WebKitGTK's public signal on this widget only, before showing it.
    import ctypes as c
    lib = c.CDLL('libwebkit2gtk-4.1.so.0')
    ptr = c.c_void_p
    widget = ptr(int(view.GetNativeBackend()))
    lib.webkit_file_chooser_request_cancel.argtypes = [ptr]
    lib.webkit_file_chooser_request_cancel.restype = None

    @c.CFUNCTYPE(c.c_int, ptr, ptr, ptr)
    def cancel(widget, request, data):
        lib.webkit_file_chooser_request_cancel(request)
        status.SetLabel('File selection is disabled in previews.')
        return 1

    lib.gtk_drag_dest_unset.argtypes = [ptr]
    lib.gtk_drag_dest_unset.restype = None
    lib.gtk_drag_dest_unset(widget)
    if not lib.g_signal_connect_data(widget, b'run-file-chooser', cancel, None, None, 0):
        raise ProjectError(_UNAVAILABLE)
    return cancel  # Keep the C callback alive for the lifetime of the webview.


class _Preview:
    """The only web content here is the requested site. No local page or message handler."""
    def __init__(self, parent, close, initial, *, disposable=False):
        import wx
        import wx.html2 as html

        self.wx = wx
        self.html = html
        backend = html.WebViewBackendEdge if sys.platform == 'win32' else html.WebViewBackendWebKit
        if not html.WebView.IsBackendAvailable(backend):
            raise ProjectError(_UNAVAILABLE)
        self.closing = False
        self.loading = False
        self.failure = ''
        # A page must never be a subframe of the document that owns the bridge.
        # Older wxPython wheels do not expose the private configuration factory.
        self.disposable = disposable
        if disposable:
            from .browser_windows import child_frame
            parent = child_frame(wx, close)
        self.panel = panel = parent
        self.native = not disposable and not hasattr(html.WebView, 'NewConfiguration')
        self.view = None
        try:
            if self.native:
                if sys.platform == 'linux':
                    from .browser_gtk import GtkPage as Page
                elif sys.platform == 'darwin':
                    from .browser_mac import MacPage as Page
                else:
                    raise ProjectError(_UNAVAILABLE)
                surface = wx.Panel(panel, name='Web content')
                self.view = view = Page(surface, self, _web_url)
            else:
                self.view = view = html.WebView.New(backend) if disposable else _private_view(html, backend)
                surface = view
            bar = wx.BoxSizer(wx.HORIZONTAL)
            gap = panel.FromDIP(4)

            def button(text, action):
                control = wx.Button(panel, label=text, style=wx.BU_EXACTFIT)
                control.SetMinSize((control.GetBestSize().width + gap, panel.FromDIP(30)))
                control.Bind(wx.EVT_BUTTON, lambda event: action())
                bar.Add(control, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, gap)
                return control

            self.back = button('←', view.GoBack)
            self.back.SetToolTip('Back')
            self.forward = button('→', view.GoForward)
            self.forward.SetToolTip('Forward')
            self.reload = button('Reload', self.reload_or_stop)
            self.bar = wx.TextCtrl(panel, style=wx.TE_PROCESS_ENTER)
            self.bar.SetName('Web address')
            self.bar.SetMinSize((panel.FromDIP(30), -1))
            self.bar.SetMaxLength(2048)
            self.bar.Bind(wx.EVT_TEXT_ENTER, lambda event: self.go())
            bar.Add(self.bar, 1, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, gap)
            self.submit = button('Go', self.go)
            self.system = button('↗', self.external)
            self.system.SetToolTip('Open the current page in your default browser')
            self.status = wx.StaticText(panel, label='Loading…', style=wx.ST_ELLIPSIZE_END | wx.ST_NO_AUTORESIZE)
            if not self.native:
                view.Bind(html.EVT_WEBVIEW_NAVIGATING, self.navigating)
                view.Bind(html.EVT_WEBVIEW_NAVIGATED, self.navigated)
                view.Bind(html.EVT_WEBVIEW_LOADED, self.loaded)
                view.Bind(html.EVT_WEBVIEW_ERROR, self.failed)
                view.Bind(html.EVT_WEBVIEW_NEWWINDOW, self.block)
                view.Bind(wx.PyEventBinder(html.wxEVT_WEBVIEW_DOWNLOAD_REQUESTED, 1),
                          lambda event: self.block(event, download=True))
                if not view.Create(panel, url=initial):
                    raise ProjectError(_UNAVAILABLE)
                view.EnableAccessToDevTools(False)
                view.EnableContextMenu(False)
                view.EnableBrowserAcceleratorKeys(False)
                if sys.platform == 'linux':
                    self._chooser = _block_gtk_files(view, self.status)
            layout = wx.BoxSizer(wx.VERTICAL)
            layout.Add(bar, 0, wx.EXPAND | wx.ALL, gap)
            layout.Add(surface, 1, wx.EXPAND)
            layout.Add(self.status, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, gap)
            panel.SetSizer(layout)
            self.back.Disable()
            self.forward.Disable()
            self.system.Disable()
            self.bar.ChangeValue(initial)
            self.start()
            if self.native:
                view.LoadURL(initial)
            elif disposable:
                panel.Show()
        except Exception:
            self.close()
            raise

    def open(self, url):
        if self.closing or not self.panel or self.panel.IsBeingDeleted():
            return False
        self.bar.ChangeValue(url)
        self.start()
        return self.view.LoadURL(url) is not False and not self.closing

    def close(self):
        if self.closing:
            return
        self.closing = True
        if self.view and self.panel and not self.panel.IsBeingDeleted():
            if self.native:
                self.view.close()
            else:
                self.view.Stop()
        if self.disposable and self.panel:
            self.panel.Destroy()

    def go(self):
        url = address(self.bar.GetValue())
        if url:
            self.open(url)
        else:
            self.status.SetLabel(_INVALID)

    def external(self):
        url = self.view.GetCurrentURL()
        if not _web_url(url) or not self.wx.LaunchDefaultBrowser(url):
            self.status.SetLabel('Could not open this page in the system browser.')

    def reload_or_stop(self):
        if self.loading:
            self.finish('Stopped')
            self.view.Stop()
        else:
            self.start()
            self.view.Reload()

    def start(self):
        self.failure = ''
        self.loading = True
        self.reload.SetLabel('Stop')
        self.system.Disable()
        self.status.SetLabel('Loading…')

    def finish(self, message=''):
        self.loading = False
        self.failure = message
        self.reload.SetLabel('Reload')
        self.system.Enable(_web_url(self.view.GetCurrentURL()))
        self.back.Enable(self.view.CanGoBack())
        self.forward.Enable(self.view.CanGoForward())
        self.status.SetLabel(message or 'Ready')

    def block(self, event, *, download=False):
        event.Veto()
        message = 'Pop-ups and downloads are disabled in previews.'
        if download:
            self.finish(message)
        elif not self.loading:
            self.status.SetLabel(message)

    def navigating(self, event):
        if not _web_url(event.GetURL()):
            event.Veto()
            self.status.SetLabel('Only HTTP and HTTPS pages can open here.')
        # GTK does not set IsTargetMainFrame. Read the committed URL from the
        # view, not an untrusted target or a frame's proposed destination.
        elif event.IsTargetMainFrame() or (sys.platform == 'linux' and not event.GetTarget()):
            self.start()

    def navigated(self, event):
        url = self.view.GetCurrentURL()
        if _web_url(url):
            self.bar.ChangeValue(url)

    def loaded(self, event):
        if _web_url(self.view.GetCurrentURL()):
            self.finish(self.failure)

    def failed(self, event):
        # GTK sends ERROR/OTHER on Stop and LOADED for its own error page.
        if self.loading and event.GetInt() != self.html.WEBVIEW_NAV_ERR_USER_CANCELLED:
            self.finish('Could not load this page. Check the address and connection.')

def _environment():
    return {k: v for k, v in os.environ.items() if k.upper() in {
        'PATH', 'LANG', 'DISPLAY', 'WAYLAND_DISPLAY', 'DBUS_SESSION_BUS_ADDRESS', 'XAUTHORITY',
        'XDG_RUNTIME_DIR', 'XDG_CURRENT_DESKTOP', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'TMPDIR',
        'SYSTEMDRIVE', 'PATHEXT', 'COMSPEC',
    }}


def _profile_environment(home):
    return dict(HOME=home, USERPROFILE=home, MESA_SHADER_CACHE_DISABLE='true',
                XDG_CACHE_HOME=home + '/cache', XDG_DATA_HOME=home + '/data',
                XDG_CONFIG_HOME=home + '/config', XDG_STATE_HOME=home + '/state',
                WEBVIEW2_USER_DATA_FOLDER=home + '/WebView2', WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS='--inprivate')


def _directory_id(path):
    info = path.lstat()
    return f'{info.st_dev}:{info.st_ino}'


def _run():
    outer = Path(os.environ['HOME'])
    owner = os.environ.get('SUITE_PREVIEW_PID', '')
    identity = os.environ.pop('SUITE_PREVIEW_ID', '')
    # Only the helper can clean up after losing the owner. Redirect storage
    # before importing wx and recursively clean only the directory we create.
    try:
        with TemporaryDirectory(dir=outer, prefix='profile-', ignore_cleanup_errors=True) as home:
            os.environ.update(_profile_environment(home))
            _serve()
    finally:
        # Linux reparents orphans. Leave live owners in charge; even after a
        # crash only rmdir the original, empty launcher directory, never a tree.
        if (sys.platform == 'linux' and owner.isdecimal() and str(os.getppid()) != owner
                and outer.name.startswith(_PREVIEW_PREFIX) and outer.parent == Path(gettempdir())):
            with suppress(OSError):
                if _directory_id(outer) == identity:
                    outer.rmdir()


def _serve():
    with os.fdopen(0, 'rb', buffering=0, closefd=False) as pipe:
        def read():
            line = pipe.readline(16 + 1 + 2048 + 1)
            command = re.fullmatch(rb'([0-9a-f]{16}) (.+)\n', line)
            if command:
                url = command[2].decode('ascii', 'replace')
                if _web_url(url):
                    return command[1], url

        initial = read()
        if not initial:
            return
        import wx
        app = create_app(wx, 'Suite Browser')
        preview = _Preview(None, lambda: preview.close(), initial[1], disposable=True)

        def accept(tag, url=None):
            # Only the native GUI can acknowledge a command, never the site.
            if preview.closing:
                return
            try:
                if url is not None and not preview.open(url):
                    preview.close()
                elif not preview.closing and os.write(1, tag) != len(tag):
                    preview.close()
            except Exception:
                preview.close()

        def receive():
            try:
                while command := read():
                    wx.CallAfter(accept, *command)
            except OSError:
                pass
            finally:
                wx.CallAfter(preview.close)

        wx.CallAfter(accept, initial[0])
        Thread(target=receive, daemon=True).start()
        app.MainLoop()


def _launch(handle):
    root = Path(__file__).resolve().parent.parent
    script = 'import sys;sys.path.insert(0,sys.argv[1]);from devtonic_suite.browser import _run;_run()'
    # The owner keeps the outer directory so a killed helper cannot strand data.
    profile = TemporaryDirectory(prefix=_PREVIEW_PREFIX, ignore_cleanup_errors=True)
    try:
        env = _environment()
        env.update(_profile_environment(profile.name))
        env.update(SUITE_PREVIEW_PID=str(os.getpid()), SUITE_PREVIEW_ID=_directory_id(Path(profile.name)),
                   SUITE_PREVIEW_SLOT=str(handle))
        process = subprocess.Popen([sys.executable, '-I', '-B', '-c', script, root], cwd=root,
                                   env=env, close_fds=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, bufsize=0,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except BaseException:
        profile.cleanup()
        raise
    return process, profile


def _retire(process, profile):
    def reap():
        # Let the window close on EOF before resorting to a forced exit.
        with suppress(OSError):
            process.stdin.close()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            with suppress(OSError):
                process.kill()
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=2)
        finally:
            with suppress(OSError):
                process.stdout.close()
            if profile is not None:
                profile.cleanup()

    # Interpreter shutdown must not abandon the cleanup when the last frame closes.
    Thread(target=reap, daemon=False).start()


class Browser:
    """Only a native child, beside the privileged workspace, can display a site."""

    def __init__(self, frame):
        self.parent = frame
        self.slot = self.box = None
        self.suspended = False
        self.window = None
        self.process = None
        self._profile = None
        self._pending = None
        self._lock = Lock()

    def suspend(self, active):
        self.suspended = active
        self.place(self.box)

    def place(self, box):
        if not self.slot:
            return
        self.box = box
        if not box or self.suspended:
            self.slot.Hide()
            return
        left, top, right, bottom, width, height = box
        w, h = self.parent.GetClientSize()
        x, y = ceil(left * w / width), ceil(top * h / height)
        dx, dy = right * w // width - x, bottom * h // height - y
        if dx <= 0 or dy <= 0:
            self.slot.Hide()
            return
        self.slot.SetSize(x, y, dx, dy)
        self.slot.Layout()
        self.slot.Show()
        self.slot.Raise()

    def open(self, url):
        """Return a future completed on the GUI thread upon acceptance, not page load."""
        if not _web_url(url):
            raise ProjectError(_INVALID)
        if self._pending is not None:
            raise ProjectError('A preview is already opening. Please try again shortly.')
        import wx
        import wx.html2 as html
        ready = Future()
        if self.process is not None and self.process.poll() is not None:
            self.close()
        try:
            if self.slot is None:
                self.slot = wx.Panel(self.parent, name='Browser preview', size=(1, 1))
                self.slot.Hide()
            if sys.platform == 'win32' and not hasattr(html.WebView, 'NewConfiguration'):
                self._send(url, ready, self.slot.GetHandle())
                return ready
            if self.window is None:
                self.window = _Preview(self.slot, self.close, url)
            elif not self.window.open(url):
                raise ProjectError(_UNAVAILABLE)
        except Exception:
            self.close()
            raise ProjectError(_UNAVAILABLE) from None
        ready.set_result(True)
        return ready

    def _check_exit(self, process):
        # Reap a manually closed preview even if the user never opens another.
        import wx
        if self.process is not process:
            return
        if process.poll() is None:
            wx.CallLater(1000, self._check_exit, process)
        else:
            self.close()

    def _send(self, url, ready, handle):
        import wx
        launching = self.process is None
        deadline = monotonic() + _ACK_TIMEOUT

        def finish(accepted):
            if self._pending is not ready:
                return
            if not accepted or monotonic() >= deadline or self.process.poll() is not None:
                self.close()
                return
            if launching:
                wx.CallLater(1000, self._check_exit, self.process)
            self._pending = None
            ready.set_result(True)

        def exchange(process):
            # Spawn and both pipe operations may block, including on Windows.
            try:
                if process is None:
                    process, profile = _launch(handle)
                    # A close or project change can race a slow launch. Publish
                    # the child atomically with respect to close, never the I/O.
                    with self._lock:
                        current = self._pending is ready
                        if current:
                            self.process, self._profile = process, profile
                    if not current:
                        _retire(process, profile)
                        return
                tag = secrets.token_hex(8).encode('ascii')
                line = tag + b' ' + url.encode('ascii') + b'\n'
                accepted = (self._pending is ready and monotonic() < deadline
                            and process.stdin.write(line) == len(line)
                            and process.stdout.read(len(tag)) == tag)
            except (OSError, ValueError, subprocess.SubprocessError):
                accepted = False
            if self._pending is ready:
                wx.CallAfter(finish, accepted)

        timer = wx.CallLater(_ACK_TIMEOUT * 1000, finish, False)
        ready.add_done_callback(lambda _: timer.Stop())
        self._pending = ready
        try:
            Thread(target=exchange, args=(self.process,), daemon=True).start()
        except RuntimeError:
            self.close()

    def close(self):
        window, self.window = self.window, None
        if window is not None:
            window.close()
        slot, self.slot, self.box = self.slot, None, None
        if slot:
            slot.Hide()
            slot.Destroy()
        with self._lock:
            pending, self._pending = self._pending, None
            process, self.process = self.process, None
            profile, self._profile = self._profile, None
        if process is not None:
            _retire(process, profile)
        if pending is not None:
            pending.set_exception(ProjectError(_UNAVAILABLE))
