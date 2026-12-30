"""Small, explicit projection of a single Studio. Called only by its serialized worker."""
import json
from pathlib import Path
import secrets

from . import home
from .project import ProjectError, check_private_text


_FIELDS = {'state': set(), 'send': {'id', 'version', 'text'}, 'new': {'id', 'version'},
           'select': {'id', 'version', 'target'}, 'stop': {'id', 'version'}}
_CHANGED = 'Desktop changed. Refresh and try again.'


def _text(value, limit):
    try:
        check_private_text(value)
        value.encode('utf-8')
    except (ValueError, UnicodeError):
        return '[Private text withheld]'
    return value if len(value) <= limit else value[:limit] + '…'


def _messages(rows):
    # Budget even for emitters using JSON ASCII escapes. Never include file reviews,
    # drafts, raw tool traffic, usage records or the model's request history.
    remaining = 125000
    messages = []
    for row in reversed(rows[-100:]):
        if row.get('who') not in ('user', 'hermes', 'system'):
            continue
        item = {'who': row['who'], 'text': _text(row['text'], 8000)}
        remaining -= len(json.dumps(item)) + 2
        if remaining < 0:
            break
        messages.append(item)
    return messages[::-1]


def _mission(studio):
    try:
        data = studio.insights.mission.handle('mission.load', {})
    except (ValueError, OSError):
        return None
    if not data['source']:
        return None
    return {'count': data['count'], 'done': data['done'], 'upNext': [_text(t, 160) for t in data['upNext']],
            'phases': [{'title': _text(p['name'], 100), 'status': _text(p['status'], 32)}
                       for p in data['phases'][:16]]}


class PhoneActions:
    def __init__(self, studio):
        self.studio = studio
        self.epoch = studio.epoch
        self.project = studio.project
        self.profile = home.active_home()
        self._scope = None

    def _check(self):
        if (not self.project or self.studio.project is not self.project or self.studio.epoch != self.epoch
                or self.profile != home.active_home()):
            raise ValueError(_CHANGED)
        if self.studio.setup:
            home.check_current()
        with self.project._folder(Path()):
            pass

    def _can_send(self, chat):
        return bool(chat['provider'] and chat['model'] and not chat['missing'] and not self.studio.chat.blocked
                    and not self.studio.review.state(self.studio.chat)['locked'] and not chat['contextReady'])

    def _state(self):
        studio = self.studio
        chat = studio.chat.state()
        view = {k: chat[k] for k in ('id', 'version', 'busy', 'canStop')}
        # The desktop's revision counter can repeat after a restart. Issue an
        # opaque, JS-safe revision to the phone for this live snapshot only.
        scope = chat['id'], chat['version']
        if self._scope != scope:
            self._scope = scope
            self._ticket = secrets.randbits(53)
        view['version'] = self._ticket
        view.update(provider=_text(chat['provider'], 128), model=_text(chat['model'], 192),
                    status=_text(chat['status'], 120), queue=len(chat['pending']), canSend=self._can_send(chat),
                    chats=[{'id': c['id'], 'name': _text(c['name'], 80)} for c in chat['chats']],
                    messages=_messages(chat['messages']),
                    plan=[{'text': _text(row['content'], 160), 'status': row['status']} for row in chat['plan'][:24]])
        return {'project': _text(self.project.root.name, 128), 'slot': studio.store.slot if studio.saving else 0,
                'chat': view, 'mission': _mission(studio)}

    def call(self, name, args, *, admission=None):
        if (type(name) is not str or type(args) is not dict or args.keys() != _FIELDS.get(name)
                or any(type(args[k]) is not int for k in args.keys() - {'text'})):
            raise ValueError('Unsupported phone request.')
        try:
            self._check()
            if name == 'send':
                if not self._can_send(self.studio.chat.state()):
                    raise ValueError('Finish work or set up the chat on the computer first.')
                if type(args['text']) is not str or not 0 < len(args['text']) <= 8000:
                    raise ValueError('Enter a message up to 8,000 characters.')
            if name != 'state':
                if not self._scope or args['id'] != self._scope[0] or args['version'] != self._ticket:
                    raise ValueError(_CHANGED)
                self.studio.phone_action(name, dict(args, version=self._scope[1]), admission)
            value = self._state()
            self._check()
            return value
        except (OSError, ProjectError, UnicodeError):
            raise ValueError(_CHANGED) from None
