"""User-initiated Ollama management. Never use the project's PATH or a page-supplied host."""
from contextlib import closing, suppress
import ctypes
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic

from .profile import public_route
from .project import ProjectError


HOST, PORT = '127.0.0.1', 11434
CONTEXT = 65536
GIB = 1024 ** 3
# Pinned local tags only, never a remote catalog, renderer or custom server.
# Approximate GB on disk; conservative GiB of system RAM including 64K context and OS.
MODELS = {
    'qwen3.5:0.8b': ('Qwen 3.5 · 0.8B', 'Lightweight chat', 1.4, 7),
    'llama3.2:1b': ('Llama 3.2 · 1B', 'Fast short answers', 1.4, 9),
    'qwen3.5:2b': ('Qwen 3.5 · 2B', 'Everyday questions', 2.7, 10),
    'qwen3.5:4b': ('Qwen 3.5 · 4B', 'Chat and small edits', 3.4, 13),
    'gemma4:e2b': ('Gemma 4 · E2B', 'Writing and summaries', 4.6, 15),
    'qwen3.5:9b': ('Qwen 3.5 · 9B', 'Reasoning and code', 6.6, 19),
    'qwen3-coder:30b': ('Qwen3 Coder · 30B', 'Coding · 3B active', 18.6, 32),
    'qwen3.5:35b': ('Qwen 3.5 · 35B', 'General reasoning · 3B active', 22.1, 40),
}


def _memory():
    if sys.platform == 'win32':
        kib = ctypes.c_ulonglong()
        if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kib)):
            return kib.value * 1024
    elif sys.platform == 'darwin':
        size = ctypes.c_uint64()
        length = ctypes.c_size_t(ctypes.sizeof(size))
        if ctypes.CDLL(None).sysctlbyname(b'hw.memsize', ctypes.byref(size), ctypes.byref(length), None, 0) == 0:
            return size.value
    else:
        return os.sysconf('SC_PHYS_PAGES') * os.sysconf('SC_PAGE_SIZE')
    return None


def hardware():
    ram = disk = None
    with suppress(OSError, AttributeError, ValueError):
        ram = _memory()
    with suppress(OSError):
        disk = shutil.disk_usage(Path.home()).free
    return ram, disk, os.cpu_count() or 1


def options(ram, disk, threads, installed):
    rows = []
    for mid in dict.fromkeys([*MODELS, *installed]):
        name, use, size, need = MODELS.get(mid, (mid, 'On this computer', 0, 0))
        present = mid in installed
        size = installed[mid] if present else round(size * 1e9)
        blocked = ''
        if not present and disk is not None and disk < size + GIB:
            blocked = 'Low disk space'
        elif need and ram is not None and ram < need * GIB:
            blocked = f'Needs about {need} GiB RAM'
        rows.append(dict(id=mid, name=name, use=use, size=size, ram=need, installed=present,
                         blocked=blocked, suggested=False))
    # Prefer an efficient coding model on larger machines; avoid dense large
    # models on small CPUs. Never add GPU memory to potentially shared RAM.
    if ram and disk is not None:
        for mid in ('qwen3-coder:30b', 'qwen3.5:9b', 'qwen3.5:4b', 'qwen3.5:2b', 'qwen3.5:0.8b'):
            item = next(row for row in rows if row['id'] == mid)
            if not item['blocked'] and (threads >= 8 or item['ram'] <= 13):
                item['suggested'] = True
                break
    return sorted(rows, key=lambda row: (not row['suggested'], not row['installed'], bool(row['blocked'])))


def _tag(mid):
    return (isinstance(mid, str) and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)?', mid))
            and 'cloud' not in mid.lower() and not mid.lower().endswith(':online') and bool(public_route('custom', mid)))


def valid_request(name, args):
    if name in ('local.list', 'local.start', 'local.status'):
        return not args
    if name == 'local.cancel':
        return args.keys() == {'job'} and type(args['job']) is int and args['job'] > 0
    if name in ('local.run', 'local.pull') and args.keys() == {'model'} and _tag(args['model']):
        return name == 'local.run' or args['model'] in MODELS
    return False


def installed(data):
    if not isinstance(data.get('models'), list):
        raise ValueError
    return {row['name']: row['size'] for row in data['models'][:512]
            if isinstance(row, dict) and _tag(row.get('name')) and not row.get('remote_host')
            and not row.get('remote_model') and type(row.get('size')) is int and 0 < row['size'] < 2**53}


def check_model(data):
    if data.get('remote_model') or data.get('remote_host') or 'completion' not in data.get('capabilities', ['completion']):
        raise ProjectError('Choose a local chat model, not a cloud or embedding model.')
    # The embedded Agent rejects short context windows even for a first turn.
    info = data.get('model_info', {})
    limit = info.get(str(info.get('general.architecture')) + '.context_length')
    if limit is None:
        limit = next((v for k, v in info.items() if k.endswith('.context_length') and 'vision' not in k), None)
    override = re.search(r'(?m)^num_ctx\s+(\d+)', data.get('parameters', ''))
    if (type(limit) is int and limit < 64000) or (override and int(override[1]) < 64000):
        raise ProjectError('Devtonic Agent needs 64K context. Choose another model or increase num_ctx in Ollama.')


def executable():
    if sys.platform == 'win32':
        paths = [Path.home() / 'AppData/Local/Programs/Ollama/ollama.exe', Path('C:/Program Files/Ollama/ollama.exe')]
    elif sys.platform == 'darwin':
        paths = [Path('/Applications/Ollama.app/Contents/Resources/ollama'), Path('/opt/homebrew/bin/ollama'),
                 Path('/usr/local/bin/ollama')]
    else:
        paths = [Path('/usr/local/bin/ollama'), Path('/usr/bin/ollama'), Path.home() / '.local/bin/ollama']
    for path in paths:
        if path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def server_env():
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        'HOME', 'USERPROFILE', 'USER', 'LOCALAPPDATA', 'APPDATA', 'SYSTEMROOT', 'WINDIR', 'TEMP', 'TMP', 'LANG'}}
    env.update(OLLAMA_HOST=f'{HOST}:{PORT}', OLLAMA_NO_CLOUD='1', OLLAMA_CONTEXT_LENGTH=str(CONTEXT),
               OLLAMA_NUM_PARALLEL='1', PATH=os.defpath)
    return env


def exchange(path, body=None, *, progress=None, job=None):
    # No proxy, redirects, credentials or renderer-specified URL. Bound both
    # ordinary JSON and individual lines in the streaming download response.
    timeout = 2 if body is None else 180 if path == '/api/generate' else 45
    with closing(http.client.HTTPConnection(HOST, PORT, timeout=timeout)) as conn:
        conn.connect()
        if job:
            job.attach(conn.sock)
        try:
            if body is None:
                conn.request('GET', path)
            else:
                conn.request('POST', path, json.dumps(body), {'Content-Type': 'application/json'})
            response = conn.getresponse()
            if response.status != 200:
                raise ValueError
            if progress is not None:
                for _ in range(200000):
                    line = response.readline(16385)
                    if not line or len(line) > 16384:
                        break
                    event = json.loads(line)
                    if not isinstance(event, dict) or event.get('error'):
                        break
                    if event.get('status') == 'success':
                        return event
                    progress(event)
                raise ValueError
            raw = response.read(4_194_305)
            if len(raw) > 4_194_304:
                raise ValueError
            data = json.loads(raw)
            if not isinstance(data, dict) or data.get('error'):
                raise ValueError
            return data
        finally:
            if job:
                job.attach(None)


class Library:
    """A single cancellable operation per desktop window. Polling never performs I/O."""
    def __init__(self):
        self.lock = Lock()
        self.stop = Event()
        self.sock = None
        self.state = dict(job=0, busy=False, phase='idle')

    def status(self):
        with self.lock:
            return self.state.copy()

    def list(self):
        ram, disk, threads = hardware()
        try:
            models = installed(exchange('/api/tags'))
        except (OSError, http.client.HTTPException, ValueError):
            models = None
        return dict(ram=ram, disk=disk, threads=threads, online=models is not None,
                    available=bool(executable()), models=options(ram, disk, threads, models or {}), job=self.status())

    def attach(self, sock):
        with self.lock:
            if sock is not None and self.stop.is_set():
                raise InterruptedError
            self.sock = sock

    def cancel(self, job=None):
        with self.lock:
            if not self.state['busy'] or (job is not None and job != self.state['job']):
                return False
            self.stop.set()
            if self.sock is not None:
                with suppress(OSError):
                    self.sock.shutdown(socket.SHUT_RDWR)
            return True

    def begin(self, action, model, confirm):
        if not valid_request('local.' + action, {'model': model} if action != 'start' else {}):
            raise ProjectError('Choose a local model from the library.')
        if self.status()['busy']:
            raise ProjectError('Another model operation is in progress.')
        if action == 'start':
            if not executable():
                raise ProjectError('Install Ollama, then refresh the library.')
            if not confirm('Start the installed Ollama service on 127.0.0.1:11434? It stays running after Suite closes.'):
                return False
        elif action == 'pull':
            size = MODELS[model][2]
            if not confirm(f'Download {model} from Ollama (about {size:g} GB) and load it locally?\n\n'
                           'The model will be stored in Ollama’s shared library. No conversation will be sent.'):
                return False
        with self.lock:
            if self.state['busy']:
                raise ProjectError('Another model operation is in progress.')
            self.stop.clear()
            self.state = dict(job=self.state['job'] + 1, busy=True, phase='starting' if action == 'start' else 'checking',
                              model=model, completed=0, total=0, error='')
            state = self.state.copy()
        Thread(target=self._run, args=(action, model), daemon=True, name='ollama-model').start()
        return state

    def _start(self):
        try:
            installed(exchange('/api/tags', job=self))
            return
        except ConnectionRefusedError:
            pass
        binary = executable()
        if not binary or self.stop.is_set():
            raise OSError
        process = subprocess.Popen([str(binary), 'serve'], env=server_env(), cwd=binary.parent,
                                   close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        Thread(target=process.wait, daemon=True).start()
        deadline = monotonic() + 15
        while monotonic() < deadline and not self.stop.wait(.25):
            try:
                installed(exchange('/api/tags', job=self))
                return
            except ConnectionRefusedError:
                if process.poll() is not None:
                    break
        raise OSError

    def _progress(self, event):
        total, done = event.get('total'), event.get('completed', 0)
        if self.stop.is_set():
            raise InterruptedError
        if type(total) is int and type(done) is int and 0 <= done <= total < 2**53:
            with self.lock:
                self.state.update(total=total, completed=done)

    def _load(self, action, mid):
        models = installed(exchange('/api/tags', job=self))
        if mid not in models:
            if action != 'pull':
                raise ProjectError('Model not installed. Refresh the library to choose a download.')
            item = next(row for row in options(*hardware(), models) if row['id'] == mid)
            if item['blocked']:
                raise ProjectError(item['blocked'])
            with self.lock:
                self.state.update(phase='downloading')
            exchange('/api/pull', {'model': mid, 'stream': True}, job=self, progress=self._progress)
            if self.stop.is_set() or mid not in installed(exchange('/api/tags', job=self)):
                raise ValueError
        with self.lock:
            self.state.update(phase='loading')
        check_model(exchange('/api/show', {'model': mid}, job=self))
        answer = exchange('/api/generate', {'model': mid, 'stream': False, 'keep_alive': '15m',
                                            'options': {'num_ctx': CONTEXT}}, job=self)
        if answer.get('done') is not True:
            raise ValueError
        running = exchange('/api/ps', job=self)['models']
        if not any(row.get('name') == mid and row.get('context_length', 0) >= 64000 for row in running):
            raise ProjectError('Could not verify a 64K context. Update Ollama or increase its context length.')

    def _run(self, action, mid):
        error = ''
        try:
            if action == 'start':
                self._start()
            else:
                self._load(action, mid)
        except ProjectError as exc:
            error = str(exc)
        except Exception:
            error = {'downloading': 'Download failed. Check your connection and disk, then retry to resume.',
                     'loading': 'Load failed. Check available memory, update Ollama or try a smaller model.'}.get(
                         self.state['phase'], 'Cannot reach Ollama. Start it on 127.0.0.1:11434 and try again.')
        with self.lock:
            self.state.update(busy=False, error='' if self.stop.is_set() else error,
                              phase='cancelled' if self.stop.is_set() else 'error' if error else 'ready')
