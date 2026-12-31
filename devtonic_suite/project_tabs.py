"""One native frame; independent, live workspace owners. GUI thread only."""
from copy import deepcopy

from .project import ProjectError


class InactiveTab(Exception):
    """Retry a native prompt when its source tab can own the frame."""


def valid_request(name, args):
    if name == 'tabs.new':
        return not args
    return (name in ('tabs.select', 'tabs.close') and args.keys() == {'id'}
            and type(args['id']) is int and 0 < args['id'] < 2**53)


def _working(tab):
    state = tab.state
    return bool(state['chat']['busy'] or state['chat']['pending'] or state['review']['locked']
                or any(not run.get('ended') for run in (state.get('workers') or {}).get('runs', [])))


def _label(tab):
    return tab.state.get('project') or 'New tab'


def _blocked(tab):
    return tab.modal or tab.writing or tab.pending or tab.restarting or tab.signing_in is not None


def can_close(active, targets, *, quitting=False):
    """Do the entire preflight before releasing even one workspace lease."""
    if any(_blocked(t) for t in targets):
        return False
    downloads = [t for t in targets if t.worker.library.status()['busy']]
    at_risk = [t for t in targets if t.dirty or _working(t) or t.state.get('workspace', {}).get('warning')
               or t in downloads or (t.tabs and t in t.tabs.waiting)]
    if not at_risk:
        return True
    message = 'Close Suite?' if quitting else f'Close project tab “{_label(targets[0])}”?'
    message += ' Unsaved changes and active or queued work will be lost. Completed changes are not undone.'
    if quitting and len(targets) > 1:
        message += '\n\nCheck these tabs: ' + ', '.join(_label(t) for t in at_risk)
    if downloads:
        message += '\n\nThis will interrupt the local model download or startup.'
    active.modal = True
    try:
        if not active.confirm(message):
            return False
    finally:
        active.modal = False
    # The native sheet ran a nested event loop. A late write or guard wins.
    return not any(t.closed or _blocked(t) or t not in at_risk and (t.dirty or _working(t)) for t in targets)


class ProjectTabs:
    def __init__(self):
        self.items = []
        self.active = None
        self.waiting = {}
        self._draining = False
        self.saving = None
        self.normal_close = False
        self._sequence = 0
        self._last = None

    def add(self, tab):
        self._sequence += 1
        tab.tab_id = self._sequence
        self.items.append(tab)
        self.select(tab)

    def select(self, tab):
        if self.active is tab:
            return
        if self.active:
            self.active.browser.suspend(True)
            self.active.view.GetParent().Hide()
        self.active = tab
        frame = tab.frame
        frame._review_backdrop = tab._backdrop
        tab.view.GetParent().Show()
        frame.Layout()
        tab.view.SetSize(frame.GetClientSize())
        tab.browser.suspend(False)
        frame.SetTitle(tab.window_title())
        if tab.theme:
            tab.chrome.apply(tab.theme)
        tab.view.SetFocus()
        self._schedule()
        self.refresh()

    def defer(self, tab, run):
        self.waiting.setdefault(tab, []).append(run)
        self.refresh()
        self._schedule()

    def discard(self, tab, run):
        pending = self.waiting.get(tab)
        if pending and run in pending:
            pending.remove(run)
            if not pending:
                del self.waiting[tab]
            self.refresh()

    def _schedule(self):
        if not self._draining and self.active in self.waiting and not self.active.closed:
            self._draining = True
            self.active.wx.CallAfter(self._drain)

    def _drain(self):
        # A sheet pumps its own wx loop. Keep the rest of the FIFO parked
        # (and cancellable) until the previous callback has fully returned.
        tab = self.active
        if tab in self.waiting and not tab.closed:
            if tab.modal or getattr(tab.frame, '_reviewing', False) is True:
                tab.wx.CallLater(100, self._drain)
                return
            run = self.waiting[tab][0]
            self.discard(tab, run)
            try:
                run()
            finally:
                self._draining = False
                self._schedule()
        else:
            self._draining = False

    def refresh(self):
        tab = self.active
        if not tab or not tab.ready or tab.closed:
            return
        # Only display metadata crosses the boundary, never a path, prompt,
        # token, draft, chat or permission from another workspace.
        data = {'active': tab.tab_id, 'items': [
            dict(id=t.tab_id, label=_label(t), dirty=t.dirty, busy=_working(t), attention=t in self.waiting)
            for t in self.items]}
        if data != self._last:
            self._last = data
            tab.send('showProjectTabs', data)

    def begin_profile(self, source, request):
        # Config and connection settings live in the shared profile, not a
        # project. Never replace credentials under another tab's live session.
        peers = [t for t in self.items if t is not source]
        if self.saving or any(not t._idle() for t in peers):
            raise ProjectError('Finish work in the other tabs before changing profile settings.')
        endpoint = request.args.get('endpoint')
        if peers and (request.name in ('setup.key', 'setup.codex') or
                      endpoint and endpoint != source.state['setup']['endpoint']):
            raise ProjectError('Close the other project tabs before changing a connection.')
        self.saving = source, request.id, request.name

    def finish_profile(self, source, reply):
        if not self.saving or self.saving[:2] != (source, reply.get('id')):
            return
        name = self.saving[2]
        self.saving = None
        if 'error' in reply or name not in ('config.save', 'setup.save'):
            return
        for peer in self.items:
            if peer is not source:
                # A snapshot, never a second owner of the same mutable store.
                studio = source.worker.studio
                if name == 'config.save':
                    peer.update_profile(config=deepcopy(studio.config))
                else:
                    peer.update_profile(settings=studio.setup.state())

    def dispatch(self, source, name, args):
        if source is not self.active or source.modal or source.signing_in is not None:
            raise ProjectError('Return to the current project tab first.')
        if self.saving:
            raise ProjectError('Wait for the profile change to finish.')
        if name == 'tabs.new':
            if len(self.items) >= 8:
                raise ProjectError('Close a project tab before opening another one (8 per window).')
            source.new_tab()
            return True
        target = next((t for t in self.items if t.tab_id == args['id']), None)
        if not target:
            raise ProjectError('That project tab is no longer open.')
        if name == 'tabs.select':
            self.select(target)
            return True
        if len(self.items) == 1:
            raise ProjectError('Use Close folder to clear the last tab.')
        if _blocked(target):
            raise ProjectError('Finish the current action in that tab first.')
        if not can_close(source, [target]):
            return False
        self.remove(target)
        return True

    def remove(self, target):
        index = self.items.index(target)
        self.items.remove(target)
        if target is self.active:
            self.select(self.items[min(index, len(self.items) - 1)])
        target.dispose()
        clip = target.view.GetParent()
        target.frame.GetSizer().Detach(clip)
        # The closing page may still be inside a WebView message callback.
        target.wx.CallAfter(clip.Destroy)
        self.refresh()

    def close(self, event):
        self.active.close(event)
        self.normal_close = self.active.normal_close
