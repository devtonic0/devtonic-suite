"""Run the installed launcher, then exercise its window factory under bundled Python.

This external test is never copied into a package. Only the HTTP peer is simulated.
"""
import argparse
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
TURNS = [('Remember a color.', 'Cobalt.'), ('Which color?', 'You chose cobalt.'),
         ('Wait for Stop.', 'Discard this answer.'), ('Still there?', 'Ready again.'),
         ('New project.', 'Fresh conversation.')]
STOP, NEW_PROJECT = 2, 4


def expected_history(index):
    history = []
    if index != NEW_PROJECT:
        for question, answer in TURNS[:min(index, STOP)]:
            history.extend([('user', question), ('assistant', answer)])
    return [*history, ('user', TURNS[index][0])]


def isolated_environment(home):
    keep = ('SYSTEMROOT', 'WINDIR', 'COMSPEC', 'PATHEXT', 'SYSTEMDRIVE',
            'DISPLAY', 'XAUTHORITY', 'LANG', 'LC_ALL', 'LC_CTYPE')
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), PATH=os.defpath,
               TMPDIR=str(home), TEMP=str(home), TMP=str(home))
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
        self.reply(json.dumps({'object': 'list', 'data': [{'id': MODEL, 'context_length': 128000}]}).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        history = [(m['role'], m['content']) for m in body['messages'] if m['role'] != 'system']
        index = len(self.server.requests)
        self.server.requests.append(history)
        if (index >= len(TURNS) or self.path != '/v1/chat/completions' or history != expected_history(index)
                or body.get('tools') or body.get('model') != MODEL):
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
        response = {'id': f'chatcmpl-{index}', 'model': MODEL, 'created': int(time.time())}
        if body.get('stream'):
            response['object'] = 'chat.completion.chunk'
            frames = []
            for delta, reason in [(message, None), ({}, 'stop')]:
                response['choices'] = [{'index': 0, 'delta': delta, 'finish_reason': reason}]
                frames.append('data: ' + json.dumps(response) + '\n\n')
            self.reply((''.join(frames) + 'data: [DONE]\n\n').encode(), 'text/event-stream')
        else:
            response['object'] = 'chat.completion'
            response['choices'] = [{'index': 0, 'message': message, 'finish_reason': 'stop'}]
            self.reply(json.dumps(response).encode())


def offline(event, args):
    if event == 'socket.getaddrinfo' and args[0] != '127.0.0.1':
        raise OSError('Smoke test forbids external DNS')
    if event == 'socket.connect' and (not isinstance(args[1], tuple) or args[1][0] != '127.0.0.1'):
        raise OSError('Smoke test permits only loopback')
    if event in ('subprocess.Popen', 'os.exec', 'os.system', 'os.posix_spawn'):
        raise OSError('Smoke test forbids external processes')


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
        with (profile / 'config.yaml').open('x', encoding='utf-8') as config:
            config.write(f'model:\n  provider: custom\n  default: {MODEL}\n'
                         f'  base_url: http://127.0.0.1:{server.server_port}/v1\n'
                         '  context_length: 128000\nagent:\n  api_max_retries: 1\n')
        ui = runpy.run_path(str(payload / 'launch.py'))['create_window']()
        ui.root.withdraw()
        try:
            ui.choose(project)
            ui.provider.set('custom')
            ui.model.set(MODEL)
            for index, (question, answer) in enumerate(TURNS):
                if index == NEW_PROJECT:
                    other = home / 'second project'
                    other.mkdir()
                    ui.choose(other)
                    if TURNS[0][1] in ui.transcript.get('1.0', 'end'):
                        raise RuntimeError('Old conversation remained visible in a new project')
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
            print('Installed Tk', ui.root.tk.call('info', 'patchlevel'),
                  'passed in-process history, stop, follow-up and project isolation')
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


def smoke(install):
    payload, command = installed_command(install)
    python = payload / ('python/python.exe' if sys.platform == 'win32' else 'python/bin/python3.14')
    with tempfile.TemporaryDirectory(prefix='suite-smoke-') as tmp:
        home = Path(tmp).resolve()
        env = isolated_environment(home)
        # Exercise the unmodified entry point, not just the interpreter. A second,
        # hidden window drives the very same factory without any production test flag.
        process = subprocess.Popen(command, cwd=home, env=env)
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
