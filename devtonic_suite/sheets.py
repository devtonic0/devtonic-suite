"""Private, in-frame Suite controls. No renderer callback can answer a prompt."""
from contextlib import contextmanager


_DARK = dict(panel='#15171d', field='#1e2029', line='#30333e', ink='#eceef4',
             dim='#a0a6b6', accent='#a9afff', press='#5957d1')
_LIGHT = dict(panel='#ffffff', field='#f2f3f7', line='#e0e2ea', ink='#212332',
              dim='#61687a', accent='#4b48c0', press='#5350cb')


def workspace(wx, frame, create_view, backdrop):
    """Clip the page at the sheet edge instead of reflowing or covering the WebView."""
    clip = wx.Panel(frame, name='Workspace')
    if frame.GetSizer() is None:
        frame._review_backdrop = backdrop
        frame.SetSizer(wx.BoxSizer(wx.HORIZONTAL))
    else:
        clip.Hide()
    frame.GetSizer().Add(clip, 1, wx.EXPAND)
    try:
        view = create_view(clip)
    except Exception:
        frame.GetSizer().Detach(clip)
        clip.Destroy()
        raise

    def resize(event):
        if view:
            view.SetSize(frame.GetClientSize())
        event.Skip()

    clip.Bind(wx.EVT_SIZE, resize)
    view.SetSize(frame.GetClientSize())
    return view


class Sheet:
    def __init__(self, wx, frame, panel, section, title):
        self.wx, self.frame, self.panel = wx, frame, panel
        self.colors = _DARK if frame.GetBackgroundColour().Red() < 128 else _LIGHT
        self.dip = panel.FromDIP
        self.width = self.dip(520)
        self.inner = self.width - self.dip(76)
        self.result = False
        self.loop = wx.GUIEventLoop()
        self.done = False
        panel.SetBackgroundColour(self.colors['panel'])
        box = wx.BoxSizer(wx.HORIZONTAL)
        panel.SetSizer(box)
        box.Add(self._line(), 0, wx.EXPAND)
        self.column = wx.BoxSizer(wx.VERTICAL)
        box.Add(self.column, 1, wx.EXPAND)
        self.body = wx.ScrolledWindow(panel, style=wx.VSCROLL | wx.TAB_TRAVERSAL)
        self.body.SetBackgroundColour(self.colors['panel'])
        self.body.SetScrollRate(0, self.dip(12))
        self.stack = wx.BoxSizer(wx.VERTICAL)
        self.body.SetSizer(self.stack)
        self.column.Add(self.body, 1, wx.EXPAND)
        self.column.Add(self._line(), 0, wx.EXPAND)
        self.section = self.label(section, tone='accent', bold=True, gap=28)
        self.heading = self.label(title, size=17, tone='ink', bold=True, gap=10)

    def _line(self):
        line = self.wx.Panel(self.panel, size=(1, 1))
        line.SetBackgroundColour(self.colors['line'])
        return line

    def add(self, widget, *, gap=12, center=False, stretch=False):
        wx = self.wx
        row = wx.BoxSizer(wx.VERTICAL)
        row.Add(widget, int(stretch), wx.ALIGN_CENTER_HORIZONTAL if center else wx.EXPAND)
        self.stack.AddSpacer(self.dip(gap))
        self.stack.Add(row, int(stretch), wx.EXPAND | wx.LEFT | wx.RIGHT, self.dip(26))
        return widget

    def style(self, widget, *, size=10, bold=False, tone='ink', bg='panel'):
        widget.SetBackgroundColour(self.colors[bg])
        widget.SetForegroundColour(self.colors[tone])
        font = widget.GetFont()
        font.SetPointSize(size)
        widget.SetFont(font.Bold() if bold else font)
        return widget

    def label(self, text, *, size=10, tone='dim', bold=False, gap=12, center=False):
        wx = self.wx
        label = wx.StaticText(self.body, style=wx.ALIGN_CENTER if center else 0)
        self.style(label, size=size, tone=tone, bold=bold)
        label.SetLabelText(text)
        label.Wrap(self.inner)
        return self.add(label, gap=gap)

    def preview(self, text, *, name='Review details', height=100, stretch=False):
        wx = self.wx
        box = wx.Panel(self.body)
        box.SetBackgroundColour(self.colors['field'])
        layout = wx.BoxSizer(wx.VERTICAL)
        box.SetSizer(layout)
        field = wx.TextCtrl(box, name=name, value=text, size=(-1, self.dip(height)),
                            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_BESTWRAP | wx.TE_RICH2 | wx.BORDER_NONE)
        self.style(field, bg='field')
        field.SetInsertionPoint(0)
        field.ShowPosition(0)
        layout.Add(field, 1, wx.EXPAND | wx.ALL, self.dip(12))
        self.add(box, stretch=stretch)
        return field

    def field(self, name, *, masked=False):
        wx = self.wx
        control = wx.TextCtrl(self.body, name=name, style=wx.TE_PASSWORD if masked else 0)
        control.SetMinSize((-1, self.dip(40)))
        return self.add(self.style(control, size=11, bg='field'), gap=6)

    def actions(self, cancel='Cancel', accept=None, *, always=None, on_accept=None):
        wx = self.wx
        self.stack.AddSpacer(self.dip(24))
        row = wx.BoxSizer(wx.HORIZONTAL)

        def button(label, identifier, callback, primary=False):
            item = wx.Button(self.panel, identifier, label, style=wx.BU_EXACTFIT)
            self.style(item, size=10, bold=True, bg='press' if primary else 'field')
            if primary:
                item.SetForegroundColour('#ffffff')
            width = max(self.dip(90), item.GetBestSize().width, item.GetTextExtent(label).width + self.dip(32))
            item.SetMinSize((width, max(self.dip(38), item.GetBestSize().height)))
            item.Bind(wx.EVT_BUTTON, lambda _: callback() if item.IsEnabled() and not self.done else None)
            row.Add(item, 0, wx.ALIGN_CENTER_VERTICAL)
            return item

        self.cancel = button(cancel, wx.ID_CANCEL, self.finish)
        row.AddStretchSpacer()
        if accept:
            self.accept = button(accept, wx.ID_OK, on_accept or (lambda: self.finish(True)), True)
        if always:
            row.AddSpacer(self.dip(8))
            button(always, wx.ID_YES, lambda: self.finish('always'))
        self.column.Add(row, 0, wx.EXPAND | wx.ALL, self.dip(20))
        self.panel.SetMinSize((max(self.width, row.GetMinSize().width + self.dip(42)), -1))

    def refresh(self):
        self.panel.Layout()
        self.body.Layout()
        self.body.FitInside()

    def finish(self, result=False):
        if not self.done:
            self.done = True
            self.result = result
            self.loop.ScheduleExit(0)

    def _close(self, event):
        self.finish()
        if event.CanVeto():
            event.Veto()
        else:
            event.Skip()

    def _key(self, event):
        if event.GetKeyCode() == self.wx.WXK_ESCAPE:
            self.finish()
        else:
            event.Skip()

    def run(self, focus=None):
        wx, frame = self.wx, self.frame
        frame.Bind(wx.EVT_CHAR_HOOK, self._key)
        frame.Bind(wx.EVT_CLOSE, self._close)
        try:
            self.panel.Show()
            frame.Layout()
            self.refresh()
            (focus or self.cancel).SetFocus()
            with wx.EventLoopActivator(self.loop):
                self.loop.Run()
            return self.result if frame and self.panel else False
        finally:
            if frame:
                frame.Unbind(wx.EVT_CLOSE, handler=self._close)
                frame.Unbind(wx.EVT_CHAR_HOOK, handler=self._key)


@contextmanager
def sheet(wx, frame, section, title):
    if getattr(frame, '_reviewing', False):
        raise RuntimeError('Finish the current review first.')
    focus = wx.Window.FindFocus()
    layout = frame.GetSizer()
    if not layout:
        layout = wx.BoxSizer(wx.HORIZONTAL)
        frame.SetSizer(layout)
    blocked = [w for w in frame.GetChildren() if w.IsEnabled() and not w.IsTopLevel()]
    panel = wx.Panel(frame, name='Suite review')
    backdrop = getattr(frame, '_review_backdrop', None)
    frame._reviewing = True
    try:
        panel.Hide()
        layout.Add(panel, 0 if blocked else 1, wx.EXPAND)
        for child in blocked:
            child.Disable()
        if backdrop:
            backdrop(True)
        yield Sheet(wx, frame, panel, section, title)
    finally:
        if frame:
            if panel:
                panel.Hide()
                layout.Detach(panel)
                panel.Destroy()
            for child in blocked:
                if child:
                    child.Enable()
            frame.Layout()
            frame._reviewing = False
            if backdrop:
                backdrop(False)
            if focus and focus.IsEnabled() and focus.IsShownOnScreen():
                focus.SetFocus()


def cancel_decision(frame):
    finish = getattr(frame, '_cancel_decision', None)
    if finish:
        finish()


def decision(wx, frame, title, description, allow, *, always=None, cancel='Decline', section='Agent permission'):
    if not description or '\x00' in description or getattr(frame, '_reviewing', False):
        return False
    with sheet(wx, frame, section, title) as review:
        if len(description) <= 190 and '\n' not in description and section == 'Workspace':
            review.label(description, tone='ink', size=11)
        else:
            review.preview(description, stretch=True)
        review.actions(cancel, allow, always=always)
        frame._cancel_decision = review.finish
        try:
            return review.run()
        finally:
            frame._cancel_decision = None


def confirm(wx, frame, text):
    if not text or '\x00' in text:
        return False
    question, _, details = text.partition('\n\n')
    if question == 'Remember this workspace on this device?':
        return decision(wx, frame, question, details, 'Remember', cancel='Use temporarily', section='Workspace')
    if question == 'Enable Full access for this window?':
        return decision(wx, frame, question, details, 'Enable Full access', cancel='Cancel', section='Agent permissions')
    if question.startswith('Open ') and question.endswith('?') and len(question) <= 65 and details:
        return decision(wx, frame, question, details, 'Open', cancel='Cancel', section='Open outside Suite')
    title, action = 'Confirm this action', 'Confirm'
    if text.startswith('Discard '):
        title, action = 'Discard changes?', 'Discard'
    elif text.startswith('Reset Agent preferences'):
        title, action = 'Reset preferences?', 'Reset'
    elif text.startswith('Stop this chain'):
        title, action = 'Stop worker chain?', 'Stop chain'
    elif text.startswith('Close Suite?'):
        title, action = 'Close Suite?', 'Close Suite'
    return decision(wx, frame, title, text, action, cancel='Cancel', section='Workspace')


def entry(wx, frame, section, title, description, label, action, *, masked=False, hint=''):
    with sheet(wx, frame, section, title) as review:
        review.label(description)
        review.label(label, bold=True, tone='ink', gap=28)
        field = review.field(label, masked=masked)
        if hint:
            field.SetHint(hint)
        review.actions(accept=action)
        review.accept.Disable()
        field.Bind(wx.EVT_TEXT, lambda _: review.accept.Enable(bool(field.GetValue().strip())))
        try:
            if review.run(field) is True:
                return field.GetValue()
        finally:
            if field:
                field.ChangeValue('')


def notice(wx, frame, title, text):
    with sheet(wx, frame, 'Devtonic Suite', title) as review:
        review.label(text)
        review.actions('Close')
        review.run()


def updating(wx):
    # No desktop may open until the installer releases its exclusive lock.
    from .window_chrome import WindowChrome
    frame = wx.Frame(None, title='Devtonic Suite')
    try:
        WindowChrome(frame)
        frame.SetClientSize(frame.FromDIP((520, 300)))
        frame.Centre()
        frame.Show()
        notice(wx, frame, 'Suite may be updating', 'Try again after installation or check the installation permissions.')
    finally:
        if frame:
            frame.Destroy()
