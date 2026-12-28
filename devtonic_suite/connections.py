"""Offline provider picker and profile-bound credentials for the embedded Agent."""
from collections.abc import Callable
from contextlib import contextmanager
import hmac
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
from queue import Empty, Queue
import secrets
import stat
from threading import Event, Thread
from time import monotonic
from urllib.parse import parse_qs, urlsplit

from .project import ProjectError
from .runtime import valid_route


_CODEX = 'openai-codex'
_FIRST = (_CODEX, 'openai-api', 'anthropic', 'openrouter')
_LABELS = {_CODEX: 'ChatGPT / Codex', 'zai': 'Z.AI / GLM', 'huggingface': 'Hugging Face'}


def _agent(expected=None):
    # The launcher secures the profile before any Agent import. Also check the
    # Agent's thread-local override and reject any global credential fallback.
    from .home import active_home, check_runtime
    check_runtime()
    home = active_home()
    root = Path.home() / '.devtonic'
    if (not home.is_absolute() or (home != root and home.parent != root / 'accounts')
            or str(home) != os.environ.get('HERMES_HOME') or home.resolve(strict=True) != home
            or (expected is not None and home != expected)):
        raise ValueError
    info = home.stat()
    if (not stat.S_ISDIR(info.st_mode)
            or os.name == 'posix' and (info.st_uid != os.getuid() or info.st_mode & 0o077)):
        raise ValueError
    for name in ('auth.json', 'auth.lock', 'auth.json.corrupt'):
        try:
            info = (home / name).lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError

    from hermes_constants import get_hermes_home
    if get_hermes_home() != home:
        raise ValueError
    from hermes_cli import auth
    if auth._auth_file_path() != home / 'auth.json' or auth._global_auth_file_path() is not None:
        raise ValueError
    from agent.credential_sources import adopt_external_logins_enabled
    if adopt_external_logins_enabled():
        raise ValueError
    return home, auth


def _endpoint(auth, slug):
    # OpenRouter has its own routing rung, not a PROVIDER_REGISTRY row.
    if slug == 'openrouter':
        return auth.OPENROUTER_BASE_URL
    config = auth.PROVIDER_REGISTRY.get(slug)
    return config.inference_base_url if config and config.auth_type == 'api_key' else ''


def _catalog(auth):
    from hermes_cli.models import static_catalog
    from hermes_cli.models_catalog_static import OPENROUTER_MODELS
    from hermes_cli.provider_catalog import provider_catalog
    from providers import bundled_profile, provider_source

    rows = {}
    for item in provider_catalog():
        slug = item.slug
        if slug in ('custom', 'moa') or provider_source(slug) not in (None, 'bundled'):
            continue
        profile = bundled_profile(slug)
        # Two built-in key routes in this pin only have registry metadata.
        if profile is None and slug not in ('openai-api', 'tencent-tokenplan'):
            continue
        if profile and (profile.process_command or profile.api_mode not in (
                'chat_completions', 'anthropic_messages', 'codex_responses')):
            continue
        if slug == _CODEX and item.auth_type == 'oauth_external':
            kind = 'codex'
        elif (item.auth_type == 'api_key' and item.api_key_env_vars
              and _endpoint(auth, slug).startswith('https://')):
            kind = 'key'
        else:
            continue
        models = static_catalog(slug)
        if not models and slug == 'openrouter':
            models = [mid for mid, _ in OPENROUTER_MODELS]
        if not models and profile:
            models = profile.fallback_models
        ids = dict.fromkeys(mid for mid in models if isinstance(mid, str) and valid_route(slug, mid)
                            and 'online' not in mid.lower().split(':')[1:])
        rows[slug] = {'id': slug, 'label': _LABELS.get(slug, item.label), 'models': list(ids), 'kind': kind}
    first = [rows.pop(slug) for slug in _FIRST if slug in rows]
    local = {'id': 'custom', 'label': 'Local (OpenAI-compatible)', 'models': [], 'kind': 'local'}
    return [*first, *rows.values(), local]


def catalog() -> list[dict]:
    """Only public, static IDs. Never ask the provider for a live model list."""
    try:
        _, auth = _agent()
        return _catalog(auth)
    except (Exception, SystemExit):
        pass
    raise ProjectError('The embedded Agent provider list is unavailable.')


def codex_models():
    """Only the current Suite account's live list, with Agent-validated context variants."""
    try:
        folder, auth = _agent()
        # Unlike get_codex_model_ids, the API-only function never falls back
        # to ~/.codex, which may belong to a completely different account.
        from hermes_cli.codex_models import _fetch_models_from_api
        token, endpoint = auth.resolve_codex_catalog_credentials()
        if (token and endpoint.rstrip('/') == auth.DEFAULT_CODEX_BASE_URL
                and not auth._codex_access_token_is_expiring(token, 0)):
            ids = _fetch_models_from_api(token, base_url=auth.DEFAULT_CODEX_BASE_URL)
            _agent(folder)
            return ids
    except (Exception, SystemExit):
        pass
    return []


def _store(home, auth):
    # Unlike load_pool / auth status helpers, do not seed, refresh, discover
    # logins, or repair corrupt data. Preflight writes for the same reason.
    from .profile import _unique
    try:
        store = json.loads(auth.read_store_text(home / 'auth.json'), object_pairs_hook=_unique)
    except FileNotFoundError:
        return {}, {}
    if 'providers' not in store and 'credential_pool' not in store:
        raise ValueError
    providers, pool = store.get('providers', {}), store.get('credential_pool', {})
    if not isinstance(providers, dict) or not isinstance(pool, dict):
        raise ValueError
    return providers, pool


@contextmanager
def _writing(home, auth):
    # Imports, the browser and waiting on the cross-process lock may take time.
    # Never acquire a lock or save a reply under a different profile.
    _agent(home)
    with auth._auth_store_lock(target_path=home / 'auth.json'):
        _agent(home)
        _, pool = _store(home, auth)
        yield pool


def _pair(tokens):
    return isinstance(tokens, dict) and all(isinstance(tokens.get(k), str) and tokens[k].strip()
                                            for k in ('access_token', 'refresh_token'))


def status() -> dict:
    """Report local credential presence, not account identity or remote validity."""
    try:
        home, auth = _agent()
        providers, pool = _store(home, auth)
        keys = [item['id'] for item in _catalog(auth) if item['kind'] == 'key' and any(
            isinstance(row, dict) and row.get('auth_type') == 'api_key'
            and auth.has_usable_secret(row.get('access_token')) for row in pool.get(item['id'], []))]
        codex = _pair(providers.get(_CODEX, {}).get('tokens')) or any(
            _pair(row) and row.get('auth_type') == 'oauth' for row in pool.get(_CODEX, []))
        return {'keys': sorted(keys), 'codex': codex}
    except (Exception, SystemExit):
        pass
    raise ProjectError('Could not read the current profile’s connections.')


def runtime_provider(provider, model):
    """Authorize every real turn, including Classic, file reviews and automatic follow-ups."""
    from .home import check_runtime, settings
    check_runtime()
    if valid_route(provider, model) and 'online' not in model.lower().split(':')[1:]:
        access = status()  # Recheck the local store; never rely on a stale renderer snapshot.
        if provider == 'custom' and settings()[3]:
            return 'custom:suite-local'
        if provider in access['keys'] or provider == _CODEX and access['codex']:
            return provider
    raise ProjectError('Set up this provider and model in Devtonic Settings before sending.')


def save_key(provider: str, value: str) -> None:
    """Replace just Suite's row, preserving unrelated credentials and settings."""
    try:
        home, auth = _agent()
        if provider not in {r['id'] for r in _catalog(auth) if r['kind'] == 'key'}:
            raise ValueError
        if (not isinstance(value, str) or len(value) > 16384 or not value.isascii()
                or not value.isprintable() or ' ' in value or not auth.has_usable_secret(value)):
            raise ValueError
        from agent.credential_pool import PooledCredential
        row_id = 'devtonic-' + provider
        row = PooledCredential(provider=provider, id=row_id, label='Devtonic', auth_type='api_key',
                               priority=0, source='manual:devtonic', access_token=value,
                               base_url=_endpoint(auth, provider)).to_dict()
        if row['auth_type'] != 'api_key':
            raise ValueError
        with _writing(home, auth) as pool:
            # The Agent's merge only preserves rows with IDs. Don't replace a
            # malformed pool or an unrelated credential using our reserved ID.
            entries = pool.get(provider, [])
            if not isinstance(entries, list) or any(
                    not isinstance(e, dict) or not e.get('id')
                    or (e['id'] == row_id and e.get('source') != row['source']) for e in entries):
                raise ValueError
            # Agent merges other IDs under its reentrant lock. A new key must
            # not inherit a failed key's dead status or model cooldowns.
            auth.write_credential_pool(provider, [row], status_cleared_ids={row_id})
        return
    except (Exception, SystemExit):
        pass
    # Raise outside the handler: not even __context__ carries Agent diagnostics.
    raise ProjectError('Could not save the API key. Check the provider, key and current profile.')


def _callback(path, state, result):
    # The CLI callback page is branded for a different app and its shared
    # mutable result can be overwritten by another request. Capture one reply.
    class Callback(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass  # Never log a URL containing an authorization code.

        def do_GET(self):
            target = urlsplit(self.path)
            if target.path != path:
                self.send_error(404)
                return
            params = parse_qs(target.query, keep_blank_values=True, max_num_fields=32)
            states, codes = params.get('state', []), params.get('code', [])
            valid = (len(states) == 1 and states[0].isascii() and hmac.compare_digest(states[0], state)
                     and 'error' not in params and len(codes) == 1 and codes[0].strip())
            result.put_nowait(codes[0] if valid else None)
            self.send_response(200 if valid else 400)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.end_headers()
            self.wfile.write(b'Return to Devtonic Suite to check your sign-in. You can close this tab.')

    return Callback


def sign_in(open_url: Callable[[str], bool], cancel: Event) -> bool:
    """Run on a worker. Use Codex's registered redirect and PKCE, never CLI fallback."""
    if cancel.is_set():
        return False
    message = 'ChatGPT sign-in is unavailable for this profile.'
    try:
        home, auth = _agent()
        from hermes_cli import auth_codex_browser as browser, auth_device_flow as flow
        verifier = flow._pkce_code_verifier()
        state = secrets.token_urlsafe(32)
        path = browser.CODEX_BROWSER_CALLBACK_PATH
        result = Queue(maxsize=1)
        message = 'Could not start sign-in. Close any other Codex sign-in and try again.'
        with flow._bind_loopback_callback_server(
                '127.0.0.1', browser.CODEX_BROWSER_CALLBACK_PORT, _callback(path, state, result),
                err=browser._codex_err, bind_failed_code=browser.CODEX_BROWSER_PORT_BUSY_CODE) as server:
            server.handle_error = lambda *_: None  # Suppress socketserver traceback output.
            redirect = f'http://localhost:{server.server_address[1]}{path}'
            url = browser._codex_browser_authorize_url(
                redirect_uri=redirect, state=state, code_challenge=flow._pkce_code_challenge(verifier))
            thread = Thread(target=server.serve_forever, args=(.05,), daemon=True)
            thread.start()
            try:
                message = 'Could not open your browser for ChatGPT sign-in.'
                if cancel.is_set():
                    return False
                if not open_url(url):
                    raise ValueError
                message = 'ChatGPT sign-in timed out. Please try again.'
                deadline = monotonic() + browser.CODEX_BROWSER_CALLBACK_TIMEOUT_SECONDS
                while not cancel.is_set():
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    try:
                        code = result.get(timeout=min(.1, remaining))
                        break
                    except Empty:
                        continue
                else:
                    return False
            finally:
                server.shutdown()
                thread.join()
        message = 'ChatGPT sign-in failed. Please try again.'
        if not code:
            raise ValueError
        if cancel.is_set():
            return False
        _agent(home)
        tokens = browser._codex_browser_exchange_code(code, redirect_uri=redirect, code_verifier=verifier)
        if cancel.is_set():
            return False
        if not _pair(tokens):
            raise ValueError
        message = 'Could not save ChatGPT sign-in to the current profile.'
        with _writing(home, auth):
            if cancel.is_set():
                return False
            auth._save_codex_tokens({k: tokens[k] for k in ('access_token', 'refresh_token')},
                                    set_active=False, write_through=False)
        return True
    except (Exception, SystemExit):
        if cancel.is_set():
            return False
    raise ProjectError(message)
