"""Host-authorized shell for local project work. Not a sandbox or a bridge action."""
import os
from pathlib import Path
import re
import stat
import tempfile

from . import project_command as commands
from .project import ProjectError, _version


_TIMEOUT = 30 * 60
# These catch common mistakes, not every way a program could access a file.
_PRIVATE = re.compile(r'''(?:^|[\s/\\=<>"'`])(?:\.env(?:\.[\w-]+)*|\.ssh|\.gnupg|\.aws|\.devtonic|\.hermes|
                        id_(?:rsa|ed25519)|credentials\.json)(?=$|[\s/\\;|&<>"'`])''', re.I | re.X)
_QUEUE = re.compile(r'scripts/(?:chain/(?:driver\.py|queue\.mjs)|gate\.sh)|docs/chain/repairs\.md|\.gate\b', re.I)


def valid_script(text):
    return (type(text) is str and 0 < len(text) <= 16384 and text.strip() not in ('', '*')
            and text.replace('\n', '').replace('\t', '').isprintable()
            and (not commands._WINDOWS or ('\n' not in text and len(text.encode('utf-16-le')) <= 16000)))


def use_shell(text):
    """Choose once, before approval. Never retry a refused or failed built-in via a shell."""
    if not valid_script(text):
        raise ProjectError('Use a plain text command (one line on Windows). Split long scripts into steps.')
    # Preserve exact automatic inspections, special destructive-operation reviews
    # and the queue protocol. A shell grant never counts as a gate receipt.
    if (text.startswith(commands._RESTORE) or text == 'npm ci' or text == commands._VENDOR_CHECK
            or text.startswith('git ') and text[4:] in commands._GIT
            or _QUEUE.search(text.replace('\\', '/'))):
        return False
    if text.startswith('node --check '):
        try:
            commands._node_file(text)
        except ProjectError:
            pass  # A compound command needs shell review, never a routine grant.
        else:
            return False
    if _PRIVATE.search(text):
        raise ProjectError('Do not request private files in a shell command.')
    return True


def tool_path(project, system, *, inherit):
    # GUI launches often miss user toolchains. Don't run login scripts, use
    # relative/empty search entries, or implicitly search the workspace.
    user = Path.home()
    inherited = os.environ.get('PATH', '').split(os.pathsep) if inherit else []
    paths = [*inherited, *system.split(os.pathsep),
             *(str(user / entry) for entry in ('.blood/bin', '.local/bin', '.cargo/bin', 'bin'))]
    result = []
    for value in paths:
        directory = Path(value)
        if (not directory.is_absolute() or not value.isprintable() or os.pathsep in value
                or directory.anchor.startswith(('//', '\\\\')) or '..' in directory.parts):
            continue
        try:
            resolved = directory.resolve(strict=True)
            if (not resolved.is_dir() or resolved.is_relative_to(project.root) or project._in_profile(resolved)
                    or resolved.is_relative_to(user / '.devtonic') or resolved.is_relative_to(user / '.hermes')):
                continue
        except (OSError, RuntimeError):
            continue
        if value not in result:
            result.append(value)
    if not result:
        raise ProjectError('No executable search path available for this workspace.')
    return os.pathsep.join(result)


def _askpass():
    # Only the system helper receives the password from its own dialog. Never
    # trust a project-provided helper or pass a password through Suite's pipes.
    for path in ('/usr/libexec/gcr4-ssh-askpass', '/usr/libexec/gcr-ssh-askpass', '/usr/bin/ssh-askpass',
                 '/usr/lib/openssh/gnome-ssh-askpass', '/usr/lib/ssh/ssh-askpass', '/usr/libexec/ssh-askpass'):
        try:
            info = os.stat(path)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022 and os.access(path, os.X_OK):
            return path
    return None  # sudo can also have a system-wide askpass configuration.


def _launch(text, job, env):
    if job:
        # CreateProcess needs the original cmd language, not C-runtime quoting.
        return [str(job.comspec), '/d', '/s', '/c', text]
    if not (os.name == 'posix' and hasattr(os, 'killpg') and (commands._waitid() or commands._darwin_kqueue())):
        raise ProjectError('Command execution needs process group and non-reaping wait support.')
    if re.match(r'^\s*(?:/usr/bin/)?sudo[ \t]', text):
        # No controlling tty. -A lets sudo decide whether authentication is
        # required, including cached and passwordless authorizations.
        helper = _askpass()
        if helper:
            env['SUDO_ASKPASS'] = helper
        for key in ('DISPLAY', 'WAYLAND_DISPLAY', 'XDG_RUNTIME_DIR', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS'):
            if key in os.environ:
                env[key] = os.environ[key]
        text = re.sub(r'^\s*(?:/usr/bin/)?sudo(?=[ \t])', '/usr/bin/sudo -A', text, count=1)
    return ['/bin/sh', '-c', '--', text]


def run(project, text, ask, stopped):
    if not valid_script(text):
        raise ProjectError('Invalid shell command.')
    with commands._job(project) as job:
        shell = str(job.comspec) if job else '/bin/sh'
        version = _version(os.stat(shell))
        ask('shell', f'Run this command with {shell}? It can run project code, use the network and change '
            'files outside the project as your OS user. This is not a sandbox. Review the entire command:', text)
        with tempfile.TemporaryDirectory(prefix='suite-shell-', dir=commands._scratch(project)) as tmp:
            env = {'HOME': str(Path.home()), 'TMPDIR': tmp, 'NO_COLOR': '1', 'TERM': 'dumb',
                   'LANG': os.environ.get('LANG') or 'C'}
            if job:
                env.update(job.environment(tmp, shell, npm=True))
                env['USERPROFILE'] = env['HOME']
                for field in ('APPDATA', 'LOCALAPPDATA', 'SYSTEMDRIVE', 'USERNAME'):
                    if field in os.environ:
                        env[field] = os.environ[field]
            env['PATH'] = tool_path(project, env.get('PATH', commands._PATH), inherit=True)
            argv = _launch(text, job, env)

            def recheck():
                if _version(os.stat(shell)) != version:
                    raise ProjectError('The system shell changed. Review the command again.')

            with commands._launch_folder(project, stopped, recheck) as folder:
                if job:
                    code, raw = job.run(argv, folder.path, env, stopped, recheck, timeout=_TIMEOUT, drain=True)
                else:
                    code, raw = commands._posix(argv, folder.fd, env, stopped, timeout=_TIMEOUT, drain=True)
    if raw is None:
        return code, None  # Drained past the sharing limit, verified EOF and process exit.
    try:
        return code, raw.decode('utf-8').replace('\r\n', '\n')
    except UnicodeError:
        return code, None  # The collector already verified EOF and exit.
