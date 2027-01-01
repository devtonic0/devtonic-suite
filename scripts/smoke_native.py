"""Run the installed launcher, then exercise its window factory under bundled Python.

This external test is never copied into a package. Only the HTTP peer is simulated.
"""
import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import threading
import time
import runpy


MODEL = 'suite-loopback'
OTHER_MODEL = 'suite-loopback-other'
TURNS = [('Remember a color.', 'Cobalt.'), ('Remember a number.', 'Seven.'),
         ('Which color?', 'You chose cobalt.'), ('Which number?', 'You chose seven.'),
         ('Wait for Stop.', 'Discard this answer.'), ('Still there?', 'Ready again.'),
         ('New project.', 'Fresh conversation.')]
SECOND_CHAT = (1, 3)
STOP, NEW_PROJECT = 4, 6


def expected_history(index):
    history = []
    if index != NEW_PROJECT:
        for previous, (question, answer) in enumerate(TURNS[:min(index, STOP)]):
            if (previous in SECOND_CHAT) == (index in SECOND_CHAT):
                history.extend([('user', question), ('assistant', answer)])
    return [*history, ('user', TURNS[index][0])]


def isolated_environment(home):
    keep = ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'SYSTEMDRIVE',
            'DISPLAY', 'XAUTHORITY', 'LANG', 'LC_ALL', 'LC_CTYPE')
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), PATH=os.defpath,
               TMPDIR=str(home), TEMP=str(home), TMP=str(home))
    if sys.platform == 'linux':
        # No XDG portal or D-Bus autolaunch inside the disposable profile.
        env.update(DBUS_SESSION_BUS_ADDRESS='disabled:', GTK_USE_PORTAL='0', XDG_RUNTIME_DIR=str(home))
    if sys.platform == 'win32':
        system = Path(env['SYSTEMROOT'])
        env['PATH'] = os.pathsep.join([str(system / 'System32'), str(system)])
    for key in ('HERMES_HOME', 'APPDATA', 'LOCALAPPDATA', 'XDG_CONFIG_HOME',
                'XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME'):
        path = home / key.lower()
        path.mkdir()
        env[key] = str(path)
    return env


class Loopback(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Never log requests, headers or prompts.

    def reply(self, data, kind='application/json'):
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        models = [{'id': model, 'context_length': 128000} for model in (MODEL, OTHER_MODEL)]
        self.reply(json.dumps({'object': 'list', 'data': models}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        history = [(m['role'], m['content']) for m in body['messages'] if m['role'] != 'system']
        index = len(self.server.requests)
        self.server.requests.append(history)
        expected_model = OTHER_MODEL if index in SECOND_CHAT else MODEL
        if (index >= len(TURNS) or self.path != '/v1/chat/completions' or history != expected_history(index)
                or body.get('tools') or body.get('model') != expected_model):
            self.send_error(400, 'Unexpected route or conversation')
            return
        if index == STOP:
            self.server.waiting.set()
            if not self.server.release.wait(15):
                self.send_error(408, 'Stop not received')
                return
        try:
            self.complete(index, body)
        except (BrokenPipeError, ConnectionResetError):
            if index != STOP:
                raise

    def complete(self, index, body):
        message = {'role': 'assistant', 'content': TURNS[index][1]}
        response = {'id': f'chatcmpl-{index}', 'model': body['model'], 'created': int(time.time())}
        usage = {'prompt_tokens': 17, 'completion_tokens': 4, 'total_tokens': 21}
        if body.get('stream'):
            response['object'] = 'chat.completion.chunk'
            frames = []
            for delta, reason in [(message, None), ({}, 'stop')]:
                response['choices'] = [{'index': 0, 'delta': delta, 'finish_reason': reason}]
                frames.append('data: ' + json.dumps(response) + '\n\n')
            frames.append('data: ' + json.dumps({**response, 'choices': [], 'usage': usage}) + '\n\n')
            self.reply((''.join(frames) + 'data: [DONE]\n\n').encode(), 'text/event-stream')
        else:
            response['object'] = 'chat.completion'
            response['usage'] = usage
            response['choices'] = [{'index': 0, 'message': message, 'finish_reason': 'stop'}]
            self.reply(json.dumps(response).encode())


def offline(event, args):
    if event == 'socket.getaddrinfo' and args[0] != '127.0.0.1':
        raise OSError('Smoke test forbids external DNS')
    if event == 'socket.connect' and (not isinstance(args[1], tuple) or args[1][0] != '127.0.0.1'):
        raise OSError('Smoke test permits only loopback')
    if event in ('subprocess.Popen', 'os.exec', 'os.system', 'os.posix_spawn'):
        raise OSError('Smoke test forbids external processes')


def check_workspace(ui, project, pump):
    def wait_for(condition):
        deadline = time.monotonic() + 10
        while not condition():
            if time.monotonic() > deadline:
                raise RuntimeError('Installed panel did not finish its operation')
            pump(ui.root)
            time.sleep(.01)

    ui.profile_button.invoke()
    ui.activity.window.withdraw()
    wait_for(lambda: not ui.activity.job.busy)
    if (ui.provider.get(), ui.model.get()) != ('custom', MODEL):
        raise RuntimeError('Could not load model IDs from the disposable Agent profile')
    if ui.activity.revision != json.loads((Path(sys.prefix).parent / 'build.json').read_text())['agent']:
        raise RuntimeError('Agent activity does not identify the installed runtime')
    ui.close_activity()
    (project / 'example.txt').write_text('first line\nsuite marker\n', encoding='utf-8')
    ui.show_palette()
    ui.palette.window.withdraw()
    ui.palette.query.set('project search')
    ui.palette.choose()
    ed = ui.editor
    ed.search.query.set('suite marker')
    ed.search.go_button.invoke()
    wait_for(lambda: not ed.busy and not ed.search.job.busy)
    ed.search.open_button.invoke()
    wait_for(lambda: not ed.busy)
    if not ed.docked or ed.text.index('insert') != '2.0' or not ed.text.tag_ranges('match'):
        raise RuntimeError('Installed project search did not open and highlight the saved match')
    ed.text.insert('end', 'unsaved example')
    ui.focus_chat()
    ui.show_files()
    if ui.editor is not ed or not ed.dirty or 'unsaved example' not in ed.text.get('1.0', 'end'):
        raise RuntimeError('Switching panes lost an unsaved edit')
    ed.save_button.invoke()
    wait_for(lambda: not ed.busy)
    if ed.dirty or not (project / 'example.txt').read_text().endswith('unsaved example'):
        raise RuntimeError('Installed editor failed to save the disposable document')
    ui.focus_chat()


def probe(payload):
    home = Path.cwd().resolve()
    profile = home / 'hermes_home'
    if (Path.home().resolve() != home or Path(os.environ['HERMES_HOME']).resolve() != profile
            or Path(sys.prefix).resolve() != payload / 'python'):
        raise RuntimeError('Expected isolated home and installed interpreter')
    sys.addaudithook(offline)
    pump = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'tests/tk_events.py'))['pump']
    project = home / 'disposable project'
    project.mkdir()
    with ThreadingHTTPServer(('127.0.0.1', 0), Loopback) as server:
        server.requests = []
        server.waiting, server.release = threading.Event(), threading.Event()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        launcher = runpy.run_path(str(payload / 'launch.py'))
        launcher['prepare']()
        from devtonic_suite import home as suite_home
        suite_home.save('custom', MODEL, f'http://127.0.0.1:{server.server_port}/v1')
        ui = launcher['create_window']()
        ui.root.withdraw()
        try:
            if sys.platform == 'linux' and ui.root.winfo_class() != 'Devtonic-suite':
                raise RuntimeError('Classic does not match the Suite desktop launcher')
            if Path(os.environ['HERMES_HOME']) != home / '.devtonic' or any(profile.iterdir()):
                raise RuntimeError('Classic did not isolate the Suite home')
            ui.choose(project)
            check_workspace(ui, project, pump)
            for index, (question, answer) in enumerate(TURNS):
                if index == SECOND_CHAT[0]:
                    ui.new_chat()
                    if len(ui.chats) != 2 or TURNS[0][1] in ui.transcript.get('1.0', 'end'):
                        raise RuntimeError('New chat did not start with a clean context')
                    ui.model.set(OTHER_MODEL)
                elif index == NEW_PROJECT:
                    other = home / 'second project'
                    other.mkdir()
                    ui.choose(other)
                    if TURNS[0][1] in ui.transcript.get('1.0', 'end'):
                        raise RuntimeError('Old conversation remained visible in a new project')
                else:
                    ui.select_chat(1 if index in SECOND_CHAT else 0)
                ui.input.insert('1.0', question)
                ui.submit.invoke()
                deadline = time.monotonic() + 60
                if index == STOP:
                    while ui.workspace.busy and not server.waiting.is_set() and time.monotonic() < deadline:
                        pump(ui.root)
                        time.sleep(.02)
                    if not server.waiting.is_set():
                        raise RuntimeError('Stop probe did not reach the loopback provider')
                    ui.stop_button.invoke()
                    server.release.set()
                while ui.workspace.busy and time.monotonic() < deadline:
                    pump(ui.root)
                    time.sleep(.02)
                transcript = ui.transcript.get('1.0', 'end')
                expected = 'Suite\nTurn stopped.\n' if index == STOP else f'Agent\n{answer}\n'
                if ui.workspace.busy or expected not in transcript or TURNS[STOP][1] in transcript:
                    raise RuntimeError(f'Installed GUI turn failed ({len(server.requests)} HTTP requests)')
                if 'HERMES_SESSION_ID' in os.environ:
                    raise RuntimeError('Agent modified the host session identity')
            if len(server.requests) != len(TURNS):
                raise RuntimeError('Unexpected number of chat requests')
            for module in ('devtonic_suite.app', 'devtonic.session', 'run_agent', 'openai', '_tkinter'):
                if not Path(sys.modules[module].__file__).resolve().is_relative_to(payload):
                    raise RuntimeError(f'Non-bundled module: {module}')
            learning = home / 'learning fixture'
            learning.mkdir()
            check = runpy.run_path(str(Path(__file__).with_name('smoke_learning.py')))['check_learning']
            check(learning, Loopback, MODEL)
            print('Installed Skills & Tools passed: create, recall, worker update and isolation')
            print('Installed Tk', ui.root.tk.call('info', 'patchlevel'),
                  'passed profile, Agent revision, docked search/save, interleaved two-model chats,',
                  'in-process history, stop, follow-up and project isolation')
        finally:
            server.release.set()
            server.shutdown()
            if not ui.workspace.busy:
                ui.close()
            else:
                ui.root.destroy()


def installed_command(install):
    if sys.platform == 'linux':
        payload = install / 'opt/devtonic-suite'
        launcher = install / 'usr/bin/devtonic-suite'
        if launcher.resolve(strict=True) != payload / 'devtonic-suite':
            raise RuntimeError('Broken desktop launcher')
        return payload, [launcher]
    if sys.platform == 'darwin':
        contents = install / 'Contents'
        info = plistlib.loads((contents / 'Info.plist').read_bytes())
        return contents / 'Resources', [contents / 'MacOS' / info['CFBundleExecutable']]
    return install, [install / 'python/pythonw.exe', '-I', '-B', install / 'launch.py']


@contextmanager
def disposable_home(prefix):
    # WebKit/WebView2 helpers may still be releasing files when the last
    # window exits. Retry cleanup only, never a failing application check.
    directory = tempfile.TemporaryDirectory(prefix=prefix)
    try:
        yield Path(directory.name).resolve()
    finally:
        deadline = time.monotonic() + 10
        while True:
            try:
                directory.cleanup()
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.2)


def smoke(install):
    payload, command = installed_command(install)
    python = payload / ('python/python.exe' if sys.platform == 'win32' else 'python/bin/python3.14')
    # The WebView2 preview can require a private helper. Exercise it separately
    # rather than loosening the offline workspace probe's no-process policy.
    with disposable_home('suite-browser-') as browser_home:
        subprocess.run([python, '-I', '-B', Path(__file__).resolve().with_name('smoke_browser.py'), payload],
                       cwd=browser_home, env=isolated_environment(browser_home), timeout=65, check=True)
    with disposable_home('suite-studio-') as home:
        subprocess.run([python, '-I', '-B', Path(__file__).resolve().with_name('smoke_studio.py'), payload],
                       cwd=home, env=isolated_environment(home), timeout=110, check=True)
    with disposable_home('suite-smoke-') as home, disposable_home('suite-launch-') as launch_home:
        env = isolated_environment(home)
        # Exercise the unmodified entry point and the Classic fallback separately.
        # Use the same persisted opt-out as a user, not a special launcher mode.
        cache = launch_home / '.devtonic' / 'updates'
        cache.mkdir(mode=0o700, parents=True)
        (cache / 'automatic').write_text('off\n', encoding='utf-8')
        process = subprocess.Popen(command, cwd=launch_home, env=isolated_environment(launch_home))
        try:
            subprocess.run([python, '-I', '-B', Path(__file__).resolve(), '--probe', payload],
                           cwd=home, env=env, timeout=150, check=True)
            if process.poll() is not None:
                raise RuntimeError(f'Installed launcher exited early: {process.returncode}')
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=15)
    print('Installed launcher passed:', command[0])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--install', type=Path, help='Linux install root, installed .app or Windows app directory')
    group.add_argument('--probe', type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.install:
        smoke(args.install.resolve(strict=True))
    else:
        probe(args.probe.resolve(strict=True))
