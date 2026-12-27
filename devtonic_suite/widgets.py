"""Shared controls and lifecycle helpers for the native windows."""
from queue import Empty, SimpleQueue
from threading import Thread
import tkinter as tk

BG, PANEL, FIELD = '#10141d', '#19202e', '#242e3f'
TEXT, MUTED, GREEN, BLUE = '#edf2fa', '#acb9cd', '#b6e59e', '#8cbcff'


def button(parent, text, action, color=FIELD):
    return tk.Button(parent, text=text, command=action, bg=color, fg=TEXT if color == FIELD else BG,
                     activebackground=BLUE, activeforeground=BG, highlightcolor=BLUE,
                     padx=14, pady=6, bd=0, relief='flat')


def checkbutton(parent, text, variable, action):
    return tk.Checkbutton(parent, text=text, variable=variable, command=action,
                          fg=TEXT, bg=parent['bg'], activebackground=FIELD,
                          activeforeground=TEXT, selectcolor=FIELD, highlightcolor=BLUE)


def _run(results, action, args, failure, public):
    try:
        results.put((action(*args), None))
    except Exception as exc:
        results.put((None, str(exc) if isinstance(exc, public) else failure))


class WindowJob:
    """One active poll. A retired job can only deliver to its abandoned queue."""
    def __init__(self, window):
        self.window = window
        self.busy = self.poll = None
        window.bind('<Destroy>', self._retire, add='+')

    def _retire(self, event=None):
        if event is None or event.widget is self.window:
            if self.poll is not None:
                self.window.after_cancel(self.poll)
            self.busy = self.poll = None

    def start(self, kind, action, args, receive, failure, public=()):
        self._retire()
        self.busy = kind
        results = SimpleQueue()
        # The thread has no references to widgets or the receive callback.
        Thread(target=_run, args=(results, action, args, failure, public),
               name='suite-' + kind, daemon=True).start()
        self.poll = self.window.after(25, self._check, results, receive)

    def _check(self, results, receive):
        try:
            result, error = results.get_nowait()
        except Empty:
            self.poll = self.window.after(25, self._check, results, receive)
            return
        self.busy = self.poll = None
        receive(result, error)


def bind_traversal(widget):
    def traverse(event, back=False):
        target = event.widget.tk_focusPrev() if back else event.widget.tk_focusNext()
        target.focus_set()
        return 'break'

    widget.bind('<Tab>', traverse)
    widget.bind('<Shift-Tab>', lambda event: traverse(event, back=True))
    if widget.tk.call('tk', 'windowingsystem') == 'x11':
        widget.bind('<ISO_Left_Tab>', lambda event: traverse(event, back=True))
