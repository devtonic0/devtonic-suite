"""Native WebKit / WebView2 host for the installed, offline Suite workspace."""
from concurrent.futures import Future
import json
import os
from pathlib import Path
from queue import Empty, Queue
import secrets
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
from urllib.parse import urlsplit

from . import project_env
from .browser import Browser
from .desktop_actions import open_action, valid_action
from .home import current_profile, notify_started, startup_signal
from .local_models import Library
from .profile import agent_revision
from .project import ProjectError
from .setup import Setup
from .studio import Studio, decode, local_page, public_error
from .updates import Updater


class Worker:
    """Serialize project/session actions away from the GUI. Never block it on model I/O."""
    def __init__(self, studio, deliver, updates, confirm=None, ask_env=None):
        self.studio = studio
        self.deliver = deliver
        self.updates = updates
        self.library = Library()
        self.confirm = confirm
        self.ask_env = ask_env
        self.lookups = {}
        self.jobs = Queue()
        self.thread = Thread(target=self.run, name='workspace', daemon=True)
        self.thread.start()

    def background(self, request, function, *args):
        # Only this worker creates jobs. Network reads must not hold up chat,
        # Stop, folder changes, or closing a window with no unsaved work.
        key = request.name, request.args.get('source')
        previous = self.lookups.get(key)
        if request.name != 'usage.prices' and previous and previous.is_alive():
            raise ProjectError('A model lookup is already running. Please try again shortly.')

        def lookup():
            try:
                data = function(*args)
            except Exception as error:
                self.deliver(id=request.id, error=public_error(error))
            else:
                self.deliver(id=request.id, data=data)

        self.lookups[key] = Thread(target=lookup, daemon=True)
        self.lookups[key].start()

    def run(self):
        studio = self.studio
        while True:
            try:
                job = self.jobs.get(timeout=.08 if studio.chat.workspace.busy else None)
            except Empty:
                job = ()
            if job is None:
                self.library.cancel()
                studio.chat.close()
                return
            if job:
                request, path = job
                reply = {'id': request.id}
                try:
                    studio.check_epoch(request.epoch)
                    if request.name == 'project.pick':
                        studio.choose(path)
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
                if request.name.startswith(('chat.', 'review.', 'project.', 'setup.')) or request.name == 'config.save':
                    reply['state'] = studio.state()
                self.deliver(**reply)
            if studio.chat.workspace.busy and studio.tick():
                self.deliver(state=studio.state())
                offer = studio.chat.take_request()
                if offer and self.ask_env:
                    # Still on the serialized worker. A project switch or queued
                    # send cannot cross the native prompt's check/write window.
                    try:
                        self.ask_env(studio.project, *offer, automatic=True)
                    except Exception:
                        self.deliver(envError=True)


class Desktop:
    def __init__(self, root, *, project=None, updates=None):
        import wx
        import wx.html2 as html

        self.wx = wx
        self.root = root
        self.updates = updates or Updater()
        self.normal_close = False
        self.entry = root / 'ui' / 'index.html'
        self.token = secrets.token_urlsafe(32)
        self.ready = self.closed = self.modal = False
        self.dirty = self.writing = False
        self.pending = set()
        self.signing_in = None
        self.setup = Setup(self.ask_key, self.open_browser, self.launch_profile)
        studio = Studio(agent=agent_revision(root / 'launch.py') or '', setup=self.setup,
                        confirm_history=self.confirm_model)
        if project is not None:
            studio.choose(project)
        self.state = studio.state()
        backend = html.WebViewBackendEdge if sys.platform == 'win32' else html.WebViewBackendWebKit
        if not self.entry.is_file() or not html.WebView.IsBackendAvailable(backend):
            raise RuntimeError('System webview unavailable')
        frame = self.frame = wx.Frame(None, title=f'Devtonic Suite · {current_profile()}')
        self.browser = Browser(frame)
        frame.SetBackgroundColour('#101116')
        frame.SetMinSize(frame.FromDIP((800, 560)))
        area = wx.GetClientDisplayRect()
        wanted = frame.FromDIP((1440, 900))
        frame.SetSize(min(wanted.width, area.width), min(wanted.height, area.height))
        frame.Centre()
        if sys.platform != 'darwin':
            frame.SetIcon(wx.Icon(str(root / 'suite.png'), wx.BITMAP_TYPE_PNG))
        self.view = view = html.WebView.New(frame, backend=backend)
        view.EnableHistory(False)
        view.EnableAccessToDevTools(False)
        view.EnableBrowserAcceleratorKeys(False)
        view.EnableContextMenu(False)
        view.Bind(html.EVT_WEBVIEW_NAVIGATING, self.navigating)
        view.Bind(html.EVT_WEBVIEW_NEWWINDOW, lambda event: event.Veto())
        view.Bind(wx.PyEventBinder(html.wxEVT_WEBVIEW_DOWNLOAD_REQUESTED, 1), lambda event: event.Veto())
        view.Bind(html.EVT_WEBVIEW_LOADED, self.loaded)
        view.Bind(html.EVT_WEBVIEW_SCRIPT_MESSAGE_RECEIVED, self.message)
        if not view.AddScriptMessageHandler('suite'):
            frame.Destroy()
            raise RuntimeError('Native messaging unavailable')
        self.worker = Worker(studio, self.deliver, self.updates, self.confirm_model, self.ask_env)
        frame.Bind(wx.EVT_CLOSE, self.close)
        frame.Show()
        view.LoadURL(self.entry.as_uri())

    def navigating(self, event):
        if self.ready or not (event.GetURL() == 'about:blank' or local_page(event.GetURL(), self.entry)):
            event.Veto()

    def loaded(self, event):
        if not self.ready and local_page(event.GetURL(), self.entry):
            self.ready = True
            self.send('startStudio', {'token': self.token, 'state': self.state})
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
            self.wx.MessageBox('Could not open the project variable editor. Try Secrets.',
                               'Devtonic Suite', self.wx.OK | self.wx.ICON_WARNING, self.frame)
            return
        self.pending.discard(reply.get('id'))
        if reply.get('id') == self.signing_in:
            self.signing_in = None
        if 'state' in reply:
            if reply['state']['epoch'] != self.state['epoch']:
                self.browser.close()
                self.dirty = self.writing = False
            self.state = reply['state']
        self.send('receiveStudio', reply)

    def confirm(self, text):
        wx = self.wx
        with wx.MessageDialog(self.frame, text, 'Devtonic Suite',
                              wx.YES_NO | wx.NO_DEFAULT | wx.ICON_QUESTION) as dialog:
            return dialog.ShowModal() == wx.ID_YES

    def _native(self, action):
        # Invoked only by the serialized worker. No secret or authorization URL
        # is part of a Request, a job queue entry or a message to the renderer.
        result = Future()

        def run():
            try:
                result.set_result(None if self.closed else action())
            except ProjectError as exc:
                result.set_exception(exc)
            except Exception:
                result.set_exception(RuntimeError('Native dialog unavailable.'))

        self.wx.CallAfter(run)
        return result.result()

    def confirm_model(self, text):
        def prompt():
            self.modal = True
            try:
                return self.confirm(text)
            finally:
                self.modal = False
        return self._native(prompt)

    def ask_env(self, project, key, target, *, automatic=False):
        def prompt():
            if (self.modal or self.writing or self.signing_in is not None or not project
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
            wx = self.wx
            self.modal = True
            try:
                text = (f'{label} API key for “{current_profile()}”\n\n'
                        'Saved in this Devtonic profile on this computer.\n'
                        'This replaces the previous key for this provider.')
                with wx.PasswordEntryDialog(self.frame, text, 'Devtonic Suite · API key') as dialog:
                    return dialog.GetValue() if dialog.ShowModal() == wx.ID_OK else None
            finally:
                self.modal = False
        return self._native(prompt)

    def open_browser(self, url):
        parsed = urlsplit(url)
        if ((parsed.scheme, parsed.netloc, parsed.path) != ('https', 'auth.openai.com', '/oauth/authorize')
                or not parsed.query or parsed.fragment or not url.isprintable()):
            return False
        return bool(self._native(lambda: self.wx.LaunchDefaultBrowser(url)))

    def launch_profile(self, name):
        # Always start the adjacent isolated launcher, never a project executable.
        env = os.environ.copy()
        for key in ('DEVTONIC_SUITE_MODEL', 'DEVTONIC_SUITE_PROVIDER', 'HERMES_HOME', 'WEBVIEW2_USER_DATA_FOLDER'):
            env.pop(key, None)
        env['DEVTONIC_SUITE_PROFILE'] = name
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

    def message(self, event):
        if self.closed or not self.ready or not local_page(self.view.GetCurrentURL(), self.entry):
            return
        request = decode(event.GetString(), self.token)
        if request is None or request.id in self.pending:
            return
        name, args = request.name, request.args
        if request.epoch != self.state['epoch'] or self.modal:
            self.reply(id=request.id, error='The workspace changed. Please try again.')
            return
        if name == 'app.updates' and args['action'] == 'status':
            self.reply(id=request.id, data=self.updates.action('status'))
            return
        if name in ('ui.scale', 'browser.open'):
            try:
                if name == 'ui.scale':
                    self.view.SetZoomFactor(args['percent'] / 100)
                    self.reply(id=request.id, data=True)
                else:
                    self.pending.add(request.id)
                    ready = self.browser.open(args['url'])
                    ready.add_done_callback(lambda result: self._browser_ack(request, result))
            except Exception as error:
                self.reply(id=request.id, error=public_error(error))
            return
        if name == 'ui.guard':
            if args.keys() == {'dirty', 'writing'} and all(type(x) is bool for x in args.values()):
                self.dirty, self.writing = args['dirty'], args['writing']
            self.reply(id=request.id)
            return
        if name == 'setup.cancel':
            if self.signing_in is not None:
                self.setup.cancel.set()
            self.reply(id=request.id, data=self.signing_in is not None)
            return
        if self.signing_in is not None or (self.writing and (
                name.startswith('setup.') and name not in ('setup.catalog', 'setup.refresh')
                or name in ('local.start', 'local.pull', 'local.run', 'env.prompt'))):
            self.reply(id=request.id, error='Finish the current action first.')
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
        if name == 'setup.codex':
            self.setup.cancel.clear()
            self.signing_in = request.id
        path = None
        if name in ('project.pick', 'ui.confirm'):
            self.modal = True
            try:
                if name == 'ui.confirm':
                    text = args.get('message')
                    self.reply(id=request.id, data=isinstance(text, str) and 0 < len(text) <= 2048
                               and self.confirm(text))
                    return
                if args or self.writing or self.pending:
                    self.reply(id=request.id, error='Finish the current action before changing folders.')
                    return
                if self.dirty and not self.confirm('Discard unsaved changes and drafts and switch projects?'):
                    self.reply(id=request.id, data=False)
                    return
                wx = self.wx
                with wx.DirDialog(self.frame, 'Open project folder', style=wx.DD_DIR_MUST_EXIST) as picker:
                    if picker.ShowModal() != wx.ID_OK:
                        self.reply(id=request.id, data=False)
                        return
                    path = Path(picker.GetPath())
            finally:
                self.modal = False
        if name not in ('usage.prices', 'setup.refresh', 'local.list', 'local.status'):
            self.pending.add(request.id)
        self.worker.jobs.put((request, path))

    def close(self, event):
        if self.signing_in is not None:
            self.setup.cancel.set()
        ordinary = event.CanVeto()
        if ordinary:
            if self.modal or self.writing or self.pending:
                event.Veto()
                return
            chat = self.state['chat']
            if self.dirty or chat['busy'] or chat['pending'] or self.state['review']['locked']:
                self.modal = True
                try:
                    if not self.confirm('Close Suite? Unsaved changes, drafts and any active work will be lost.'):
                        event.Veto()
                        return
                finally:
                    self.modal = False
        self.normal_close = ordinary
        self.closed = True
        self.browser.close()
        self.worker.jobs.put(None)
        self.worker.thread.join(timeout=1)
        self.frame.Destroy()


def launch(root):
    import wx
    from .update_install import register
    app = wx.App(False)
    app.SetAppName('Devtonic Suite')
    # The installer can be replacing build.json. Never use that file to
    # decide whether to participate in the installation-wide window lock.
    lease = register(root)
    if lease.file is None:
        wx.MessageBox('Suite may be updating. Try again after installation or check the installation permissions.',
                      'Devtonic Suite', wx.OK | wx.ICON_INFORMATION)
        return
    updates = None
    try:
        updates = Updater(root)
        window = Desktop(root, updates=updates)
        app.SetTopWindow(window.frame)
        updates.start()
        app.MainLoop()
        if window.normal_close:
            updates.finish(lease)
    finally:
        if updates is not None:
            updates.stop()
        lease.close()
