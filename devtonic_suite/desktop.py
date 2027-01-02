"""Native WebKit / WebView2 host for the installed, offline Suite workspace."""
from concurrent.futures import Future, wait
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
from urllib.parse import urlsplit

from . import project_create, project_env, project_tabs, sheets
from .access_controls import AccessControls, approval_origin, valid_request as access_request
from .browser import Browser
from .desktop_actions import open_action, valid_action
from .home import current_profile, notify_started, startup_signal
from .local_models import Library
from .profile import agent_revision
from .project import ProjectError
from .setup import Setup
from .studio import Studio, decode, local_page, public_error
from .studio_chat import ChatController
from .updates import Updater
from .window_chrome import WindowChrome, create_app


_SWITCH = ('workspace.open', 'workspace.close', 'project.pick', 'project.create')
# Explicit allowlist: never ignore an unknown request, project mutation,
# foreground turn, worker launch or linked-phone action during a native grant.
_PASSIVE_VIEWS = ('workspace.view', 'workspace.recent', 'files.list', 'files.search', 'git.status', 'git.diff', 'git.review',
                  'mission.load', 'progress.load', 'history.list', 'setup.catalog', 'config.schema', 'config.read')
_MODEL_BUSY = 'Finish or stop the local model operation before restarting.'


class Worker:
    """Serialize project/session actions away from the GUI. Never block it on model I/O."""
    def __init__(self, studio, deliver, updates, confirm=None, ask_env=None, *, google=None, launch_window=None):
        self.studio = studio
        self.deliver = deliver
        self.updates = updates
        self.library = Library()
        self.confirm = confirm
        self.ask_env = ask_env
        self.google = google
        self.launch_window = launch_window
        self.lookups = {}
        self.closing = self.steering = False
        self.jobs = Queue()
        self.thread = Thread(target=self.run, name='workspace', daemon=True)
        self.thread.start()

    def close(self):
        # The GUI has stopped accepting requests and approval prompts. Hold
        # on to this turn even if the dispatcher retires its session first.
        self.closing = True
        tools = self.studio.chat.workspace.plan.project_tools
        self.jobs.put(None)
        self.thread.join(timeout=1)
        if tools is not None:
            tools.finish_commands()

    def background(self, request, function, *args):
        # Only this worker creates jobs. Network reads must not hold up chat,
        # Stop, folder changes, or closing a window with no unsaved work.
        key = request.name, request.args.get('source')
        previous = self.lookups.get(key)
        if request.name != 'usage.prices' and previous and previous.is_alive():
            raise ProjectError('This action is already running. Please try again shortly.')

        def lookup():
            try:
                data = function(*args)
            except Exception as error:
                self.deliver(id=request.id, error=public_error(error))
            else:
                self.deliver(id=request.id, data=data)

        self.lookups[key] = Thread(target=lookup, daemon=True)
        self.lookups[key].start()

    def _steer(self, studio, request, active):
        # Keep the renderer request pending across the decision. Only the
        # confirmation waits off-queue; admission and replies stay serialized.
        if self.steering:
            raise ProjectError('Finish the current worker change first.')
        chains = studio.chains
        if not chains:
            raise ProjectError('Workers unavailable.')

        def current():
            return not self.closing and self.studio is studio and (active is None or active(self))

        confirm = chains.prepare_steer(studio, request.args, current=current)
        decision = Future()

        def finish():
            self.steering = False
            if self.closing:
                return
            reply = {'id': request.id}
            try:
                admit = decision.result(timeout=0)
                reply['data'] = admit()
            except Exception as error:
                reply['error'] = public_error(error)
            if studio.chains is chains and studio.epoch == request.epoch:
                chains.poll(studio, force=True)
            self.deliver(**reply, state=studio.state())

        def review():
            try:
                decision.set_result(confirm())
            except Exception as error:
                decision.set_exception(error)
            # No waiting on the owner or on a wx callback after shutdown.
            if not self.closing:
                self.jobs.put(finish)

        Thread(target=review, name='worker-change', daemon=True).start()
        self.steering = True

    def run(self):
        studio = self.studio
        while True:
            try:
                job = self.jobs.get(timeout=.08 if studio.chat.workspace.busy else 1 if studio.chains else None)
            except Empty:
                job = ()
            if job is None:
                self.closing = True
                self.library.cancel()
                if self.google:
                    self.google.cancel()
                studio.close()
                return
            if callable(job):
                # Only the native frame can enqueue a handoff or a linked-phone action.
                job()
                continue
            if job:
                request, target = job
                reply = {'id': request.id}
                warning = studio.warning if request.name == 'workspace.view' else None
                try:
                    studio.check_epoch(request.epoch)
                    if request.name == 'project.pick':
                        studio.pick(target)
                    elif request.name == 'project.create':
                        reply['data'] = studio.create_project(target, request.args)
                    elif request.name == 'workers.steer':
                        self._steer(studio, request, target)
                        continue
                    elif request.name == 'workspace.new':
                        self.background(request, self.launch_window, studio.window_key())
                        continue
                    elif request.name == 'google.cancel':
                        self.google.cancel()
                        reply['data'] = True
                    elif request.name.startswith('google.'):
                        self.background(request, self.google.handle, request.name, request.args)
                        continue
                    elif request.name == 'env.prompt':
                        args = request.args
                        studio.chat.check_env(args['id'], args['version'])
                        if studio.review.state(studio.chat)['locked']:
                            raise ProjectError('Finish or cancel the file review first.')
                        reply['data'] = self.ask_env(studio.project, args['key'], args['target'])
                    elif request.name == 'app.updates':
                        reply['data'] = self.updates.action(request.args['action'])
                    elif request.name == 'usage.prices' and not request.args:
                        self.background(request, studio.insights.find_prices)
                        continue
                    elif request.name == 'setup.refresh':
                        self.background(request, studio.setup.refresh, request.args['source'])
                        continue
                    elif request.name == 'local.list':
                        self.background(request, self.library.list)
                        continue
                    elif request.name == 'local.status':
                        reply['data'] = self.library.status()
                    elif request.name == 'local.cancel':
                        reply['data'] = self.library.cancel(request.args['job'])
                    elif request.name in ('local.start', 'local.pull', 'local.run'):
                        if studio.chat.blocked or studio.review.state(studio.chat)['locked']:
                            raise ProjectError('Finish the current turn, queue or review before loading a model.')
                        reply['data'] = self.library.begin(request.name[6:], request.args.get('model', ''), self.confirm)
                    else:
                        reply['data'] = studio.handle(request.epoch, request.name, request.args)
                except Exception as error:
                    reply['error'] = public_error(error)
                if (request.name.startswith(('chat.', 'review.', 'project.', 'setup.', 'workers.'))
                        or request.name in ('config.save', 'workspace.open', 'workspace.close', 'git.action')
                        or warning is not None and studio.warning != warning):
                    reply['state'] = studio.state()
                self.deliver(**reply)
            if (studio.chat.workspace.busy or studio.chains) and studio.tick() is True:
                self.deliver(state=studio.state())
                offer = studio.chat.take_request()
                if offer and self.ask_env:
                    # Still on the serialized worker. A project switch or queued
                    # send cannot cross the native prompt's check/write window.
                    try:
                        self.ask_env(studio.project, *offer, automatic=True)
                    except Exception:
                        self.deliver(envError=True)


class Desktop(AccessControls):
    _creation_guard = None
    tabs = theme = None
    normal_close = restarting = False

    def __init__(self, root, *, project=None, updates=None, lease=None, tabs=None):
        import wx
        import wx.html2 as html
        from .google_workspace import GoogleWorkspace
        from .tool_permissions import ToolPermissions
        from .worker_chains import Chains
        from .workspace_store import WorkspaceStore

        self.wx = wx
        self.root = root
        self.updates = updates or Updater()
        self.lease, self.restarting = lease, False
        self.normal_close = False
        self.entry = root / 'ui' / 'index.html'
        self.token = secrets.token_urlsafe(32)
        self.ready = self.closed = self.modal = False
        self.dirty = self.writing = self.code_dirty = False
        self.pending = set()
        self.switching = None
        self.signing_in = None
        self.permissions = ToolPermissions()
        self.phone = None
        self.setup = Setup(self.ask_key, self.open_browser, self.launch_profile)
        studio = Studio(ChatController(approve=self.approve_project, launch_chain=self.launch_chain,
                                       check_editor=self.check_editor),
                        chains=Chains(root, self.confirm_chain, self.approve_project),
                        agent=agent_revision(root / 'launch.py') or '', setup=self.setup,
                        confirm_history=self.confirm_model, store=WorkspaceStore(), git_host=self)
        resume = 'blank' if tabs else os.environ.pop('DEVTONIC_SUITE_WORKSPACE', '')
        if project is not None:
            studio.choose(project)
        elif resume != 'blank' and not self.setup.state()['firstRun']:
            studio.reopen(resume)
        self.state = studio.state()
        backend = html.WebViewBackendEdge if sys.platform == 'win32' else html.WebViewBackendWebKit
        if not self.entry.is_file() or not html.WebView.IsBackendAvailable(backend):
            raise RuntimeError('System webview unavailable')
        self.tabs = tabs or project_tabs.ProjectTabs()
        if tabs:
            self.frame, self.chrome = tabs.active.frame, tabs.active.chrome
        else:
            frame = self.frame = wx.Frame(None, title=self.window_title())
            self.chrome = WindowChrome(frame)
            frame.SetMinSize(frame.FromDIP((800, 560)))
            area = wx.GetClientDisplayRect()
            wanted = frame.FromDIP((1440, 900))
            frame.SetSize(min(wanted.width, area.width), min(wanted.height, area.height))
            frame.Centre()
            if sys.platform != 'darwin':
                frame.SetIcon(wx.Icon(str(root / 'suite.png'), wx.BITMAP_TYPE_PNG))
            frame.Bind(wx.EVT_CLOSE, self.tabs.close)
        try:
            self.view = sheets.workspace(wx, self.frame, lambda parent: self._create_view(parent, html, backend),
                                         self._backdrop)
            self.browser = Browser(self.view.GetParent())
            google = GoogleWorkspace(pick_client=self.pick_google_client, open_browser=self.open_google,
                                     confirm=self.confirm_google)
            self.worker = Worker(studio, self.deliver, self.updates, self.confirm_model, self.ask_env,
                                 google=google, launch_window=self.new_window)
            self.tabs.add(self)
            if not tabs:
                self.frame.Show()
            self.view.LoadURL(self.entry.as_uri())
        except Exception:
            if tabs and self in tabs.items:
                tabs.remove(self)
            else:
                studio.close()
                if not tabs:
                    self.frame.Destroy()
                elif hasattr(self, 'view'):
                    self.view.GetParent().Destroy()
            raise

    def _create_view(self, parent, html, backend):
        wx = self.wx
        view = html.WebView.New(parent, backend=backend)
        view.EnableHistory(False)
        view.EnableAccessToDevTools(False)
        view.EnableBrowserAcceleratorKeys(False)
        view.EnableContextMenu(False)
        view.Bind(html.EVT_WEBVIEW_NAVIGATING, self.navigating)
        view.Bind(html.EVT_WEBVIEW_NEWWINDOW, lambda event: event.Veto())
        view.Bind(wx.PyEventBinder(html.wxEVT_WEBVIEW_DOWNLOAD_REQUESTED, 1), lambda event: event.Veto())
        view.Bind(html.EVT_WEBVIEW_LOADED, self.loaded)
        view.Bind(html.EVT_WEBVIEW_ERROR, self._load_failed)
        view.Bind(html.EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED, self.message)
        if not view.AddScriptMessageHandler('suite'):
            raise RuntimeError('Native messaging unavailable')
        return view

    def new_tab(self):
        Desktop(self.root, updates=self.updates, lease=self.lease, tabs=self.tabs)

    def update_profile(self, *, config=None, settings=None):
        def update():
            studio = self.worker.studio
            if self.closed or studio.chat.blocked or studio.review.state(studio.chat)['locked']:
                return  # Existing on-disk revision checks still fail closed.
            if config is not None:
                studio.chat.configure(config.runtime())
                studio.config = config
            else:
                studio.setup.use_defaults(settings)
                studio.chat.use_defaults(studio.setup.default)
            self.deliver(state=studio.state())
        self.worker.jobs.put(update)

    def _load_failed(self, event):
        if not self.ready and not self.closed and self in self.tabs.items and len(self.tabs.items) > 1:
            self.tabs.remove(self)
            self.tabs.active.send('projectTabError', 'Could not load the new project tab.')

    def navigating(self, event):
        if self.ready or not (event.GetURL() == 'about:blank' or local_page(event.GetURL(), self.entry)):
            event.Veto()

    def window_title(self):
        project = self.state.get('project', '')
        slot = self.state.get('workspace', {}).get('slot')
        suffix = f' · Window {slot}' if slot else ''
        return f'{project}{suffix}' if project else ' '

    def loaded(self, event):
        if not self.closed and not self.ready and local_page(event.GetURL(), self.entry):
            self.ready = True
            self.restore_phone()
            self.send('startStudio', {'token': self.token, 'state': self.state, 'newTab': self.tab_id != 1})
            self.tabs.refresh()
            if self.tab_id == 1:
                notify_started()

    def send(self, callback, payload):
        if self.closed or not self.ready or not local_page(self.view.GetCurrentURL(), self.entry):
            return
        # The callback is constant. No part of a filename, draft or response is executable.
        data = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
        self.view.RunScriptAsync(f'window.{callback}({data});void 0')

    def deliver(self, **reply):
        if not self.closed:
            self.wx.CallAfter(self.reply, **reply)

    def reply(self, **reply):
        if self.closed:
            return
        if reply.get('envError'):
            if not self.modal and self._active():
                self.modal = True
                try:
                    sheets.notice(self.wx, self.frame, 'Could not open the variable editor',
                                  'Open Secrets to review the file and try again.')
                finally:
                    self.modal = False
            return
        self.pending.discard(reply.get('id'))
        if self.tabs:
            self.tabs.finish_profile(self, reply)
        if 'id' in reply and reply['id'] == getattr(self, '_git_pending', None):
            self._git_pending = None
        self._pending_views.discard(reply.get('id'))
        if reply.get('id') == self.signing_in:
            self.signing_in = None
        if 'state' in reply:
            switched = reply['state']['epoch'] != self.state['epoch']
            if switched:
                self.leave_project()
                self.browser.close()
                self.dirty = self.writing = self.code_dirty = False
            self.state = reply['state']
            if switched:
                self.restore_phone()
                if self._active():
                    self.frame.SetTitle(self.window_title())
        self.send('receiveStudio', reply)
        if self.tabs and 'state' in reply:
            self.tabs.refresh()
        if 'id' in reply and reply['id'] == getattr(self, 'switching', None):
            self.switching = None
            self._creation_guard = None
            self.view.Enable(True)

    def confirm(self, text):
        return sheets.confirm(self.wx, self.frame, text)

    def _active(self):
        return not self.tabs or self.tabs.active is self

    def _native(self, action):
        # Invoked only by host workers. No secret or authorization URL
        # is part of a Request, a job queue entry or a message to the renderer.
        result = Future()
        origin = approval_origin.get()

        def cancel():
            if result.done():
                return
            if self._project_decision is origin:
                # The sheet is pumping this event. Let its own callback unwind.
                sheets.cancel_decision(self.frame)
            else:
                if self.tabs:
                    self.tabs.discard(self, run)
                result.set_result(False)

        def run():
            if result.done():
                return
            try:
                result.set_result(None if self.closed else action())
            except project_tabs.InactiveTab:
                self.tabs.defer(self, run)
            except ProjectError as exc:
                result.set_exception(exc)
            except Exception:
                result.set_exception(RuntimeError('Review panel unavailable.'))

        if self.closed:
            return None
        self.wx.CallAfter(run)
        # A hidden tab may never be selected again. Check on the originating
        # thread, not a GUI timer: a worker's Stop can come from another window.
        cancelling = False
        while origin is not None and not wait([result], timeout=.25).done:
            if self.closed:
                return False  # The frame can exit before either CallAfter runs.
            if cancelling:
                continue
            try:
                if origin():
                    continue
            except Exception:
                pass  # An unverifiable owner cannot keep a decision alive.
            self.wx.CallAfter(cancel)
            cancelling = True
        return result.result()

    def decision(self, title, description, allow, *, always=None):
        """A native, deny-by-default decision. No renderer method can grant it."""
        if not self._active():
            raise project_tabs.InactiveTab
        return sheets.decision(self.wx, self.frame, title, description, allow, always=always)

    def _exclusive(self, action, *, background=False):
        def prompt():
            if self.closed or self.signing_in is not None:
                return False
            if self.modal or (self.tabs and self._active() and getattr(self.frame, '_reviewing', False) is True):
                if self.tabs:
                    raise project_tabs.InactiveTab
                return False
            if not background and not self._active():
                raise project_tabs.InactiveTab
            self.modal = True
            try:
                return action()
            finally:
                self.modal = False
        return self._native(prompt)

    def confirm_model(self, text):
        return self._exclusive(lambda: self.confirm(text))

    def check_editor(self, project):
        # Only read host state here. At launch the GUI can be waiting for
        # command cleanup on close, so never wait on wx or ask for consent.
        if (self.closed or self.switching is not None or self.restarting
                or self.worker.studio.project is not project):
            raise ProjectError('The workspace changed. Please try again.')
        if self.writing or self.code_dirty:
            raise ProjectError('Save your open edits before running a command or making a change.')

    def _steer_current(self, worker):
        # Local flags only: this is also the journal's last cancellation check.
        return (self.worker is worker and self._active() and not self.closed and not self.restarting
                and self.switching is None and self.signing_in is None and not self.writing and not self.code_dirty)

    def _git_current(self, project):
        # Git marks its own write as pending, so the Chat writing guard does not apply.
        return (not self.closed and self.switching is None and not self.restarting
                and not self.code_dirty and self.signing_in is None and self.worker.studio.project is project
                and getattr(self, '_git_pending', None) in self.pending)

    def git_guard(self, project):
        if self._native(lambda: not self.modal and self._git_current(project)) is not True:
            raise ProjectError('Save the editor and review Git in the current workspace again.')

    def confirm_git(self, message, *, project=None):
        title, _, details = message.partition('\n\n')

        def prompt():
            if project is not None:
                if not self._git_current(project):
                    return False
                studio, request = self.worker.studio, self._git_pending
                if studio.chat.workspace.project_access is True and self._full_access(project):
                    return (self._git_current(project) and self._git_pending == request and self.worker.studio is studio
                            and studio.chat.workspace.project_access is True)
            return sheets.decision(self.wx, self.frame, title, details or message, 'Confirm', section='Git')

        return self._exclusive(prompt) is True

    def github_device(self, code):
        # No login URL, code or response supplied by the renderer.
        if not isinstance(code, str) or not re.fullmatch('[A-Z0-9]{4}-[A-Z0-9]{4}', code):
            return False

        def connect():
            if not self.wx.LaunchDefaultBrowser('https://github.com/login/device'):
                return False
            return self.decision('Sign in to GitHub', 'Enter this one-time code only at github.com/login/device:'
                                 f'\n\n{code}\n\nReturn here after authorizing GitHub CLI.', 'Continue')
        return self._exclusive(connect) is True

    def confirm_chain(self, description):
        origin = approval_origin.get()
        studio = self.worker.studio
        project = studio.project

        def current():
            self.check_editor(project)
            return (self.worker.studio is studio and studio.chat.workspace.project_access is True
                    and (origin is None or origin()))

        def prompt():
            if not current():
                return False
            full = self._full_access(project)
            if not current():
                return False
            if full:
                return True
            # Only a live turn has a cancellable decision. Panel starts stay modal.
            self._project_decision = origin or False
            try:
                return self.decision('Start this worker chain?', description, 'Start worker chain')
            finally:
                self._project_decision = False
        # A background project can use its own grant. decision() still waits
        # for this tab to become active if a human needs to review the launch.
        return self._exclusive(prompt, background=True)

    def launch_chain(self, plan, steps):
        # Keep the turn waiting on its own decision, not the queue serving Stop.
        worker = self.worker
        studio = worker.studio

        def guard(project):
            if self.worker is not worker or worker.studio is not studio or self.signing_in is not None:
                raise ProjectError('The workspace changed. Please try again.')
            self.check_editor(project)

        def on_owner(action):
            result = Future()

            def submit():
                try:
                    guard(studio.project)
                    result.set_result(action())
                except Exception as exc:
                    result.set_exception(exc)
                if not self.closed and self.worker is worker and worker.studio is studio:
                    self.deliver(state=studio.state())

            if self.closed:
                raise ProjectError('Window closed.')
            worker.jobs.put(submit)
            # Closing can put the shutdown sentinel just ahead of this job.
            while not wait([result], timeout=.25).done:
                if self.closed or not worker.thread.is_alive():
                    raise ProjectError('Window closed.')
            return result.result()

        return studio.chains.start(studio, steps, plan=plan, on_owner=on_owner, check_editor=guard)

    def confirm_google(self, text):
        return self._exclusive(lambda: sheets.decision(self.wx, self.frame, 'Confirm Google action', text,
                                                       'Confirm', section='Google Workspace'))

    def pick_google_client(self):
        def pick():
            wx = self.wx
            with wx.FileDialog(self.frame, 'Select Google OAuth Desktop client JSON',
                               wildcard='Desktop client JSON (*.json)|*.json',
                               style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as dialog:
                if dialog.ShowModal() == wx.ID_OK:
                    return Path(dialog.GetPath())
        return self._exclusive(pick) or None

    def open_google(self, url):
        parsed = urlsplit(url)
        if ((parsed.scheme, parsed.netloc, parsed.path) != ('https', 'accounts.google.com', '/o/oauth2/v2/auth')
                or not parsed.query or parsed.fragment or not url.isprintable()):
            return False
        return bool(self._exclusive(lambda: self.wx.LaunchDefaultBrowser(url)))

    def ask_env(self, project, key, target, *, automatic=False):
        def prompt():
            if (not self._active() or self.modal or self.writing or self.signing_in is not None or not project
                    or automatic and self.pending):
                if automatic:
                    return False  # Still available in Secrets, never stack a dialog.
                raise ProjectError('Finish the current action first.')
            self.modal = True
            try:
                return project_env.ask(self.frame, project, key, target)
            finally:
                self.modal = False
        return self._native(prompt)

    def ask_key(self, label):
        def prompt():
            if not self._active():
                raise project_tabs.InactiveTab
            if self.modal:
                return None
            self.modal = True
            try:
                return sheets.entry(self.wx, self.frame, 'Settings  /  Connections', f'Connect {label}',
                                    f'Save a key for the “{current_profile()}” profile on this computer. '
                                    'This replaces any previous key for this provider.',
                                    'API key', 'Save key', masked=True)
            finally:
                self.modal = False
        return self._native(prompt)

    def open_browser(self, url):
        parsed = urlsplit(url)
        if ((parsed.scheme, parsed.netloc, parsed.path) != ('https', 'auth.openai.com', '/oauth/authorize')
                or not parsed.query or parsed.fragment or not url.isprintable()):
            return False
        return bool(self._native(lambda: self._active() and self.wx.LaunchDefaultBrowser(url)))

    def new_window(self, workspace):
        if not self.launch_profile(current_profile(), workspace):
            raise ProjectError('The other window did not finish opening. Check before trying again.')
        return True

    def launch_profile(self, name, workspace=''):
        # Always start the adjacent isolated launcher, never a project executable.
        env = os.environ.copy()
        for key in ('DEVTONIC_SUITE_MODEL', 'DEVTONIC_SUITE_PROVIDER', 'HERMES_HOME', 'WEBVIEW2_USER_DATA_FOLDER'):
            env.pop(key, None)
        env['DEVTONIC_SUITE_PROFILE'] = name
        if workspace:
            env['DEVTONIC_SUITE_WORKSPACE'] = workspace
        with startup_signal() as (signal, ready):
            env['DEVTONIC_SUITE_WINDOW'] = signal
            child = subprocess.Popen([sys.executable, '-I', '-B', self.root / 'launch.py'],
                                     cwd=self.root, env=env, close_fds=True)
            Thread(target=child.wait, name='profile-window', daemon=True).start()
            deadline = monotonic() + 15
            while child.poll() is None and monotonic() < deadline:
                if ready():
                    return True
                sleep(.05)
        return False

    def _backdrop(self, active):
        self.browser.suspend(active)
        self.send('showReviewBackdrop', active)

    def _browser_ack(self, request, ready):
        if self.closed:
            return
        if request.epoch != self.state['epoch']:
            self.reply(id=request.id, error='The workspace changed. Please try again.')
            return
        try:
            accepted = ready.result(timeout=0)
        except Exception as error:
            self.reply(id=request.id, error=public_error(error))
        else:
            self.reply(id=request.id, data=accepted)

    def _reload_editor(self, request):
        # Serialized with opens, saves and reviews. The inactive page may only
        # refresh its own exact clean buffer, never open a new path or search hit.
        studio = self.worker.studio
        try:
            files = studio.files
            self.check_editor(studio.project)
            if (files.document is None or request.args['path'] != files.document.path.as_posix()
                    or request.args['revision'] != files.revision):
                raise ProjectError('The open file changed. Reload it in Code.')
            data = studio.handle(request.epoch, 'files.open', {'path': request.args['path']})
        except Exception as error:
            self.deliver(id=request.id, error=public_error(error))
        else:
            self.deliver(id=request.id, data=data)

    def message(self, event):
        if self.closed or not self.ready or not local_page(self.view.GetCurrentURL(), self.entry):
            return
        request = decode(event.GetString(), self.token)
        if request is None or request.id in self.pending:
            return
        name, args = request.name, request.args
        locked = self.modal or getattr(self, 'switching', None) is not None
        if (getattr(self, '_git_pending', None) is not None and not (name == 'access.full' and args['enabled'] is False)
                and name not in ('ui.guard', 'ui.theme', 'workspace.view', 'browser.place', 'browser.close',
                                 'access.status', 'app.updates', 'chat.stop', 'workers.stop')):
            self.reply(id=request.id, error='Wait for the Git action to finish.')
            return
        if (request.epoch != self.state['epoch'] or getattr(self, 'restarting', False)
                or locked and name not in ('ui.guard', 'workspace.view', 'ui.theme', 'browser.place', 'browser.close')):
            self.reply(id=request.id, error='The workspace changed. Please try again.')
            return
        if name == 'ui.theme':
            self.theme = args['theme']
            if self._active():
                self.chrome.apply(self.theme)
            self.reply(id=request.id, data=True)
            return
        if not self._active() and name not in _PASSIVE_VIEWS and name not in (
                'ui.guard', 'browser.place', 'browser.close', 'access.status', 'local.status', 'usage.prices', 'files.reload'):
            self.reply(id=request.id, error='Return to this project tab first.')
            return
        if project_tabs.valid_request(name, args):
            try:
                changed = self.tabs.dispatch(self, name, args)
                if not self.closed:
                    self.reply(id=request.id, data=changed)
            except Exception as error:
                self.reply(id=request.id, error=public_error(error))
            return
        if access_request(name, args):
            self.access_request(request)
            return
        if name == 'app.restart':
            self._restart(request.id, args['version'])
            return
        if name == 'app.updates' and args['action'] == 'status':
            self.reply(id=request.id, data=self.updates.action('status'))
            return
        if name in ('ui.scale', 'browser.open', 'browser.place', 'browser.close'):
            try:
                if name == 'ui.scale':
                    self.view.SetZoomFactor(args['percent'] / 100)
                    self.reply(id=request.id, data=True)
                elif name == 'browser.place':
                    self.browser.place(args['box'])
                    self.reply(id=request.id, data=True)
                elif name == 'browser.close':
                    self.browser.close()
                    self.reply(id=request.id, data=True)
                else:
                    self.pending.add(request.id)
                    ready = self.browser.open(args['url'])
                    ready.add_done_callback(lambda result: self._browser_ack(request, result))
            except Exception as error:
                self.reply(id=request.id, error=public_error(error))
            return
        if name == 'ui.guard':
            if (args.keys() in ({'dirty', 'writing'}, {'dirty', 'writing', 'codeDirty'})
                    and all(type(x) is bool for x in args.values())):
                # A guard notification can represent another dirty tab even if
                # the aggregate flags match. A later clear cannot renew consent.
                if self._creation_guard is not None and not self._creation_guard.cancel():
                    # The worker committed the switch; its GUI reply is still in flight.
                    self.reply(id=request.id, error='The workspace changed. Please try again.')
                    return
                self.dirty, self.writing = args['dirty'], args['writing']
                self.code_dirty = args.get('codeDirty', self.dirty)
                if self.tabs:
                    self.tabs.refresh()
            self.reply(id=request.id)
            return
        if name == 'setup.cancel':
            if self.signing_in is not None:
                self.setup.cancel.set()
            self.reply(id=request.id, data=self.signing_in is not None)
            return
        if (self.signing_in is not None and name != 'workspace.view') or (self.writing and (
                name.startswith('setup.') and name not in ('setup.catalog', 'setup.refresh')
                or name in ('local.start', 'local.pull', 'local.run', 'env.prompt'))):
            self.reply(id=request.id, error='Finish the current action first.')
            return
        if name == 'files.reload':
            if self.writing or self.code_dirty or args.keys() != {'path', 'revision'}:
                self.reply(id=request.id, error='Save or discard open edits before reloading.')
                return
            self.pending.add(request.id)
            self.worker.jobs.put(lambda: self._reload_editor(request))
            return
        if valid_action(name, args):
            if self.pending or self.writing:
                self.reply(id=request.id, error='Finish the current action first.')
                return
            self.modal = True
            try:
                opened = open_action(name, args, self.worker.studio.project, self.confirm, self.wx.LaunchDefaultBrowser)
                self.reply(id=request.id, data=opened)
            except Exception as error:
                self.reply(id=request.id, error=public_error(error))
            finally:
                self.modal = False
            return
        if name == 'git.action':
            if not self._idle() or self.code_dirty:
                self.reply(id=request.id, error='Save your edits and finish the current action before using Git.')
                return
            self._git_pending = request.id
        if self.tabs and name in ('config.save', 'setup.save', 'setup.codex', 'setup.key'):
            try:
                self.tabs.begin_profile(self, request)
            except ProjectError as error:
                self.reply(id=request.id, error=str(error))
                return
        if name == 'setup.codex':
            self.setup.cancel.clear()
            self.signing_in = request.id
        if name in ('workspace.open', 'workspace.close'):
            if self.writing or self.pending:
                self.reply(id=request.id, error='Finish the current action before changing workspaces.')
                return
            if self.dirty:
                self.modal = True
                try:
                    if not self.confirm('Discard unsaved changes and switch workspaces?'):
                        self.reply(id=request.id, data=False)
                        return
                finally:
                    self.modal = False
        path = None
        if name in ('project.pick', 'project.create', 'ui.confirm'):
            self.modal = True
            try:
                if name == 'ui.confirm':
                    text = args.get('message')
                    self.reply(id=request.id, data=isinstance(text, str) and 0 < len(text) <= 2048
                               and self.confirm(text))
                    return
                creating = name == 'project.create'
                if creating and not args:
                    raise ProjectError('Enter a single, non-private folder name without path separators.')
                if (args and not creating) or self.writing or self.pending or (creating and not self._idle()):
                    raise ProjectError('Finish the current action before changing folders.')
                if creating:
                    self._creation_guard = project_create.SwitchGuard()
                dirty = self.dirty or (creating and self.code_dirty)
                if dirty and not self.confirm('Discard unsaved changes and drafts and switch projects?'):
                    self.reply(id=request.id, data=False)
                    return
                wx = self.wx
                title = f'Choose a parent folder to create “{args["name"]}”' if creating else 'Open project folder'
                with wx.DirDialog(self.frame, title, style=wx.DD_DIR_MUST_EXIST) as picker:
                    if picker.ShowModal() != wx.ID_OK:
                        self.reply(id=request.id, data=False)
                        return
                    path = Path(picker.GetPath())
                if creating:
                    # A modal picker runs a nested event loop. Recheck writes,
                    # drafts and the workspace before handing off the selection.
                    if (request.epoch != self.state['epoch'] or self.pending or not self._idle()
                            or self.closed or self.restarting or self.switching is not None
                            or not dirty and (self.dirty or self.code_dirty)):
                        raise ProjectError('The workspace changed. Please try again.')
                    self._creation_guard.check()
                    path = project_create.select(path, args['name'], guard=self._creation_guard)
            except Exception as error:
                self.reply(id=request.id, error=public_error(error))
                return
            finally:
                self.modal = False
                if not isinstance(path, project_create.Destination):
                    self._creation_guard = None
        if name in _SWITCH:
            # Keep the old workspace read-only until this exact request either
            # fails or publishes its replacement. Catalog locks can take time.
            self.switching = request.id
            self.view.Enable(False)
        if name not in ('usage.prices', 'setup.refresh', 'local.list', 'local.status'):
            self.pending.add(request.id)
            if name in _PASSIVE_VIEWS:
                self._pending_views.add(request.id)
        self.worker.jobs.put((request, self._steer_current if name == 'workers.steer' else path))

    def _start_restart(self, operation):
        self.worker.jobs.put(operation)

    def _restart(self, request_id, version):
        if self.tabs and len(self.tabs.items) > 1:
            self.reply(id=request_id, error='Close the other project tabs before restarting Suite.')
            return
        chat = self.state['chat']
        if self.worker.library.status()['busy']:
            self.reply(id=request_id, error=_MODEL_BUSY)
            return
        if (self.dirty or self.writing or self.pending or self.signing_in is not None or chat['busy']
                or chat['pending'] or self.state['review']['locked'] or self.state['workspace']['warning']):
            self.reply(id=request_id, error='Save changes and finish pending work before restarting.')
            return
        status = self.updates.action('status')
        if (not self.lease or not status.get('enabled') or status.get('phase') != 'ready'
                or status.get('version') != version):
            self.reply(id=request_id, error='That update is no longer ready. Check again in Settings.')
            return

        def done(error):
            if self.closed:
                return
            if error:
                self.restarting = False
                self.view.Enable(True)
                self.reply(id=request_id, error=error)
                return
            # The helper is already waiting for this PID. Do not run a second
            # ordinary-quit handoff or allow new work after the final save.
            self.frame.Close(True)

        def prepare():
            error = ''
            try:
                self.worker.studio.flush()
                if self.worker.library.status()['busy']:
                    raise ProjectError(_MODEL_BUSY)
                if self.updates.prepare_restart(self.lease, version) is not True:
                    error = 'Update not started. Close other Suite windows and check again.'
            except Exception as exc:
                error = public_error(exc) or 'Update not started. Check again in Settings.'
            self.wx.CallAfter(done, error)

        self.restarting = True
        self.view.Enable(False)
        self._start_restart(prepare)

    def close(self, event):
        targets = self.tabs.items if self.tabs else [self]
        for target in targets:
            if target.signing_in is not None:
                target.setup.cancel.set()
        ordinary = event.CanVeto()
        if ordinary and not project_tabs.can_close(self, targets, quitting=True):
            event.Veto()
            return
        self.normal_close = ordinary
        for target in targets:
            if target is not self:
                target.dispose()
        self.dispose()
        self.frame.Destroy()

    def dispose(self):
        self.closed = True
        if self.tabs:
            for run in self.tabs.waiting.pop(self, []):
                run()  # Return a denial before joining the worker.
        self.leave_project()
        self.browser.close()
        self.worker.close()


def launch(root):
    import wx
    from .update_install import register
    app = create_app(wx)
    # The installer can be replacing build.json. Never use that file to
    # decide whether to participate in the installation-wide window lock.
    lease = register(root)
    if lease.file is None:
        sheets.updating(wx)
        return
    updates = None
    try:
        updates = Updater(root)
        window = Desktop(root, updates=updates, lease=lease)
        app.SetTopWindow(window.frame)
        lifecycle = window.tabs or window
        del window
        updates.start()
        app.MainLoop()
        if lifecycle.normal_close:
            updates.finish(lease)
    finally:
        if updates is not None:
            updates.stop()
        lease.close()
