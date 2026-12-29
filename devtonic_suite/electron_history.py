"""Read-only Electron transcripts. No message is appended to an embedded session."""
import json
import os
from pathlib import Path
import re
from secrets import token_hex

from . import home, profile
from .project import ProjectError, check_private_text


_MAX_FILE = 64 * 1024 * 1024
_MAX_MESSAGES = 100
_PAGE = 256 * 1024
_STALE = 'Electron history changed or was disconnected. Refresh History.'
_BAD = 'Cannot load Electron history. Check the local file and its size (64 MiB maximum), then refresh.'
_HIDDEN = re.compile(r'<\s*/?\s*(?:think(?:ing)?|analysis|tool_?call|tool_?result|reasoning)\b|<\|(?:channel|im_start)\|>', re.I)


def valid_request(name, args):
    if name in ('history.list', 'history.enable', 'history.disable'):
        return not args
    return (name == 'history.open' and args.keys() in ({'session'}, {'session', 'before'})
            and isinstance(args['session'], str) and bool(re.fullmatch('[a-f0-9]{32}', args['session']))
            and ('before' not in args or type(args['before']) is int and 0 < args['before'] < 2**53))


def _public(text, *, title=False):
    if not isinstance(text, str) or len(text) > (180 if title else _PAGE) or not text.strip():
        return False
    if title and ('::' in text or not text.isprintable()):
        return False
    if _HIDDEN.search(text) or '\x00' in text:
        return False
    try:
        text.encode('utf-8')
        check_private_text(text)
    except ValueError:
        return False
    return True


def _page(rows, end):
    if end > len(rows):
        raise ProjectError(_STALE)
    messages, size, omitted = [], 0, 0
    while end and len(messages) < _MAX_MESSAGES:
        row = rows[end - 1]
        if (not isinstance(row, dict) or row.get('who') not in ('user', 'hermes')
                or not _public(row.get('text'))):
            omitted += 1
        else:
            text = row['text']
            if messages and size + len(text) > _PAGE:
                break
            size += len(text)
            messages.append({'who': row['who'], 'text': text})
        end -= 1
    return {'messages': messages[::-1], 'omitted': omitted, 'before': end}


class ElectronHistory:
    def __init__(self, project, confirm):
        self.project = project
        self.confirm = confirm
        self.flag = home.active_home() / 'electron-history'
        self.handles = {}

    def _enabled(self):
        home.check_current()
        if self.flag.parent != home.active_home():
            raise ProjectError(_STALE)
        try:
            return profile._read(self.flag, 8)[0].strip() == 'on'
        except FileNotFoundError:
            return False
        except (OSError, ValueError):
            raise ProjectError(_STALE) from None

    def _source(self):
        path = Path.home() / '.hermes-mission-control.json'
        try:
            with self.project._folder(Path()):
                pass
            text, version = profile._read(path, _MAX_FILE)
            if os.name == 'posix' and path.lstat().st_uid != os.geteuid():
                raise ValueError
            data = json.loads(text, object_pairs_hook=profile._unique)
            if not isinstance(data, dict) or not isinstance(data.get('chatHistory', {}), dict):
                raise ValueError
        except FileNotFoundError:
            return {}, None, ''
        except (ValueError, OSError, RecursionError, OverflowError):
            raise ProjectError(_BAD) from None
        if not self._enabled():
            raise ProjectError(_STALE)
        # Electron uses <absolute project path>::<session>. Never fall back
        # to the unqualified slot, even for a matching project basename.
        root = str(self.project.root)
        prefix = root + '::'
        history = {key[len(prefix):]: value for key, value in data.get('chatHistory', {}).items()
                   if key.startswith(prefix) and _public(key[len(prefix):], title=True) and isinstance(value, list)}
        active = data.get('chatActiveByProject')
        active = active.get(root) if isinstance(active, dict) else None
        listed = data.get('chatSessionsByProject')
        listed = listed.get(root) if isinstance(listed, dict) else None
        order = [active, *(listed if isinstance(listed, list) else []), *history]
        ordered = {name: history[name] for name in order if isinstance(name, str) and name in history}
        return ordered, version, active

    def handle(self, name, args):
        if not valid_request(name, args):
            raise ProjectError('Invalid history action.')
        enabled = self._enabled()
        if name == 'history.disable' or name == 'history.enable' and not enabled:
            if name == 'history.disable' or (self.confirm and self.confirm(
                    f'Link Electron chat history to Suite profile “{home.current_profile()}”?\n\n'
                    'When you open a project, Suite will list its conversations from the local Electron settings '
                    'file. No settings or sign-ins will be copied. Opening a conversation will not send it to a model.')):
                home.check_current()
                home._write(self.flag, 'on' if name == 'history.enable' else 'off')
                enabled = self._enabled()
        if name != 'history.open':
            self.handles = {}
        empty = {'enabled': enabled, 'available': False, 'sessions': []}
        if not enabled or not self.project:
            if name == 'history.open':
                raise ProjectError(_STALE)
            return empty
        if name == 'history.open' and args['session'] not in self.handles:
            raise ProjectError(_STALE)
        history, version, active = self._source()
        if name == 'history.open':
            session, previous = self.handles[args['session']]
            if previous != version or session not in history:
                raise ProjectError(_STALE)
            rows = history[session]
            return _page(rows, args.get('before', len(rows)))
        if not version:
            return empty
        self.handles = {token_hex(16): (key, version) for key in history}
        return {'enabled': True, 'available': True, 'sessions': [
            {'name': key, 'id': handle, 'active': key == active} for handle, (key, _) in self.handles.items()]}
