"""Google is simulated at HTTPSConnection. The callback really goes to the ephemeral port."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr
from email import policy
from email.parser import BytesParser
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import secrets
import stat
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from devtonic_suite import google_workspace as google, home
from devtonic_suite.project import ProjectError


MAIL = '/gmail/v1/users/me/messages'
EVENTS = '/calendar/v3/calendars/primary/events'
ADDRESS = 'fixture@example.test'
SIGNED_OUT = {'connected': False, 'email': '', 'revision': ''}
DRAFT = {'to': 'recipient@example.test', 'subject': 'Résumé', 'body': 'Line one\n\nLine two ✓'}
EVENT = {'summary': 'Design review', 'location': 'Lab', 'description': 'One\nTwo',
         'allDay': False, 'start': '2026-08-03T09:30', 'end': '2026-08-03T10:30'}


def encoded(text):
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip('=')


class GoogleFixture(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.folder = home.initialize()
        self.store = self.folder / 'google-workspace.json'
        self.client = user / 'download.json'
        self.client_id = '123-suite.apps.googleusercontent.com'
        self.secret, self.access, self.refresh, self.code = [secrets.token_urlsafe(32) for _ in range(4)]
        self.client.write_text(json.dumps({'installed': {
            'client_id': self.client_id, 'client_secret': self.secret,
            'auth_uri': 'https://untrusted.invalid/', 'token_uri': 'https://untrusted.invalid/',
            'redirect_uris': ['https://untrusted.invalid/']}}))
        self.requests = []
        self.prompts = []
        self.approve = False
        self.email = ADDRESS
        self.replies = {}
        self.state = None
        self.challenge = None
        self.redirect = None
        self.bad_callbacks = []
        self.oauth = {'access_token': self.access, 'refresh_token': self.refresh, 'expires_in': 3600}
        self.enterContext(patch.object(http.client, 'HTTPSConnection', self.transport))
        self.api = self.window()

    def window(self, **overrides):
        return google.GoogleWorkspace(**({'pick_client': lambda: self.client,
                                          'open_browser': self.browser, 'confirm': self.confirm} | overrides))

    def confirm(self, text):
        self.prompts.append(text)
        return self.approve

    def callback(self, params, *, host=None, path=None):
        target = urlsplit(self.redirect)
        client = http.client.HTTPConnection('127.0.0.1', target.port, timeout=3)
        try:
            client.request('GET', (path or target.path) + '?' + urlencode(params, doseq=True),
                           headers={'Host': host or target.netloc})
            response = client.getresponse()
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            self.public(response.read().decode())
            return response.status
        finally:
            client.close()

    def browser(self, url):
        target = urlsplit(url)
        self.assertEqual((target.scheme, target.netloc, target.path),
                         ('https', 'accounts.google.com', '/o/oauth2/v2/auth'))
        q = parse_qs(target.query, strict_parsing=True)
        self.assertEqual(q['response_type'], ['code'])
        self.assertEqual(q['access_type'], ['offline'])
        self.assertIn('consent', q['prompt'][0])
        self.assertEqual(q['code_challenge_method'], ['S256'])
        self.assertEqual({s.rsplit('/', 1)[-1] for s in q['scope'][0].split()},
                         {'gmail.readonly', 'gmail.send', 'calendar.events.owned'})
        self.assertNotIn('client_secret', q)
        self.assertNotIn('code_verifier', q)
        self.state = q['state'][0]
        self.challenge = q['code_challenge'][0]
        self.redirect = q['redirect_uri'][0]
        self.assertGreaterEqual(len(self.state), 32)
        target = urlsplit(self.redirect)
        self.assertEqual((target.scheme, target.hostname), ('http', '127.0.0.1'))
        self.assertTrue(target.port)
        params = {'state': self.state, 'code': self.code}
        for change, options in self.bad_callbacks:
            self.assertGreaterEqual(self.callback(params | change, **options), 400)
        self.assertEqual(self.callback(params), 200)
        return True

    def transport(self, host, timeout):
        self.assertTrue(0 < timeout <= 30)
        fixture = self

        class Connection:
            def request(self, method, target, body=None, headers=None):
                url = urlsplit(target)
                fixture.assertFalse(url.netloc or url.fragment)
                if url.path == '/token':
                    fixture.assertEqual((host, method), ('oauth2.googleapis.com', 'POST'))
                    fixture.assertNotIn('Authorization', headers)
                    form = parse_qs(body.decode(), strict_parsing=True)
                    fixture.assertTrue(form['client_id'] == [fixture.client_id])
                    fixture.assertTrue(form['client_secret'] == [fixture.secret])
                    if form['grant_type'] == ['authorization_code']:
                        fixture.assertTrue(form['code'] == [fixture.code])
                        fixture.assertTrue(form['redirect_uri'] == [fixture.redirect])
                        digest = hashlib.sha256(form['code_verifier'][0].encode()).digest()
                        fixture.assertTrue(base64.urlsafe_b64encode(digest).decode().rstrip('=') == fixture.challenge)
                    else:
                        fixture.assertEqual(form['grant_type'], ['refresh_token'])
                        fixture.assertTrue(form['refresh_token'] == [fixture.refresh])
                    payload = None
                    default = fixture.oauth
                else:
                    fixture.assertEqual(host, 'gmail.googleapis.com' if url.path.startswith('/gmail/') else 'www.googleapis.com')
                    fixture.assertTrue(headers['Authorization'] == 'Bearer ' + fixture.access)
                    payload = json.loads(body) if body is not None else None
                    default = {'emailAddress': fixture.email} if url.path.endswith('/profile') else {}
                fixture.requests.append((method, url.path, parse_qs(url.query), payload))
                self.reply = fixture.replies.get((method, url.path), (200, default))

            def getresponse(self):
                self.status, data = self.reply() if callable(self.reply) else self.reply
                self.read = io.BytesIO(json.dumps(data).encode()).read
                return self

            def close(self):
                pass

        return Connection()

    def public(self, value):
        text = json.dumps(value)
        for private in (self.secret, self.client_id, self.code, self.access, self.refresh,
                        self.state, self.redirect, 'accounts.google.com', str(self.client)):
            if private:
                self.assertFalse(private in text, 'Private sign-in data crossed the native boundary')

    def connect(self):
        status = self.api.handle('google.connect', {})
        self.public(status)
        self.assertEqual(status.keys(), {'connected', 'email', 'revision'})
        self.assertTrue(status['connected'])
        self.assertEqual(status['email'], self.email)
        self.assertRegex(status['revision'], r'^[0-9a-f]{24}$')
        self.rev = {'revision': status['revision']}
        return status

    def run_action(self, action, **args):
        result = self.api.handle('google.' + action, self.rev | args)
        self.public(result)
        return result

    def assert_safe_error(self, action, *args):
        with self.assertRaises(ProjectError) as raised:
            action(*args)
        self.public(str(raised.exception))
        self.assertIsNone(raised.exception.__context__)
        return str(raised.exception)


class ConnectionTests(GoogleFixture):
    def test_desktop_pkce_state_fixed_origins_private_roundtrip_and_local_disconnect(self):
        self.assertEqual(self.api.handle('google.status', {}), SIGNED_OUT)
        self.bad_callbacks = [({'state': 'other'}, {}), ({'state': ['one', 'two']}, {}),
                              ({'code': ['one', 'two']}, {}), ({}, {'host': 'elsewhere.invalid'}),
                              ({}, {'path': '/unrelated'})]
        with redirect_stderr(io.StringIO()) as log:
            status = self.connect()
        self.assertFalse(log.getvalue())
        self.assertTrue(self.store.is_file())
        self.assertNotIn(self.access.encode(), self.store.read_bytes())
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o600)
        with self.assertRaises(OSError):
            self.callback({'state': self.state})
        self.client.unlink()
        self.assertEqual(self.window().handle('google.status', {}), status)
        self.assertEqual(self.run_action('disconnect'), status)
        self.assertIn(ADDRESS, self.prompts[-1])
        self.approve = True
        self.assertEqual(self.run_action('disconnect'), SIGNED_OUT)
        self.assertFalse(self.store.exists())
        self.assertEqual(self.window().handle('google.status', {}), SIGNED_OUT)
        self.assertEqual(len(self.requests), 2)

    def test_cancelled_picker_wrong_client_link_duplicate_and_oversized_json_never_open_browser(self):
        self.assertEqual(self.window(pick_client=lambda: None).handle('google.connect', {}), SIGNED_OUT)
        for bad in ['{"web": {}}', '{"installed":{},"installed":{}}', 'x' * 100_000,
                    '{"installed":{"client_id":"other","client_secret":"fake"}}']:
            self.client.write_text(bad)
            self.assert_safe_error(self.api.handle, 'google.connect', {})
        os.link(self.client, self.client.with_suffix('.linked'))
        self.assert_safe_error(self.api.handle, 'google.connect', {})
        self.assertIsNone(self.redirect)
        self.assertFalse(self.requests)
        self.assertFalse(self.store.exists())

    def test_missing_offline_grant_partial_scopes_redirect_and_native_failure_are_private(self):
        for response in [(200, {'access_token': self.access, 'expires_in': 3600}),
                         (200, self.oauth | {'scope': 'openid'}), (302, {'error': self.secret})]:
            self.replies['POST', '/token'] = response
            self.assert_safe_error(self.api.handle, 'google.connect', {})
            self.assertFalse(self.store.exists())
        self.assertEqual(len(self.requests), 3)
        self.assert_safe_error(self.window(open_browser=lambda url: False).handle, 'google.connect', {})

        def failure(url):
            raise ProjectError(url)
        self.assert_safe_error(self.window(open_browser=failure).handle, 'google.connect', {})
        self.assertFalse(self.store.exists())

    def test_cancel_listener_and_inflight_exchange_cannot_publish_late_credentials(self):
        ready = Event()
        api = self.window(open_browser=lambda url: ready.set() or True)
        with ThreadPoolExecutor() as executor:
            pending = executor.submit(api.handle, 'google.connect', {})
            self.assertTrue(ready.wait(3))
            self.assert_safe_error(api.handle, 'google.connect', {})
            api.cancel()
            self.assert_safe_error(pending.result, 3)
        self.assertFalse(self.requests)

        def delayed():
            self.api.cancel()
            return 200, self.oauth
        self.replies['POST', '/token'] = delayed
        self.assert_safe_error(self.api.handle, 'google.connect', {})
        self.assertFalse(self.store.exists())
        self.replies.clear()
        self.connect()

    def test_browser_denial_cannot_be_exchanged_or_echoed(self):
        def denied(url):
            query = parse_qs(urlsplit(url).query)
            self.redirect = query['redirect_uri'][0]
            self.state = query['state'][0]
            self.assertEqual(self.callback({'state': self.state, 'error': self.secret}), 400)
            return True
        with redirect_stderr(io.StringIO()) as log:
            self.assert_safe_error(self.window(open_browser=denied).handle, 'google.connect', {})
        self.assertFalse(self.requests or self.store.exists() or log.getvalue())

    def test_rotation_keeps_list_open_and_an_existing_draft_on_the_same_connection(self):
        self.oauth['expires_in'] = 5
        status = self.connect()
        draft = self.rev | DRAFT
        self.assertEqual(self.api.handle('google.status', {}), status)
        self.requests.clear()
        self.oauth.update(expires_in=3600, refresh_token=secrets.token_urlsafe(32))
        self.replies['GET', MAIL] = (200, {'messages': [{'id': 'ab23'}]})
        self.replies['GET', MAIL + '/ab23'] = (200, {'id': 'ab23', 'payload': {
            'mimeType': 'text/plain', 'body': {'data': encoded('Message text')}}})
        listing = self.run_action('gmail.list', query='')
        self.assertEqual(listing.keys(), {'messages', 'more'})
        opened = self.run_action('gmail.open', id=listing['messages'][0]['id'])
        self.assertEqual(opened['body'], 'Message text')
        self.assertEqual([r[1] for r in self.requests].count('/token'), 1)
        self.refresh = self.oauth.pop('refresh_token')
        other = self.window()
        self.assertEqual(other.handle('google.status', {}), status)
        self.approve = True
        self.replies['POST', MAIL + '/send'] = (200, {'id': 'sent'})
        self.assertEqual(other.handle('google.gmail.send', draft), {'completed': True})
        self.assertEqual([r[1] for r in self.requests].count('/token'), 2)
        self.assertEqual(self.api.handle('google.status', {}), status)

    def test_late_rotation_cannot_overwrite_another_window_or_send(self):
        status = self.connect()
        self.approve = True
        ready, release = Event(), Event()

        def delayed():
            ready.set()
            self.assertTrue(release.wait(4))
            return 200, self.oauth | {'refresh_token': secrets.token_urlsafe(32)}

        self.replies['POST', '/token'] = delayed
        self.replies['POST', MAIL + '/send'] = (200, {'id': 'sent'})
        with ThreadPoolExecutor() as pool:
            pending = pool.submit(self.window().handle, 'google.gmail.send', self.rev | DRAFT)
            try:
                self.assertTrue(ready.wait(3))
                del self.replies['POST', '/token']
                self.oauth['refresh_token'] = secrets.token_urlsafe(32)
                self.window().handle('google.gmail.list', self.rev | {'query': ''})
                saved = self.store.read_bytes()
            finally:
                release.set()
            self.assertIn('changed', self.assert_safe_error(pending.result, 3))
        self.assertTrue(self.store.read_bytes() == saved)
        self.assertNotIn(MAIL + '/send', [r[1] for r in self.requests])
        self.assertEqual(self.api.handle('google.status', {}), status)
        self.refresh = self.oauth.pop('refresh_token')
        self.window().handle('google.gmail.list', self.rev | {'query': ''})

    def test_rotation_rechecks_file_version_after_staging_even_for_identical_contents(self):
        status = self.connect()
        original = self.store.read_bytes()
        self.oauth['refresh_token'] = secrets.token_urlsafe(32)
        fsync = os.fsync

        def change_version(fd):
            fsync(fd)
            info = self.store.stat()
            os.utime(self.store, ns=(info.st_atime_ns, info.st_mtime_ns - 10_000_000_000))

        with patch.object(os, 'fsync', change_version):
            error = self.assert_safe_error(self.window().handle, 'google.gmail.list', self.rev | {'query': ''})
        self.assertIn('changed', error)
        self.assertTrue(self.store.read_bytes() == original)
        self.assertEqual(self.window().handle('google.status', {}), status)
        self.assertNotIn(MAIL, [r[1] for r in self.requests])

    def test_read_invalidated_after_disconnect_in_another_window(self):
        self.connect()
        self.approve = True

        def disconnect():
            self.window().handle('google.disconnect', self.rev)
            return 200, {'items': []}
        self.replies['GET', EVENTS] = disconnect
        self.assert_safe_error(self.window().handle, 'google.calendar.list', self.rev | {'date': '', 'days': 7})
        self.assertFalse(self.store.exists())

    def test_new_window_refreshes_once_and_never_adopts_a_different_account(self):
        self.connect()
        self.requests.clear()
        self.api = self.window()
        self.access = secrets.token_urlsafe(32)
        self.oauth = {'access_token': self.access, 'expires_in': 3600}
        with ThreadPoolExecutor() as pool:
            work = [pool.submit(self.run_action, 'gmail.list', query='') for _ in range(2)]
            self.assertEqual([p.result(4)['messages'] for p in work], [[], []])
        self.assertEqual([r[1] for r in self.requests].count('/token'), 1)
        self.email = 'another@example.test'
        self.oauth['refresh_token'] = secrets.token_urlsafe(32)
        original = self.store.read_bytes()
        self.requests.clear()
        self.assert_safe_error(self.window().handle, 'google.gmail.list', self.rev | {'query': ''})
        self.assertTrue(self.store.read_bytes() == original)
        self.assertNotIn(MAIL, [r[1] for r in self.requests])

    def test_no_stale_window_write_after_disconnect_reconnect_during_confirmation(self):
        self.connect()
        old = self.rev.copy()
        self.approve = True

        def replace(text):
            self.run_action('disconnect')
            self.connect()
            return True
        api = self.window(confirm=replace)
        self.assert_safe_error(api.handle, 'google.gmail.send', old | DRAFT)
        self.assertNotEqual(old, self.rev)
        self.assertEqual(self.api.handle('google.status', {})['email'], ADDRESS)
        self.assertNotIn(MAIL + '/send', [r[1] for r in self.requests])
        self.requests.clear()
        self.assert_safe_error(api.handle, 'google.disconnect', old)
        self.assert_safe_error(api.handle, 'google.gmail.list', old | {'query': 'sensitive'})
        self.assert_safe_error(self.api.handle, 'google.gmail.open', old | {'id': 'ab23'})
        self.assertFalse(self.requests)

    @unittest.skipUnless(os.name == 'posix', 'Plaintext private record')
    def test_changed_stored_address_invalidates_handles_even_if_other_fields_are_unchanged(self):
        status = self.connect()
        record = json.loads(self.store.read_text())
        record['email'] = 'another@example.test'
        self.store.write_text(json.dumps(record))
        self.requests.clear()
        self.assertNotEqual(self.window().handle('google.status', {})['revision'], status['revision'])
        self.assert_safe_error(self.api.handle, 'google.gmail.list', self.rev | {'query': 'sensitive'})
        self.assert_safe_error(self.window().handle, 'google.gmail.send', self.rev | DRAFT)
        self.assertFalse(self.requests or self.prompts)

    def test_other_profile_and_unsafe_storage_are_never_used(self):
        self.connect()
        with patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='other'):
            (self.folder / 'accounts' / 'other').mkdir(parents=True)
            home.initialize()
            self.assertEqual(self.window().handle('google.status', {}), SIGNED_OUT)
            self.assert_safe_error(self.api.handle, 'google.status', {})
        home.initialize()
        if os.name == 'posix':
            self.store.chmod(0o644)
            self.assert_safe_error(self.api.handle, 'google.status', {})
            self.store.chmod(0o600)
        linked = self.folder / 'linked'
        os.link(self.store, linked)
        self.assert_safe_error(self.api.handle, 'google.status', {})
        self.assert_safe_error(self.api.handle, 'google.disconnect', self.rev)
        self.assertTrue(linked.is_file())
        if os.name == 'posix':
            self.store.unlink()
            self.store.symlink_to(linked)
            self.assert_safe_error(self.api.handle, 'google.status', {})

    @unittest.skipUnless(os.name == 'posix', 'POSIX permissions')
    def test_unsafe_staging_permissions_rejected_before_any_private_bytes(self):
        original, probes = os.open, []

        def insecure(path, flags, *args, **kwargs):
            fd = original(path, flags, *args, **kwargs)
            if flags & os.O_CREAT:
                os.fchmod(fd, 0o644)
                probes.append(os.dup(fd))
                self.addCleanup(os.close, probes[-1])
            return fd
        with patch.object(os, 'open', insecure):
            self.assert_safe_error(self.api.handle, 'google.connect', {})
        self.assertTrue(probes)
        self.assertTrue(all(os.fstat(fd).st_size == 0 for fd in probes))
        self.assertFalse(self.store.exists())


class WorkspaceTests(GoogleFixture):
    def setUp(self):
        super().setUp()
        self.connect()
        self.requests.clear()

    def test_bridge_rejects_unexpected_keys_types_controls_and_paths(self):
        for action, args in [('status', {}), ('connect', {}), ('cancel', {}), ('disconnect', self.rev),
                             ('gmail.list', self.rev | {'query': ''}), ('gmail.open', self.rev | {'id': 'abc123'}),
                             ('gmail.send', self.rev | DRAFT), ('calendar.create', self.rev | EVENT),
                             ('calendar.list', self.rev | {'date': '', 'days': 7})]:
            self.assertTrue(google.valid_request('google.' + action, args))
            self.assertFalse(google.valid_request('google.' + action, args | {'url': 'https://untrusted.invalid'}))
        for action, args in [('google.delete', {}), ('google.status', []), ('gmail.send', DRAFT),
                             ('google.gmail.list', {'query': ''}), ('google.gmail.open', self.rev | {'id': '../foo'}),
                             ('google.gmail.send', self.rev | DRAFT | {'subject': 'yes\nBcc: other@example.test'}),
                             ('google.gmail.send', self.rev | DRAFT | {'body': 'a' * 100_000}),
                             ('google.gmail.send', self.rev | DRAFT | {'to': 'a@b.test\rb@c.test'}),
                             ('google.calendar.create', self.rev | EVENT | {'allDay': 0}),
                             ('google.calendar.list', self.rev | {'date': '', 'days': True}),
                             ('google.calendar.list', self.rev | {'date': '', 'days': 365})]:
            self.assertFalse(google.valid_request(action, args))
            self.assert_safe_error(self.api.handle, action, args)
        self.assertFalse(self.requests or self.prompts)

    def test_gmail_list_search_metadata_and_plain_text_only(self):
        message = {'id': 'ab23', 'labelIds': ['UNREAD'], 'snippet': 'Short preview',
                   'payload': {'headers': [{'name': 'From', 'value': 'Sender'}, {'name': 'SUBJECT', 'value': 'Hello'}],
                               'mimeType': 'multipart/mixed', 'parts': [
                                   {'mimeType': 'text/plain', 'filename': 'note.txt', 'body': {'data': encoded('attachment')}},
                                   {'mimeType': 'multipart/alternative', 'parts': [
                                       {'mimeType': 'text/html', 'body': {'data': encoded('<img src="https://untrusted.invalid/">')}},
                                       {'mimeType': 'text/plain', 'body': {'data': encoded('Just text ✓')}}]}]}}
        self.replies['GET', MAIL] = (200, {'messages': [{'id': 'ab23'}]})
        self.replies['GET', MAIL + '/ab23'] = (200, message)
        listing = self.run_action('gmail.list', query='')
        self.assertEqual(self.requests[0][2]['q'], ['in:inbox'])
        self.assertEqual(self.requests[1][2]['format'], ['metadata'])
        self.assertNotIn('body', listing['messages'][0])
        self.assertTrue(listing['messages'][0]['unread'])
        self.assertEqual(listing['messages'][0]['subject'], 'Hello')
        search = 'from:me is:unread &x=y'
        self.run_action('gmail.list', query=search)
        self.assertEqual(self.requests[2][2]['q'], [search])
        self.assertNotIn('x', self.requests[2][2])
        opened = self.run_action('gmail.open', id='ab23')
        self.assertEqual(self.requests[-1][2]['format'], ['full'])
        self.assertEqual(opened['body'], 'Just text ✓')
        self.assertNotIn('untrusted', str(opened))
        message['payload']['parts'][1]['parts'].pop()
        self.assertNotIn('untrusted', str(self.run_action('gmail.open', id='ab23')))
        self.assertTrue(all(r[0] == 'GET' for r in self.requests))

    def test_blank_plain_alternative_does_not_hide_readable_html(self):
        html = '<style>hidden</style><p>Readable &amp; safe</p><img src="https://untrusted.invalid/">'
        for blank in (' \t\r\n\u00a0', ' ' * (google._BODY_LIMIT + 1)):
            with self.subTest(length=len(blank)):
                payload = {'mimeType': 'multipart/alternative', 'parts': [
                    {'mimeType': 'text/plain', 'body': {'data': encoded(blank)}},
                    {'mimeType': 'text/html', 'body': {'data': encoded(html)}}]}
                self.replies['GET', MAIL + '/ab23'] = (200, {'id': 'ab23', 'payload': payload})
                self.assertEqual(self.run_action('gmail.open', id='ab23')['body'], 'Readable & safe')

    def test_decline_keeps_exact_mail_and_event_unsent_without_even_refreshing(self):
        self.api = self.window()
        for action, draft in [('gmail.send', DRAFT), ('calendar.create', EVENT)]:
            self.assertEqual(self.run_action(action, **draft), {'completed': False})
            for value in [ADDRESS, *[x for x in draft.values() if isinstance(x, str)]]:
                self.assertIn(value, self.prompts[-1])
        self.assertFalse(self.requests)

    def test_send_raw_mime_matches_the_decision_and_is_never_replayed(self):
        self.approve = True
        self.replies['POST', MAIL + '/send'] = (200, {'id': 'mail1', 'extra': self.secret})
        self.assertEqual(self.run_action('gmail.send', **DRAFT), {'completed': True})
        self.assertEqual(len(self.requests), 1)
        raw = self.requests[0][3]['raw']
        msg = BytesParser(policy=policy.default).parsebytes(base64.urlsafe_b64decode(raw + '==='))
        self.assertEqual((msg['To'], msg['From'], msg['Subject']), (DRAFT['to'], ADDRESS, DRAFT['subject']))
        self.assertEqual(msg.get_content_type(), 'text/plain')
        self.assertEqual(msg.get_content().replace('\r\n', '\n').rstrip('\n'), DRAFT['body'])
        self.assertIsNone(msg['Bcc'])
        for code in (401, 429, 503):
            self.replies['POST', MAIL + '/send'] = (code, {'error': self.secret})
            self.assert_safe_error(self.api.handle, 'google.gmail.send', self.rev | DRAFT)
        self.assertEqual([r[1] for r in self.requests].count(MAIL + '/send'), 4)
        self.assertEqual([r[1] for r in self.requests].count('/token'), 1)
        self.assertEqual(len(self.prompts), 4)

    def test_concurrent_write_is_not_queued_behind_approval_and_cancel_prevents_submission(self):
        ready, release = Event(), Event()

        def hold(text):
            ready.set()
            return release.wait(3)
        self.api = self.window(confirm=hold)
        with ThreadPoolExecutor() as pool:
            pending = pool.submit(self.run_action, 'gmail.send', **DRAFT)
            try:
                self.assertTrue(ready.wait(2))
                self.assert_safe_error(self.api.handle, 'google.gmail.send', self.rev | DRAFT)
                self.api.cancel()
            finally:
                release.set()
            self.assert_safe_error(pending.result, 3)
        self.assertFalse(self.requests)

    def test_calendar_upcoming_date_details_all_day_inclusive_editor_exclusive_wire(self):
        event = {'id': 'example', 'summary': 'Out of office', 'location': 'Away', 'description': 'Details',
                 'start': {'date': '2026-04-01'}, 'end': {'date': '2026-04-03'}, 'htmlLink': 'hidden',
                 'organizer': {'email': ADDRESS}, 'attendees': [{'email': 'guest@example.test'}]}
        self.replies['GET', EVENTS] = (200, {'items': [event]})
        result = self.run_action('calendar.list', date='', days=7)['events'][0]
        self.assertEqual(result['description'], 'Details')
        self.assertTrue(result['allDay'])
        self.assertEqual((result['start'], result['end']), ('2026-04-01', '2026-04-02'))
        self.assertNotIn('hidden', str(result))
        self.assertEqual(self.requests[-1][2]['singleEvents'], ['true'])
        self.assertEqual(self.requests[-1][2]['orderBy'], ['startTime'])
        self.run_action('calendar.list', date='2026-04-01', days=1)
        q = self.requests[-1][2]
        self.assertTrue(q['timeMin'][0].startswith('2026-04-01T00:00:00'))
        self.assertTrue(q['timeMax'][0].startswith('2026-04-02T00:00:00'))
        self.approve = True
        self.replies['POST', EVENTS] = (200, {'id': 'event1'})
        draft = EVENT | {'allDay': True, 'start': '2026-04-01', 'end': '2026-04-02'}
        self.assertEqual(self.run_action('calendar.create', **draft), {'completed': True})
        body = self.requests[-1][3]
        self.assertEqual(body['start'], event['start'])
        self.assertEqual(body['end'], event['end'])
        self.assertIn('2026-04-02', self.prompts[-1])
        self.assertIn('2026-04-03', self.prompts[-1])
        self.assertNotIn('attendees', body)
        self.replies['POST', EVENTS] = (503, {'error': self.secret})
        self.assert_safe_error(self.api.handle, 'google.calendar.create', self.rev | draft)
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual(len(self.requests), 4)

    @unittest.skipUnless(hasattr(time, 'tzset'), 'POSIX local time')
    def test_local_offsets_each_side_of_dst_nonexistent_and_ambiguous_times(self):
        self.addCleanup(time.tzset)
        self.enterContext(patch.dict(os.environ, TZ='America/New_York'))
        time.tzset()
        self.approve = True
        self.replies['POST', EVENTS] = (200, {'id': 'event2'})
        self.run_action('calendar.create', **(EVENT | {'start': '2026-03-08T01:30', 'end': '2026-03-08T03:30'}))
        body = self.requests[-1][3]
        for key, expected in [('start', '2026-03-08T01:30:00-05:00'), ('end', '2026-03-08T03:30:00-04:00')]:
            self.assertEqual(body[key], {'dateTime': expected})
            self.assertIn(expected, self.prompts[-1])
        self.run_action('calendar.list', date='2026-03-08', days=1)
        query = self.requests[-1][2]
        self.assertEqual(query['timeMin'], ['2026-03-08T00:00:00-05:00'])
        self.assertEqual(query['timeMax'], ['2026-03-09T00:00:00-04:00'])
        for start in ('2026-03-08T02:30', '2026-11-01T01:30'):
            self.assert_safe_error(self.api.handle, 'google.calendar.create',
                                   self.rev | EVENT | {'start': start, 'end': start[:10] + 'T04:00'})
        self.assertEqual(len(self.prompts), 1)

    def test_invalid_drafts_never_prompt_or_mutate(self):
        for key, value in [('to', 'Someone <recipient@example.test>'), ('to', 'user@localhost'),
                           ('to', '=?utf-8?Q?a?=@example.test'),
                           ('subject', 'text\u202econfusing'), ('body', 'pause\x00continue')]:
            self.assert_safe_error(self.api.handle, 'google.gmail.send', self.rev | DRAFT | {key: value})
        for change in [{'end': EVENT['start']}, {'start': '2026-02-31T02:00'}, {'allDay': True},
                       {'summary': ' '}, {'location': 'other\ninvite'}]:
            self.assert_safe_error(self.api.handle, 'google.calendar.create', self.rev | EVENT | change)
        self.assertFalse(self.prompts or self.requests)
