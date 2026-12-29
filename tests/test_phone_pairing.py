from importlib.util import find_spec
import unittest
from unittest.mock import Mock

from devtonic_suite.phone_pairing import qr_image, relay_origin
from devtonic_suite.phone_link import PhoneLink


class PairingWindowTests(unittest.TestCase):
    def test_paste_public_service_url_or_existing_secure_address(self):
        wx = Mock()
        dialog = wx.TextEntryDialog.return_value
        dialog.__enter__ = Mock(return_value=dialog)
        dialog.__exit__ = Mock(return_value=False)
        dialog.ShowModal.return_value = wx.ID_OK
        for value, expected in [(' https://link.up.railway.app/ ', 'wss://link.up.railway.app'),
                                ('https://example.test:8443', 'wss://example.test:8443'),
                                ('wss://relay.example/', 'wss://relay.example'),
                                ('wss://relay.example', 'wss://relay.example')]:
            dialog.GetValue.return_value = value
            self.assertEqual(relay_origin(wx, Mock()), expected)
        for value in ('http://relay.example', 'ws://relay.example', 'https://user@relay.example',
                      'https://relay.example/path', 'https://relay.example//', 'https://relay.example?',
                      'https://relay.example#', 'https://relay.example:0', 'https://relay.example\\else'):
            dialog.GetValue.return_value = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                PhoneLink(relay_origin(wx, Mock()), bool, dict)

    @unittest.skipUnless(find_spec('qrcode'), 'QR library is part of the native runtime')
    def test_qr_is_rendered_locally_without_a_secret_on_disk_or_in_a_url(self):
        payload = '{"v":1,"url":"wss://relay.invalid/v1/' + 'a' * 32 + '","expires":1,"secret":"' + 'b'*64 + '"}'
        wx = Mock()
        bitmap = qr_image(wx, payload)
        self.assertIs(bitmap, wx.Bitmap.FromBuffer.return_value)
        width, height, data = wx.Bitmap.FromBuffer.call_args.args
        self.assertEqual(width, height)
        self.assertTrue(240 <= width <= 390)
        self.assertEqual(len(data), width * height * 3)
        self.assertEqual(set(data), {0, 255})

    def test_cancel_does_not_use_or_retain_relay(self):
        wx = Mock()
        dialog = wx.TextEntryDialog.return_value
        dialog.__enter__ = Mock(return_value=dialog)
        dialog.__exit__ = Mock(return_value=False)
        dialog.ShowModal.return_value = wx.ID_CANCEL
        self.assertFalse(relay_origin(wx, Mock()))
        dialog.GetValue.assert_not_called()
