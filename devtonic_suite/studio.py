"""Small, versioned message boundary shared by the native frame and offline UI."""
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass
import json
from pathlib import Path
import re
import secrets
from urllib.parse import unquote, urlsplit

from . import (browser, electron_history, git_actions, mission, preferences, project_create, project_env,
               worker_profile, worker_store, workspace_state)
from .access_controls import valid_request as access_request
from .desktop_actions import valid_action
from .local_models import valid_request as local_request
from .profile import _unique
from .project import Project, ProjectError
from .project_tabs import valid_request as tab_request
from .setup import valid_request
from .studio_chat import PIN_ACTIONS, ChatController
from .studio_files import FilesController
from .studio_git import GitController
from .studio_insights import InsightsController
from .studio_review import ReviewController
from .workspace_store import WorkspaceStore


@dataclass(frozen=True)
class Request:
    id: int
    epoch: int
    name: str
    args: dict


def local_page(url, entry):
    """Accept only this launcher's file, allowing URL escaping of spaces and UTF-8."""
    try:
        page = urlsplit(url)
        return (page.scheme == 'file' and not page.netloc and not page.query and not page.fragment
                and unquote(page.path, errors='strict') == unquote(urlsplit(entry.as_uri()).path))
    except (ValueError, UnicodeError):
        return False


def _invalid(_):
    raise ValueError('Invalid JSON number')


def _google_request(name, args):
    if not name.startswith('google.'):
        return False
    from .google_workspace import valid_request as valid_google
    return valid_google(name, args)


def _library_request(name, args):
    if not name.startswith('library.'):
        return False
    from .learning_store import valid_request as valid_library
    return valid_library(name, args)


def decode(raw, token):
    if not token or not isinstance(raw, str) or len(raw) > 4_000_000:
        return None
    try:
        data = json.loads(raw, parse_constant=_invalid, object_pairs_hook=_unique)
        if (not isinstance(data, dict) or data.keys() != {'token', 'id', 'epoch', 'name', 'args'}
                or not isinstance(data['token'], str) or not secrets.compare_digest(data.pop('token'), token)
                or not all(type(data[k]) is int and 0 <= data[k] < 2**53 for k in ('id', 'epoch'))
                or not isinstance(data['name'], str)):
            return None
        if data['name'] == 'project.create':
            # A switch makes the page inert. Preserve the authenticated reply ID
            # even on invalid arguments, but never forward a renderer path.
            if not project_create.valid_args(data['args']):
                data['args'] = {}
            return Request(**data)
        if (not isinstance(data['args'], dict)
                or not (valid_request(data['name'], data['args'])
                        or _google_request(data['name'], data['args'])
                        or access_request(data['name'], data['args'])
                        or worker_store.valid_request(data['name'], data['args'])
                        or workspace_state.valid_request(data['name'], data['args'])
                        or tab_request(data['name'], data['args'])
                        or preferences.valid_request(data['name'], data['args'])
                        or _library_request(data['name'], data['args'])
                        or browser.valid_request(data['name'], data['args'])
                        or electron_history.valid_request(data['name'], data['args'])
                        or mission.valid_request(data['name'], data['args'])
                        or project_env.valid_request(data['name'], data['args'])
                        or local_request(data['name'], data['args'])
                        or valid_action(data['name'], data['args'])
                        or git_actions.valid_request(data['name'], data['args'])
                        or (data['name'] == 'ui.theme' and data['args'].keys() == {'theme'}
                            and data['args']['theme'] in ('dark', 'light'))
                        or (data['name'] == 'app.restart' and data['args'].keys() == {'version'}
                            and isinstance(data['args']['version'], str) and len(raw) <= 512
                            and re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:a[0-9]+)?', data['args']['version']))
                        or (data['name'] == 'app.updates' and len(raw) <= 512
                            and data['args'].keys() == {'action'}
                            and data['args']['action'] in ('status', 'check', 'enable', 'disable'))
                        or re.fullmatch(r'(?:files|chat|usage|progress|review)\.[a-z][A-Za-z0-9_-]{0,39}'
                                        r'|project\.pick|ui\.(?:confirm|guard)', data['name']))):
            return None
        return Request(**data)
    except (ValueError, RecursionError, TypeError):
        return None


def public_error(exc):
    # No provider errors, local paths, or tracebacks in the page.
    return str(exc) if isinstance(exc, ProjectError) else 'Could not complete that action. Please try again.'


class Studio:
    """One owner, one queue. Project roots are only supplied by the native picker."""
    def __init__(self, chat=None, *, agent='', setup=None, confirm_history=None, store=None, chains=None, git_host=None):
        self.chat = chat or ChatController()
        self.git_host = git_host
        self.git_version = 0
        self.chains = chains
        self.store = store
        self.saving = False
        self.warning = ''
        self.view = {}
        self.confirm_history = confirm_history
        self.setup = setup
        self.config = preferences.Preferences() if setup else None
        if setup:
            self.chat.use_defaults(setup.default)
            self.chat.check_connection = self._check_route
            self.chat.configure(self.config.runtime())
        self.agent = agent
        self.epoch = 0
        self._bind(None)

    def _bind(self, project):
        self.project = project
        self.files = FilesController(project)
        self.git = GitController(project)
        self.insights = InsightsController(project)
        self.insights.mission.poll()
        self.history = electron_history.ElectronHistory(project, self.confirm_history)
        self.review = ReviewController()
        if self.chains:
            self.chains.bind(project)
            self.chains.poll(self, force=True)

    def state(self):
        return {'project': self.project.root.name if self.project else '', 'epoch': self.epoch,
                'gitVersion': self.git_version, 'trackerVersion': self.insights.mission.version,
                'workspace': {'slot': self.store.slot if self.saving else 0, 'warning': self.warning,
                              'view': self.view.copy()},
                'setup': self.setup.state() if self.setup else None,
                'config': self.config.state() if self.config else None,
                'workers': self.chains.state if self.chains else None,
                'agent': self.agent, 'chat': self.chat.state(), 'review': self.review.state(self.chat)}

    def _check_route(self, provider):
        self.setup.require(provider)
        self.config.check()

    def window_key(self):
        return self.store.window_key() if self.saving else 'blank'

    def pick(self, path):
        project = Project(path)
        remember = self._remember(project)
        # Keep the picker's original identity across the native prompt.
        with project._folder(Path()):
            self.choose(project, remember=remember)

    def create_project(self, target, args):
        if not isinstance(target, project_create.Destination) or args != {'name': target.root.name}:
            raise ProjectError('Choose a name and a parent folder for the project.')
        # A failed outgoing save must block mkdir, not leave an orphan project.
        epoch = self.epoch
        target.check_parent()
        target.guard.check()
        self._before_switch()
        with project_create.new_folder(target) as (project, check_folder):
            remember = self._remember(project)
            self.check_epoch(epoch)
            self._check_switch()
            check_folder(empty=True)
            project.save_mission(None, mission._encode(mission.starter()), stopped=target.guard.cancelled)
            check_folder()

            def commit():
                self.check_epoch(epoch)
                self._check_switch()
                check_folder(commit=True)

            self._switch(project, remember=remember, commit=commit)
        return True

    def _remember(self, project):
        if not self.store:
            return False
        try:
            for row in self.store.recent():
                if row['path'] == str(project.root) and self.store.resolve(row['id']).root == project.root:
                    return True
        except (OSError, ValueError):
            # A new directory at a remembered path needs fresh consent.
            pass
        return bool(self.confirm_history and self.confirm_history(
            f'Remember this workspace on this device?\n\n{project.root}\n\n'
            'Save the folder path, layout, recent file paths, model and effort pins, visible chats and drafts in this profile. '
            'These local copies may contain project information. Do not include secrets. '
            'Nothing is sent to a model on restore. Choose Use temporarily to skip saving.'))

    def reopen(self, key=None):
        """Never trust a path from the renderer or a former directory at this location."""
        if not self.store:
            return
        try:
            candidate = WorkspaceStore() if self.saving else self.store
            opened = candidate.reopen(key)
            if opened is None:
                return
            project, snapshot = opened
            try:
                saved, view = workspace_state.restore(snapshot)
                self._before_switch()
            except Exception:
                candidate.close()
                raise
            self._adopt(candidate, project, saved, view)
        except (OSError, ValueError):
            self.warning = 'Last workspace unavailable. Open a trusted folder or use Workspaces.'

    def _adopt(self, candidate, project, saved, view):
        if candidate is not self.store:
            self.store.close()
        self.store, self.saving, self.view = candidate, True, view
        self.warning = ''
        self.chat.reset_project(project)
        self.chat.restore(saved)
        self._bind(project)
        self.epoch += 1

    def _check_switch(self):
        if self.chat.blocked or self.review.state(self.chat)['locked']:
            raise ProjectError('Finish the current chat or review before switching folders.')

    def _before_switch(self):
        self._check_switch()
        # A failed restore has a warning but no outgoing lease to save.
        if self.saving:
            self._save()
            if self.warning:
                raise ProjectError(self.warning)

    def choose(self, path, *, remember=True, resume=False):
        project = path if path is None or isinstance(path, Project) else Project(path)
        self._before_switch()
        # An ordinary picker can reopen this same window slot.
        if self.saving:
            self.store.close()
            self.saving = False
        self._switch(project, remember=remember, resume=resume)

    def _switch(self, project, *, remember, resume=False, commit=None):
        # Creation can still be cancelled while opening the new slot. Keep the
        # outgoing lease, view and controllers live until the final guard wins.
        candidate, saved, view, warning = None, None, {}, ''
        with ExitStack() as rollback:
            if self.store and project and remember:
                candidate = WorkspaceStore() if self.saving else self.store
                rollback.callback(candidate.close)
                try:
                    saved, view = workspace_state.restore(candidate.open(project, resume=resume))
                except (ValueError, OSError):
                    # Never overwrite a snapshot we couldn't validate or acquire.
                    candidate = None
                    warning = 'Opened temporarily. Could not load or lock the saved workspace.'
            if commit:
                commit()
            if self.saving:
                self.store.close()
            if candidate is not None:
                self.store = candidate
                rollback.pop_all()
        self.saving, self.view, self.warning = candidate is not None, view, warning
        self.chat.reset_project(project)
        if saved:
            self.chat.restore(saved)
        self._bind(project)
        self.epoch += 1

    def _save(self):
        if not self.saving:
            return
        try:
            chat = self.chat.snapshot()
            if 'drafts' in self.view:
                ids = {str(c['id']) for c in chat['items']}
                self.view['drafts'] = {k: v for k, v in self.view['drafts'].items() if k in ids}
            self.store.save({'chat': chat, 'view': self.view})
            self.warning = ''
        except (ValueError, OSError):
            # Do not make a successfully dispatched turn appear safe to replay.
            self.warning = 'Workspace not saved. Check profile permissions and free space before closing.'

    def flush(self):
        if self.chat.blocked or self.review.state(self.chat)['locked']:
            raise ProjectError('Finish the active chat or review before restarting.')
        self._save()
        if self.warning:
            raise ProjectError(self.warning)

    def close(self):
        if self.chains:
            self.chains.bind(None)
        self._save()
        if self.store:
            self.store.close()
        self.saving = False
        self.chat.close()

    def _workspace(self, name, args):
        if name == 'workspace.recent':
            return self.store.recent()
        if name == 'workspace.open':
            project = self.store.resolve(args['id'])
            slot = args.get('slot')
            if not slot:
                self.choose(project)
                return True
            if not any(row['id'] == args['id'] and slot in row['slots'] for row in self.store.recent()):
                raise ProjectError('Choose a saved window from the current list.')
            if (self.saving and self.store.slot == slot and self.project.root == project.root
                    and self.window_key() == args['id']):
                return True
            # Acquire and validate first. A window that's still in use must
            # not drop this window's live chat or release the wrong lease.
            self._before_switch()
            candidate = WorkspaceStore()
            try:
                saved, view = workspace_state.restore(candidate.open(project, slot=slot))
            except Exception:
                candidate.close()
                raise
            self._adopt(candidate, project, saved, view)
            return True
        if name == 'workspace.close':
            self.choose(None)
            return True
        if name == 'workspace.forget':
            item = next((row for row in self.store.recent() if row['id'] == args['id']), None)
            if not item:
                raise ProjectError('Workspace list changed. Refresh it and try again.')
            if self.confirm_history and self.confirm_history(
                    f'Forget the saved workspace for this folder?\n\n{item["path"]}\n\n'
                    'This removes chats, drafts, pins and phone links from all saved windows. No project files will be deleted.'):
                self.store.forget(args['id'])
                return True
            return False
        if name == 'workspace.view' and self.saving:
            update = workspace_state.view_data(args, [c['id'] for c in self.chat.state()['chats']])
            if any(self.view.get(key) != value for key, value in update.items()) or self.warning:
                self.view.update(update)
                self._save()
                if self.warning:
                    raise ProjectError(self.warning)
            return True
        raise ProjectError('Open a saved workspace first.')

    def check_epoch(self, epoch):
        if epoch != self.epoch:
            raise ProjectError('The project changed. Please try again.')

    def phone_action(self, name, args, admission):
        # Native channel only. No provider, tool setting, interrupted prompt or
        # local draft can be supplied by a linked phone.
        if admission is None or name not in ('new', 'select', 'stop', 'send', 'work', 'workerStart', 'workerQueue'):
            raise ProjectError('Unknown phone action.')
        if name != 'stop' and self.review.state(self.chat)['locked']:
            raise ProjectError('Finish the current review or context action first.')
        if name in ('send', 'work', 'workerStart', 'workerQueue'):
            self.chat.check_scope(args['id'], args['version'])
            if self.chat.workspace.resume_history:
                raise ProjectError('Finish the current context action first.')
            if self.setup:
                self._check_route(self.chat.provider)
            if name in ('workerStart', 'workerQueue'):
                if not self.chains:
                    raise ProjectError('Workers unavailable.')
                steps = args['steps'] if name == 'workerStart' else None
                self.chains.start(self, steps, phone_admission=admission)
                return  # Chains saves the receipt in the originating conversation.
            destination = dict(provider=self.chat.provider, model=self.chat.model)
            self.chat.handle('chat.send', {**args, **destination}, phone_admission=admission, phone_work=name == 'work')
        else:
            with admission:
                self.chat.handle('chat.' + name, args)
        self._save()

    def _profile_change(self):
        return worker_profile.profile_access(changing=True) if self.chains else nullcontext()

    def handle(self, epoch, name, args):
        self.check_epoch(epoch)
        if self.store and workspace_state.valid_request(name, args):
            return self._workspace(name, args)
        locked = self.review.state(self.chat)['locked']
        if _library_request(name, args):
            from .learning_store import Library
            if not self.project:
                raise ProjectError('Open a project folder first.')
            library = Library(self.project)
            if name == 'library.read':
                return library.read()
            if locked:
                raise ProjectError('Finish or cancel the current review first.')
            if name == 'library.configure' and args['enabled']:
                before = library.read()
                if before['revision'] != args['revision']:
                    raise ProjectError('Skills & Tools changed. Refresh before continuing.')
                if any(args[k] and not before[k] for k in ('enabled', 'globalEnabled', 'autoReview')):
                    scope = 'project and global entries' if args['globalEnabled'] else 'project entries'
                    review = (' A complex task may use one additional billed request to learn from the request '
                              'and public answer.' if args['autoReview'] else '')
                    if not self.confirm_history or not self.confirm_history(
                            f'Enable learning for {self.project.root}?\n\nShare enabled {scope} from this profile '
                            'with the models you choose for project Chat and desktop-launched workers here. '
                            'They can save and revise project knowledge across sessions. Saved commands still '
                            'follow project permissions.' + review):
                        raise ProjectError('Learning settings were not changed.')
                    self.check_epoch(epoch)
            return library.apply(name, args)
        if self.chains and worker_store.valid_request(name, args):
            if name == 'workers.steer':
                return self.chains.steer(self, args)
            if name in ('workers.start', 'workers.queue', 'workers.recover', 'workers.startRecovered'):
                self.chat.check_scope(args['id'], args['version'])
                if (args['provider'], args['model']) != (self.chat.provider, self.chat.model):
                    raise ProjectError('The worker destination changed. Check the current model.')
                if name == 'workers.recover':
                    return self.chains.recover(self, args)
                options = {'workflow': True} if args.get('workflow') is True else {}
                if name == 'workers.startRecovered':
                    return self.chains.start(self, args['steps'], recovery=args, **options)
                return self.chains.start(self, args.get('steps'), **options)
            return self.chains.control(self, args['run'], name.split('.')[1], args.get('revision'))
        if name == 'env.list' and project_env.valid_request(name, args):
            if not self.project:
                raise ProjectError('Open a project folder first.')
            return project_env.names(self.project, args['target'])
        if self.config and name.startswith('config.') and preferences.valid_request(name, args):
            if name == 'config.schema':
                return {'live': preferences.LIVE, 'portable': preferences.PORTABLE,
                        'defaults': preferences.DEFAULTS, 'personas': preferences.PERSONAS}
            if name == 'config.read':
                return self.config.read()
            if self.chat.blocked or locked:
                raise ProjectError('Finish the current turn, queue or review before saving Config.')
            with self._profile_change():
                saved = self.config.save(args)
            self.chat.configure(self.config.runtime())
            return saved
        if self.setup and name.startswith('setup.'):
            if name not in ('setup.save', 'setup.skip', 'setup.key', 'setup.codex'):
                return self.setup.handle(name, args, self.chat, locked)
            with self._profile_change():
                return self.setup.handle(name, args, self.chat, locked)
        if locked and (
                name in ('files.save', 'files.open', 'progress.save', 'mission.create', 'mission.scan',
                         'mission.applyScan', 'mission.notes', 'mission.phases')
                or name.startswith('chat.') and name != 'chat.stop'):
            raise ProjectError('Finish or cancel the current review first.')
        if name.startswith('history.'):
            return self.history.handle(name, args)
        if name.startswith('mission.'):
            return self.insights.mission.handle(name, args)
        if self.setup:
            if name in ('chat.route', 'chat.pinModel', 'chat.send', 'chat.retry', 'chat.resume'):
                self._check_route(args.get('provider'))
            elif name in ('chat.resetModel', 'chat.followModel'):
                route = self.chat.default_route if name == 'chat.resetModel' else self.chat.workspace_route
                if route[0]:
                    self._check_route(route[0])
                else:
                    self.config.check()
            elif name == 'chat.effort':
                self.config.check()
            elif name == 'chat.profile':
                self.setup.require(self.setup.state()['provider'])
            elif name == 'review.send':
                self.setup.require(self.chat.provider)
        if name.startswith('chat.'):
            result = self.chat.handle(name, args)
            if name == 'chat.send':
                # Admission (including enqueue) and draft removal share one save.
                key = str(args['id'])
                drafts = self.view.get('drafts', {})
                if drafts.get(key, '').strip() == args['text'].strip():
                    self.view['drafts'] = {k: v for k, v in drafts.items() if k != key}
            self._save()
            if self.saving and self.warning and name in PIN_ACTIONS:
                raise ProjectError(self.warning)
            return result
        if name.startswith('files.'):
            return self.files.handle(name, args)
        if name in ('git.status', 'git.diff'):
            return self.git.handle(name, args)
        if name == 'git.review' and self.project and git_actions.valid_request(name, args):
            from .git_runs import review
            return review(self.project, args['run'])
        if name == 'git.action':
            updates_files = args.get('action') in ('pull', 'sync', 'switchBranch')
            try:
                result = git_actions.perform(self, args)
            except Exception:
                # A failed remote verification is not proof that nothing changed.
                if updates_files:
                    self.git_version += 1
                raise
            if result and args['action'] not in ('github', 'login', 'switchAccount', 'logout', 'draftPr', 'createPr', 'mergePr'):
                self.git.invalidate()
            if result and updates_files:
                self.git_version += 1
            return result
        if name.startswith(('usage.', 'progress.')):
            return self.insights.handle(name, args)
        if name.startswith('review.'):
            return self.review.handle(name, args, self.chat, self.files)
        raise ProjectError('Unknown workspace action.')

    def tick(self):
        was_busy = self.chat.workspace.busy
        turn = self.chat.turn
        changed = self.chat.tick()
        if self.insights.mission.poll():
            changed = True
        if self.chains and self.chains.poll(self):
            changed = True
        if was_busy and (not self.chat.workspace.busy or turn != self.chat.turn):
            self._save()
        if self.chat.review_result is not None:
            turn, reply = self.chat.review_result
            self.chat.review_result = None
            self.review.receive(self.chat, turn, reply)
            return True
        return changed
