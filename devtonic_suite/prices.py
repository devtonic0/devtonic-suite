"""Public base prices (USD per million tokens). No profile or network configuration."""
from contextlib import closing
from decimal import Decimal
import http.client
import json
import re


FIELDS = ('input', 'output', 'cache_read', 'cache_write')
MAX_CATALOG = 24 * 1024 * 1024
_ALIASES = {
    'openai-api': 'openai', 'openai-codex': 'openai',
    'gemini': 'google', 'google-ai-studio': 'google', 'google-gemini': 'google',
    'vertex': 'google-vertex', 'vertex-ai': 'google-vertex', 'bedrock': 'amazon-bedrock',
    'opencode-zen': 'opencode', 'fireworks': 'fireworks-ai', 'together': 'togetherai',
}


def money(value):
    if type(value) not in (int, float, Decimal):  # In particular, False isn't a free rate.
        return None
    number = Decimal(str(value))
    return number if number.is_finite() and number >= 0 else None


def parse_amount(text):
    text = text.strip()
    if not text:
        return None
    if len(text) > 20 or not re.fullmatch(r'[0-9]+(?:\.[0-9]*)?|\.[0-9]+', text):
        raise ValueError('Enter a non-negative USD amount or leave blank.')
    return Decimal(text)


def parse_rate(text):
    # One cent per token. This guard is for manual unit prices, not budgets.
    rate = parse_amount(text)
    if rate is not None and rate > 10_000:
        raise ValueError('Enter a price up to $10,000 per million tokens, not a token count.')
    return rate


def _object(value):
    return value if isinstance(value, dict) else {}


def normalize_route(provider, model):
    return (provider.strip().casefold() if isinstance(provider, str) else '',
            model.strip() if isinstance(model, str) else '')


def match_rates(routes, catalog):
    result = {}
    for route in routes:
        provider, model = normalize_route(*route)
        if not provider or not model:
            continue
        provider = _ALIASES.get(provider, provider)
        models = _object(_object(catalog.get(provider)).get('models'))
        if model not in models:
            # Never remove the vendor prefix from an aggregator route.
            if provider in ('openai', 'google', 'anthropic'):
                model = model.removeprefix(provider + '/')
            if provider == 'openai':
                model = model.removesuffix('-900k')
        cost = _object(_object(models.get(model)).get('cost'))
        rates = {key: rate for key in FIELDS if (rate := money(cost.get(key))) is not None}
        if rates:
            result[route] = rates
    return result


def _catalog():
    # A fresh direct HTTPS connection: no proxy credentials, cookies, referer,
    # environment-supplied URL, redirects, model names or request body.
    with closing(http.client.HTTPSConnection('models.dev', timeout=15)) as connection:
        connection.request('GET', '/api.json')
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError('Catalog unavailable')
        raw = response.read(MAX_CATALOG + 1)
    if len(raw) > MAX_CATALOG:
        raise ValueError('Catalog too large')
    catalog = json.loads(raw)
    if not _object(_object(_object(catalog).get('openai')).get('models')):
        raise ValueError('Invalid catalog')
    return catalog


def find_prices(routes):
    return match_rates(routes, _catalog())
