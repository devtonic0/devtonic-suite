"""Project-only dotenv prompts. The webview and chat deal in public names, never values."""
from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import stat
from textwrap import fill

from .project import (MAX_BYTES, MAX_ENTRIES, Project, ProjectError, _identity, _lock_save,
                      _plain_file, _safe, _version, check_private_text, review_writes_supported)


_TARGETS = ('.env', '.env.local')
_NAME = re.compile(r'[A-Z][A-Z0-9_]{2,95}')
_CONTROL = re.compile(
    r'PATH|HOME|USER|SHELL|PWD|OLDPWD|TERM|LANG|HOSTNAME|EDITOR|TMPDIR|DISPLAY|XAUTHORITY|'
    r'LOGNAME|SHLVL|IFS|MAIL|BASH_ENV|ENV|SHELLOPTS|BASHOPTS|NODE_ENV|NODE_OPTIONS|NODE_PATH|'
    r'NODE_EXTRA_CA_CERTS|DESKTOP_SESSION|GDM_LANG|MODULE_NOT_FOUND|COMSPEC|PATHEXT|USERPROFILE|'
    r'APPDATA|LOCALAPPDATA|TEMP|TMP|WINDIR|SYSTEMROOT|RUBYOPT|RUBYLIB|JAVA_TOOL_OPTIONS|'
    r'JDK_JAVA_OPTIONS|MAKEFLAGS|PROMPT_COMMAND|PS[1-4]|ZDOTDIR|HISTFILE|PAGER|VISUAL|'
    r'(?:BASH_|ELECTRON_|LD_|DYLD_|PYTHON|HERMES_|DEVTONIC_|SSH_|GIT_|'
    r'XDG_|DBUS_|LC_|DOTENV_CONFIG_|NPM_CONFIG_|PERL5).*')
_CREDENTIAL = re.compile(r'(?:^|_)(?:KEY|APIKEY|TOKEN|SECRET|PASSWORD|PASS|PWD|URL|URI|DSN|'
                         r'CREDENTIALS|CLIENT_ID|ACCESS_ID|USERNAME|PASSPHRASE)$')


def _valid_key(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name) or _CONTROL.fullmatch(name):
        return False
    try:
        check_private_text(name)
    except ProjectError:
        return False
    return True


def valid_request(name, args):
    if not isinstance(args, dict) or args.get('target') not in _TARGETS:
        return False
    if name == 'env.list':
        return args.keys() == {'target'}
    return (name == 'env.prompt' and args.keys() == {'id', 'version', 'key', 'target'}
            and all(type(args[k]) is int and 0 <= args[k] < 2**53 for k in ('id', 'version'))
            and _valid_key(args['key']))


# Match entire error lines, never search a sentence for uppercase-looking words.
_PREFIX = r'(?:error: )?'
_ENV = r'env(?:ironment)? var(?:iable)?'
_TOKEN = r'''(?P<quote>[`'"]?)(?P<name>[A-Z][A-Z0-9_]{2,95})(?P=quote)'''
_MISSING = re.compile(_PREFIX + rf'(?:missing (?:required )?{_ENV}|{_ENV} not found):? ' + _TOKEN + r'\.?', re.I)
_ERROR = re.compile(_PREFIX + r'(?:keyerror: |missing )' + _TOKEN + r'\.?', re.I)
_STATUS = re.compile(_PREFIX + rf'(?P<env>{_ENV} |process\.env\.)?' + _TOKEN
                     + r'(?:: unbound variable| (?:is )?(?:not set|missing|undefined|required|unset)| must be set)\.?', re.I)
_FENCE = re.compile(r'(`{3,}|~{3,})')
_EXAMPLE = re.compile(r'\b(?:examples?|syntax|samples?|documentation)\b', re.I)
_HTML = re.compile(r'<!--|<(pre|code|script|style)\b', re.I)


def _requested(line):
    # The pinned Agent masks the RHS of SECRET labels, including names.
    # Keep the legacy Desktop spelling for already-visible messages only.
    if line.startswith(('DEVTONIC_ENV_REQUEST: ', 'DEVTONIC_SECRET_REQUEST: ')):
        return line.partition(': ')[2]
    if match := _MISSING.fullmatch(line):
        return match['name']
    if match := _ERROR.fullmatch(line):
        return match['name'] if _CREDENTIAL.search(match['name']) else None
    if match := _STATUS.fullmatch(line):
        return match['name'] if match['env'] or _CREDENTIAL.search(match['name']) else None


def requests(text) -> list[str]:
    """Inspect a bounded prefix of a visible final answer, not deltas or tool output."""
    if not isinstance(text, str):
        return []
    if len(text) > 64_000:
        # Don't start inside a code fence or turn a truncated assignment into a name.
        text = text[:64_000].rpartition('\n')[0]
    result = []
    fence = html = ''
    example = False
    for line in text.replace('\r\n', '\n').split('\n'):
        stripped = line.strip(' \t')
        if html:
            if html in stripped.lower():
                html = ''
            continue
        if fence:
            if stripped.startswith(fence) and not stripped.lstrip(fence[0]):
                fence = ''
            continue
        if match := _FENCE.match(stripped):
            fence = match[1]
            continue
        if match := _HTML.search(line):
            end = f'</{match[1].lower()}>' if match[1] else '-->'
            if end not in stripped.lower():
                html = end
            continue
        if not stripped:
            continue
        key = _requested(line)
        if not key:
            example = bool(_EXAMPLE.search(line))
        elif not example and _valid_key(key) and key not in result:
            result.append(key)
            if len(result) == 16:
                break
    return result


_CHANGED = 'The project or environment file changed. Check the destination and try again.'
_UNSAFE = 'Choose a regular, unlinked project environment file you own (up to 256 KiB).'
_FORMAT = 'Use UTF-8, single-line assignments and unique variable names. Check the file in a secure editor.'
_INVALID = 'Enter one plain value, not an assignment, command or quoted string (up to 4,096 characters).'
_ASSIGN = re.compile(r'[ \t]*(?:export[ \t]+)?([A-Za-z_][A-Za-z_0-9]*)[ \t]*=[ \t]*')
_QUOTED = re.compile(r'''(['"`])(?:\\.|(?!\1)[^\\])*\1''')


def _rows(text):
    """Locate just the value spans. Never interpret substitutions or guess at multiline syntax."""
    if re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]|\r(?!\n)', text):
        raise ProjectError(_FORMAT)
    rows = {}
    seen = set()
    offset = int(text.startswith('\ufeff'))
    for source in text[offset:].split('\n'):
        start = offset
        offset += len(source) + 1
        line = source.removesuffix('\r')
        stripped = line.lstrip(' \t')
        if not stripped or stripped.startswith('#'):
            continue
        prefix = _ASSIGN.match(line)
        if not prefix or prefix[1].upper() in seen or len(rows) >= MAX_ENTRIES:
            raise ProjectError(_FORMAT)
        name, pos = prefix[1], prefix.end()
        seen.add(name.upper())
        if line.startswith(("'", '"', '`'), pos):
            quoted = _QUOTED.match(line, pos)
            if not quoted or not re.fullmatch(r'[ \t]*(?:#.*)?', line[quoted.end():]):
                raise ProjectError(_FORMAT)
            end = quoted.end()
        else:
            comment = line.find('#', pos)
            if comment < 0:
                comment = len(line)
            elif line[comment - 1] not in ' \t':
                raise ProjectError(_FORMAT)  # Might be part of a password or URL, not a comment.
            plain = line[pos:comment].rstrip(' \t')
            if plain.endswith('\\') or any(c in plain for c in "'\"`"):
                raise ProjectError(_FORMAT)
            end = pos + len(plain)
        rows[name] = (start + pos, start + end)
    return rows


@dataclass(frozen=True)
class _Snapshot:
    project: Project
    path: Path
    key: str | None
    version: tuple | None
    text: str = field(repr=False)
    rows: dict = field(repr=False)

    @property
    def replacing(self):
        return self.key in self.rows


def _read(folder, name, device, *, editing):
    try:
        before = folder.stat(name)
    except FileNotFoundError:
        return b'', None
    if (not _safe(before, device) or not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES
            or os.name == 'posix' and before.st_uid != os.geteuid()):
        raise ProjectError(_UNSAFE)
    flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0)
    if os.name == 'posix':
        flags |= os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(folder.child(name), flags, dir_fd=folder.fd), 'rb') as stream:
        fd = stream.fileno()
        opened = os.fstat(fd)
        if not os.path.samestat(before, opened) or not _safe(opened, device):
            raise ProjectError(_CHANGED)
        if editing:
            if not opened.st_mode & stat.S_IWUSR or opened.st_mode & 0o7111:
                raise ProjectError(_UNSAFE)
            _plain_file(fd)
        raw = stream.read(MAX_BYTES + 1)
        if (len(raw) != before.st_size or _version(os.fstat(fd)) != _version(opened)
                or _version(folder.stat(name)) != _version(before)):
            raise ProjectError(_CHANGED)
    return raw, before


def _snapshot(project, target, key=None):
    if (not isinstance(project, Project) or target not in _TARGETS
            or project._in_profile(project.root / target) or not str(project.root).isprintable()):
        raise ProjectError('Choose a trusted project and either .env or .env.local in its root.')
    if key is not None:
        if not _valid_key(key):
            raise ProjectError('Choose a valid project variable name.')
        if not review_writes_supported():
            raise ProjectError('Cannot verify owner-only file permissions here. Use a secure editor.')
    with project._folder(Path()) as folder:
        raw, info = _read(folder, target, project.identity[0], editing=key is not None)
    try:
        text = raw.decode('utf-8')
    except UnicodeError:
        text = None  # Never attach a codec exception containing file bytes.
    if text is None:
        raise ProjectError(_FORMAT)
    rows = _rows(text)
    if key and key not in rows and any(k.upper() == key for k in rows):
        raise ProjectError(_FORMAT)
    return _Snapshot(project, project.root / target, key, _version(info) if info else None, text, rows)


def _public(action, *args):
    try:
        return action(*args)
    except ProjectError as error:
        message = str(error)  # Only fixed ProjectError messages from the file policy.
    except Exception:
        message = 'Could not access this project variable. Check the file in a secure editor.'
    # Do not retain a traceback or exception context with file bytes or native input.
    raise ProjectError(message)


def names(project, target) -> list[str]:
    """Only in response to Show names, and only for the file the user selected."""
    return [key for key in _public(_snapshot, project, target).rows if _valid_key(key)]


def _valid_value(key, value):
    return (isinstance(value, str) and 1 <= len(value) <= 4096 and value.isprintable()
            and value.strip() == value and not any(c in value for c in "\\'\"`$;|<>")
            and not value.startswith(key + '=')
            and not re.match(r'(?:export +)?[A-Za-z_][A-Za-z_0-9]* *=.*[^=]', value))


def _updated(edit, value):
    if not _valid_key(edit.key) or not _valid_value(edit.key, value):
        raise ProjectError(_INVALID)
    encoded = value if re.fullmatch(r'[A-Za-z0-9_@%+:,./=-]+', value) else "'" + value + "'"
    text = edit.text
    if edit.replacing:
        start, end = edit.rows[edit.key]
        gap = ' ' if text.startswith('#', end) else ''
        text = text[:start] + encoded + gap + text[end:]
    else:
        newline = '\r\n' if '\r\n' in text else '\n'
        end = not text.removeprefix('\ufeff') or text.endswith('\n')
        text += ('' if end else newline) + edit.key + '=' + encoded + (newline if end else '')
    raw = text.encode('utf-8')
    if len(raw) > MAX_BYTES or edit.key not in _rows(text):
        raise ProjectError(_FORMAT)
    return raw


def _save(edit, value):
    """Only publish fully synced, owner-only staging files under the original pinned root."""
    raw = _updated(edit, value)
    project, target = edit.project, edit.path.name
    with project._writes, project._folder(Path()) as folder:
        _lock_save(folder.fd)
        if _snapshot(project, target, edit.key) != edit:
            raise ProjectError(_CHANGED)
        # Never copy the old mode: even a formerly public file becomes owner-only.
        with folder.stage(raw, None, private=True) as (tmp, created):
            with project._folder(Path()) as current:
                data, staged = _read(current, tmp, project.identity[0], editing=True)
                if (not staged or not os.path.samestat(created, staged) or data != raw
                        or stat.S_IMODE(staged.st_mode) != 0o600 or _snapshot(project, target, edit.key) != edit
                        or _version(current.stat(tmp)) != _version(staged)):
                    raise ProjectError(_CHANGED)
                if edit.version is None:
                    # Link without replacement, including if a dangling link just appeared.
                    os.link(tmp, target, src_dir_fd=current.fd, dst_dir_fd=current.fd, follow_symlinks=False)
                else:
                    if _version(current.stat(target)) != edit.version:
                        raise ProjectError(_CHANGED)
                    os.replace(tmp, target, src_dir_fd=current.fd, dst_dir_fd=current.fd)
        saved = _snapshot(project, target, edit.key)
        if (not saved.version or saved.version[:2] != _identity(staged)
                or saved.text.encode('utf-8') != raw or stat.S_IMODE(saved.version[-1]) != 0o600):
            raise ProjectError(_CHANGED)


def _dialog(frame, project, key, target):
    edit = _snapshot(project, target, key)
    import wx

    with wx.Dialog(frame, title='Devtonic Suite · Project variable') as dialog:
        layout = wx.BoxSizer(wx.VERTICAL)
        width = dialog.FromDIP(460)

        def add(control, space=8):
            layout.Add(control, 0, wx.EXPAND | wx.TOP, dialog.FromDIP(space))
            return control

        def label(text):
            item = add(wx.StaticText(dialog, label=text))
            item.Wrap(width)
            return item

        heading = label(fill(key, width=36))
        heading.SetFont(heading.GetFont().Bold())
        purpose = {'TOKEN': 'an authentication token', 'KEY': 'a key', 'PASSWORD': 'a password',
                   'URL': 'a URL', 'SECRET': 'a secret'}.get(key.split('_')[-1], 'a setting')
        label(f'Purpose: provide {purpose} to programs that load this file. Only save it if you trust this project.')
        label('Project file')
        choice = add(wx.Choice(dialog, choices=_TARGETS), 4)
        choice.SetStringSelection(target)
        path = add(wx.TextCtrl(dialog, size=dialog.FromDIP((460, 66)),
                               style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_CHARWRAP))
        path.SetName('Absolute destination')
        status = label('')
        value_label = label('New value')
        secret = add(wx.TextCtrl(dialog, style=wx.TE_PASSWORD), 4)
        secret.SetName('New value')
        label('Saved as plain text, owner only. The value is not shared with the agent or stored in Chat. '
              'Keep this file out of version control.')
        add(dialog.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL), 16)
        save = dialog.FindWindow(wx.ID_OK)
        dialog.FindWindow(wx.ID_CANCEL).SetDefault()

        def display():
            path.ChangeValue(str(project.root / choice.GetStringSelection()))
            secret.ChangeValue('')
            value_label.SetLabelText('New value')
            secret.Enable(edit is not None)
            save.Disable()
            if edit is not None:
                action = ('Replace the existing value.' if edit.replacing else
                          'Create the file and add this variable.' if not edit.version else 'Add a new variable.')
                status.SetLabelText(action)
                save.SetLabelText('Replace value' if edit.replacing else 'Save value')
            status.Wrap(width)
            dialog.Layout()
            dialog.Fit()

        def select(event):
            nonlocal edit
            edit = None
            try:
                edit = _snapshot(project, choice.GetStringSelection(), key)
            except ProjectError as error:
                status.SetLabelText(str(error))
            display()

        def validate(event):
            valid = edit is not None and _valid_value(key, secret.GetValue())
            save.Enable(valid)
            value_label.SetLabelText('New value' if valid or secret.IsEmpty() else _INVALID)
            value_label.Wrap(width)
            dialog.Fit()

        choice.Bind(wx.EVT_CHOICE, select)
        secret.Bind(wx.EVT_TEXT, validate)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(layout, 1, wx.ALL | wx.EXPAND, dialog.FromDIP(16))
        dialog.SetSizer(outer)
        display()
        dialog.CentreOnParent()
        secret.SetFocus()
        try:
            if dialog.ShowModal() != wx.ID_OK:
                return False
            if (not edit or edit.path.name != choice.GetStringSelection()
                    or str(edit.path) != path.GetValue()):
                raise ProjectError(_CHANGED)
            _save(edit, secret.GetValue())
            return True
        finally:
            secret.ChangeValue('')


def ask(frame, project, key, target) -> bool:
    """Call on the wx thread with a pinned Project. No value or native error leaves this boundary."""
    if not _valid_key(key):
        raise ProjectError('Choose a valid project variable name.')
    return _public(_dialog, frame, project, key, target)
