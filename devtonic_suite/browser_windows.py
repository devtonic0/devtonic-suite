"""Embed the private WebView2 process in the desktop's native Browser slot."""
import ctypes as c
from ctypes import wintypes as w
import os

from .window_chrome import _function


class _Child:
    def __init__(self, handle, slot, owner):
        self.handle, self.slot, self.owner = handle, slot, owner
        user = c.WinDLL('user32', use_last_error=True)
        self._process = _function(user, 'GetWindowThreadProcessId', w.DWORD, w.HWND, c.POINTER(w.DWORD))
        self._parent = _function(user, 'GetParent', w.HWND, w.HWND)
        self._rect = _function(user, 'GetClientRect', w.BOOL, w.HWND, c.POINTER(w.RECT))
        self._move = _function(user, 'MoveWindow', w.BOOL, w.HWND, c.c_int, c.c_int, c.c_int, c.c_int, w.BOOL)
        self.size = None
        if not slot or owner != os.getppid() or not self._owned():
            raise OSError('Preview owner unavailable')
        # SetParent does not adjust WS_CHILD and WS_POPUP. Set them while the
        # window is still hidden. Never show a detached frame on failure.
        style = _function(user, 'GetWindowLongW', w.LONG, w.HWND, c.c_int)(handle, -16)
        change = _function(user, 'SetWindowLongW', w.LONG, w.HWND, c.c_int, w.LONG)
        change(handle, -16, (style & ~0x80000000) | 0x40000000)
        if not user.GetWindowLongW(handle, -16) & 0x40000000:
            raise OSError('Preview child style unavailable')
        _function(user, 'SetParent', w.HWND, w.HWND, w.HWND)(handle, slot)
        if self._parent(handle) != slot:
            raise OSError('Cannot attach preview')

    def _owned(self):
        pid = w.DWORD()
        return self._process(self.slot, c.byref(pid)) and pid.value == self.owner

    def resize(self):
        area = w.RECT()
        if (not self._owned() or self._parent(self.handle) != self.slot
                or not self._rect(self.slot, c.byref(area))):
            return False
        size = max(1, area.right), max(1, area.bottom)
        if self.size != size:
            if not self._move(self.handle, 0, 0, *size, True):
                return False
            self.size = size
        return True


def child_frame(wx, close):
    slot = int(os.environ.pop('SUITE_PREVIEW_SLOT'))
    owner = int(os.environ.pop('SUITE_PREVIEW_PID'))
    frame = wx.Frame(None, style=wx.FRAME_NO_TASKBAR | wx.BORDER_NONE)
    try:
        child = _Child(frame.GetHandle(), slot, owner)
        if not child.resize():
            raise OSError('Preview container unavailable')

        def tick(event):
            if not frame.IsBeingDeleted() and not child.resize():
                close()

        frame.Bind(wx.EVT_CLOSE, lambda event: close())
        # Only the helper touches its HWND. A stalled page must never block a
        # resize of the desktop, and the parent clips the child in the meantime.
        frame.preview_timer = wx.Timer(frame)
        frame.Bind(wx.EVT_TIMER, tick, frame.preview_timer)
        frame.preview_timer.Start(60)
        return frame
    except Exception:
        frame.Destroy()
        raise
