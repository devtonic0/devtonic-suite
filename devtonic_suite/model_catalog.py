"""Profile-local public model suggestions and transient account discovery."""
from datetime import date
import json

from . import connections, home, prices, profile
from .project import ProjectError


_LIMIT = 1024 * 1024
_ALIASES = {'openai-api': 'openai', 'fireworks': 'fireworks-ai', 'opencode-zen': 'opencode',
            'tencent-tokenplan': 'tencent-token-plan', 'gmi': 'gmicloud', 'kilocode': 'kilo'}


def _ids(provider, values):
    if not isinstance(values, list):
        return []
    ids = dict.fromkeys(mid for mid in values[:1024] if profile.public_route(provider, mid)
                        and 'online' not in mid.lower().split(':')[1:])
    return list(ids)[:512]


def _suggestions(models):
    if not isinstance(models, dict):
        return []
    ranked = []
    for mid, info in models.items():
        if (not isinstance(info, dict) or info.get('status') in ('deprecated', 'retired')
                or info.get('type') in ('embedding', 'rerank', 'image', 'audio')):
            continue
        modes = info.get('modalities', {})
        if not isinstance(modes, dict) or any(not isinstance(modes[k], list) or 'text' not in modes[k]
                                              for k in ('input', 'output') if k in modes):
            continue
        try:
            released = date.fromisoformat(info.get('release_date', ''))
        except (ValueError, TypeError):
            released = date.min
        ranked.append((released, mid))
    return [mid for _, mid in sorted(ranked, reverse=True)]


def with_cache(entries):
    try:
        raw, _ = profile._read(home.active_home() / 'models.json', _LIMIT)
        data = json.loads(raw)
        if not isinstance(data, dict):
            return entries
    except (OSError, ValueError, RecursionError):
        return entries
    result = []
    for row in entries:
        if row['kind'] == 'key':
            ids = _ids(row['id'], data.get(row['id']))
            row = {**row, 'models': list(dict.fromkeys(ids + row['models']))}
        result.append(row)
    return result


def refresh(entries, source):
    """Never learn endpoints, provider kinds, prices or credentials from the catalog."""
    home.check_current()
    revision = home.revision()
    if source == 'codex':
        models = _ids('openai-codex', connections.codex_models())
        if not models or revision != home.revision():
            raise ProjectError('Could not refresh this ChatGPT account. Keeping the previous list.')
        return {'openai-codex': models}
    if source != 'public':
        raise ProjectError('Unknown model source.')
    try:
        data = prices._catalog()
        result = {}
        for row in entries:
            provider = row['id']
            if row['kind'] != 'key':
                continue
            item = data.get(_ALIASES.get(provider, provider))
            if isinstance(item, dict) and (ids := _ids(provider, _suggestions(item.get('models')))):
                result[provider] = ids
        if not result or revision != home.revision():
            raise ValueError
    except Exception:
        raise ProjectError('Could not refresh models.dev. Keeping the previous list.') from None
    # Only filtered public IDs are cached. A read-only or unsafe cache must not
    # make the current list unusable or become a reason to overwrite a link.
    try:
        text = json.dumps(result, separators=(',', ':'))
        if len(text) < _LIMIT:
            home._write(home.active_home() / 'models.json', text)
    except (OSError, ProjectError):
        pass
    return result
