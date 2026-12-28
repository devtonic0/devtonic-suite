"""User-initiated desktop handoffs. No shell input, executable or folder from the page."""
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Thread
from urllib.parse import urlsplit

from .project import ProjectError


def public_link(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 2048 or not value.isascii()
            or not value.isprintable() or re.search(r'[\s\\"<>`]|%(?:0[0ad]|5c)', value, re.I)):
        return False
    try:
        parts = urlsplit(value)
        if parts.scheme == 'mailto':
            return bool(re.fullmatch(r'mailto:[a-zA-Z0-9._+-]+@[a-zA-Z0-9.-]+', value))
        return (parts.scheme in ('http', 'https') and bool(parts.hostname) and parts.username is None
                and '%' not in parts.netloc and parts.port != 0)
    except ValueError:
        return False


def valid_action(name, args):
    if name == 'ui.link':
        return args.keys() == {'url'} and public_link(args['url'])
    return name in ('ui.terminal', 'ui.reveal') and not args


def _launch(root, terminal):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        'HOME', 'USER', 'LOGNAME', 'LANG', 'PATH', 'DISPLAY', 'WAYLAND_DISPLAY', 'DBUS_SESSION_BUS_ADDRESS',
        'XAUTHORITY', 'XDG_RUNTIME_DIR', 'XDG_CURRENT_DESKTOP', 'USERPROFILE', 'SYSTEMROOT', 'WINDIR', 'TEMP',
        'TMP', 'COMSPEC', 'APPDATA', 'LOCALAPPDATA', 'PATHEXT', 'SYSTEMDRIVE', 'USERNAME', 'HOMEPATH', 'HOMEDRIVE',
    }}
    flags = 0
    cwd = None
    if sys.platform == 'win32':
        windows = os.environ.get('SYSTEMROOT', 'C:\\Windows')
        if terminal:
            # No AutoRun scripts and no /c or /k command, even for unusual folder names.
            command = [windows + r'\System32\cmd.exe', '/D']
            flags = subprocess.CREATE_NEW_CONSOLE
            cwd = root
        else:
            command = [windows + r'\explorer.exe', str(root)]
    elif sys.platform == 'darwin':
        command = ['/usr/bin/open', '-b', 'com.apple.Terminal' if terminal else 'com.apple.finder', str(root)]
    elif not terminal:
        command = ['/usr/bin/xdg-open', str(root)]
    elif Path('/usr/bin/gnome-terminal').is_file():
        command = ['/usr/bin/gnome-terminal', '--working-directory', str(root)]
    elif Path('/usr/bin/konsole').is_file():
        command = ['/usr/bin/konsole', '--workdir', str(root)]
    else:
        command = ['/usr/bin/x-terminal-emulator']
        cwd = root
    process = subprocess.Popen(command, cwd=cwd, env=env, close_fds=True, creationflags=flags)
    Thread(target=process.wait, daemon=True).start()


def open_action(name, args, project, confirm, browser):
    if not valid_action(name, args):
        raise ProjectError('Unsupported desktop action.')
    if name == 'ui.link':
        url = args['url']
        if not confirm(f'Open this link outside Suite?\n\n{url}'):
            return False
        if not browser(url):
            raise ProjectError('Could not open this link in your system application.')
        return True
    if not project:
        raise ProjectError('Choose a project folder first.')
    terminal = name == 'ui.terminal'
    destination = 'a new system terminal' if terminal else 'your file manager'
    if not confirm(f'Open this folder in {destination}?\n\n{project.root}'):
        return False
    with project._folder(Path()) as folder:
        try:
            _launch(folder.path, terminal)
        except OSError:
            raise ProjectError(f'Could not open {destination}. Check that it is installed.') from None
    return True
