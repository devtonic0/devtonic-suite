"""Offline setup tests. No installed Agent, existing home, browser or issuer required."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

from devtonic_suite import connections
from devtonic_suite.project import ProjectError


CODEX = 'openai-codex'
KEY = 'fixture-only-opaque-value'
PAIR = {'access_token': 'fixture-access', 'refresh_token': 'fixture-refresh'}


def descriptor(slug, auth='api_key'):
    return NS(slug=slug, label=slug.title(), auth_type=auth, api_key_env_vars=('FAKE',))


class ConnectionsTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.home / '.devtonic' / 'accounts' / 'test'
        self.folder.mkdir(parents=True, mode=0o700)
        self.enterContext(patch.dict(os.environ, {
            'HOME': str(self.home), 'USERPROFILE': str(self.home), 'HERMES_HOME': str(self.folder),
        }, clear=True))
        self.path = self.folder / 'auth.json'
        self.rows = [descriptor(CODEX, 'oauth_external'), descriptor('openai-api'),
                     descriptor('anthropic'), descriptor('openrouter'), descriptor('custom'),
                     descriptor('moa', 'virtual'), descriptor('acp', 'external_process'),
                     descriptor('nous', 'oauth_device_code'), descriptor('bedrock', 'aws_sdk'),
                     descriptor('vertex', 'vertex'), descriptor('azure-foundry'),
                     descriptor('untrusted'), descriptor('process'), descriptor('tool')]
        registry = {d.slug: NS(auth_type=d.auth_type, inference_base_url='https://example.invalid/v1')
                    for d in self.rows if d.slug != 'openrouter'}
        registry['azure-foundry'].inference_base_url = ''
        registry['process'].inference_base_url = 'acp://process'
        self.auth = NS(PROVIDER_REGISTRY=registry, OPENROUTER_BASE_URL='https://example.invalid/router',
                       _auth_file_path=Mock(return_value=self.path), _global_auth_file_path=Mock(return_value=None),
                       _auth_store_lock=Mock(side_effect=lambda **kw: nullcontext()),
                       read_store_text=lambda path: path.read_text(encoding='utf-8'),
                       has_usable_secret=lambda v: isinstance(v, str) and len(v.strip()) >= 4,
                       write_credential_pool=Mock(), _save_codex_tokens=Mock())
        self.flow = NS(_pkce_code_verifier=lambda: 'fixture-verifier', _pkce_code_challenge=lambda v: 'challenge',
                       _bind_loopback_callback_server=self.bind)
        self.browser = NS(CODEX_BROWSER_CALLBACK_PATH='/auth/callback', CODEX_BROWSER_CALLBACK_PORT=1455,
                          CODEX_BROWSER_CALLBACK_TIMEOUT_SECONDS=2, CODEX_BROWSER_PORT_BUSY_CODE='busy',
                          _codex_err=ValueError, _codex_browser_exchange_code=Mock(return_value=PAIR),
                          _codex_browser_authorize_url=lambda **kw: 'https://example.invalid/?' + urlencode(kw))
        self.cancel = Event()
        self.models = {'openai-api': ['one', 'two', 'one', 'bad:online', 'https://bad.invalid'], CODEX: ['gpt']}
        cli = NS(auth=self.auth, auth_codex_browser=self.browser, auth_device_flow=self.flow)
        self.enterContext(patch.dict(sys.modules, {
            'devtonic_suite.home': NS(active_home=lambda: self.folder, check_runtime=Mock()),
            'agent.credential_sources': NS(adopt_external_logins_enabled=lambda: False),
            'hermes_constants': NS(get_hermes_home=lambda: self.folder),
            'hermes_cli': cli, 'hermes_cli.auth': self.auth, 'hermes_cli.auth_codex_browser': self.browser,
            'hermes_cli.auth_device_flow': self.flow,
            'hermes_cli.provider_catalog': NS(provider_catalog=lambda: self.rows),
            'hermes_cli.models': NS(static_catalog=lambda slug: self.models.get(slug, [])),
            'hermes_cli.models_catalog_static': NS(OPENROUTER_MODELS=[('org/router', 'recommended')]),
            'providers': NS(provider_source=lambda s: 'user' if s == 'untrusted' else 'bundled',
                            bundled_profile=lambda s: NS(api_mode='acp' if s == 'tool' else 'chat_completions',
                                                         process_command='', fallback_models=['other'])),
            'agent.credential_pool': NS(PooledCredential=lambda **fields: NS(to_dict=lambda: fields)),
        }))

    def bind(self, host, port, handler, **kwargs):
        self.assertEqual((host, port), ('127.0.0.1', 1455))
        self.server = ThreadingHTTPServer((host, 0), handler)
        return self.server

    def callback(self, url, **overrides):
        params = parse_qs(urlsplit(url).query)
        self.assertEqual(params['code_challenge'], ['challenge'])
        self.assertNotIn('fixture-verifier', url)
        address = self.server.server_address
        self.assertEqual(params['redirect_uri'], [f'http://localhost:{address[1]}/auth/callback'])
        query = {'state': params['state'][0], 'code': 'fixture-code', **overrides}
        client = HTTPConnection(*address, timeout=2)
        try:
            client.request('GET', '/auth/callback?' + urlencode(query, doseq=True))
            response = client.getresponse()
            self.assertNotIn(b'fixture-code', response.read())
        finally:
            client.close()
        return True

    def test_offline_catalog_only_offers_supported_routes_and_deduplicates(self):
        with patch.object(socket.socket, 'connect', side_effect=AssertionError):
            rows = json.loads(json.dumps(connections.catalog()))
        by_id = {row['id']: row for row in rows}
        self.assertEqual(set(by_id), {CODEX, 'openai-api', 'anthropic', 'openrouter', 'custom'})
        self.assertEqual(by_id[CODEX], {'id': CODEX, 'kind': 'codex', 'label': 'ChatGPT / Codex', 'models': ['gpt']})
        self.assertEqual(by_id['openai-api']['models'], ['one', 'two'])
        self.assertEqual(by_id['openrouter']['models'], ['org/router'])
        self.assertEqual(by_id['anthropic']['kind'], 'key')
        self.assertEqual(by_id['custom']['kind'], 'local')
        self.assertEqual(by_id['custom']['models'], [])
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_status_only_returns_supported_stored_credentials(self):
        self.assertEqual(connections.status(), {'codex': False, 'keys': []})
        row = {'access_token': KEY, 'auth_type': 'api_key', 'label': 'private name', 'source': 'manual'}
        store = {'credential_pool': {'anthropic': [row, row], 'other': [row],
                                     'openai-api': [{**row, 'access_token': ''}],
                                     'openrouter': [{**row, 'auth_type': 'oauth'}]},
                 'providers': {CODEX: {'tokens': PAIR, 'label': 'private name'}}}
        self.path.write_text(json.dumps(store), encoding='utf-8')
        self.assertEqual(connections.status(), {'codex': True, 'keys': ['anthropic']})
        del store['providers'][CODEX]['tokens']
        self.path.write_text(json.dumps(store), encoding='utf-8')
        self.assertFalse(connections.status()['codex'])
        self.auth.write_credential_pool.assert_not_called()
        self.auth._save_codex_tokens.assert_not_called()

    def test_replacement_is_a_single_dedicated_pool_entry_and_never_an_environment_key(self):
        ids = []
        for value in (KEY, 'another-fixture'):
            self.assertIsNone(connections.save_key('openai-api', value))
            args, kwargs = self.auth.write_credential_pool.call_args
            self.assertEqual(args[0], 'openai-api')
            row, = args[1]
            ids.append(row['id'])
            self.assertEqual(row['access_token'], value)
            self.assertEqual(row['auth_type'], 'api_key')
            self.assertEqual(row['label'], 'Devtonic')
            self.assertIn(row['id'], kwargs['status_cleared_ids'])
            self.assertNotIn(value, os.environ.values())
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_reject_unsupported_provider_or_invalid_key_before_saving(self):
        for provider in (CODEX, 'custom', 'moa', 'acp', 'nous', 'openai', 'azure-foundry', 'other', 'untrusted', []):
            with self.assertRaises(ProjectError):
                connections.save_key(provider, KEY)
        for value in (None, 4, ' ', 'a b c d', 'two\nlines', 'nul\x00byte', 'a' * 65537):
            with self.assertRaises(ProjectError):
                connections.save_key('anthropic', value)
        self.auth.write_credential_pool.assert_not_called()

    def test_reject_wrong_home_global_fallback_links_and_unreadable_store(self):
        with patch.dict(os.environ, HERMES_HOME=str(self.home / '.hermes')):
            for call in (connections.catalog, connections.status, lambda: connections.save_key('anthropic', KEY)):
                with self.assertRaises(ProjectError):
                    call()
            self.auth._auth_file_path.assert_not_called()
        self.auth._global_auth_file_path.return_value = self.home / 'elsewhere'
        with self.assertRaises(ProjectError):
            connections.save_key('anthropic', KEY)
        self.auth._global_auth_file_path.return_value = None
        self.path.write_text('not JSON', encoding='utf-8')
        with self.assertRaises(ProjectError):
            connections.save_key('anthropic', KEY)
        if os.name == 'posix':
            self.path.unlink()
            self.path.symlink_to(self.home / 'missing')
            with self.assertRaises(ProjectError):
                connections.save_key('anthropic', KEY)
        self.auth.write_credential_pool.assert_not_called()

    def test_agent_or_storage_failure_never_exposes_diagnostics(self):
        with patch.dict(sys.modules, {'hermes_constants': None}), self.assertRaises(ProjectError):
            connections.catalog()
        self.auth.write_credential_pool.side_effect = RuntimeError(KEY)
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output), self.assertRaises(ProjectError) as failure:
            connections.save_key('anthropic', KEY)
        self.assertNotIn(KEY, str(failure.exception) + output.getvalue())
        self.assertIsNone(failure.exception.__context__)

    def test_key_write_rechecks_home_before_lock_and_wont_overwrite_damaged_pool(self):
        def switch(slug):
            os.environ['HERMES_HOME'] = str(self.home / '.devtonic')
            return []

        with patch.object(sys.modules['hermes_cli.models'], 'static_catalog', switch), \
                patch.dict(os.environ), self.assertRaises(ProjectError):
            connections.save_key('anthropic', KEY)
        self.auth._auth_store_lock.assert_not_called()
        for damaged in ({}, [{'access_token': KEY}], [{'id': 'devtonic-anthropic', 'source': 'unrelated'}]):
            self.path.write_text(json.dumps({'credential_pool': {'anthropic': damaged}}), encoding='utf-8')
            with self.assertRaises(ProjectError):
                connections.save_key('anthropic', KEY)
        self.auth.write_credential_pool.assert_not_called()

    def test_busy_port_does_not_fall_back_to_device_or_cli_login(self):
        self.flow._bind_loopback_callback_server = Mock(side_effect=OSError(KEY))
        opener = Mock()
        with self.assertRaises(ProjectError) as failure:
            connections.sign_in(opener, self.cancel)
        self.assertNotIn(KEY, str(failure.exception))
        opener.assert_not_called()
        self.auth._save_codex_tokens.assert_not_called()

    def test_sign_in_uses_pkce_and_saves_only_token_pair(self):
        self.browser._codex_browser_exchange_code.return_value = {**PAIR, 'id_token': 'private'}
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            self.assertTrue(connections.sign_in(self.callback, self.cancel))
        self.assertEqual(output.getvalue(), '')
        self.assertEqual(self.server.fileno(), -1)
        self.browser._codex_browser_exchange_code.assert_called_once_with(
            'fixture-code', redirect_uri=f'http://localhost:{self.server.server_address[1]}/auth/callback',
            code_verifier='fixture-verifier')
        self.auth._save_codex_tokens.assert_called_once_with(PAIR, set_active=False, write_through=False)

    def test_failed_callback_timeout_or_browser_refusal_never_exchange(self):
        for params in ({'state': 'different'}, {'state': ['one', 'two']}, {'code': ''}, {'error': KEY}):
            with self.assertRaises(ProjectError) as failure:
                connections.sign_in(lambda url: self.callback(url, **params), self.cancel)
            self.assertNotIn(KEY, str(failure.exception))
            self.assertEqual(self.server.fileno(), -1)
        self.browser.CODEX_BROWSER_CALLBACK_TIMEOUT_SECONDS = .01
        for opened in (True, False):
            with self.assertRaises(ProjectError):
                connections.sign_in(lambda url: opened, self.cancel)
            self.assertEqual(self.server.fileno(), -1)
        self.browser._codex_browser_exchange_code.assert_not_called()
        self.auth._save_codex_tokens.assert_not_called()

    def test_cancel_before_browser_during_wait_and_during_exchange(self):
        opener = Mock()
        self.cancel.set()
        self.assertFalse(connections.sign_in(opener, self.cancel))
        opener.assert_not_called()
        self.cancel.clear()
        self.assertFalse(connections.sign_in(lambda url: self.cancel.set() or True, self.cancel))
        self.assertEqual(self.server.fileno(), -1)
        self.browser._codex_browser_exchange_code.assert_not_called()
        self.cancel.clear()
        self.browser._codex_browser_exchange_code.side_effect = lambda *a, **kw: self.cancel.set() or PAIR
        self.assertFalse(connections.sign_in(self.callback, self.cancel))
        self.auth._save_codex_tokens.assert_not_called()

    def test_exchange_failure_partial_grant_or_profile_switch_never_saves(self):
        def switch(*args, **kwargs):
            self.folder = self.home / '.devtonic'
            os.environ['HERMES_HOME'] = str(self.folder)
            self.auth._auth_file_path.return_value = self.folder / 'auth.json'
            return PAIR

        for effect in (RuntimeError(KEY), lambda *a, **kw: {'access_token': KEY}, switch):
            self.browser._codex_browser_exchange_code.side_effect = effect
            with self.assertRaises(ProjectError) as failure:
                connections.sign_in(self.callback, self.cancel)
            self.assertNotIn(KEY, str(failure.exception))
        self.auth._save_codex_tokens.assert_not_called()
