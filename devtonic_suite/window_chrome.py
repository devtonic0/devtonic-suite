"""Match the workspace surface without replacing native window management.

Keep resize borders, caption gestures, system menus, close vetoes and accessible
window buttons in the OS. The page supplies only a dark/light preference.
"""
import ctypes as c
import sys


_PALETTE = {'dark': ('#101116', '#a0a6b6', '#292c35'), 'light': ('#f2f3f7', '#61687a', '#e0e2ea')}
_PTR = c.c_void_p
LINUX_APP_ID = 'devtonic-suite'


def _function(lib, name, result, *args):
    function = getattr(lib, name)
    function.argtypes, function.restype = args, result
    return function


def create_app(wx, name='Devtonic Suite'):
    if sys.platform == 'linux' and wx.Platform == '__WXGTK__':
        # GTK takes Wayland's app ID from the program name at startup. Without
        # this, the shell looks for launch.py.desktop (or -c.desktop for Browser).
        gtk = c.CDLL('libgtk-3.so.0')
        _function(gtk, 'g_set_prgname', None, c.c_char_p)(LINUX_APP_ID.encode())
        _function(gtk, 'g_set_application_name', None, c.c_char_p)(b'Devtonic Suite')
        # wx sets X11's WM_CLASS from this name. Match Tk and StartupWMClass.
        name = LINUX_APP_ID.capitalize()
    app = wx.App(False)
    app.SetAppName(name)
    return app


class _GtkHeader:
    _controls = b':minimize,maximize,close'

    def __init__(self, frame):
        import wx

        # wxGTK's GetHandle is an XID on X11; only GetGtkWidget exposes a
        # GtkWidget on both Wayland and X11. Install the CSD before realization.
        gtk = c.CDLL('libgtk-3.so.0')
        window = _function(gtk, 'gtk_widget_get_toplevel', _PTR, _PTR)(int(frame.GetGtkWidget()))
        if not window or _function(gtk, 'gtk_widget_get_realized', c.c_int, _PTR)(window):
            raise ValueError('Frame already realized')
        bar = self.bar = _function(gtk, 'gtk_header_bar_new', _PTR)()
        _function(gtk, 'gtk_widget_set_name', None, _PTR, c.c_char_p)(window, b'suite-window')
        _function(gtk, 'gtk_widget_set_name', None, _PTR, c.c_char_p)(bar, b'suite-titlebar')
        _function(gtk, 'gtk_header_bar_set_has_subtitle', None, _PTR, c.c_int)(bar, 0)
        self.get_layout = _function(gtk, 'gtk_header_bar_get_decoration_layout', c.c_char_p, _PTR)
        self.set_layout = _function(gtk, 'gtk_header_bar_set_decoration_layout', None, _PTR, c.c_char_p)
        self.set_layout(bar, self._controls)
        _function(gtk, 'gtk_header_bar_set_show_close_button', None, _PTR, c.c_int)(bar, 1)
        self.provider = _function(gtk, 'gtk_css_provider_new', _PTR)()
        self.load = _function(gtk, 'gtk_css_provider_load_from_data', c.c_int, _PTR, c.c_char_p, c.c_ssize_t, _PTR)
        screen = _function(gtk, 'gtk_widget_get_screen', _PTR, _PTR)(window)
        _function(gtk, 'gtk_style_context_add_provider_for_screen', None, _PTR, _PTR, c.c_uint)(screen, self.provider, 600)
        # The screen now owns this provider for the life of the desktop process.
        _function(gtk, 'g_object_unref', None, _PTR)(self.provider)
        _function(gtk, 'gtk_window_set_titlebar', None, _PTR, _PTR)(window, bar)
        _function(gtk, 'gtk_widget_show', None, _PTR)(bar)
        frame.Bind(wx.EVT_SHOW, self.on_show)

    def on_show(self, event):
        # wxGTK can reset the decoration layout to menu:close when mapping
        # a Wayland frame. Restore the native buttons after that reset.
        event.Skip()
        if event.IsShown() and self.get_layout(self.bar) != self._controls:
            self.set_layout(self.bar, self._controls)

    def apply(self, theme):
        bg, ink, hover = _PALETTE[theme]
        css = f'''
        #suite-window.solid-csd decoration {{ background: {bg}; border: 1px solid {hover}; box-shadow: none; }}
        #suite-window.solid-csd.maximized decoration {{ border: none; }}
        #suite-titlebar {{ background: {bg}; color: {ink}; box-shadow: none; border: 0;
            min-height: 32px; padding: 2px 8px 0; }}
        #suite-titlebar .title {{ font-size: 12px; font-weight: 500; color: {ink}; text-shadow: none; }}
        #suite-titlebar button.titlebutton {{ min-width: 26px; min-height: 26px; padding: 0;
            color: {ink}; background: transparent; border: 0; border-radius: 6px;
            box-shadow: none; -gtk-icon-shadow: none; }}
        #suite-titlebar button.titlebutton:hover {{ background: {hover}; }}
        #suite-titlebar button.titlebutton.close:hover {{ color: white; background: #cb394b; }}
        #suite-window button:not(.titlebutton), #suite-window entry {{
            border: 1px solid {hover}; border-radius: 8px; box-shadow: none; text-shadow: none;
            background-image: none; outline: none; }}
        #suite-window button:not(.titlebutton):hover {{ border-color: {ink}; }}
        #suite-window button:not(.titlebutton):focus, #suite-window entry:focus {{
            border-color: #8987f8; box-shadow: 0 0 0 1px #8987f8; }}
        #suite-window button:not(.titlebutton):disabled {{ opacity: .5; }}
        #suite-preview button, #suite-preview label, #suite-preview entry {{ color: {ink}; }}
        #suite-preview button, #suite-preview entry {{ background: {bg}; }}
        #suite-preview button:hover {{ background: {hover}; }}
        '''
        self.load(self.provider, css.encode('ascii'), -1, None)


class _WindowsCaption:
    def __init__(self, frame):
        self.hwnd = frame.GetHandle()
        self.set_attr = _function(c.WinDLL('dwmapi'), 'DwmSetWindowAttribute', c.c_long,
                                  _PTR, c.c_uint, _PTR, c.c_uint)

    def apply(self, theme):
        def color(value):
            return int.from_bytes(bytes.fromhex(value[1:]), 'little')  # Win32 COLORREF
        bg, ink, _ = _PALETTE[theme]
        # Older Windows 10 versions only support immersive dark mode. DWM
        # ignores unsupported attributes; keep OS resizing and Snap layouts.
        for attribute, value in ((20, int(theme == 'dark')), (35, color(bg)), (36, color(ink)), (34, color(bg))):
            number = c.c_uint(value)
            self.set_attr(self.hwnd, attribute, c.byref(number), c.sizeof(number))


class _MacCaption:
    def __init__(self, frame):
        objc = c.CDLL('/usr/lib/libobjc.A.dylib')
        self.selector = _function(objc, 'sel_registerName', _PTR, c.c_char_p)
        self.color = _function(objc, 'objc_getClass', _PTR, c.c_char_p)(b'NSColor')
        # objc_msgSend must have the exact argument ABI on Apple silicon.
        def send(result, *args):
            return c.CFUNCTYPE(result, _PTR, _PTR, *args)(('objc_msgSend', objc))
        view = frame.GetHandle()
        responds = send(c.c_bool, _PTR)
        if not view or not responds(view, self.selector(b'respondsToSelector:'), self.selector(b'window')):
            raise ValueError('Not an NSView')
        self.window = send(_PTR)(view, self.selector(b'window'))
        if not self.window or not self.color:
            raise ValueError('Missing native window')
        send(None, c.c_long)(self.window, self.selector(b'setTitleVisibility:'), 1)
        send(None, c.c_bool)(self.window, self.selector(b'setTitlebarAppearsTransparent:'), True)
        self.make_color = send(_PTR, c.c_double, c.c_double, c.c_double, c.c_double)
        self.set_color = send(None, _PTR)

    def apply(self, theme):
        rgb = (component / 255 for component in bytes.fromhex(_PALETTE[theme][0][1:]))
        color = self.make_color(self.color, self.selector(b'colorWithSRGBRed:green:blue:alpha:'), *rgb, 1.0)
        self.set_color(self.window, self.selector(b'setBackgroundColor:'), color)


class WindowChrome:
    def __init__(self, frame, *, platform=sys.platform):
        self.frame, self.native = frame, None
        factory = {'linux': _GtkHeader, 'win32': _WindowsCaption, 'darwin': _MacCaption}.get(platform)
        if factory:
            try:
                self.native = factory(frame)
            except (OSError, AttributeError, ValueError, TypeError, c.ArgumentError):
                pass  # Never strand an editor without native controls.
        self.apply('dark')

    def apply(self, theme):
        self.frame.SetBackgroundColour(_PALETTE[theme][0])
        if self.native:
            self.native.apply(theme)
