"""Small, explicit projection of a single Studio. Called only by its serialized worker."""
from contextlib import contextmanager
import json
from pathlib import Path
import secrets

from . import home
from .phone_link import WORKER_CONTROLS, _valid_action
from .profile import public_route
from .project import ProjectError, check_private_text
from .studio_insights import InsightsController
from .worker_store import ACTIVE


_CHANGED = 'Desktop changed. Refresh and try again.'
_WORK = ('work', 'workerStart', 'workerQueue')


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


def _tasks(project):
    # Loading Progress replaces its edit revision. Never invalidate the open
    # desktop editor just because the paired phone is refreshing.
    try:
        rows = InsightsController(project).handle('progress.load', {})['items']
    except (OSError, ValueError):
        return None
    items = []
    remaining = 32000
    for row in sorted(rows, key=lambda row: row['done'])[:100]:
        item = {'text': _text(row['title'], 160), 'status': 'completed' if row['done'] else 'pending'}
        remaining -= len(json.dumps(item, ensure_ascii=False).encode()) + 1
        if remaining < 0:
            break
        items.append(item)
    return {'count': len(rows), 'done': sum(row['done'] for row in rows), 'items': items}


def _workers(chains):
    if not chains or chains.state['error']:
        return None
    workers = []
    for row in chains.state['runs']:
        # Only counters and host progress. Stage names can contain the entire
        # prompt. Keep reports, file lists, errors and model inputs on desktop.
        status = row['status']
        count, done = len(row['labels']), len(row['results'])
        workers.append(dict(id=row['id'], revision=row['revision'], status=status, done=done, count=count,
                            phase=_text(row['phase'], 120), canStop=status in ACTIVE and status != 'stopping',
                            canPause=status == 'running' and done + 1 < count,
                            canResume=status in ('pausing', 'paused', 'gate')))
    return workers


class PhoneActions:
    def __init__(self, studio, *, controls=False, work=False):
        self.studio = studio
        self.epoch = studio.epoch
        self.project = studio.project
        self.profile = home.active_home()
        self.controls = controls
        self.work = work is True
        # Chat numbers can repeat after a desktop restart. Unlike the write
        # ticket, this stays stable across chat changes and phone reconnects.
        self.draft_scope = secrets.token_hex(16)
        self._worker = None
        self._scope = None

    def _check(self):
        if (not self.project or self.studio.project is not self.project or self.studio.epoch != self.epoch
                or self.profile != home.active_home()):
            raise ValueError(_CHANGED)
        if self.studio.setup:
            home.check_current()
        with self.project._folder(Path()):
            pass

    def _send_reason(self, chat):
        if chat['busy']:
            return chat['status'] or 'Wait for the current turn or stop it.'
        if chat['pending']:
            return 'Finish or remove queued prompts on the computer.'
        if self.studio.review.state(self.studio.chat)['locked']:
            return 'Finish the file review on the computer.'
        if chat['contextReady']:
            return 'Saved context selected. Start a new chat or use it on the computer.'
        if chat['missing'] or not chat['provider'] or not chat['model']:
            return 'Set up a model in Suite on the computer.'
        if self.studio.setup:
            try:
                self.studio._check_route(chat['provider'])
            except ProjectError:
                return 'Check the model connection in Suite on the computer.'
        return ''

    @property
    def _work_enabled(self):
        return self.controls is True and self.work is True

    def _work_state(self, chat, reason):
        ws = self.studio.chat.workspace
        if not reason and (chat['projectTools'] is not True or not ws.approve or ws.project is not self.project):
            reason = 'Choose a project-enabled chat or turn on project tools on the computer.'
        if not reason and not public_route(chat['provider'], chat['model']):
            reason = 'Check the provider and model on the computer.'
        start = reason
        chains = self.studio.chains
        if not start:
            if not chains or not chains.store or chains.state['error']:
                start = 'Workers unavailable. Check Workers on the computer.'
            elif 'auto' in (chat['provider'].casefold(), chat['model'].casefold()):
                start = 'Choose a specific provider and model on the computer to start workers.'
            elif chains.state['runs'] and chains.state['runs'][0]['status'] in ACTIVE:
                start = 'Wait for the active chain to finish or stop it in Workers.'
        return dict(canPrompt=not reason, canStart=not start,
                    promptReason=_text(reason, 160), startReason=_text(start, 160))

    @contextmanager
    def _admit_work(self, admission, scope):
        # Preflight can outlast either the link or the selected conversation.
        with admission:
            if not self._work_enabled:
                raise ValueError(_CHANGED)
            self.studio.chat.check_scope(*scope)
            yield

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
        reason = self._send_reason(chat)
        view.update(provider=_text(chat['provider'], 128), model=_text(chat['model'], 192),
                    status=_text(chat['status'], 120), queue=len(chat['pending']), canSend=not reason,
                    sendReason=_text(reason, 160),
                    chats=[{'id': c['id'], 'name': _text(c['name'], 80)} for c in chat['chats']],
                    messages=_messages(chat['messages']),
                    plan=[{'text': _text(row['content'], 160), 'status': row['status']} for row in chat['plan'][:100]])
        data = {'project': _text(self.project.root.name, 128), 'slot': studio.store.slot if studio.saving else 0,
                'chat': view, 'mission': _mission(studio)}
        if self.controls:
            workers = _workers(studio.chains)
            self._worker = workers[0].copy() if workers else None
            data.update(workers=workers, tasks=_tasks(self.project))
            if self._work_enabled:
                data['work'] = self._work_state(chat, reason)
        return data

    @staticmethod
    def restrict_for_project_decision(data):
        """Limit only this outgoing snapshot, not the underlying chat or run."""
        reason = 'Answer the project approval prompt on the computer before sending.'
        data['chat'].update(canSend=False, sendReason=reason)
        if 'work' in data:
            data['work'].update(canPrompt=False, canStart=False, promptReason=reason, startReason=reason)
        for worker in data.get('workers') or ():
            worker['canResume'] = False

    def _control(self, name, args, admission):
        action = WORKER_CONTROLS[name]
        row = self._worker
        if (not self.controls or not row or not row['can' + action.title()] or row['id'] != args['run']
                or action != 'stop' and row['revision'] != args['revision']):
            raise ValueError(_CHANGED)
        # The store revalidates the run under its own lock. Stop targets the
        # whole chain; pause/resume must still refer to the observed handoff.
        with admission:
            self.studio.chains.control(self.studio, row['id'], action, args.get('revision'))

    def call(self, name, args, *, admission=None):
        if (not _valid_action(name, args) or 'window' in args or name == 'unlink'
                or (name != 'state' and admission is None) or (name in _WORK and not self._work_enabled)):
            raise ValueError('Unsupported phone request.')
        try:
            self._check()
            if name != 'state':
                if not self._scope or args['id'] != self._scope[0] or args['version'] != self._ticket:
                    raise ValueError(_CHANGED)
                if name in WORKER_CONTROLS:
                    self._control(name, args, admission)
                else:
                    if name == 'send' or name in _WORK:
                        chat = self.studio.chat.state()
                        reason = self._send_reason(chat)
                        if name in _WORK:
                            work = self._work_state(chat, reason)
                            reason = work['promptReason' if name == 'work' else 'startReason']
                            admission = self._admit_work(admission, self._scope)
                        if reason:
                            raise ValueError(_CHANGED)
                    self.studio.phone_action(name, dict(args, version=self._scope[1]), admission)
            value = self._state()
            self._check()
            return value
        except (OSError, ProjectError, UnicodeError):
            raise ValueError(_CHANGED) from None
