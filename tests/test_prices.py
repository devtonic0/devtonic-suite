"""The network boundary is replaced, not the matching or validation code."""
import io
import json
from decimal import Decimal
import unittest
from unittest.mock import patch

from devtonic_suite.prices import find_prices, match_rates, parse_rate


CATALOG = {
    'openai': {'models': {'demo': {'cost': {'input': 2, 'output': 10, 'cache_read': .5, 'cache_write': 3}}}},
    'openrouter': {'models': {'openai/demo': {'cost': {'input': 7, 'output': 20}}}},
    'google': {'models': {'gem': {'cost': {'input': 0, 'output': 4}}}},
}


class PriceTests(unittest.TestCase):
    def test_manual_blanks_and_zero_are_different(self):
        self.assertIsNone(parse_rate('  '))
        self.assertEqual(parse_rate('0'), 0)
        self.assertEqual(parse_rate(' .125 '), Decimal('.125'))
        for value in ('word', '-1', 'NaN', '1e2000', 'Infinity', '0,5', '1_234'):
            with self.assertRaises(ValueError):
                parse_rate(value)

    def test_token_counts_are_not_unit_prices(self):
        self.assertEqual(parse_rate('10000'), Decimal('10000'))
        for value in ('10000.01', '2000000', '100000000'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'per million'):
                parse_rate(value)

    def test_fixed_public_get_local_route_matching_and_no_redirects(self):
        codex = ('openai-codex', 'demo-900k')
        direct = ('openai-api', 'openai/demo')
        router = ('openrouter', 'openai/demo')
        gemini = ('gemini', 'google/gem')
        miss = [('private-provider', 'private-model'), ('openrouter', 'demo'), ('openai', 'demo-pro')]
        with patch('http.client.HTTPSConnection') as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value
            response.status = 200
            response.read.side_effect = io.BytesIO(json.dumps(CATALOG).encode()).read
            rates = find_prices([codex, direct, router, gemini, *miss])
            connect.assert_called_once_with('models.dev', timeout=15)
            conn.request.assert_called_once_with('GET', '/api.json')
            conn.close.assert_called_once()
            self.assertEqual(set(rates), {codex, direct, router, gemini})
            self.assertEqual(rates[codex], rates[direct])
            self.assertEqual(rates[codex]['cache_read'], Decimal('.5'))
            self.assertEqual(rates[router], {'input': 7, 'output': 20})
            self.assertEqual(rates[gemini]['input'], 0)

    def test_unavailable_malformed_and_oversize_responses_fail_closed(self):
        for status, body in ((302, b''), (503, b''), (200, b'{}'), (200, b'[]'),
                             (200, b'not json'), (200, json.dumps(CATALOG).encode())):
            with self.subTest(status=status), patch('http.client.HTTPSConnection') as connect, \
                    patch('devtonic_suite.prices.MAX_CATALOG', 64):
                conn = connect.return_value
                response = conn.getresponse.return_value
                response.status = status
                response.read.side_effect = io.BytesIO(body).read
                with self.assertRaises(ValueError):
                    find_prices([('openai', 'demo')])
                self.assertEqual(conn.request.call_count, 1)
                conn.close.assert_called_once()

    def test_invalid_catalog_fields_do_not_become_zero_or_replace_good_fields(self):
        key = ('openai', 'demo')
        for rate in (None, False, -1, '2', float('inf'), float('nan')):
            catalog = {'openai': {'models': {'demo': {'cost': {'input': 2, 'cache_read': rate}}}}}
            self.assertEqual(match_rates([key], catalog), {key: {'input': 2}})
        self.assertFalse(match_rates([key], {'openai': {'models': {'demo': []}}}))
        self.assertFalse(match_rates([key], {}))

    def test_alias_matching_normalizes_case_and_surrounding_spaces(self):
        key = (' OpenAI-CoDeX ', ' demo-900k ')
        self.assertEqual(match_rates([key], CATALOG).get(key), CATALOG['openai']['models']['demo']['cost'])
