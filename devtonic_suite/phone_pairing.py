"""Native-only pairing. Never send a QR, session key or relay URL to a WebView."""


def relay_origin(wx, parent):
    with wx.TextEntryDialog(parent,
                            'Paste the public HTTPS URL of your relay or its wss:// address.\n'
                            'Need a relay? Cancel and choose “Create your own relay” in Settings.',
                            'Link a phone') as dialog:
        if dialog.ShowModal() == wx.ID_OK:
            value = dialog.GetValue().strip().removesuffix('/')
            # Only translate the scheme. PhoneLink still validates the entire
            # origin, including credentials, paths and empty query delimiters.
            if value.startswith('https://'):
                return 'wss://' + value[len('https://'):]
            return value
    return ''


def qr_image(wx, payload):
    import qrcode
    qr = qrcode.QRCode(border=4, box_size=1)
    qr.add_data(payload, optimize=0)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    scale = max(1, 380 // len(matrix))
    size = scale * len(matrix)
    image = bytearray()
    for row in matrix:
        stripe = b''.join((b'\x00' if dark else b'\xff') * (3 * scale) for dark in row)
        image.extend(stripe * scale)
    return wx.Bitmap.FromBuffer(size, size, image)


def invite(wx, parent, link):
    with wx.Dialog(parent, title='Link a phone') as dialog:
        panel = wx.BoxSizer(wx.VERTICAL)
        caption = wx.StaticText(dialog, label='Connecting to your relay…')
        panel.Add(caption, 0, wx.ALIGN_CENTER | wx.ALL, 12)
        graphic = wx.StaticBitmap(dialog, bitmap=wx.NullBitmap, size=(380, 380))
        panel.Add(graphic, 0, wx.ALIGN_CENTER | wx.LEFT | wx.RIGHT, 18)
        panel.Add(wx.StaticText(dialog, label='Keep this code private. It expires in two minutes.'),
                  0, wx.ALIGN_CENTER | wx.ALL, 12)
        cancel = wx.Button(dialog, wx.ID_CANCEL, 'Cancel')
        panel.Add(cancel, 0, wx.ALIGN_CENTER | wx.BOTTOM, 14)
        dialog.SetSizerAndFit(panel)
        dialog.CentreOnParent()
        dialog.SetEscapeId(wx.ID_CANCEL)
        previous = None

        def tick(_):
            nonlocal previous
            phase = link.status()
            if phase == previous or not dialog.IsModal():
                return
            if phase == 'linked':
                dialog.EndModal(wx.ID_OK)
                return
            if phase in ('expired', 'offline', 'closed'):
                dialog.EndModal(wx.ID_CANCEL)
                return
            if phase == 'waiting':
                payload = link.invitation()
                if not payload:
                    return
                try:
                    graphic.SetBitmap(qr_image(wx, payload))
                except Exception:
                    dialog.EndModal(wx.ID_ABORT)
                    return
                caption.SetLabel('Scan in the Devtonic phone app')
            else:
                graphic.SetBitmap(wx.NullBitmap)
                caption.SetLabel('Check the code on your phone' if phase == 'confirming' else 'Connecting…')
            previous = phase
            dialog.Layout()

        timer = wx.Timer(dialog)
        dialog.Bind(wx.EVT_TIMER, tick, timer)
        timer.Start(200)
        try:
            result = dialog.ShowModal()
        finally:
            timer.Stop()
        if result == wx.ID_ABORT or link.status() in ('offline', 'expired'):
            raise ValueError('Pairing unavailable')
        return result == wx.ID_OK and link.status() == 'linked'
