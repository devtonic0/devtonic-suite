"""Desktop window title, native theme negotiation, and caption controls."""
from configparser import ConfigParser
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from devtonic_suite import desktop, window_chrome
from devtonic_suite.desktop import Desktop
from devtonic_suite.studio import decode


class ChromeTests(unittest.TestCase):
    def setUp(self):
        self.host = Desktop.__new__(Desktop)
        self.host.__dict__.update(ready=True, closed=False, modal=False, pending=set(), entry=Path(__file__).resolve(),
                                  state={'epoch': 1, 'project': 'example', 'workspace': {'slot': 2}},
                                  token='ui', frame=Mock(), chrome=Mock(), view=Mock(), reply=Mock(), worker=Mock())
        self.host.view.GetCurrentURL.return_value = self.host.entry.as_uri()

    def event(self, args, epoch=1):
        return SimpleNamespace(GetString=lambda: json.dumps(dict(id=1, epoch=epoch, name='ui.theme', token='ui', args=args)))

    def test_gtk_identifies_the_launcher_before_app_startup(self):
        entry = Path(__file__).resolve().parents[1] / 'scripts/native/devtonic-suite.desktop'
        config = ConfigParser()
        config.read(entry, encoding='utf-8')
        launcher = config['Desktop Entry']
        self.assertEqual(launcher['Icon'], entry.stem)
        startup = Mock()
        wx = Mock(Platform='__WXGTK__', App=startup.App, OK=1, ICON_INFORMATION=2)
        installer = Mock()
        installer.register.return_value.file = None
        self.enterContext(patch.object(desktop.sheets, 'updating'))
        with patch.dict(sys.modules, wx=wx, **{'devtonic_suite.update_install': installer}), \
                patch.object(sys, 'platform', 'linux'), patch.object(window_chrome.c, 'CDLL', return_value=startup):
            desktop.launch(entry.parent)
        self.assertEqual(startup.mock_calls[:3], [call.g_set_prgname(entry.stem.encode()),
                                                  call.g_set_application_name(launcher['Name'].encode()),
                                                  call.App(False)])
        wx.App.return_value.SetAppName.assert_called_once_with(launcher['StartupWMClass'])

    def test_gtk_restores_controls_after_wayland_maps_a_close_only_header(self):
        gtk, frame, wx = Mock(), Mock(), Mock()
        gtk.gtk_widget_get_realized.return_value = 0
        gtk.gtk_header_bar_get_decoration_layout.return_value = b'menu:close'
        frame.GetGtkWidget.return_value = 1
        with patch.dict(sys.modules, wx=wx), patch.object(window_chrome.c, 'CDLL', return_value=gtk):
            chrome = window_chrome.WindowChrome(frame, platform='linux')
            frame.Bind.assert_called_once_with(wx.EVT_SHOW, chrome.native.on_show)
            gtk.gtk_header_bar_set_decoration_layout.reset_mock()
            event = Mock()
            event.IsShown.return_value = True
            chrome.native.on_show(event)
            event.Skip.assert_called_once()
            gtk.gtk_header_bar_set_decoration_layout.assert_called_once_with(
                gtk.gtk_header_bar_new.return_value, b':minimize,maximize,close')
            gtk.gtk_header_bar_get_decoration_layout.return_value = b':minimize,maximize,close'
            chrome.native.on_show(event)
            gtk.gtk_header_bar_set_decoration_layout.assert_called_once()

    def test_preview_controls_follow_the_window_palette_on_gtk(self):
        gtk, frame = Mock(), Mock()
        gtk.gtk_widget_get_realized.return_value = 0
        frame.GetGtkWidget.return_value = 1
        with patch.dict(sys.modules, wx=Mock()), patch.object(window_chrome.c, 'CDLL', return_value=gtk):
            chrome = window_chrome.WindowChrome(frame, platform='linux')
            for theme, (background, ink, _) in window_chrome._PALETTE.items():
                chrome.apply(theme)
                css = gtk.gtk_css_provider_load_from_data.call_args.args[1].decode('ascii')
                for control in ('button', 'label', 'entry'):
                    self.assertIn('#suite-preview ' + control, css)
                self.assertIn(f'color: {ink}', css.split('#suite-preview ', 1)[1])
                self.assertIn(f'background: {background}', css.split('#suite-preview ', 1)[1])

    def test_native_title_is_a_workspace_label_not_the_app_name(self):
        self.assertEqual(self.host.window_title(), 'example · Window 2')
        self.host.state = {'epoch': 2, 'project': 'temporary'}
        self.assertEqual(self.host.window_title(), 'temporary')
        self.host.state = {'epoch': 3}
        self.assertFalse(self.host.window_title().strip())

    def test_only_fixed_themes_reach_the_native_frame(self):
        for args in ({}, {'theme': '#bbbbbb'}, {'theme': []}, {'theme': 'light', 'title': 'injected'}):
            self.assertIsNone(decode(self.event(args).GetString(), 'ui'))
        self.host.message(self.event({'theme': 'dark'}, epoch=0))
        self.host.chrome.apply.assert_not_called()
        self.host.message(self.event({'theme': 'light'}))
        self.host.chrome.apply.assert_called_once_with('light')
        self.host.worker.jobs.put.assert_not_called()
        self.host.reply.assert_called_with(id=1, data=True)

    def test_native_palette_matches_the_webview_and_fails_open_to_os_controls(self):
        from devtonic_suite.window_chrome import WindowChrome
        frame = Mock()
        chrome = WindowChrome(frame, platform='unknown')
        for theme, color in [('dark', '#101116'), ('light', '#f2f3f7')]:
            chrome.apply(theme)
            frame.SetBackgroundColour.assert_called_with(color)
        frame.SetWindowStyleFlag.assert_not_called()
        frame.Close.assert_not_called()
