"""Narrow native API for Suite's offline Gmail and Calendar panels."""
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from email import policy
from email.message import EmailMessage
from html import unescape
from html.parser import HTMLParser
import re
from threading import Event, Lock
from urllib.parse import urlencode

from .google_auth import CALENDAR, GMAIL, GoogleAccount, GoogleError, check_cancel
from .project import ProjectError


_MAIL = '/gmail/v1/users/me/messages'
_EVENTS = '/calendar/v3/calendars/primary/events'
_MESSAGE_ID = re.compile(r'[a-zA-Z0-9_-]{1,128}')
_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]')
_MAIL_LIMIT = 15
_EVENT_LIMIT = 60
_BODY_LIMIT = 128_000


def _text(text, limit, *, multiline=False):
    return (isinstance(text, str) and len(text) <= limit and not _CONTROL.search(text)
            and (multiline or '\n' not in text and '\t' not in text))


def valid_request(name, args):
    if not isinstance(name, str) or not isinstance(args, dict):
        return False
    if name in ('google.status', 'google.cancel', 'google.connect'):
        return not args
    revision = args.get('revision')
    if not isinstance(revision, str) or not re.fullmatch('[0-9a-f]{24}', revision):
        return False
    if name == 'google.disconnect':
        return args.keys() == {'revision'}
    if name == 'google.gmail.list':
        return args.keys() == {'revision', 'query'} and _text(args['query'], 512)
    if name == 'google.gmail.open':
        return (args.keys() == {'revision', 'id'} and isinstance(args['id'], str)
                and bool(_MESSAGE_ID.fullmatch(args['id'])))
    if name == 'google.gmail.send':
        return (args.keys() == {'revision', 'to', 'subject', 'body'}
                and _text(args['to'], 1024) and _text(args['subject'], 256)
                and _text(args['body'], 64_000, multiline=True))
    if name == 'google.calendar.list':
        return (args.keys() == {'revision', 'date', 'days'} and _text(args['date'], 10)
                and type(args['days']) is int and args['days'] in (1, 3, 7, 14))
    if name == 'google.calendar.create':
        return (args.keys() == {'revision', 'summary', 'location', 'description', 'allDay', 'start', 'end'}
                and type(args['allDay']) is bool and _text(args['summary'], 256) and _text(args['location'], 512)
                and _text(args['description'], 8192, multiline=True)
                and _text(args['start'], 16) and _text(args['end'], 16))
    return False


def _display(value, limit=1024):
    if not isinstance(value, str):
        return ''
    value = _CONTROL.sub('', value.replace('\r\n', '\n').replace('\r', '\n'))
    return value if len(value) <= limit else value[:limit] + '…'


class _PlainText(HTMLParser):
    """HTML-only mail is flattened locally. Never use attributes, links or remote resources."""
    def __init__(self):
        super().__init__()
        self.text = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('head', 'script', 'style'):
            self.hidden += 1
        elif tag in ('p', 'br', 'div', 'li', 'tr', 'h1', 'h2', 'h3'):
            self.handle_data('\n')

    def handle_endtag(self, tag):
        if tag in ('head', 'script', 'style') and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def _flatten(text):
    parser = _PlainText()
    parser.feed(text)
    parser.close()
    return ''.join(parser.text).strip()


def _headers(part):
    return {h['name'].lower(): h.get('value', '') for h in part.get('headers', [])}


def _body(payload):
    stack = [payload]
    fallback = ''
    while stack:
        part = stack.pop()
        headers = _headers(part)
        if part.get('filename') or headers.get('content-disposition', '').lower().startswith('attachment'):
            continue
        mime = part.get('mimeType', '').lower()
        if mime.startswith('multipart/'):
            stack.extend(reversed(part.get('parts', [])))
            continue
        data = part.get('body', {}).get('data')
        if mime not in ('text/plain', 'text/html') or not data:
            continue
        raw = base64.b64decode(data + '=' * (-len(data) % 4), altchars=b'-_', validate=True)
        # Never select arbitrary Python codecs from a message header.
        content_type = headers.get('content-type', '').lower()
        charset = next((s for s in ('iso-8859-1', 'windows-1252') if s in content_type), 'utf-8')
        text = _display(raw.decode(charset, errors='replace'), _BODY_LIMIT)
        # A truncation ellipsis added by _display is not message content.
        if not text[:_BODY_LIMIT].strip():
            continue
        if mime == 'text/plain':
            return text
        if not fallback:
            fallback = text
    return (_flatten(fallback) if fallback else '') or 'No readable message text. Attachments and images are not loaded.'


def _message(fetch, mid, *, full=False):
    if not _MESSAGE_ID.fullmatch(mid):
        raise GoogleError('Gmail returned an invalid message ID.')
    query = {'format': 'full'} if full else {'format': 'metadata', 'metadataHeaders': ['From', 'To', 'Subject', 'Date']}
    item = fetch(GMAIL, f'{_MAIL}/{mid}?' + urlencode(query, doseq=True), limit=8_000_000 if full else 128_000)
    if item.get('id') != mid:
        raise GoogleError('Message unavailable. Reload Gmail.')
    payload = item['payload']
    headers = _headers(payload)
    result = {field: _display(headers.get(field)) for field in ('from', 'to', 'subject', 'date')}
    result.update(id=mid, unread='UNREAD' in item.get('labelIds', []), snippet=unescape(_display(item.get('snippet'), 512)))
    if full:
        result['body'] = _body(payload)
    return result


def _mail_list(fetch, query):
    params = {'maxResults': _MAIL_LIMIT, 'q': query.strip() or 'in:inbox'}
    response = fetch(GMAIL, _MAIL + '?' + urlencode(params))
    ids = [item['id'] for item in response.get('messages', [])[:_MAIL_LIMIT]]
    # messages.list only returns IDs. Preserve list order, without serializing every TLS handshake.
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(lambda mid: _message(fetch, mid), ids))
    return {'messages': rows, 'more': bool(response.get('nextPageToken'))}


def _address(value):
    local, _, domain = value.partition('@')
    # An encoded-word inside the local part can be silently reinterpreted by the MIME encoder.
    return (len(value) <= 254 and 0 < len(local) <= 64 and '=?' not in local and '..' not in local
            and not local.startswith('.') and not local.endswith('.')
            and re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+", local)
            and '.' in domain and all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label)
                                      for label in domain.split('.')))


def _send(email, args):
    recipients = [part.strip() for part in args['to'].split(',')]
    if len(recipients) > 10 or not all(_address(address) for address in recipients):
        raise GoogleError('Use up to ten plain email addresses separated by commas, without names.')
    subject, body = args['subject'], args['body']
    if not body.strip() or '=?' in subject or subject != subject.strip():
        raise GoogleError('Enter message text and a plain subject without surrounding spaces.')
    message = EmailMessage(policy=policy.SMTP)
    message['From'], message['To'], message['Subject'] = email, ', '.join(recipients), subject
    message.set_content(body.replace('\n', '\r\n').encode('utf-8'), maintype='text', subtype='plain', cte='base64')
    message.set_param('charset', 'utf-8')
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode('ascii')
    text = (f"Send this plain-text email?\n\nFrom: {email}\nTo: {message['To']}\nSubject: {subject}"
            f'\n\nMessage:\n{body}')
    return text, GMAIL, _MAIL + '/send', {'raw': raw}


def _date(value):
    try:
        day = date.fromisoformat(value)
        if day.isoformat() == value and 1971 <= day.year <= 9998:
            return day
    except ValueError:
        pass
    raise GoogleError('Choose a valid calendar date (1971–9998).')


def _local(value):
    try:
        _date(value[:10])
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is not None or dt.isoformat(timespec='minutes') != value:
            raise ValueError
        # Python's local conversion silently moves missing times into another hour.
        if dt.timestamp() != dt.replace(fold=1).timestamp() or datetime.fromtimestamp(dt.timestamp()) != dt:
            raise GoogleError('That local time is skipped or repeated at a clock change. Choose a different time.')
        return dt.astimezone()
    except (OSError, OverflowError, ValueError):
        raise GoogleError('Choose a valid local date and time.')


def _create(email, args):
    event = {key: args[key] for key in ('summary', 'location', 'description')}
    if not event['summary'].strip():
        raise GoogleError('Enter an event title.')
    if args['allDay']:
        start, through = _date(args['start']), _date(args['end'])
        if through < start:
            raise GoogleError('The last day must be on or after the first day.')
        end = through + timedelta(days=1)
        event.update(start={'date': str(start)}, end={'date': str(end)})
        when = f'All day: {start} through {through}\nGoogle end date (exclusive): {end}'
    else:
        start, end = _local(args['start']), _local(args['end'])
        if end <= start:
            raise GoogleError('The event must end after it starts.')
        event.update(start={'dateTime': start.isoformat()}, end={'dateTime': end.isoformat()})
        when = f'Local start: {start.isoformat()}\nLocal end: {end.isoformat()}'
    text = (f"Create this event on the primary calendar?\n\nAccount: {email}\nTitle: {event['summary']}\n{when}"
            f"\nLocation: {event['location']}\nNo guests will be invited.\n\nDescription:\n{event['description']}")
    return text, CALENDAR, _EVENTS, event


def _event(item):
    start, end = item['start'], item['end']
    all_day = 'date' in start
    if all_day:
        first = date.fromisoformat(start['date'])
        last = date.fromisoformat(end['date']) - timedelta(days=1)
    else:
        first, last = (datetime.fromisoformat(part['dateTime']) for part in (start, end))
        if first.tzinfo is None or last.tzinfo is None:
            raise GoogleError('Google returned an event without a time zone.')
        first, last = first.astimezone(), last.astimezone()
    return {'summary': _display(item.get('summary')), 'start': first.isoformat(), 'end': last.isoformat(),
            'allDay': all_day, 'description': _flatten(_display(item.get('description'), 16_384)),
            'location': _display(item.get('location')), 'organizer': _display(item.get('organizer', {}).get('email')),
            'attendees': [_display(person.get('email'), 254) for person in item.get('attendees', [])[:50]]}


def _calendar_list(fetch, args):
    start = datetime.combine(_date(args['date']), time.min) if args['date'] else datetime.now().replace(microsecond=0)
    end = start + timedelta(days=args['days'])
    # Convert separately: the UTC offset can change during the selected range.
    params = {'timeMin': start.astimezone().isoformat(), 'timeMax': end.astimezone().isoformat(),
              'singleEvents': 'true', 'orderBy': 'startTime', 'maxResults': _EVENT_LIMIT,
              'fields': 'nextPageToken,items(status,summary,location,description,start,end,organizer(email),attendees(email))'}
    result = fetch(CALENDAR, _EVENTS + '?' + urlencode(params), limit=4_000_000)
    return {'events': [_event(item) for item in result.get('items', [])[:_EVENT_LIMIT] if item.get('status') != 'cancelled'],
            'more': bool(result.get('nextPageToken'))}


class GoogleWorkspace:
    def __init__(self, *, pick_client, open_browser, confirm):
        self._pick = pick_client
        self._open = open_browser
        self._confirm = confirm
        self._account = GoogleAccount()
        self._decision = Lock()
        self._cancel = Event()

    def cancel(self):
        self._cancel.set()
        self._cancel = Event()
        return True

    def handle(self, name, args):
        try:
            if not valid_request(name, args):
                raise GoogleError('Invalid Google action or fields.')
            if name == 'google.cancel':
                return self.cancel()
            cancel = self._cancel
            if name == 'google.status':
                return self._account.current()
            if name in ('google.connect', 'google.disconnect', 'google.gmail.send', 'google.calendar.create'):
                if not self._decision.acquire(blocking=False):
                    raise GoogleError('Finish the other Google action first.')
                try:
                    return self._write(name, args.copy(), cancel)
                finally:
                    self._decision.release()
            return self._read(name, args.copy(), cancel)
        except GoogleError as exc:
            message = str(exc)
        except Exception:
            message = 'Could not complete the Google action. Check your connection and reload.'
        # No callback, HTTP, codec or provider exceptions may cross the bridge.
        raise ProjectError(message)

    def _write(self, name, args, cancel):
        account = self._account
        if name == 'google.connect':
            return account.connect(self._pick, self._open, cancel)
        revision = args['revision']
        status = account.current(revision)
        email = status['email']
        check_cancel(cancel)
        if name == 'google.disconnect':
            prompt = (f'Disconnect {email} from Gmail and Calendar in this Suite profile?\n\n'
                      'This removes the local sign-in, not the app permission in your Google Account.')
            return account.disconnect(revision, cancel) if self._confirm(prompt) is True else status
        build = _send if name == 'google.gmail.send' else _create
        prompt, host, path, payload = build(email, args)
        if self._confirm(prompt) is not True:
            return {'completed': False}
        # No lock while the user decides. Recheck both after consent and immediately before POST.
        access, version = account.access(revision, cancel)
        with account.locked(revision, cancel, version=version):
            try:
                response = account.fetch(access, host, path, data=payload, limit=1_000_000)
                if not response.get('id'):
                    raise ValueError
            except Exception:
                destination = 'Gmail Sent' if host == GMAIL else 'your calendar'
                raise GoogleError(f'Could not confirm the result. Check {destination} before trying again. Nothing was retried.')
        return {'completed': True}

    def _read(self, name, args, cancel):
        account = self._account
        revision = args['revision']
        access, _ = account.access(revision, cancel)

        def fetch(host, path, **options):
            check_cancel(cancel)
            account.current(revision)
            return account.fetch(access, host, path, **options)

        if name == 'google.gmail.list':
            data = _mail_list(fetch, args['query'])
        elif name == 'google.gmail.open':
            data = _message(fetch, args['id'], full=True)
        else:
            data = _calendar_list(fetch, args)
        check_cancel(cancel)
        account.current(revision)
        return data
