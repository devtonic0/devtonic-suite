"""Drive the real installed system webview. This file is not shipped."""
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import runpy
import sys
import threading


def probe(payload):
    home = Path.cwd().resolve()
    profile = home / 'hermes_home'
    if (Path.home().resolve() != home or Path(os.environ['HERMES_HOME']).resolve() != profile
            or Path(sys.prefix).resolve() != payload / 'python' or not sys.flags.isolated):
        raise RuntimeError('Expected isolated home and installed interpreter')
    helpers = runpy.run_path(str(Path(__file__).with_name('smoke_native.py')))
    sys.addaudithook(helpers['offline'])
    runpy.run_path(str(payload / 'launch.py'))['prepare']()
    import wx
    import wx.html2 as html
    from devtonic_suite.desktop import Desktop

    project = home / 'sample project'
    project.mkdir()
    (project / 'hello.py').write_text('greeting = "Hello"\n', encoding='utf-8')
    script = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
    with ThreadingHTTPServer(('127.0.0.1', 0), helpers['Loopback']) as server:
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with (profile / 'config.yaml').open('x', encoding='utf-8') as config:
            config.write(f"model:\n  provider: custom\n  default: {helpers['MODEL']}\n"
                         f'  base_url: http://127.0.0.1:{server.server_port}/v1\n'
                         '  context_length: 128000\nagent:\n  api_max_retries: 1\n')
        app = wx.App(False)
        window = Desktop(payload, project=project)
        if not window.state['agent']:
            raise RuntimeError('Missing installed Agent provenance')
        results = []

        def on_title(event):
            title = event.GetString()
            if title.startswith('probe:'):
                print(title, flush=True)
                results.append(title)
                if title.startswith(('probe: passed', 'probe: failed')):
                    wx.CallAfter(window.frame.Close, True)

        def start():
            if window.ready:
                window.view.RunScriptAsync(script)
            elif not window.closed:
                wx.CallLater(80, start)

        window.view.Bind(html.EVT_WEBVIEW_TITLE_CHANGED, on_title)
        timeout = wx.CallLater(80000, window.frame.Close, True)
        wx.CallLater(80, start)
        app.MainLoop()
        timeout.Stop()
        server.shutdown()
        if not results or results[-1] != 'probe: passed' or server.requests != [helpers['expected_history'](0)]:
            raise RuntimeError(f'Installed webview failed: {results[-3:]} ({len(server.requests)} requests)')
        if 'Check the installed build' not in (project / 'devtonic-progress.json').read_text(encoding='utf-8'):
            raise RuntimeError('Progress failed to persist')
        print('Installed webview passed: split dock, themes, CodeMirror, Usage, Progress, Agent, independent chats.')


if __name__ == '__main__':
    probe(Path(sys.argv[1]).resolve(strict=True))
