"""Small, versioned message boundary shared by the native frame and offline UI."""
from dataclasses import dataclass
import json
import re
import secrets
from urllib.parse import unquote, urlsplit

from . import browser, electron_history, mission, preferences, project_env
from .desktop_actions import valid_action
from .local_models import valid_request as local_request
from .profile import _unique
from .project import Project, ProjectError
from .setup import valid_request
from .studio_chat import ChatController
from .studio_files import FilesController
from .studio_git import GitController
from .studio_insights import InsightsController
from .studio_review import ReviewController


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


def decode(raw, token):
    if not token or not isinstance(raw, str) or len(raw) > 4_000_000:
        return None
    try:
        data = json.loads(raw, parse_constant=_invalid, object_pairs_hook=_unique)
        if (not isinstance(data, dict) or data.keys() != {'token', 'id', 'epoch', 'name', 'args'}
                or not isinstance(data['token'], str) or not secrets.compare_digest(data.pop('token'), token)
                or not all(type(data[k]) is int and 0 <= data[k] < 2**53 for k in ('id', 'epoch'))
                or not isinstance(data['args'], dict) or not isinstance(data['name'], str)
                or not (valid_request(data['name'], data['args'])
                        or preferences.valid_request(data['name'], data['args'])
                        or browser.valid_request(data['name'], data['args'])
                        or electron_history.valid_request(data['name'], data['args'])
                        or mission.valid_request(data['name'], data['args'])
                        or project_env.valid_request(data['name'], data['args'])
                        or local_request(data['name'], data['args'])
                        or valid_action(data['name'], data['args'])
                        or data['name'] in ('git.status', 'git.diff')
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
    def __init__(self, chat=None, *, agent='', setup=None, confirm_history=None):
        self.chat = chat or ChatController()
        self.confirm_history = confirm_history
        self.setup = setup
        self.config = preferences.Preferences() if setup else None
        if setup:
            self.chat.default_route = setup.default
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
        self.history = electron_history.ElectronHistory(project, self.confirm_history)
        self.review = ReviewController()

    def state(self):
        return {'project': self.project.root.name if self.project else '', 'epoch': self.epoch,
                'setup': self.setup.state() if self.setup else None,
                'config': self.config.state() if self.config else None,
                'agent': self.agent, 'chat': self.chat.state(), 'review': self.review.state(self.chat)}

    def _check_route(self, provider):
        self.setup.require(provider)
        self.config.check()

    def choose(self, path):
        if self.chat.blocked or self.review.state(self.chat)['locked']:
            raise ProjectError('Finish the current chat or review before switching folders.')
        project = Project(path) if path is not None else None
        self.chat.reset_project(project)
        self._bind(project)
        self.epoch += 1

    def check_epoch(self, epoch):
        if epoch != self.epoch:
            raise ProjectError('The project changed. Please try again.')

    def handle(self, epoch, name, args):
        self.check_epoch(epoch)
        locked = self.review.state(self.chat)['locked']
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
            saved = self.config.save(args)
            self.chat.configure(self.config.runtime())
            return saved
        if self.setup and name.startswith('setup.'):
            return self.setup.handle(name, args, self.chat, locked)
        if locked and (
                name in ('files.save', 'files.open', 'progress.save', 'mission.create', 'mission.notes', 'mission.phases')
                or name.startswith('chat.') and name != 'chat.stop'):
            raise ProjectError('Finish or cancel the current review first.')
        if name.startswith('history.'):
            return self.history.handle(name, args)
        if name.startswith('mission.'):
            return self.insights.mission.handle(name, args)
        if self.setup:
            if name in ('chat.route', 'chat.send', 'chat.retry', 'chat.resume'):
                self._check_route(args.get('provider'))
            elif name == 'chat.profile':
                self.setup.require(self.setup.state()['provider'])
            elif name == 'review.send':
                self.setup.require(self.chat.provider)
        if name.startswith('chat.'):
            return self.chat.handle(name, args)
        if name.startswith('files.'):
            return self.files.handle(name, args)
        if name in ('git.status', 'git.diff'):
            return self.git.handle(name, args)
        if name.startswith(('usage.', 'progress.')):
            return self.insights.handle(name, args)
        if name.startswith('review.'):
            return self.review.handle(name, args, self.chat, self.files)
        raise ProjectError('Unknown workspace action.')

    def tick(self):
        changed = self.chat.tick()
        if self.chat.review_result is not None:
            turn, reply = self.chat.review_result
            self.chat.review_result = None
            self.review.receive(self.chat, turn, reply)
            return True
        return changed
