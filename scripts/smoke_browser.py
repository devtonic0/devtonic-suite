"""Drive the installed Browser dock and an unprivileged loopback page, never a live profile."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
from queue import Queue
import runpy
import sys
from threading import Event, Thread


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/advance':
            # Hold the same-document route change until the original page
            # finished loading. A late load event must not mask stale controls.
            self.send_response(204 if self.server.advance.wait(12) else 408)
            self.end_headers()
            return
        if self.path.startswith('/seen/'):
            self.server.reports.put(self.path)
            self.send_response(204)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(b'''<!doctype html><style>body{background:#e7f5ef;color:#184032;font:18px system-ui;padding:25px}</style>
            <h1>Local preview</h1><p>Running inside the Browser tab.</p>
            <script>
            const shared = !!(window.suite || window.opener || window.startStudio || window.receiveStudio ||
                             window.webkit?.messageHandlers?.suite || window !== top);
            const wasHere = localStorage.getItem('visited') !== null;
            localStorage.setItem('visited', 'yes');
            function report() {
              if (innerWidth > 80 && innerHeight > 50) fetch(`/seen/${shared}/${wasHere}${location.pathname}`);
              else setTimeout(report, 60);
            }
            report();
            if (location.search === '?spa=1') {
              fetch('/advance').then(r => { if (r.ok) history.pushState(null, '', '/inside'); });
            }
            </script>''')


def helper_visible(browser):
    # wx.GetTopLevelWindows cannot see another process's WebView2 helper.
    if browser.process is None:
        return browser.window is not None
    import ctypes as c
    from ctypes import wintypes as w
    from devtonic_suite.window_chrome import _function

    user = c.WinDLL('user32')
    parent = browser.slot.GetHandle()
    child = _function(user, 'GetWindow', w.HWND, w.HWND, w.UINT)(parent, 5)  # GW_CHILD
    pid = w.DWORD()
    return (child and _function(user, 'IsWindowVisible', w.BOOL, w.HWND)(child)
            and _function(user, 'GetWindowThreadProcessId', w.DWORD, w.HWND, c.POINTER(w.DWORD))(child, c.byref(pid))
            and pid.value == browser.process.pid)


def probe(payload):
    home = Path.cwd().resolve()
    if (Path.home().resolve() != home or Path(os.environ['HERMES_HOME']).resolve() != home / 'hermes_home'
            or Path(sys.prefix).resolve() != payload / 'python' or not sys.flags.isolated):
        raise RuntimeError('Expected disposable home and installed interpreter')
    runpy.run_path(str(payload / 'launch.py'))['prepare']()
    import wx
    from devtonic_suite.desktop import Desktop
    from devtonic_suite.studio import local_page
    from devtonic_suite.window_chrome import create_app

    app = create_app(wx)
    project = home / 'sample'
    project.mkdir()
    with ThreadingHTTPServer(('127.0.0.1', 0), Fixture) as server:
        server.reports = Queue()
        server.advance = Event()
        Thread(target=server.serve_forever, daemon=True).start()
        desktop = Desktop(payload, project=project)
        browser = desktop.browser
        original_size = desktop.frame.GetClientSize()
        script = desktop.view.RunScriptAsync
        address = f'http://127.0.0.1:{server.server_port}'
        first = address + ('/first' if sys.platform == 'win32' else '/first?spa=1')
        launch = '''(async () => {
          const q = selector => document.querySelector(selector);
          const wait = async selector => {
            while (!q(selector)) await new Promise(done => setTimeout(done, 60));
            return q(selector);
          };
          if (FIRST_RUN) (await wait('.setup-tour[open] [data-action="skip"]:enabled')).click();
          await wait('html:not(:has(.setup-tour[open])) .rail [data-panel="browser"]');
          q('.rail [data-panel="browser"]').click();
          const input = await wait('.studio-browser input');
          Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,'LOOPBACK');
          input.dispatchEvent(new Event('input', {bubbles:true}));
          (await wait('.studio-browser [type="submit"]:enabled')).click();
        })(); void 0'''
        phase = 'startup'
        passed = False

        def maximize():
            nonlocal phase
            phase = 'maximize'
            script('document.querySelector(".browser-preview").closest(".dock-panel").querySelector(".pane-tools button").click();void 0')

        def step():
            nonlocal phase, passed
            if desktop.closed:
                return
            slot = browser.slot
            page = browser.window
            shown = bool(slot and slot.IsShownOnScreen())
            if phase == 'startup' and desktop.ready:
                phase = 'first'
                script(launch.replace('FIRST_RUN', 'true').replace('LOOPBACK', first))
            elif phase in ('first', 'return', 'fresh') and shown and not server.reports.empty():
                prior_visit = 'true' if phase == 'return' else 'false'
                if (server.reports.get_nowait() != f'/seen/false/{prior_visit}/{phase}'
                        or not helper_visible(browser)
                        or slot.GetParent() != desktop.view.GetParent() or slot.IsTopLevel()
                        or slot.GetSize().width >= desktop.frame.GetClientSize().width
                        or any(w.IsShown() and w != desktop.frame for w in wx.GetTopLevelWindows())
                        or not local_page(desktop.view.GetCurrentURL(), desktop.entry)):
                    phase = 'unexpected page context, storage or container'
                    desktop.frame.Close(True)
                    return
                if phase == 'fresh':
                    phase = 'close tab'
                    script('document.querySelector(".browser-preview").closest(".dock-panel").querySelector(".dock-tab-active .dock-tab-close-btn").click();void 0')
                elif phase == 'return':
                    phase = 'end'
                    script('document.querySelector(".browser-preview footer button").click();void 0')
                elif page is not None and page.native:
                    phase = 'initial load'
                else:
                    server.advance.set()
                    maximize()
            elif phase == 'initial load' and not page.loading and page.bar.GetValue() == first:
                phase = 'pushState'
                server.advance.set()
            elif phase == 'pushState' and page.bar.GetValue() == address + '/inside' and page.back.IsEnabled():
                phase = 'back'
                page.view.GoBack()
            elif phase == 'back' and page.bar.GetValue() == first and page.forward.IsEnabled():
                phase = 'forward'
                page.view.GoForward()
            elif phase == 'forward' and page.bar.GetValue() == address + '/inside' and not page.forward.IsEnabled():
                maximize()
            elif phase == 'maximize' and shown and slot.GetSize().width > desktop.frame.GetClientSize().width * .65:
                phase = 'restore width'
                script('document.querySelector(".browser-preview").closest(".dock-panel").querySelector(".pane-tools button").click();void 0')
            elif phase == 'restore width' and shown and slot.GetSize().width < desktop.frame.GetClientSize().width * .6:
                if sys.platform == 'linux':
                    # At this scale the dock minimum is wider than the CSS
                    # viewport. Its visible portion still needs a native child.
                    phase = 'zoom'
                    desktop.frame.SetClientSize(desktop.frame.FromDIP((800, 600)))
                    desktop.view.SetZoomFactor(1.35)
                else:
                    phase = 'restored'
            elif (phase == 'zoom' and shown and browser.box and browser.box[4] < 640
                  and slot.GetSize().width > 60 and slot.GetRect().right < browser.parent.GetClientSize().width):
                phase = 'restored'
                desktop.view.SetZoomFactor(1.0)
                desktop.frame.SetClientSize(original_size)
            elif phase == 'restored' and shown and browser.box:
                phase = 'drag'
                script('document.body.classList.add("dock-dragging");void 0')
            elif phase == 'drag' and slot and not shown:
                phase = 'drop'
                script('document.body.classList.remove("dock-dragging");void 0')
            elif phase == 'drop' and shown:
                phase = 'private review'
                desktop._backdrop(True)
            elif phase == 'private review' and slot and not shown and browser.box is None:
                phase = 'dismiss review'
                desktop._backdrop(False)
            elif phase == 'dismiss review' and shown:
                phase = 'hide'
                script('document.querySelector(\'.rail [data-panel="code"]\').click();void 0')
            elif phase == 'hide' and slot and not shown:
                phase = 'restore'
                script('document.querySelector(\'.rail [data-panel="browser"]\').click();void 0')
            elif phase == 'restore' and shown:
                phase = 'return'
                browser.open(address + '/return')
            elif phase == 'end' and slot is None:
                phase = 'fresh'
                script(launch.replace('FIRST_RUN', 'false').replace('LOOPBACK', address + '/fresh'))
            elif phase == 'close tab' and slot is None:
                passed = True
                desktop.frame.Close(True)
                return
            wx.CallLater(90, step)

        timeout = wx.CallLater(45000, desktop.frame.Close, True)
        wx.CallAfter(step)
        app.MainLoop()
        timeout.Stop()
        server.advance.set()
        server.shutdown()
        if not passed:
            raise RuntimeError('Browser dock smoke did not complete: ' + phase)
        print('Installed Browser: in-pane preview, no bridge, hide/restore, new private session and tab close passed.')


if __name__ == '__main__':
    probe(Path(sys.argv[1]).resolve(strict=True))
