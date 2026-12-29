"""Desktop-only controls. The renderer may ask for a native decision, never supply one."""
from concurrent.futures import Future, TimeoutError
from functools import cached_property
from threading import Event

from .project import ProjectError


_RULES = {
    'read': 'read and share non-private project files',
    'edit': 'edit and create project files without reviewing each diff',
    'terminal': 'run this exact command, even if the project scripts change',
    'output': 'share checked output from all supported commands',
    'context': 'share saved conversations when you select the context action',
}
_ACTIONS = ('access.status', 'access.clear', 'phone.pair', 'phone.unlink')
_BUSY = 'Finish the current action before granting access.'
_STALE = 'The desktop is unavailable or this link has ended.'


def valid_request(name, args):
    if name == 'access.full':
        return args.keys() == {'enabled'} and type(args['enabled']) is bool
    return name in _ACTIONS and not args


class AccessControls:
    def approve_project(self, project, chat, provider, model, kind, summary, detail, *, project_access=True):
        from .home import current_profile
        from .tool_permissions import MissingBirth, require_grant

        if project_access is not True and kind != 'context':
            return False
        require_grant(provider, model, kind, detail)
        title, label = {
            'read': ('Share project files with this model?', 'Allow reads this turn'),
            'edit': ('Apply this change to disk?', 'Apply this change'),
            'terminal': ('Run this command on your computer?', 'Run once'),
            'output': ('Send this output to the model?', 'Share this output'),
            'context': ('Continue with these saved messages?', 'Use this context'),
        }[kind]

        def show():
            if self.writing or kind in ('edit', 'terminal') and getattr(self, 'code_dirty', False):
                raise ProjectError('Save your open edits before running a command or making a change.')
            scope = project, provider, model, kind, detail
            once = project_access is not True
            if once:
                self.permissions.check_once(project)
            else:
                try:
                    if self.permissions.allows(*scope) is True:
                        return True
                except MissingBirth:
                    once = True
            text = (f'Profile: {current_profile()}  ·  Chat: {chat}\nFolder: {project.root}\n'
                    f'Destination: {provider} · {model}\n\n')
            if not once:
                text += (f'Always allow: {_RULES[kind]} in this folder '
                         'for this profile and model, including future sessions. Revoke in Settings.\n\n')
            choice = self.decision(title, text + f'{summary}\n\n{detail}', label,
                                   always=None if once else 'Always allow')
            if choice == 'always' and not once:
                self.permissions.remember(*scope)
                return True
            if choice is not True:
                return False
            self.permissions.check_once(project)
            return True
        return self._exclusive(show)

    def end_phone(self):
        phone, self.phone = getattr(self, 'phone', None), None
        if phone is not None:
            phone.close()

    def leave_project(self):
        self.end_phone()
        if hasattr(self, 'permissions'):
            self.permissions.set_full_access(None, False)

    @cached_property
    def _pending_views(self):
        # Window-local subset of pending. These still guard close, switch and
        # restart, but cannot start a turn or change its permission scope.
        return set()

    def _idle(self):
        return (self.pending <= self._pending_views and not self.writing and self.signing_in is None
                and not self.state['chat']['busy'] and not self.state['chat']['pending']
                and not self.state['review']['locked'])

    def access_request(self, request):
        from .studio import public_error
        name = request.name
        try:
            studio = self.worker.studio
            if not studio.project or request.epoch != studio.epoch:
                raise ProjectError('Open a project first.')
            project = studio.project
            if name == 'phone.unlink':
                self.end_phone()
            elif name == 'access.clear':
                self.permissions.clear(project)
            elif name == 'access.full' and not request.args['enabled']:
                self.permissions.set_full_access(project, False)
            elif name in ('access.full', 'phone.pair'):
                if not self._idle():
                    raise ProjectError(_BUSY)
                self.modal = True
                try:
                    if name == 'phone.pair':
                        self.pair_phone()
                    elif self.confirm(
                        f'Enable Full access for this window?\n\n{project.root}\n\n'
                        'All models in project-enabled chats can read and change files, execute supported '
                        'commands as your OS user, and send output and saved context without further prompts. '
                        'Code can delete data, use the network or access files outside this project. '
                        'Only enable this in a trusted project.\n\nEnds on workspace switch or close. '
                        'Phone messages stay chat only. This does not grant administrator rights.') is True:
                        if (not self._idle() or studio.epoch != request.epoch
                                or studio.project is not project or self.closed):
                            raise ProjectError(_BUSY)
                        self.permissions.set_full_access(project, True)
                finally:
                    self.modal = False
            # A successful pairing must remain visible and revocable even if
            # the independent permission store cannot be read.
            try:
                full = self.permissions.full_access(project)
                count = self.permissions.count(project)
                if type(full) is not bool or type(count) is not int or not 0 <= count < 2**53:
                    raise ValueError
            except Exception:
                self.permissions.set_full_access(None, False)
                full, count = False, None
            data = {'full': full, 'count': count, 'phone': self.phone.status() if self.phone else 'closed'}
            self.reply(id=request.id, data=data)
        except Exception as exc:
            self.reply(id=request.id, error=public_error(exc))

    def queue_phone(self, owner, actions, name, args, result):
        mutation = name != 'state'

        def valid():
            return (self.phone is owner and not self.closed and not self.restarting and not self.modal
                    and self.signing_in is None and self.switching is None and not self.writing
                    and self.state['epoch'] == actions.epoch == self.worker.studio.epoch)

        def publish(state):
            # Both the pending set and window state belong to the GUI thread.
            try:
                if state is not None and not self.closed:
                    self.reply(state=state)
            finally:
                self.pending.discard(result)

        def apply():
            try:
                if not result.set_running_or_notify_cancel():
                    return
                if not valid():
                    raise ValueError(_STALE)
                data = actions.call(name, args, admission=owner.admission(valid))
                if not valid():
                    raise ValueError(_STALE)
            except Exception:
                result.set_exception(ValueError('Action unavailable. Refresh and check the desktop.'))
            else:
                result.set_result(data)
            finally:
                if mutation:
                    try:
                        state = self.worker.studio.state()
                    except Exception:
                        state = None
                    self.wx.CallAfter(publish, state)

        if result.cancelled():
            return
        # Renderer acknowledgements include benign background reads and view
        # saves. Serialize behind them and recheck the actual chat revision.
        if not valid():
            if result.set_running_or_notify_cancel():
                result.set_exception(ValueError(_STALE))
            return
        if mutation:
            # Not a renderer request ID. Unlink remains available, but idle-only
            # actions and ordinary close must wait for the updated native state.
            self.pending.add(result)
        self.worker.jobs.put(apply)

    def pair_phone(self):
        from .phone_actions import PhoneActions
        from .phone_link import PhoneLink
        from .phone_pairing import invite, relay_origin

        origin = relay_origin(self.wx, self.frame)
        if not origin:
            return
        self.end_phone()
        actions = PhoneActions(self.worker.studio)
        ready = Event()

        def confirm(code):
            def check():
                if self.phone is not link or not self.modal or self.closed:
                    return False
                return self.confirm(
                    f'Link this phone? Check that your phone shows the same code:\n\n{code}\n\n'
                    f'{actions.project.root}\n\nThe phone can read conversations, live activity and Mission, '
                    'start or select chats, send chat-only messages and stop the active turn. '
                    'Messages may incur charges. Unlink in Settings.')
            return self._native(check) is True

        def dispatch(name, args):
            # The client requests state immediately after receiving the key.
            # Let the QR dialog exit first, without bypassing the modal guard.
            if not ready.wait(3) or self.phone is not link:
                raise ValueError(_STALE)
            result = Future()
            self.wx.CallAfter(self.queue_phone, link, actions, name, args, result)
            try:
                return result.result(timeout=8)
            except TimeoutError:
                result.cancel()
                raise ValueError('Desktop busy. Check the conversation before trying again.') from None

        try:
            link = PhoneLink(origin, confirm, dispatch)
        except ValueError:
            raise ProjectError('Paste the public relay URL (https:// or wss://) without a path, login or query.') from None
        self.phone = link
        try:
            link.start()
            if not invite(self.wx, self.frame, link):
                self.end_phone()
        except Exception:
            self.end_phone()
            raise ProjectError('Could not link. Check the relay address and try again.') from None
        finally:
            ready.set()
