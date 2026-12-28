import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import connections, home, model_catalog
from devtonic_suite.project import ProjectError
from devtonic_suite.studio import decode


ROWS = [dict(id='openai-api', kind='key', models=['offline']),
        dict(id='openai-codex', kind='codex', models=['base']),
        dict(id='openrouter', kind='key', models=[]),
        dict(id='custom', kind='local', models=[])]
DATA = {'openai': {'models': {
    'older': {'release_date': '2025-01-01'}, 'newer': {'release_date': '2026-01-01', 'url': 'private'},
    'retired': {'status': 'deprecated'}, 'image': {'modalities': {'output': ['image']}},
    'bad:online': {}, 'bad:ONLINE:free': {}, 'invalid name': {}, 'http://x': {}, 'sk-test': {},
    'embed': {'type': 'embedding'}, 'malformed': 2}},
    'openrouter': {'models': {'org/model:free': {}}}, 'custom': {'models': {'remote': {}}},
    'unknown': {'models': {'surprise': {}}}, 'openai-codex': {'models': {'paid': {}}}}


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.root = home.initialize()

    def test_public_ids_are_recent_first_and_cannot_enroll_providers_or_change_billing_routes(self):
        with patch('devtonic_suite.prices._catalog', return_value=DATA) as get:
            result = model_catalog.refresh(ROWS, 'public')
            get.assert_called_once_with()
        self.assertEqual(result, {'openai-api': ['newer', 'older'], 'openrouter': ['org/model:free']})
        self.assertNotIn('private', (self.root / 'models.json').read_text())
        loaded = model_catalog.with_cache(ROWS)
        self.assertEqual(loaded[0]['models'], ['newer', 'older', 'offline'])
        self.assertEqual(loaded[1], ROWS[1])
        self.assertEqual(ROWS[0]['models'], ['offline'])
        with patch('devtonic_suite.prices._catalog', side_effect=OSError('private')):
            with self.assertRaisesRegex(ProjectError, 'previous'):
                model_catalog.refresh(ROWS, 'public')
        self.assertEqual(model_catalog.with_cache(ROWS), loaded)

    def test_cache_is_untrusted_and_cannot_replace_local_or_codex_routes(self):
        cache = self.root / 'models.json'
        cache.write_text('not json')
        self.assertEqual(model_catalog.with_cache(ROWS), ROWS)
        cache.write_text(json.dumps({'custom': ['remote'], 'openai-codex': ['paid'],
                                     'openai-api': ['a:online', 'bad name', False, 'ok', 'ok']}))
        rows = model_catalog.with_cache(ROWS)
        self.assertEqual(rows[0]['models'], ['ok', 'offline'])
        self.assertEqual(rows[1:], ROWS[1:])
        if os.name == 'posix':
            cache.unlink()
            target = self.user / 'target'
            target.write_text('{"openai-api":["other"]}')
            cache.symlink_to(target)
            self.assertEqual(model_catalog.with_cache(ROWS), ROWS)
            with patch('devtonic_suite.prices._catalog', return_value=DATA):
                self.assertIn('newer', model_catalog.refresh(ROWS, 'public')['openai-api'])
            self.assertEqual(target.read_text(), '{"openai-api":["other"]}')

    def test_codex_is_account_specific_and_never_persisted_or_substituted_with_openai(self):
        fetch = Mock(return_value=['astra', 'astra-900k', 'astra', 'no:online', 'invalid id'])
        endpoint = 'https://chatgpt.com/backend-api/codex'
        auth = NS(resolve_codex_catalog_credentials=Mock(return_value=('fixture', endpoint)),
                  _codex_access_token_is_expiring=Mock(return_value=False), DEFAULT_CODEX_BASE_URL=endpoint)
        with patch.object(connections, '_agent', return_value=(self.root, auth)), \
                patch.dict(sys.modules, {'hermes_cli.codex_models': NS(_fetch_models_from_api=fetch)}), \
                patch('devtonic_suite.prices._catalog', side_effect=AssertionError):
            self.assertEqual(model_catalog.refresh(ROWS, 'codex'), {'openai-codex': ['astra', 'astra-900k']})
            fetch.assert_called_once_with('fixture', base_url=endpoint)
            self.assertFalse((self.root / 'models.json').exists())
            for token, base in (('', endpoint), ('fixture', 'https://other.invalid')):
                auth.resolve_codex_catalog_credentials.return_value = token, base
                with self.assertRaises(ProjectError):
                    model_catalog.refresh(ROWS, 'codex')
            self.assertEqual(fetch.call_count, 1)

    def test_refresh_bridge_never_accepts_an_endpoint_or_key(self):
        def request(**args):
            return decode(json.dumps(dict(token='test', name='setup.refresh', id=1, epoch=2, args=args)), 'test')
        self.assertIsNotNone(request(source='public'))
        self.assertIsNotNone(request(source='codex'))
        self.assertIsNone(request(source='codex', key='fixture'))
        self.assertIsNone(request(source='https://invalid'))
        self.assertIsNone(request(source=['public']))
