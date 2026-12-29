"""Desktop window title, native theme negotiation, and caption controls."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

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
