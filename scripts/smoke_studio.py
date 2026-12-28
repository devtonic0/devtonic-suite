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
    os.environ.update(OPENAI_API_KEY='fixture-only', HERMES_DATA_DIR_SUFFIX='-other')
    runpy.run_path(str(payload / 'launch.py'))['prepare']()
    import wx
    import wx.html2 as html
    from devtonic_suite.desktop import Desktop
    from devtonic_suite import home as suite_home
    if 'OPENAI_API_KEY' in os.environ or Path(os.environ['HERMES_HOME']) != home / '.devtonic':
        raise RuntimeError('Inherited another account')

    project = home / 'sample project'
    project.mkdir()
    (project / 'hello.py').write_text('greeting = "Hello"\n', encoding='utf-8')
    script = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
    with ThreadingHTTPServer(('127.0.0.1', 0), helpers['Loopback']) as server:
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        endpoint = f'http://127.0.0.1:{server.server_port}/v1'
        script = script.replace('LOCAL_TEST_ENDPOINT', endpoint)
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
        from agent.credential_sources import adopt_external_logins_enabled
        from hermes_cli.auth import _global_auth_file_path
        if adopt_external_logins_enabled() or _global_auth_file_path() is not None or any(profile.iterdir()):
            raise RuntimeError('Unexpected external credential fallback')
        if suite_home.settings() != (True, 'custom', helpers['MODEL'], endpoint):
            raise RuntimeError('Setup did not persist the selected local model')
        from devtonic_suite.usage import read_usage, usage_path
        totals = read_usage(usage_path()).report(7).total
        if totals.buckets != (17, 4, 0, 0) or totals.calls != 1:
            raise RuntimeError(f'Unexpected installed usage counters: {totals.buckets}, {totals.calls}')
        print('Installed webview passed: private setup, model lists, editor, Usage, Progress, Agent and chats.')


if __name__ == '__main__':
    probe(Path(sys.argv[1]).resolve(strict=True))
