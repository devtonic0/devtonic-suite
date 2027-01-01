"""Explicitly approved developer commands, not a shell or a sandbox."""
from contextlib import closing, contextmanager, nullcontext
from datetime import date
import errno
import json
import os
from pathlib import Path
import platform
import re
import select
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from time import monotonic
import tomllib

from .project import MAX_BYTES, ProjectError, _check_stopped, _check_tool_write, _local_stop, _relative, _safe, _version
from .review import check_review_path
from .studio_git import _GitView, _metadata, _objects, _scratch, _stat


TIMEOUT = 120
_WINDOWS = sys.platform == 'win32'
_OUTPUT = 32 * 1024
_QUEUE_CHECK_LIMIT = 1024 * 1024
_PATH = ('/opt/homebrew/bin:' if sys.platform == 'darwin' else '') + '/usr/local/bin:/usr/bin:/bin'
_INVALID = 'Choose a supported developer command. Use desktop Chat for shell scripts, chaining or redirects.'
_RESTORE = 'git restore -- '
_INDEX_LIMIT = 4 * 1024 * 1024  # Same bounded local index as the Git panel.
_INDEX_ERROR = 'Restore requires one unchanged regular file at the exact path in the Git index.'
_DIRECTORY = 'Cannot verify the project directory for this command.'
_WITHHELD = 'Command ran. Output withheld: incomplete or not safe plain text.'
_NPM = {'test', 'run test', 'run test:unit', 'run build', 'run check', 'run lint', 'run typecheck', 'ci'}
# Even --check prints added lines, including lines from protected files.
_GIT_INSPECTIONS = {'status', 'status --short', 'status -sb', 'status --porcelain',
                    'diff --stat', 'diff --name-only', 'diff --cached --stat'}
_GIT = _GIT_INSPECTIONS | {'diff', 'diff --check', 'diff --cached', 'diff --staged'}
_PYTEST = {'pytest', 'pytest -q', 'pytest -v', 'pytest -x', 'pytest tests', 'pytest -q tests'}
_UNITTEST = {'unittest' + discovery + flag for discovery in ('', ' discover', ' discover -s tests')
             for flag in ('', ' -v', ' -q')}
QUEUE_SCRIPT = 'scripts/chain/queue.mjs'
QUEUE_READY = f'node {QUEUE_SCRIPT} --ready '
_VENDOR_CHECK = 'bash scripts/setup-vendor.sh --check'
_TOOLCHAIN = 'rust-toolchain.toml'
_RUST_MISSING = 'No trusted installation of the requested Rust toolchain. Suite will not install one.'


def _node_file(command):
    if command == 'node gui/test.js':
        return 'gui/test.js'
    # Match worker_queue.selection: a numbered ID only, never the title or another option.
    if command in (f'node {QUEUE_SCRIPT} --list', f'node {QUEUE_SCRIPT} --next') or (
            command.startswith(QUEUE_READY) and
            re.fullmatch(r'(?:0[1-9]|[12][0-9]|3[0-2])-[a-z][a-z-]*', command[len(QUEUE_READY):])):
        return QUEUE_SCRIPT
    match = re.fullmatch(r'node --(?:check|test) ([A-Za-z0-9_][A-Za-z0-9_./-]*\.[cm]?js)', command)
    if not match or any(part in ('', '.', '..') for part in match[1].split('/')):
        raise ProjectError(_INVALID)
    path = _relative(match[1])
    check_review_path(path)
    if (command.startswith('node --test ') and not re.search(r'(?:^|[.-])(?:test|spec)(?:[.-]|$)', path.name)
            and not any(part in ('test', 'tests') for part in path.parts[:-1])):
        raise ProjectError(_INVALID)
    return path.as_posix()


def _cargo_manifest(tail):
    match = re.fullmatch(r'(?:build|check|test)( --quiet)?(?: --manifest-path '
                         r'((?:[A-Za-z0-9_][A-Za-z0-9_.-]*/)*Cargo\.toml)( --quiet)?)?', tail)
    if not match or match[1] and match[3]:
        raise ProjectError(_INVALID)
    path = _relative(match[2] or 'Cargo.toml')
    check_review_path(path)
    return path.as_posix()


def _rust_channel(pin):
    if pin is None:
        return 'stable'
    try:
        spec = tomllib.loads(pin.text)['toolchain']
        channel = spec['channel']
        if 'path' not in spec and re.fullmatch(r'stable|nightly-[0-9]{4}-[0-9]{2}-[0-9]{2}', channel):
            if channel != 'stable':
                date.fromisoformat(channel.removeprefix('nightly-'))
            return channel
    except (ValueError, KeyError, TypeError, RecursionError):
        pass
    raise ProjectError('Use an installed stable or nightly-YYYY-MM-DD channel in rust-toolchain.toml.')


def _rust_tools(folder):
    suffix = '.exe' if _WINDOWS else ''
    return tuple(folder / (name + suffix) for name in ('cargo', 'rustc', 'rustdoc'))


def _trusted_rust(project, path):
    if _WINDOWS:
        from .windows_command import _trusted
        return _trusted(project, path)
    if (not path.is_absolute() or path.anchor == '//' or '..' in path.parts or not str(path).isprintable()
            or path.is_relative_to(project.root) or project._in_profile(path)):
        return False
    try:
        # No linked toolchains, writable public directories or rustup proxy hard links.
        for parent in reversed(path.parents):
            info = parent.lstat()
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid())
                    or (info.st_mode & stat.S_IWOTH and not info.st_mode & stat.S_ISVTX)):
                return False
        info = path.lstat()
        return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid in (0, os.geteuid())
                and not info.st_mode & 0o022 and os.access(path, os.X_OK))
    except OSError:
        return False


def _cargo(project, pin):
    # Never run rustup or consult its settings, a project path, PATH or RUSTUP_HOME.
    channel = _rust_channel(pin)
    arch = {'amd64': 'x86_64', 'x86_64': 'x86_64', 'arm64': 'aarch64', 'aarch64': 'aarch64'}.get(
        platform.machine().lower())
    if _WINDOWS:
        from .windows_command import _folder
        home, host = _folder(0x28), 'pc-windows-msvc'  # CSIDL_PROFILE
    else:
        home = Path.home()
        host = 'apple-darwin' if sys.platform == 'darwin' else 'unknown-linux-gnu'
    folders = [home / '.rustup/toolchains' / f'{channel}-{arch}-{host}' / 'bin'] if arch else []
    if pin is None and not _WINDOWS:
        folders.extend(map(Path, _PATH.split(os.pathsep)))  # An unpinned system installation is OK too.
    for folder in folders:
        tools = _rust_tools(folder)
        if all(_trusted_rust(project, tool) for tool in tools):
            return str(tools[0])
    raise ProjectError(_RUST_MISSING)


def _waitid():
    return callable(getattr(os, 'waitid', None)) and all(
        hasattr(os, field) for field in ('P_PID', 'WEXITED', 'WNOHANG', 'WNOWAIT'))


def _darwin_kqueue():
    return (sys.platform == 'darwin' and callable(getattr(select, 'kqueue', None)) and
            all(hasattr(select, field) for field in ('kevent', 'KQ_FILTER_PROC', 'KQ_EV_ADD', 'KQ_NOTE_EXIT')))


def _make_args(command):
    # Only literal goals and bounded build flags. In particular, never pass
    # variable assignments, expressions, alternate files or directory changes.
    args = command.split(' ')[1:]
    if args == ['--version']:
        return args
    parts = iter(args)
    jobs = keep_going = False
    for arg in parts:
        if arg == '-k' and not keep_going:
            keep_going = True
        elif arg.startswith('-j') and not jobs:
            count = arg[2:] or next(parts, '')
            if not re.fullmatch(r'[1-9]|[12][0-9]|3[0-2]', count):
                raise ProjectError(_INVALID)
            jobs = True
        elif re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*', arg):
            _check_tool_write(_relative(arg))
        else:
            raise ProjectError(_INVALID)
    return args


def _arguments(command):
    # Reject unsupported forms before any read decision or project file lookup.
    if type(command) is not str or len(command) > 128:
        raise ProjectError(_INVALID)
    name, _, tail = command.partition(' ')
    args = tail.split()
    source = None
    if name in ('python', 'python3') and tail.startswith('-m ') and tail[3:] in _UNITTEST | _PYTEST:
        name = 'python3'
    elif command in _PYTEST:
        name, args = 'python3', ['-m', *command.split()]
    elif name == 'npm' and tail in _NPM:
        args = ['--prefix', '.', *args]  # Don't search for a package in a parent directory.
    elif name == 'make':
        args = _make_args(command)
    elif command.startswith(_RESTORE):
        target = command[len(_RESTORE):]
        if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_./-]*', target):
            raise ProjectError(_INVALID)
        path = _relative(target)
        if path.as_posix() != target:
            raise ProjectError(_INVALID)
        check_review_path(path)
        _check_tool_write(path)
        args = ['--no-pager', '--literal-pathspecs', '-c', 'core.fsmonitor=false',
                '-c', 'core.hooksPath=' + os.devnull, 'restore', '--worktree', '--', target]
    elif name == 'git' and tail in _GIT:
        if args[0] == 'diff':
            args.extend(['--no-ext-diff', '--no-textconv'])
        args = ['--no-pager', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=' + os.devnull,
                *args, '--ignore-submodules=all', '--']
    elif name == 'node':
        if command != 'node --test':
            source = _node_file(command)
    elif command == _VENDOR_CHECK:
        source = args[0]
    elif name == 'cargo':
        source = _cargo_manifest(tail)
    else:
        raise ProjectError(_INVALID)
    return name, args, source


def queue_check_supported(command):
    """Classify focused checks without resolving tools, reading files or granting access."""
    try:
        name, args, _ = _arguments(command)
    except ProjectError:
        return False
    return (name in ('cargo', 'python3') or (name == 'npm' and command != 'npm ci')
            or (name == 'make' and command != 'make --version')
            or (name == 'node' and args[0] in ('--test', '--check', 'gui/test.js'))
            or command == _VENDOR_CHECK)


def _argv(project, name, args, pin):
    # Ordinary desktop launches need not inherit a usable PATH. Never search
    # the project, a shell's aliases, the Agent's environment or Suite's Python.
    if not _WINDOWS and (os.name != 'posix' or not hasattr(os, 'killpg') or not (_waitid() or _darwin_kqueue())):
        raise ProjectError('Command execution needs process group and non-reaping wait support.')
    if name == 'cargo':
        return [_cargo(project, pin), *args]
    if name == 'make' and args != ['--version']:
        # Bind the actual filename in the reviewed argv. Another default
        # makefile appearing during review must not redirect the build.
        args = ['-f', pin.path.name, *args]
    if _WINDOWS:
        from .windows_command import resolve
        return [*resolve(project, name), *args]
    executable = shutil.which(name, path=_PATH)
    if not executable:
        raise ProjectError('Command not installed in the system executable path.')
    resolved = Path(executable).resolve(strict=True)
    if resolved.is_relative_to(project.root) or project._in_profile(resolved):
        raise ProjectError(_INVALID)
    return [executable, *args]


def routine_command(project, detail, *, queue=False):
    """Match resolved argv, never the prompt, a basename or a command prefix."""
    argv = json.loads(detail)  # require_grant already validated the wire shape.
    args = argv[1:]
    if not args:
        return False
    if args[0] == '--no-pager':
        if not any(args == _arguments('git ' + tail)[1] for tail in _GIT_INSPECTIONS):
            return False
        name = 'git'
    elif args[0] == '--check' or (queue and args[0] == QUEUE_SCRIPT):
        try:
            name, expected, _ = _arguments('node ' + ' '.join(args))
        except ProjectError:
            return False
        if args != expected:
            return False
    else:
        return False
    return argv == _argv(project, name, args, None)


def _environment(home, git):
    # An allowlist built from scratch: no provider keys, proxies, loader paths,
    # user dotfiles or GUI/Agent control sockets. Project code still runs as the user.
    env = {'PATH': _PATH, 'HOME': home, 'TMPDIR': home, 'LC_ALL': 'C', 'CI': '1', 'NO_COLOR': '1',
           'TERM': 'dumb', 'PYTHONUTF8': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONNOUSERSITE': '1',
           'NPM_CONFIG_UPDATE_NOTIFIER': 'false', 'GIT_TERMINAL_PROMPT': '0', 'GIT_OPTIONAL_LOCKS': '0',
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
    if git:
        env.update(GIT_DIR='.git', GIT_WORK_TREE='.', GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='')
    return env


@contextmanager
def _exit_probe(pid):
    # macOS builds without waitid/WNOWAIT can watch NOTE_EXIT without reaping.
    if _waitid():
        flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
        yield lambda: os.waitid(os.P_PID, pid, flags) is not None
        return
    with closing(select.kqueue()) as queue:
        event = select.kevent(pid, filter=select.KQ_FILTER_PROC, flags=select.KQ_EV_ADD, fflags=select.KQ_NOTE_EXIT)
        try:
            queue.control([event], 0, 0)
            done = False
        except ProcessLookupError:
            done = True  # The child already exited before registration.

        def exited():
            nonlocal done
            done = done or bool(queue.control(None, 1, 0))
            return done

        yield exited


def _delay(stopped, deadline):
    if stopped.is_set():
        raise ProjectError('Turn stopped.')
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise ProjectError('Command timed out. Output withheld.')
    return min(remaining, 0.05)


def _overflow(limit):
    size = '1 MiB' if limit == _QUEUE_CHECK_LIMIT else '32 KiB'
    return ProjectError(f'Output withheld: the command exceeded the {size} capture limit.')


def _collect(process, stopped, *, timeout=None, limit=_OUTPUT, drain=False):
    # Keep the leader waitable until group cleanup so its PID cannot be reused.
    deadline = monotonic() + (TIMEOUT if timeout is None else timeout)
    data = bytearray()
    with _exit_probe(process.pid) as exited, selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        while True:
            delay = _delay(stopped, deadline)
            done = exited()
            if not selector.get_map():
                if done:
                    return data
                stopped.wait(delay)
            elif selector.select(0 if done else delay):
                chunk = os.read(process.stdout.fileno(), _OUTPUT if data is None else limit + 1 - len(data))
                if not chunk:
                    selector.unregister(process.stdout)
                if data is None:
                    continue
                data.extend(chunk)
                if len(data) > limit:
                    if not drain:
                        raise _overflow(limit)
                    data = None  # Let a verbose build finish; never return a partial log.
            elif done:
                # A descendant still owns the pipe. Never offer a partial result.
                raise ProjectError(_WITHHELD)


@contextmanager
def _posix_cwd(fd):
    if fd is None:
        raise ProjectError(_DIRECTORY)
    if sys.platform == 'linux':
        # The child changes directory before close_fds.
        yield f'/proc/self/fd/{fd}'
        return
    if sys.platform != 'darwin':
        raise ProjectError(_DIRECTORY)
    # Darwin's /dev/fd entries need not be directories. Fork inherits the
    # calling thread's cwd; never change the desktop's process-wide cwd or
    # run Python in a preexec_fn in the multithreaded host.
    import ctypes
    try:
        system = ctypes.CDLL('/usr/lib/libSystem.B.dylib')
        change = getattr(system, 'pthread_fchdir_np', None) or system.__pthread_fchdir
    except (AttributeError, OSError):
        raise ProjectError(_DIRECTORY) from None
    change.argtypes = (ctypes.c_int,)
    change.restype = ctypes.c_int
    if change(fd):
        raise ProjectError(_DIRECTORY)
    try:
        if not os.path.samestat(os.fstat(fd), os.stat('.')):
            raise ProjectError(_DIRECTORY)
        yield None
    finally:
        if change(-1):  # Drop the thread-local override, including on spawn failure.
            raise ProjectError(_DIRECTORY)


def _darwin_lone_zombie(pid):
    # XNU's killpg1 skips zombies and returns EPERM if it finds nobody
    # signalable. getpgid excludes zombies, but proc_listpgrppids includes
    # them until reap. Require both checks: a real denial must not be hidden.
    try:
        os.getpgid(pid)
    except ProcessLookupError:
        pass
    else:
        return False
    import ctypes
    try:
        list_group = ctypes.CDLL('/usr/lib/libSystem.B.dylib').proc_listpgrppids
    except (AttributeError, OSError):
        return False
    list_group.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_int)
    list_group.restype = ctypes.c_int
    members = (ctypes.c_int * 2)()  # A second member (or more) rules out a lone leader.
    return list_group(pid, members, ctypes.sizeof(members)) == 1 and members[0] == pid


def _posix(argv, fd, env, stopped, **limits):
    process = None
    try:
        with _posix_cwd(fd) as cwd:
            # Git for Windows honors this flag itself; POSIX needs a separate descriptor.
            stderr = subprocess.DEVNULL if env.get('GIT_REDIRECT_STDERR') == 'off' else subprocess.STDOUT
            _local_stop(stopped)
            process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                       stderr=stderr, shell=False, start_new_session=True, close_fds=True)
        raw = _collect(process, stopped, **limits)
    finally:
        # Includes inherited pipes and same-group grandchildren, even on a
        # successful exit. This cannot contain a deliberately detached job.
        if process is not None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError as error:
                if sys.platform != 'darwin' or error.errno != errno.EPERM or not _darwin_lone_zombie(process.pid):
                    raise
            finally:
                process.stdout.close()
                process.wait(timeout=2)
    return process.returncode, raw


def _versions(argv, command):
    # On Windows npm is a JS entry point alongside the trusted node.exe.
    paths = argv[:2] if _WINDOWS and command.startswith('npm ') else argv[:1]
    if command.startswith('cargo '):
        paths = _rust_tools(Path(argv[0]).parent)
    return tuple(_version(os.stat(path)) for path in paths)


def _job(project):
    if _WINDOWS:
        from .windows_command import WindowsJob
        return closing(WindowsJob(project))  # Each job kills descendants and closes after one run.
    return nullcontext()


def _index(project):
    # Snapshot metadata only after read consent. No Git process before terminal consent.
    with project._folder(Path()) as root:
        if _stat(root, '.git') is None:
            return None
    return _metadata(project, Path('.git/index'), _INDEX_LIMIT)


def _check_restore(project, target, index):
    if target != project.read(target.path):
        raise ProjectError('File changed while awaiting permission. Check the file again.')
    if not index or index != _index(project):
        raise ProjectError(_INDEX_ERROR)


@contextmanager
def _launch_folder(project, stopped, recheck):
    # Keep the original directory pinned across the potentially blocking
    # worker check. Re-walk the visible path after validating the inputs too.
    with project._folder(Path()):
        _check_stopped(stopped)
        recheck()
        with project._folder(Path()) as folder:
            _local_stop(stopped)
            yield folder


def _matches(project, document):
    # The full checked read precedes the fresh Stop poll. Compare the exact
    # bytes and version after it, without repeating decoding and privacy scans.
    path = document.path
    current = _metadata(project, path, MAX_BYTES, with_mtime=True)
    if current is None or current[0] != document.text.replace('\n', document.newline).encode(document.encoding):
        return False
    with project._folder(path.parent) as parent:
        info = _stat(parent, path.name)
        return info is not None and _safe(info, project.identity[0]) and _version(info) == document.version


def _run(project, command, argv, versions, stopped, job, *, probe=None, index=None, target=None,
         source=None, pin=None, queue_check=False):
    with tempfile.TemporaryDirectory(prefix='suite-command-', dir=_scratch(project)) as home:
        name, args, _ = _arguments(command)
        inspect = name == 'git' and command.removeprefix('git ') in _GIT_INSPECTIONS
        env = _environment(home, name == 'git' and not inspect)
        if inspect:
            # Never fall back to local config, even if this exact command was reviewed.
            with project._folder(Path()) as root:
                meta = _stat(root, '.git')
                if meta is None or not stat.S_ISDIR(meta.st_mode):
                    raise ProjectError('Git inspection requires a standalone checkout with a local .git directory.')
            view = _GitView(project, Path(home))
            # Resolve the work tree and validated objects relative to the pinned cwd.
            # Diagnostics may quote protected dotfiles even on a successful inspection.
            env.update(view.env, GIT_WORK_TREE='.', GIT_OBJECT_DIRECTORY='.git/objects', GIT_REDIRECT_STDERR='off')
        if job:
            env.update(job.environment(home, argv[0], npm=command.startswith('npm ')))
        elif name == 'make':
            from .workspace_command import tool_path
            # Make itself was resolved independently. Recipes can find user
            # compilers, not the host's ambient PATH, HOME or Make overrides.
            env['PATH'] = tool_path(project, env['PATH'], inherit=False)
        if name == 'cargo':
            _, rustc, rustdoc = _rust_tools(Path(argv[0]).parent)
            env.update(RUSTC=str(rustc), RUSTDOC=str(rustdoc), CARGO_HOME=str(Path(home) / '.cargo'))
            if project.read(_TOOLCHAIN, missing_ok=True) != pin:
                raise ProjectError('The Rust toolchain selection changed while awaiting approval.')
        snapshot = None
        if index is not None and probe != 'live':
            # Restore from the verified snapshot, never from a live index that could
            # become a subtree between the final check and Git opening the file.
            snapshot = Path(home) / 'index'
            snapshot.write_bytes(index)
            snapshot_version = _version(snapshot.lstat())
            env['GIT_INDEX_FILE'] = str(snapshot)

        def check_executable():
            if _argv(project, name, args, pin) != argv or _versions(argv, command) != versions:
                raise ProjectError('The executable changed. Check the installation.')

        check_executable()
        launch = [*argv[:-4], 'ls-files', '--stage', '-z', '--', argv[-1]] if probe else argv
        if target is not None:
            _check_restore(project, target, index)
        if source is not None and project.read(source.path) != source:
            raise ProjectError('The script or manifest changed while awaiting approval. Review it again.')

        def recheck():
            if inspect:
                view.check()
                _objects(project)  # Git will still open the live object store.
            check_executable()
            if name == 'cargo' and project.read(_TOOLCHAIN, missing_ok=True) != pin:
                raise ProjectError('The Rust toolchain selection changed while awaiting approval.')
            if target is not None:
                if index != _index(project) or (snapshot is not None and _version(snapshot.lstat()) != snapshot_version):
                    raise ProjectError(_INDEX_ERROR)
                if not _matches(project, target):
                    raise ProjectError('File changed while awaiting permission. Check the file again.')
            if source is not None and not _matches(project, source):
                raise ProjectError('The script or manifest changed while awaiting approval. Review it again.')

        # Allow a focused check to finish, not to share more bytes. Both
        # collectors still require EOF and a real exit within their bounds.
        limits = {'limit': _QUEUE_CHECK_LIMIT} if queue_check else {}
        if name == 'make' and not queue_check:
            limits['drain'] = True
        with _launch_folder(project, stopped, recheck) as folder:
            if job:
                code, raw = job.run(launch, folder.path, env, stopped, recheck, **limits)
            else:
                code, raw = _posix(launch, folder.fd, env, stopped, **limits)
        if inspect:
            if code:
                raise ProjectError('Git inspection failed. Output withheld.')
            view.check()
    if name == 'make' and not queue_check and raw is None and type(code) is int:
        return code, None  # Drained to EOF. Never return a partial build log.
    if queue_check:
        if type(code) is not int or not isinstance(raw, (bytes, bytearray)):
            raise ProjectError(_WITHHELD)
        if len(raw) > _QUEUE_CHECK_LIMIT:
            raise _overflow(_QUEUE_CHECK_LIMIT)
        if len(raw) > _OUTPUT:
            return code, None
    try:
        text = raw.decode('utf-8')
        return code, text.replace('\r\n', '\n') if job else text
    except UnicodeError:
        if name == 'make' or queue_check_supported(command):
            return code, None
        raise ProjectError(_WITHHELD) from None


def run(project, command, ask, stopped, *, consent_read, queue_check=False):
    """Return (exit status, text); a completed check can withhold its log as None."""
    name, args, path = _arguments(command)
    options = {'queue_check': True} if queue_check is True and queue_check_supported(command) else {}
    target = index = source = pin = None
    warning = ''
    if name == 'make' and args != ['--version']:
        consent_read()
        for filename in ('GNUmakefile', 'makefile', 'Makefile'):
            source = project.read(filename, missing_ok=True)
            if source is not None:
                break
        if source is None:
            raise ProjectError('No GNUmakefile, makefile or Makefile in the project root.')
        pin = source
        warning = 'Make runs project code, including recipes and included files. '
    elif path:
        consent_read()
        source = project.read(path)
        if name == 'cargo':
            pin = project.read(_TOOLCHAIN, missing_ok=True)
        elif args[0] == QUEUE_SCRIPT:
            warning = 'This runs a project-supplied queue selector, not a built-in read-only operation. '
    argv = _argv(project, name, args, pin)
    versions = _versions(argv, command)
    if command.startswith(_RESTORE):
        # Even a failed read can disclose file existence or private content.
        consent_read()
        target = project.read(argv[-1])
        index = _index(project)
        warning = 'Danger: this will check the Git index with git ls-files and discard unstaged changes in this file. '
    elif command == 'npm ci':
        warning = 'Danger: this replaces node_modules and can run dependency install scripts. '
    with _job(project) as job:  # Require working job control before asking.
        ask('terminal', f'{warning}Run {command}? This is not a sandbox. Runs with your OS user privileges and can '
            'run project scripts, access or change other files and use the network. Only approve trusted projects. '
            'Exact argument list:', json.dumps(argv))
        if target is not None:
            _check_restore(project, target, index)
            # Even a literal pathspec matches descendants. Compare the complete
            # stage-zero record (including the OID) in the approved and live indexes.
            expected = None
            for probe in ('snapshot', 'live'):
                with _job(project) as check:
                    code, entry = _run(project, command, argv, versions, stopped, check,
                                       probe=probe, index=index, target=target)
                if (code or not re.fullmatch(r'100(?:644|755) [0-9a-f]{40}(?:[0-9a-f]{24})? 0\t'
                                             + re.escape(argv[-1]) + '\0', entry)
                        or expected is not None and entry != expected):
                    raise ProjectError(_INDEX_ERROR)
                expected = entry
        return _run(project, command, argv, versions, stopped, job, index=index, target=target,
                    source=source, pin=pin, **options)
