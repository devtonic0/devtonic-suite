"""Locally approved full checks. Only the queue coordinator can request repair mode."""
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import TemporaryDirectory

from . import project_command as commands
from .project import (Project, ProjectError, _QUEUE_STAGE, _QUEUE_STATUS, _allowed,
                      _check_stopped, _queue_source_name, _version)
from .studio_git import _metadata, _scratch, _stat


GATE = 'scripts/gate.sh'
_CHANGED = 'Gate inputs changed. Review the project before trying again.'
_COPY = ('Cannot prepare disposable gate inputs. Use an isolated Git checkout with regular source files '
         'and a standard index, or verify the handoff externally.')
_RECEIPT = 'Full gate did not produce the expected receipt. No completion credited.'
_TIMEOUT = 2 * 60 * 60


def supported():
    return sys.platform in ('linux', 'darwin')


def _progress(callback, phase):
    if callback(phase) == 'stopping':
        raise ProjectError('Verification stopped.')


def _needs_copy(project):
    # Devnet scripts can signal a pid from a prior run and recursively remove
    # checkout-local data. Never let them see existing data as their scratch.
    with project._folder(Path()) as folder:
        with os.scandir(folder.fd) as entries:
            if any(item.name.casefold().startswith('.devnet') for item in entries):
                return True
    with project._folder(Path('scripts')) as folder:
        return _stat(folder, 'devnet.sh') is not None


def check_gate_workspace(project):
    isolated = _needs_copy(project)
    if isolated:
        # The disposable gate needs a real directory to lock and publish
        # into. No worker has permission to create missing parent folders.
        try:
            with project._folder(_QUEUE_STATUS):
                pass
        except ProjectError:
            raise ProjectError('Full verification needs an accessible, non-linked docs/chain/status folder. '
                               'Check the project setup before starting the saved queue.') from None
    return isolated


def _gate_inputs(project, target, scripts):
    inputs = []
    for source in scripts:
        if project.read(source.path) != source:
            raise ProjectError(_CHANGED)
        inputs.append((project, source))
        if target is not project:
            copied = target.read(source.path)
            if (copied.text, copied.encoding, copied.newline) != (source.text, source.encoding, source.newline):
                raise ProjectError(_CHANGED)
            inputs.append((target, copied))
    return inputs


def _build_input(path):
    # Local build inputs only, never additional model-readable paths. Include
    # normal program sources whose names also occur in secret file filters.
    parts = path.parts
    if path.name in ('.gitignore', '.bazelrc', '.bazelignore', '.bazelversion'):
        parts = parts[:-1]
    elif parts[-2:] == ('.cargo', 'config.toml'):
        parts = parts[:-2]
    if any(p.startswith('.') or p.casefold() in ('node_modules', 'target', 'vendor') for p in parts):
        return False
    if (parts != path.parts or path.name in ('Cargo.toml', 'Cargo.lock', 'BUILD')
            or path.suffix in ('.rs', '.js', '.mjs', '.cjs', '.sh', '.md', '.bazel', '.bzl')):
        if not all(_queue_source_name(p) for p in parts):
            raise ProjectError(_COPY)  # Never report a pass after omitting a test or required source.
        return True
    return all(_allowed(p) for p in parts)


def _inputs(project, run_git, stopped, dest=None, *, receipts=frozenset()):
    # Include untracked work (including the selector and current report), not
    # just HEAD. Reject ambiguous paths, special files, links and partial scans.
    code, raw = run_git(project, '-c', 'core.fsmonitor=false', 'ls-files', '-z', '--cached',
                        '--others', '--exclude-standard', limit=2**20)
    if code or not raw.endswith(b'\0') or raw.count(b'\0') > 20000:
        raise ProjectError(_COPY)
    with project._folder(Path()) as root:
        vendor = _stat(root, 'vendor')
        link = None
        if vendor:
            if not stat.S_ISLNK(vendor.st_mode):
                raise ProjectError(_COPY)
            link = os.readlink('vendor', dir_fd=root.fd)
            if (not os.path.isabs(link) or not Path(link).is_dir() or project._in_profile(Path(link).resolve())
                    or Path(link).resolve().is_relative_to(project.root)):
                raise ProjectError(_COPY)
            if dest:
                (dest / 'vendor').symlink_to(link, target_is_directory=True)
    # An empty Git repository with just the index supports git ls-files without
    # copying credentials, local config, hooks, remotes or commit history.
    index = _metadata(project, Path('.git/index'), 4 * 1024 * 1024)
    if not index:
        raise ProjectError(_COPY)
    if dest:
        (dest / '.git/index').write_bytes(index)
    manifest = {'.git/index': hashlib.sha256(index).digest(), 'vendor': link}
    total = 0
    # Only the selector's passed prefix can add a private-named or ignored
    # receipt. Include it in both snapshots and insist on a real stamp.
    entries = raw[:-1].decode('utf-8').split('\0')
    entries.extend(receipts.difference(entries))
    if len(entries) > 20000:
        raise ProjectError(_COPY)
    for name in entries:
        if stopped.is_set():
            raise ProjectError('Verification stopped.')
        path = Path(name)
        if not name.isprintable() or path.is_absolute() or '..' in path.parts or name != path.as_posix():
            raise ProjectError(_COPY)
        if name not in receipts and not _build_input(path):
            continue
        with project._folder(path.parent) as parent:
            info = parent.stat(path.name)
        total += info.st_size
        if total > 256 * 1024 * 1024 or name in manifest:
            raise ProjectError(_COPY)
        content = _metadata(project, path, 66 if name in receipts else 16 * 1024 * 1024)
        if content is None or name in receipts and not re.fullmatch(rb'[0-9a-f]{64}(?:\r?\n)?', content):
            raise ProjectError(_COPY)
        manifest[name] = (_version(info), hashlib.sha256(content).digest())
        if dest:
            target = dest / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('xb') as stream:
                stream.write(content)
            target.chmod(0o700 if info.st_mode & 0o111 else 0o600)
    if GATE not in manifest or commands.QUEUE_SCRIPT not in manifest:
        raise ProjectError(_COPY)
    return manifest


@contextmanager
def _locked_status(project):
    import fcntl
    with project._folder(_QUEUE_STATUS) as status:
        try:
            fcntl.flock(status.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ProjectError('Another verification is using this queue.') from None
        yield status


@contextmanager
def _disposable(project, temp, stopped, stage, stamp, verify, prior):
    import fcntl
    if stage and not re.fullmatch('[0-9a-f]{64}', stamp):
        raise ProjectError(_RECEIPT)
    env = commands._environment(str(temp), False)
    git = commands._argv(project, 'git', [], None)
    version = commands._versions(git, 'git')

    def check_git():
        if commands._argv(project, 'git', [], None) != git or commands._versions(git, 'git') != version:
            raise ProjectError(_CHANGED)

    def run_git(owner, *args, **limits):
        with commands._launch_folder(owner, stopped, check_git) as folder:
            return commands._posix([*git, *args], folder.fd, env, stopped, **limits)

    dest = temp / 'checkout'
    dest.mkdir()
    copy = Project(dest)
    code, _ = run_git(copy, 'init', '--quiet', '--template=')
    if code:
        raise ProjectError(_COPY)
    # Use the same advisory lock as the real repair protocol. The copy gets a
    # distinct directory, so the script can still acquire its own lock there.
    with _locked_status(project) as status:
        receipts = {project._for_receipt(key)._queue_path.as_posix() for key in prior}
        before = _inputs(project, run_git, stopped, dest, receipts=receipts)
        if stage:
            publisher = project._for_receipt(stage)
            path = publisher._queue_path
            original = publisher.read(path, missing_ok=True)
            parent = status.stat('.')
        yield copy
        if not stage:
            return
        # Import only the actual script-produced receipt after exit zero. A
        # ready token alone is never published. No logs, data or other changes.
        receipt = copy._for_receipt(stage).read(path, missing_ok=True)
        if not receipt or receipt.text not in (stamp, stamp + '\n') or (original and original.text == receipt.text):
            raise ProjectError(_RECEIPT)
    # Readiness can require a command and an output decision. Never hold the
    # status lock across either; reacquire and revalidate before publishing.
    verify()
    with _locked_status(project) as status:
        if (not os.path.samestat(status.stat('.'), parent)
                or _inputs(project, run_git, stopped, receipts=receipts) != before):
            raise ProjectError(_CHANGED)
        _check_stopped(stopped)
        if original:
            # Project.save must take its own directory lock. It also checks the
            # entire original snapshot again after reacquiring it.
            fcntl.flock(status.fd, fcntl.LOCK_UN)
            publisher.save(original, receipt.text, reviewed=sys.platform == 'linux', stopped=stopped)
        else:
            publisher.create(path, receipt.text, parent=parent, reviewed=sys.platform == 'linux', stopped=stopped)


class _Failed(Exception):
    """Exit the disposable checkout without importing any artifact."""


def run_gate(project, approve, stopped, *, stage=None, stamp=None, prior=(), verify=lambda: None,
             progress=lambda phase: None):
    if not supported():
        raise ProjectError('Full gates require Bash on Linux or macOS. Verify externally, then recheck.')
    if stage is not None and (not isinstance(stage, str) or not re.fullmatch(_QUEUE_STAGE, stage)):
        raise ProjectError('Invalid gate assignment.')
    scripts = [project.read(GATE)]
    args = [GATE, '--repair', stage] if stage else [GATE]
    argv = commands._argv(project, 'bash', args, None)
    version = commands._versions(argv, 'bash')
    isolated = check_gate_workspace(project)
    if stage or isolated:
        scripts.append(project.read(commands.QUEUE_SCRIPT))

    def check_mode():
        if (commands._argv(project, 'bash', args, None) != argv
                or commands._versions(argv, 'bash') != version or _needs_copy(project) != isolated):
            raise ProjectError(_CHANGED)

    purpose = (f'Verify {stage} and record the gate’s receipt if it passes.' if stage else
               'Run a diagnostic check only. This cannot advance the queue.')
    location = ('Run in a disposable copy of current Git files, non-ignored work and prior gate receipts. '
                'Share the vendor link and installed toolchain. Devnet data is not copied.' if isolated else
                'Run in the selected checkout. Use only a trusted development copy.')
    message = (f'{purpose}\n\n{location}\n\nDanger: this runs project code as your OS user, not in a sandbox. '
               'It can modify or delete files outside this folder, start services, access the network and use '
               'significant resources. Only approve after checking the scripts and test ports.\n\nExact arguments:')
    _check_stopped(stopped)
    if approve('gate', message, json.dumps(argv)) is not True:
        return None
    verify()
    _progress(progress, 'Preparing a disposable checkout…' if isolated else 'Preparing full gate…')
    try:
        with TemporaryDirectory(prefix='suite-gate-', dir=_scratch(project)) as tmp:
            work = (_disposable(project, Path(tmp), stopped, stage, stamp, verify, prior) if isolated
                    else nullcontext(project))
            with work as target:
                env = commands._environment(tmp, False)
                if isolated:
                    # The full gate uses installed Rust, Bazel and user scopes.
                    # Don't inherit a shell PATH, provider credentials or live ports.
                    user = Path.home()
                    env.update(PATH=os.pathsep.join([str(user / '.local/bin'), str(user / '.cargo/bin'), env['PATH']]),
                               RUSTUP_HOME=str(user / '.rustup'), DEVNET_RPC='127.0.0.1:28899', DEVNET_TX='127.0.0.1:28898')
                    if sys.platform == 'linux' and os.getenv('XDG_RUNTIME_DIR') == f'/run/user/{os.getuid()}':
                        env['XDG_RUNTIME_DIR'] = os.environ['XDG_RUNTIME_DIR']
                inputs = _gate_inputs(project, target, scripts)

                def recheck():
                    # Progress and Stop both consult the journal. Check the live
                    # scripts and the executable copy after both waits.
                    check_mode()
                    if not all(commands._matches(owner, doc) for owner, doc in inputs):
                        raise ProjectError(_CHANGED)

                check_mode()
                _progress(progress, 'Running full verification…')
                with commands._launch_folder(target, stopped, recheck) as folder:
                    code, raw = commands._posix(argv, folder.fd, env, stopped, timeout=_TIMEOUT, limit=1024 * 1024)
                _check_stopped(stopped)
                if code:
                    raise _Failed
    except _Failed:
        pass
    except (OSError, UnicodeError):
        raise ProjectError(_COPY if isolated else 'Cannot run the full gate. Check the project and Bash.') from None
    if stage:
        return code, ''  # Repair output (including the next assignment) stays off the model and journal.
    if len(raw) > commands._OUTPUT:
        raise ProjectError('Diagnostic output exceeded 32 KiB and was withheld.')
    try:
        return code, raw.decode('utf-8')
    except UnicodeError:
        raise ProjectError('Diagnostic output is not UTF-8. Output withheld.') from None
