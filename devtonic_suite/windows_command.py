"""Win32 job control for verified commands and explicitly authorized desktop shells."""
from contextlib import ExitStack, contextmanager
import ctypes as ct
import os
from pathlib import Path
import stat
import subprocess
from time import monotonic

from . import project_command as commands
from .project import ProjectError, _check_stopped, _identity, _link, _version


_UNAVAILABLE = 'Windows command execution requires native job and pipe support.'
_MISSING = 'Command not installed in a supported Windows application directory.'


def _folder(csidl):
    # Windows known folders, not the parent process's PATH, aliases or environment.
    buffer = ct.create_unicode_buffer(260)
    try:
        shell = ct.WinDLL('shell32', winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        result = shell.SHGetFolderPathW(None, csidl, None, 0, buffer)
    except (OSError, AttributeError):
        raise ProjectError(_UNAVAILABLE) from None
    if result:
        raise ProjectError(_MISSING)
    return Path(buffer.value)


def _trusted(project, path, *, system=False):
    if (not path.is_absolute() or path.anchor.startswith(('\\\\', '//')) or ';' in str(path)
            or path.is_relative_to(project.root) or project._in_profile(path)):
        return False
    try:
        for part in reversed((path, *path.parents)):
            info = part.lstat()
            if _link(info):  # Includes App Execution Aliases and directory junctions.
                return False
        # Windows system binaries can have a second link in the component store.
        return stat.S_ISREG(info.st_mode) and (system or info.st_nlink == 1) and path.resolve(strict=True) == path
    except OSError:
        return False


def resolve(project, name):
    programs = _folder(0x26)  # CSIDL_PROGRAM_FILES
    if name == 'python3':
        local = _folder(0x1c)  # CSIDL_LOCAL_APPDATA
        for minor in (14, 13, 12, 11):
            for base in (programs / f'Python3{minor}', local / f'Programs/Python/Python3{minor}',
                         local / f'Python/pythoncore-3.{minor}-64'):
                path = base / 'python.exe'
                if _trusted(project, path):
                    return [str(path)]
    elif name == 'git':
        # Git for Windows can hard-link cmd/git.exe to git-lfs.exe. Check
        # the separate bin wrapper under Program Files, never a PATH alias.
        for path in (programs / 'Git/cmd/git.exe', programs / 'Git/bin/git.exe'):
            if _trusted(project, path):
                return [str(path)]
    elif name == 'make':
        for base in (programs, _folder(0x2a)):  # Also check Program Files (x86).
            for path in (base / 'GnuWin32/bin/make.exe', base / 'Git/usr/bin/make.exe'):
                if _trusted(project, path):
                    return [str(path)]
    elif name in ('node', 'npm', 'bash'):
        paths = [programs / ('Git/usr/bin/bash.exe' if name == 'bash' else 'nodejs/node.exe')]
        if name == 'npm':
            paths.append(programs / 'nodejs/node_modules/npm/bin/npm-cli.js')
        if all(_trusted(project, path) for path in paths):
            return list(map(str, paths))
    raise ProjectError(_MISSING)


class _BasicLimits(ct.Structure):
    _fields_ = [('time', ct.c_int64 * 2), ('flags', ct.c_uint32), ('working_set', ct.c_size_t * 2),
                ('active_processes', ct.c_uint32), ('affinity', ct.c_size_t), ('priority', ct.c_uint32 * 2)]


class _ExtendedLimits(ct.Structure):
    _fields_ = [('basic', _BasicLimits), ('io', ct.c_uint64 * 6), ('memory', ct.c_size_t * 4)]


def _native():
    import _winapi
    kernel = ct.WinDLL('kernel32', winmode=0x800)
    handle = ct.c_void_p
    kernel.CreateJobObjectW.argtypes = (handle, ct.c_wchar_p)
    kernel.CreateJobObjectW.restype = handle
    kernel.SetInformationJobObject.argtypes = (handle, ct.c_int, ct.POINTER(_ExtendedLimits), ct.c_uint32)
    kernel.AssignProcessToJobObject.argtypes = (handle, handle)
    kernel.ResumeThread.argtypes = (handle,)
    if not all(hasattr(_winapi, field) for field in ('CreateFile', 'CreateProcess', 'CreatePipe', 'PeekNamedPipe',
                                                    'ReadFile', 'WaitForSingleObject', 'TerminateProcess', 'CloseHandle',
                                                    'GetExitCodeProcess')) or not hasattr(os, 'set_handle_inheritable'):
        raise ProjectError(_UNAVAILABLE)
    return _winapi, kernel


@contextmanager
def _directory(api, path):
    import msvcrt
    # FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES (attribute-only opens do
    # not enforce sharing), share read/write but NOT delete. Open the
    # directory itself, never the target of a reparse point.
    flags = 0x02000000 | 0x00200000  # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT
    handle = api.CreateFile(str(path), 0x81, 3, api.NULL, api.OPEN_EXISTING, flags, api.NULL)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY)  # Transfers ownership.
    except BaseException:
        api.CloseHandle(handle)
        raise
    try:
        yield os.fstat(fd)
    finally:
        os.close(fd)


def _verify(pins):
    for path, pinned in pins.items():
        current = path.lstat()
        if _link(current) or not stat.S_ISDIR(current.st_mode) or not os.path.samestat(current, pinned):
            raise ProjectError(commands._DIRECTORY)


class WindowsJob:
    def __init__(self, project):
        self.project = project
        self.identity = project.identity
        self.system = _folder(0x24)  # CSIDL_WINDOWS
        self.comspec = self.system / 'System32/cmd.exe'
        if not _trusted(project, self.comspec, system=True):
            raise ProjectError(_UNAVAILABLE)
        self.comspec_version = _version(self.comspec.lstat())
        self.handle = None
        try:
            self.api, self.kernel = _native()
            self.handle = self.kernel.CreateJobObjectW(None, None)
            if not self.handle:
                raise OSError
            limits = _ExtendedLimits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; no breakaway.
            if not self.kernel.SetInformationJobObject(self.handle, 9, ct.byref(limits), ct.sizeof(limits)):
                raise OSError
        except (ImportError, OSError, AttributeError):
            self.close()
            raise ProjectError(_UNAVAILABLE) from None

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None

    def environment(self, home, executable, *, npm=False):
        system32 = self.system / 'System32'
        return {'PATH': f'{Path(executable).parent};{system32}', 'SystemRoot': str(self.system),
                'WINDIR': str(self.system), 'COMSPEC': str(self.comspec),
                'PATHEXT': '.EXE;.CMD' if npm else '.EXE',  # npm scripts use local .bin shims.
                'NoDefaultCurrentDirectoryInExePath': '1', 'PYTHONSAFEPATH': '1', 'TEMP': home, 'TMP': home,
                'USERPROFILE': home, 'APPDATA': home, 'LOCALAPPDATA': home}

    def _check_launch(self, pins, stopped, recheck):
        recheck()
        if (not _trusted(self.project, self.comspec, system=True)
                or _version(self.comspec.lstat()) != self.comspec_version):
            raise ProjectError(_UNAVAILABLE)
        _verify(pins)
        commands._local_stop(stopped)

    def run(self, argv, cwd, env, stopped, recheck, **limits):
        # Popen discards the primary thread handle. Keep it until assignment;
        # the child cannot execute a single instruction outside this job.
        api = self.api
        with ExitStack() as resources:
            # CreateProcess only accepts a path. Pin every component from
            # the drive down and keep the handles live through child startup.
            pins = {}
            for path in reversed((cwd, *cwd.parents)):
                info = resources.enter_context(_directory(api, path))
                if _link(info) or not stat.S_ISDIR(info.st_mode) or not info.st_ino:
                    raise ProjectError(commands._DIRECTORY)
                pins[path] = info
            if _identity(pins[cwd]) != self.identity:
                raise ProjectError(commands._DIRECTORY)
            reader, writer = api.CreatePipe(None, 0)
            resources.callback(api.CloseHandle, reader)
            with ExitStack() as child:
                child.callback(api.CloseHandle, writer)
                stdin, end = api.CreatePipe(None, 0)
                child.callback(api.CloseHandle, stdin)
                api.CloseHandle(end)  # EOF, not the desktop's stdin.
                os.set_handle_inheritable(stdin, True)
                os.set_handle_inheritable(writer, True)
                startup = subprocess.STARTUPINFO(dwFlags=api.STARTF_USESTDHANDLES, hStdInput=stdin,
                    hStdOutput=writer, hStdError=writer, lpAttributeList={'handle_list': [stdin, writer]})
                self._check_launch(pins, stopped, recheck)
                line = subprocess.list2cmdline(argv)
                if argv[:4] == [str(self.comspec), '/d', '/s', '/c'] and len(argv) == 5:
                    # /s strips exactly the outer quotes; keep embedded quotes literal.
                    line = subprocess.list2cmdline(argv[:4]) + ' "' + argv[4] + '"'
                process, thread, _, _ = api.CreateProcess(argv[0], line, None, None,
                    True, 0x08000004, env, str(cwd), startup)  # CREATE_NO_WINDOW | CREATE_SUSPENDED
                resources.callback(api.CloseHandle, process)
                resources.callback(api.CloseHandle, thread)
                try:
                    if not self.kernel.AssignProcessToJobObject(self.handle, process):
                        raise ProjectError(_UNAVAILABLE)
                except BaseException:
                    # Not yet owned by our job, so closing the job cannot clean it up.
                    api.TerminateProcess(process, 1)
                    api.WaitForSingleObject(process, 2000)
                    raise
            try:
                _verify(pins)  # Fail while suspended, after assignment to the kill-on-close job.
                _check_stopped(stopped)
                # The journal wait can outlive both the script and the pins.
                self._check_launch(pins, stopped, recheck)
                if self.kernel.ResumeThread(thread) != 1:
                    raise ProjectError(_UNAVAILABLE)
                return self._collect(process, reader, stopped, **limits)
            finally:
                self.close()  # Even on normal exit, kill any surviving descendants.
                api.WaitForSingleObject(process, 2000)

    def _collect(self, process, reader, stopped, *, limit=commands._OUTPUT, timeout=None, drain=False):
        api = self.api
        deadline = monotonic() + (commands.TIMEOUT if timeout is None else timeout)
        data = bytearray()
        eof = False
        while True:
            delay = commands._delay(stopped, deadline)
            done = api.WaitForSingleObject(process, 0) == api.WAIT_OBJECT_0
            if not eof:
                try:
                    available = api.PeekNamedPipe(reader)[0]
                except OSError as error:
                    if error.winerror != api.ERROR_BROKEN_PIPE:
                        raise
                    eof = True
                else:
                    if available:
                        if data is not None and len(data) + available > limit:
                            if not drain:
                                raise commands._overflow(limit)
                            data = None
                        chunk = api.ReadFile(reader, min(available, commands._OUTPUT) if drain else available)[0]
                        if data is not None:
                            data.extend(chunk)
                        continue
                    if done:  # A descendant still holds the pipe. Never share partial output.
                        raise ProjectError(commands._WITHHELD)
            if done:
                return api.GetExitCodeProcess(process), data
            stopped.wait(delay)
