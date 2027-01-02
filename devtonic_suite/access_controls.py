"""Desktop-only controls. The renderer may ask for a native decision, never supply one."""
from concurrent.futures import Future, TimeoutError
from contextvars import ContextVar
from functools import cached_property
from threading import Event

from .project import ProjectError


_RULES = {
    'read': 'read and share non-private project files',
    'worker_status': 'share worker run status and queue script presence',
    'edit': 'edit and create project files without reviewing each diff',
    'terminal': 'run this exact command, even if the project scripts change',
    'shell': 'run this exact shell text, even if the tools, scripts or files it uses change',
    'output': 'share checked output from all supported commands',
    'context': 'share saved conversations when you select the context action',
}
_ACTIONS = ('access.status', 'access.clear', 'phone.pair', 'phone.unlink',
            'phone.shareWorkerTitles', 'phone.hideWorkerTitles')
_BUSY = 'Finish the current action before granting access.'
_STALE = 'The desktop is unavailable or this link has ended.'
approval_origin = ContextVar('approval_origin', default=None)


def approve_for(current, approve, *args, **options):
    # Keep the callback contract (including non-desktop clients) positional.
    # Concurrent chat and worker requests must not share a mutable owner slot.
    token = approval_origin.set(current)
    try:
        return approve(*args, **options)
    finally:
        approval_origin.reset(token)


def valid_request(name, args):
    if name == 'access.full':
        return args.keys() == {'enabled'} and type(args['enabled']) is bool
    return name in _ACTIONS and not args


class AccessControls:
    phone_record = None
    _phone_windows = None
    _phone_unavailable = False
    _project_decision = False

    def _full_access(self, project):
        """Check the live tab grant, never a saved edit/command rule or renderer state."""
        from .tool_permissions import MissingBirth
        try:
            return self.permissions.full_access(project) is True
        except MissingBirth:
            return False  # This folder only supports one-time decisions.

    def approve_project(self, project, chat, provider, model, kind, summary, detail, *, project_access=True,
                        queue=False, worker_gate=False):
        from .home import current_profile
        from .project_command import routine_command
        from .tool_permissions import MissingBirth, require_grant

        if project_access is not True and kind != 'context':
            return False
        origin = approval_origin.get()  # Capture on the requesting thread, not wx's.
        # Validate one-shot requests without granting or consulting a saved rule.
        envelope = {'gate': 'terminal', 'remove_progress': 'edit', 'git_setup': 'edit',
                    'learning': 'context', 'learning_global': 'edit', 'steer': 'edit'}.get(kind, kind)
        require_grant(provider, model, envelope, detail)
        title, label = {
            'read': ('Share project files with this model?', 'Allow reads this turn'),
            'worker_status': ('Share worker status with this model?', 'Share status this turn'),
            'edit': ('Apply this change to disk?', 'Apply this change'),
            'remove_progress': ('Remove this saved project entry?', 'Remove entry'),
            'git_setup': ('Review this Git action', 'Confirm once'),
            'steer': ('Review this worker change', 'Apply once'),
            'learning': ('Use Skills & Tools with this model?', 'Allow this turn'),
            'learning_global': ('Review a persistent library change', 'Save once'),
            'terminal': ('Run this command on your computer?', 'Run once'),
            'shell': ('Run this shell command on your computer?', 'Run once'),
            'gate': ('Run full project verification?', 'Run full gate once'),
            'output': ('Send this output to the model?', 'Share this output'),
            'context': ('Continue with these saved messages?', 'Use this context'),
        }[kind]

        def current():
            if origin is not None and not origin():
                return False
            if self.writing or envelope in ('edit', 'terminal', 'shell') and getattr(self, 'code_dirty', False):
                raise ProjectError('Save your open edits before running a command or making a change.')
            studio = getattr(getattr(self, 'worker', None), 'studio', None)
            return not self.closed and (not studio or (studio.project is project and self.switching is None
                                                       and not self.restarting))

        def show():
            if not current():
                return False
            studio = getattr(getattr(self, 'worker', None), 'studio', None)
            scope = project, provider, model, kind, detail
            # These requests never offer Always allow. Only the owning worker
            # channel can identify a chain gate, not a standalone Chat command.
            scoped = kind in ('git_setup', 'steer') or (kind == 'gate' and worker_gate is True)
            once = scoped or project_access is not True or kind in ('gate', 'remove_progress', 'learning', 'learning_global')
            if scoped:
                if self._full_access(project):
                    return current()  # Stop, editor and owner can change during permission I/O.
            elif once:
                self.permissions.check_once(project)
            else:
                try:
                    if self.permissions.allows(*scope) is True:
                        return True
                    config = getattr(studio, 'config', None)
                    if config is not None:
                        config.check()
                        if config.state().get('suite.review_tools') is False:
                            if kind in ('read', 'worker_status', 'edit', 'output'):
                                return True
                            if kind == 'terminal' and routine_command(project, detail, queue=queue):
                                return True
                except MissingBirth:
                    once = True
            text = (f'Profile: {current_profile()}  ·  Chat: {chat}\nFolder: {project.root}\n'
                    f'Destination: {provider} · {model}\n\n')
            if not once:
                text += (f'Always allow: {_RULES[kind]} in this folder '
                         'for this profile and model, including future sessions. Revoke in Settings.\n\n')
            if not current():  # Permission and configuration checks may have blocked.
                return False
            self._project_decision = origin or True
            try:
                choice = self.decision(title, text + f'{summary}\n\n{detail}', label,
                                       always=None if once else 'Always allow')
            finally:
                self._project_decision = False
            # The native review runs a nested event loop. A late editor guard
            # or workspace transition must invalidate both Run and Always allow.
            if not current():
                return False
            if choice == 'always' and not once:
                self.permissions.remember(*scope)
                return True
            if choice is not True:
                return False
            self.permissions.check_once(project)
            return True
        # A hidden tab can keep using its own existing grants. Only decision()
        # waits for the user to return, then rechecks the entire request.
        return self._exclusive(show, background=True)

    def end_phone(self):
        phone, self.phone = getattr(self, 'phone', None), None
        if phone is not None:
            phone.close()

    def leave_project(self):
        self.end_phone()
        bus, self._phone_windows = self._phone_windows, None
        if bus:
            bus.close()
        self.phone_record = None
        self._phone_unavailable = False
        if hasattr(self, 'permissions'):
            self.permissions.set_full_access(None, False)

    def restore_phone(self):
        from .phone_actions import PhoneActions
        from .phone_link import PhoneLink
        from .phone_store import PhoneStore
        from .phone_windows import WindowBus
        from .workspace_store import WorkspaceStore

        if not self.state.get('workspace', {}).get('slot'):
            return
        studio = self.worker.studio
        if not studio.saving or studio.epoch != self.state['epoch'] or self.closed:
            return
        actions = PhoneActions(studio)
        try:
            self.phone_record = PhoneStore(studio.store)
            link = PhoneLink.restore(self.phone_record, lambda name, args: self._dispatch_phone(link, actions, name, args))
            if isinstance(studio.store, WorkspaceStore):
                try:
                    self._phone_windows = WindowBus(self.phone_record, self._receive_window)
                except (ImportError, OSError, ProjectError):
                    # A single-window pairing is still usable without discovery.
                    self._phone_windows = None
            if link is not None:
                actions.controls = self.phone_record.controls is True
                actions.work = actions.controls and link.work is True
                self.phone = link
                link.start()
        except Exception:
            # A broken record must not stop workspace startup or be silently replaced.
            self.end_phone()
            self._phone_unavailable = True

    def unlink_phone(self):
        try:
            if self.phone is not None:
                self.phone.close(unlink=True)
                self.phone = None
            elif self._phone_unavailable:
                self.phone_record.clear()
        except Exception:
            raise ProjectError('Could not remove the saved phone link. Check profile permissions and retry.') from None
        self._phone_unavailable = False

    @cached_property
    def _pending_views(self):
        # Window-local subset of pending. These still guard close, switch and
        # restart, but cannot start a turn or change its permission scope.
        return set()

    def _idle(self):
        return (self.pending <= self._pending_views and not self.writing and self.signing_in is None
                and not self.state['chat']['busy'] and not self.state['chat']['pending']
                and not self.state['review']['locked'])

    def _review_worker_titles(self, request, studio, project):
        link = self.phone
        if not link or link.controls is not True or link.status() not in ('linked', 'reconnecting'):
            raise ProjectError('A phone link with Workers is required.')
        if request.name == 'phone.hideWorkerTitles':
            link.set_worker_titles(False)
            return
        if not self._idle():
            raise ProjectError(_BUSY)
        shared = link.windows is True and self._phone_windows is not None
        scope = ('All shared windows in this profile, including windows opened later.' if shared
                 else 'Only this workspace window.')
        self.modal = True
        try:
            answer = self.decision('Share worker titles with the linked phone?',
                f'Linked window: {project.root}\n{scope}\n\n'
                'For recent and future runs, send short titles from the first line of the first and current '
                'stage and one current checklist item. A title can reveal a whole short prompt or private '
                'project details. Only share with a phone you trust.\n\n'
                'No additional controls, files or reports. Hide titles in Settings to stop future sharing. '
                'Changing this folder or closing the linked tab also ends sharing. Already received text cannot be recalled.',
                'Share worker titles')
            if answer is True:
                if (self.phone is not link or self.worker.studio is not studio or studio.project is not project
                        or studio.epoch != request.epoch or not self._idle() or self.closed or self.restarting
                        or self.switching is not None or shared != (link.windows is True and self._phone_windows is not None)):
                    raise ProjectError(_STALE)
                link.set_worker_titles(True)
        finally:
            self.modal = False

    def access_request(self, request):
        from .studio import public_error
        name = request.name
        try:
            studio = self.worker.studio
            if not studio.project or request.epoch != studio.epoch:
                raise ProjectError('Open a project first.')
            project = studio.project
            if name == 'phone.unlink':
                self.unlink_phone()
            elif name in ('phone.shareWorkerTitles', 'phone.hideWorkerTitles'):
                self._review_worker_titles(request, studio, project)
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
                        'All models with project tools in this tab can read and edit files, share checked output, '
                        'saved context and worker status, and start or change worker chains without asking. '
                        'Workers can run full gates, incur charges and continue after you close Suite.\n\n'
                        'Git actions in Chat, Workers and the Git panel can commit, push, share changes with models, '
                        'publish to GitHub and merge pull requests without another prompt. Required checks and '
                        'reviews still apply. GitHub account changes still ask.\n\n'
                        'Desktop Chat and local custom workers can run arbitrary shell commands as you, including '
                        'deleting files outside the project or using the network. Phones with Allow project work '
                        'can use Git setup and start workers. '
                        'Phone work and saved queues can run builds but not a general shell. '
                        'Chat only stays restricted. Enter sudo passwords only in the system prompt.\n\n'
                        'Trust this project and its models before enabling. Applies in the background until you '
                        'turn it off, change folders or close this tab.') is True:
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
            status = 'unavailable' if self._phone_unavailable else self.phone.status() if self.phone else 'closed'
            data = {'full': full, 'count': count, 'phone': status}
            if self.phone and status in ('linked', 'reconnecting'):
                data.update(work=self.phone.work is True,
                            windows=self.phone.windows is True and self._phone_windows is not None)
                if self.phone.controls is True:
                    data['workerTitles'] = self.phone.worker_titles is True
            self.reply(id=request.id, data=data)
        except Exception as exc:
            self.reply(id=request.id, error=public_error(exc))

    def queue_phone(self, owner, actions, name, args, result):
        from .phone_windows import WindowRequest
        from .worker_queue import MissingQueueSelector
        mutation = name != 'state'

        def valid(action=name):
            # A native project approval can sit open indefinitely. The phone
            # can observe or stop work, never accept the prompt or start more.
            interrupt = self._project_decision and action in ('state', 'stop', 'workerStop', 'workerPause')
            connected = self._phone_windows is owner.bus if isinstance(owner, WindowRequest) else self.phone is owner
            return (connected and not self.closed and not self.restarting and (not self.modal or interrupt)
                    and self.signing_in is None and self.switching is None and not self.writing
                    and not (action in ('work', 'workerStart', 'workerQueue') and getattr(self, 'code_dirty', False))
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
                data = actions.call(name, args, admission=owner.admission(valid),
                                    worker_titles=owner.worker_titles is True)
                # Work may have opened its own approval or the editor may now be
                # dirty. Check snapshot visibility, not permission to start again.
                if not valid('state'):
                    raise ValueError(_STALE)
                if self._project_decision:
                    actions.restrict_for_project_decision(data)
                if getattr(self, 'code_dirty', False) and isinstance(data.get('work'), dict):
                    reason = 'Save your open edits on the computer before starting project work.'
                    data['work'].update(canPrompt=False, canStart=False, promptReason=reason, startReason=reason)
            except Exception as error:
                if name == 'workerQueue' and type(error) is MissingQueueSelector and valid('state'):
                    result.set_exception(MissingQueueSelector())
                else:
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

    def _dispatch_phone(self, link, actions, name, args):
        from .phone_link import _valid_action

        if self.phone is not link or not _valid_action(name, args):
            raise ValueError(_STALE)
        bus = self._phone_windows
        if link.windows is not True or actions.controls is not True or not bus:
            if 'window' in args:
                raise ValueError(_STALE)
            # Single-window links get a draft namespace, never a routing ID.
            return dict(self._submit_phone(link, actions, name, args), draftScope=actions.draft_scope)

        def current():
            return (self.phone is link and self._phone_windows is bus and not self.closed and not self.restarting
                    and self.switching is None and self.signing_in is None
                    and self.state['epoch'] == actions.epoch == self.worker.studio.epoch)

        # Route each request independently. Never use a mutable global selection:
        # two phone tabs may be looking at different workspaces on the same link.
        if not current() or name != 'state' and 'window' not in args:
            raise ValueError(_STALE)
        fields = args.copy()
        target = fields.pop('window', bus.id)
        rows = bus.windows()
        if not any(row['id'] == target for row in rows):
            if name != 'state':
                raise ValueError(_STALE)
            target = bus.id  # Recover the switcher on a read only, never replay a write.
        if target == bus.id:
            data = self._submit_phone(link, actions, name, fields)
        else:
            data = bus.forward(link, current, target, name, fields)
        if not current():
            raise ValueError(_STALE)
        return dict(data, window=target, windows=rows)

    def _receive_window(self, permit, name, args):
        from .phone_actions import PhoneActions
        bus = permit.bus
        if self._phone_windows is not bus or self.closed:
            raise ValueError(_STALE)
        # Session tickets must not be reusable by a new pairing or another phone.
        key = (permit.source, permit.channel, permit.work)
        if key not in bus.clients:
            if len(bus.clients) >= 32:
                del bus.clients[next(iter(bus.clients))]
            bus.clients[key] = PhoneActions(self.worker.studio, controls=True, work=permit.work)
        return self._submit_phone(permit, bus.clients[key], name, args)

    def _submit_phone(self, link, actions, name, args):
        result = Future()
        self.wx.CallAfter(self.queue_phone, link, actions, name, args, result)
        try:
            return result.result(timeout=8)
        except TimeoutError:
            result.cancel()
            raise ValueError('Desktop busy. Check the conversation before trying again.') from None

    def pair_phone(self):
        from .phone_actions import PhoneActions
        from .phone_link import PhoneLink
        from .phone_pairing import invite, relay_origin

        if self._phone_unavailable or self.phone is not None and self.phone.status() != 'closed':
            raise ProjectError('Unlink the current phone before linking another.')
        if self.phone_record is None:
            raise ProjectError('Reopen this folder and remember the workspace before linking a phone.')
        self.phone_record.check_identity()
        origin = relay_origin(self.wx, self.frame)
        if not origin:
            return
        actions = PhoneActions(self.worker.studio, controls=True)
        ready = Event()

        requested, answer = Future(), Future()

        def confirm(code):
            # Only the owner sheet can answer. The transport checks expiry again
            # before returning a key. No second prompt or renderer round trip.
            requested.set_result(code)
            return (answer.result() is True and self.phone is link and self.modal and not self.closed
                    and self.worker.studio.epoch == actions.epoch and self.worker.studio.project is actions.project)

        def dispatch(name, args):
            # The client requests state immediately after receiving the key.
            # Let the sheet exit first, without bypassing the modal guard.
            if not ready.wait(3):
                raise ValueError(_STALE)
            return self._dispatch_phone(link, actions, name, args)

        try:
            link = PhoneLink(origin, confirm, dispatch)
        except ValueError:
            raise ProjectError('Paste the public relay URL (https:// or wss://) without a path, login or query.') from None
        self.phone = link
        try:
            link.start()
            if not invite(self.wx, self.frame, link, requested, answer, actions.project.root,
                          can_share=self._phone_windows is not None):
                self.end_phone()
            elif (self.closed or self.phone is not link or self.worker.studio.epoch != actions.epoch
                  or self.worker.studio.project is not actions.project):
                raise ValueError(_STALE)
            else:
                link.remember(self.phone_record)
                actions.work = link.work is True
        except ProjectError:
            # Publication may have succeeded before its final read-back failed.
            # Keep Unlink available, without restoring or replacing that record.
            self._phone_unavailable = True
            self.phone = None
            link.close(unlink=True)
            raise ProjectError('Could not save the link. Check profile permissions, then unlink before trying again.') from None
        except Exception:
            self.end_phone()
            raise ProjectError('Could not link. Check the relay address and try again.') from None
        finally:
            if not answer.done():
                answer.set_result(False)
            ready.set()
