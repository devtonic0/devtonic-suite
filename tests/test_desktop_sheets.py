"""Exercise the installed desktop's private controls, never a real account or phone."""
from concurrent.futures import Future
import os
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import desktop, phone_pairing


def descendants(window):
    for child in window.GetChildren():
        yield child
        yield from descendants(child)


@unittest.skipUnless(os.getenv('SUITE_TEST_SHEETS') == '1', 'Requires packaged wx and an isolated display')
class SheetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import wx
        cls.wx = wx
        cls.app = wx.App.Get() or wx.App(False)

    def setUp(self):
        wx = self.wx
        self.frame = wx.Frame(None, size=(920, 600))
        self.frame.SetBackgroundColour('#101116')
        self.frame.Show()
        self.addCleanup(self.frame.Destroy)
        self.host = desktop.Desktop.__new__(desktop.Desktop)
        self.host.wx, self.host.frame = wx, self.frame
        self.host.modal = False
        self.host._native = lambda task: task()
        self.host.send = Mock()
        self.errors = []

    def interact(self, check, delay=100):
        wx = self.wx

        def run():
            try:
                self.assertFalse(any(isinstance(w, wx.Dialog) and w.IsShown() for w in wx.GetTopLevelWindows()))
                panel = self.frame.FindWindowByName('Suite review', self.frame)
                self.assertIsNotNone(panel)
                self.assertTrue(panel.IsShownOnScreen())
                self.assertIs(panel.GetParent(), self.frame)
                check(panel)
            except Exception as error:
                self.errors.append(error)
                for dialog in wx.GetTopLevelWindows():
                    if isinstance(dialog, wx.Dialog) and dialog.IsModal():
                        dialog.EndModal(wx.ID_CANCEL)
                        return
                self.frame.Close()
        wx.CallLater(delay, run)

    def press(self, panel, button_id):
        wx = self.wx
        button = panel.FindWindow(button_id)
        self.assertTrue(button.IsEnabled() and button.IsShownOnScreen())
        event = wx.CommandEvent(wx.EVT_BUTTON.typeId, button_id)
        event.SetEventObject(button)
        button.ProcessWindowEvent(event)

    def finished(self):
        if self.errors:
            raise self.errors[0]
        self.host.send.assert_not_called()
        self.assertIsNone(self.frame.FindWindowByName('Suite review', self.frame))

    def test_deny_first_full_copyable_preview_and_explicit_scoped_grant(self):
        wx = self.wx
        preview = 'A & B\n' + ('Review the exact change.\n' * 1600) + 'last line'
        for action, expected in ((wx.ID_CANCEL, False), (wx.ID_OK, True), (wx.ID_YES, 'always')):
            def check(panel):
                self.assertEqual(wx.Window.FindFocus(), panel.FindWindow(wx.ID_CANCEL))
                buttons = [item for item in panel.GetChildren() if isinstance(item, wx.Button)]
                self.assertEqual([b.GetId() for b in buttons], [wx.ID_CANCEL, wx.ID_OK, wx.ID_YES])
                self.assertLess(buttons[1].GetPosition().x, buttons[2].GetPosition().x)
                details = next(w for w in descendants(panel) if isinstance(w, wx.TextCtrl))
                self.assertFalse(details.IsEditable())
                self.assertEqual(details.GetValue(), preview)
                self.assertFalse(self.host.decision('Another request', 'Other action', 'Allow'))
                self.press(panel, action)
            self.interact(check)
            chosen = self.host.decision('Review changes', preview, 'Apply this change', always='Always allow')
            self.finished()
            self.assertEqual(chosen, expected)
        for invalid in ('', 'partial\0description'):
            self.assertFalse(self.host.decision('Review', invalid, 'Allow'))

    def test_close_dismisses_instead_of_confirming_or_closing_the_workspace(self):
        def check(panel):
            self.assertIsNone(panel.FindWindow(self.wx.ID_YES))
            self.assertFalse(self.frame.Close())
        self.interact(check)
        self.assertFalse(self.host.confirm('Discard unsaved edits?'))
        self.finished()
        self.assertTrue(self.frame.IsShown())

    def test_escape_restores_workspace_without_reflow_or_enabling_a_locked_view(self):
        wx = self.wx
        changes = []
        view = desktop.sheets.workspace(wx, self.frame, wx.Panel, changes.append)
        self.frame.Layout()
        view.Disable()

        def check(panel):
            self.assertEqual(changes, [True])
            self.assertFalse(view.GetParent().IsEnabled())
            self.assertEqual(view.GetSize(), self.frame.GetClientSize())
            self.assertEqual(view.GetParent().GetSize().width, panel.GetPosition().x)
            event = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
            event.SetKeyCode(wx.WXK_ESCAPE)
            self.frame.ProcessWindowEvent(event)

        self.interact(check)
        self.assertFalse(self.host.confirm('Remember this workspace on this device?\n\nFixture'))
        self.finished()
        self.assertEqual(changes, [True, False])
        self.assertTrue(view.GetParent().IsEnabled())
        self.assertFalse(view.IsEnabled())
        self.assertEqual(view.GetParent().GetSize(), self.frame.GetClientSize())

    def test_api_key_never_enters_the_renderer(self):
        wx = self.wx

        def check(panel):
            field = next(w for w in descendants(panel) if isinstance(w, wx.TextCtrl) and w.IsEditable())
            self.assertTrue(field.HasFlag(wx.TE_PASSWORD))
            self.assertFalse(panel.FindWindow(wx.ID_OK).IsEnabled())
            field.SetValue('inert test input')
            self.press(panel, wx.ID_OK)
        self.interact(check)
        with patch.object(desktop, 'current_profile', return_value='sample'):
            value = self.host.ask_key('Example')
        self.finished()
        self.assertEqual(value, 'inert test input')
        self.assertFalse(self.host.modal)

    def test_pairing_replaces_qr_with_code_and_waits_for_phone_receipt(self):
        wx = self.wx
        link = Mock()
        link.status.return_value = 'waiting'
        link.invitation.return_value = 'not a pairing invitation'
        code, answer = Future(), Future()

        def scan(panel):
            self.assertTrue(any(isinstance(w, wx.StaticBitmap) and w.IsShownOnScreen() and w.GetBitmap().IsOk()
                                for w in descendants(panel)))
            self.assertFalse(panel.FindWindow(wx.ID_OK).IsShownOnScreen())
            link.status.return_value = 'confirming'
            code.set_result('012345')
            self.interact(compare, 350)

        def compare(panel):
            self.assertFalse(any(isinstance(w, wx.StaticBitmap) and w.IsShownOnScreen() for w in descendants(panel)))
            work = panel.FindWindowByName('Allow project work', panel)
            windows = panel.FindWindowByName('Share open workspaces', panel)
            self.assertFalse(work.GetValue())
            self.assertFalse(windows.GetValue())
            work.SetValue(True)
            labels = ' '.join(w.GetLabelText() for w in descendants(panel) if isinstance(w, wx.StaticText))
            self.assertIn('012345', labels.replace(' ', ''))
            self.assertFalse(answer.done())
            self.press(panel, wx.ID_OK)
            self.assertIs(answer.result(timeout=.1), True)
            self.assertFalse(panel.FindWindow(wx.ID_OK).IsEnabled())
            link.status.return_value = 'linked'

        self.interact(scan, 350)
        result = phone_pairing.invite(wx, self.frame, link, code, answer, 'Sample project')
        self.finished()
        self.assertTrue(result)
        self.assertIs(link.work, True)
        self.assertIs(link.windows, False)

    def test_expiry_cannot_authorize_a_late_code(self):
        link = Mock()
        link.status.return_value = 'confirming'
        code, answer = Future(), Future()
        code.set_result('012345')
        self.interact(lambda panel: setattr(link.status, 'return_value', 'expired'), 350)
        with self.assertRaises(ValueError):
            phone_pairing.invite(self.wx, self.frame, link, code, answer, 'Sample project')
        self.finished()
        self.assertFalse(answer.done() and answer.result())
