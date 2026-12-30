"""Native-only pairing. Never send a QR, session key or relay URL to a WebView."""
from .sheets import entry, sheet


def relay_origin(wx, parent):
    address = entry(wx, parent, 'Mobile companion  /  1 of 3', 'Link a phone',
                    'Paste your relay’s public HTTPS or wss:// address. To set one up, '
                    'cancel and choose “Create your own relay” in Settings.',
                    'Relay address', 'Connect', hint='https://your-relay.example')
    if not address:
        return ''
    value = address.strip().removesuffix('/')
    # Only translate the scheme. PhoneLink still validates the entire origin.
    return 'wss://' + value[len('https://'):] if value.startswith('https://') else value


def qr_image(wx, payload, limit=380):
    import qrcode
    qr = qrcode.QRCode(border=4, box_size=1)
    qr.add_data(payload, optimize=0)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    scale = max(1, limit // len(matrix))
    size = scale * len(matrix)
    image = bytearray()
    for row in matrix:
        stripe = b''.join((b'\x00' if dark else b'\xff') * (3 * scale) for dark in row)
        image.extend(stripe * scale)
    return wx.Bitmap.FromBuffer(size, size, image)


def invite(wx, parent, link, code, answer, root, *, can_share=True):
    """Keep the invitation and code on the desktop. Wait for the encrypted receipt."""
    with sheet(wx, parent, 'Mobile companion  /  2 of 3', 'Scan with your phone') as review:
        caption = review.label('Connecting to your relay…')
        graphic = review.add(wx.StaticBitmap(review.body, bitmap=wx.NullBitmap), center=True)
        graphic.Hide()
        digits = review.label('', center=True, size=26, tone='accent', bold=True)
        digits.Hide()
        warning = review.label('Keep the QR code private. It expires in two minutes.')
        options = {}

        def option(name, label, hint):
            control = wx.CheckBox(review.body, label=label, name=label)
            control.SetValue(False)
            options[name] = review.add(review.style(control, tone='ink', bold=True))
            review.label(hint, gap=4)

        def approve():
            if code.done() and not answer.done() and link.status() == 'confirming' and options:
                for name, control in options.items():
                    setattr(link, name, control.GetValue() is True)
                    control.Disable()
                review.accept.Disable()
                review.cancel.SetFocus()
                digits.Hide()
                caption.SetLabelText('Waiting for your phone to finish linking…')
                review.refresh()
                answer.set_result(True)

        review.actions(accept='Codes match · Link phone', on_accept=approve)
        review.accept.Hide()
        previous = None

        def refresh():
            nonlocal previous
            phase = link.status()
            if phase == previous:
                return
            if phase == 'linked':
                review.finish(answer.done() and answer.result() is True)
                return
            if phase in ('expired', 'offline', 'closed'):
                review.finish(False)
                return
            if phase == 'waiting':
                payload = link.invitation()
                if not payload:
                    return
                limit = min(review.dip(350), max(review.dip(220), parent.GetClientSize().height - review.dip(310)))
                graphic.SetBitmap(qr_image(wx, payload, limit))
                graphic.Show()
                caption.SetLabelText('Open the phone app and choose Scan QR code.')
            elif phase == 'confirming':
                graphic.Hide()
                graphic.SetBitmap(wx.NullBitmap)
                if not code.done():
                    return
                review.section.SetLabelText('Mobile companion  /  3 of 3')
                review.heading.SetLabelText('Do the codes match?')
                caption.SetLabelText('Only link if your phone shows the same six digits.')
                digits.SetLabelText(code.result())
                digits.Show()
                warning.SetLabelText('The phone can see chats, Tasks, Mission and Workers, send chat-only prompts, '
                                     'stop a turn, and pause, resume or stop existing chains. Work may incur charges. '
                                     'Unlink in Settings to revoke access.')
                warning.Wrap(review.inner)
                review.label('Project', tone='ink', bold=True)
                review.preview(str(root), name='Linked project', height=48)
                option('work', 'Allow project work',
                       'Allow prompts with project tools and paid chain launches from the phone without another '
                       'launch prompt here. Workers can read project files. Desktop tool rules, including Full '
                       'access, apply. Only enable this on a trusted phone.')
                if can_share:
                    option('windows', 'Share open workspaces',
                           'Extend these permissions to all open saved windows in this profile, including windows '
                           'opened later. Keep this linked window open to switch between them.')
                else:
                    review.label('Window discovery unavailable. Only this window will be linked.')
                review.accept.Show()
                review.body.Scroll(0, 0)
            previous = phase
            review.refresh()

        def tick(_):
            if not review.done:
                try:
                    refresh()
                except Exception:
                    review.finish('error')

        timer = wx.Timer(review.panel)
        review.panel.Bind(wx.EVT_TIMER, tick, timer)
        timer.Start(150)
        try:
            result = review.run()
        finally:
            timer.Stop()
        if result == 'error' or link.status() in ('offline', 'expired'):
            raise ValueError('Pairing unavailable')
        return result is True and link.status() == 'linked'
