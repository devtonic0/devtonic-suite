"""Profile-local desktop options. The Agent's connection file is never a free-form editor."""
from contextlib import contextmanager
from copy import deepcopy
import json
import os
import re
from secrets import token_hex

from . import home, profile
from .project import ProjectError, _lock_save, check_private_text


# One catalog drives the widgets, disk reader and native admission. Only LIVE
# fields can affect the embedded session. Other Desktop options can be edited
# and copied as a portable config fragment, never applied to a CLI implicitly.
LIVE = {
    'agent.reasoning_effort': ['', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'],
    'agent.max_turns': 12,
    'agent.tool_use_enforcement': ['auto', 'always', 'never'],
    'display.personality': [''],
    'display.streaming': False,
    'display.show_cost': False,
    'display.tool_progress': True,
    'display.skin': ['default', 'ares', 'mono', 'slate'],
    'display.busy_input_mode': ['queue', 'interrupt'],
    'compression.enabled': True,
    'compression.threshold': 0.5,
    'suite.review_tools': False,
    'suite.env_prompts': True,
    'suite.env_target': ['.env', '.env.local'],
    'suite.show_stats': True,
}
PORTABLE = {
    'agent.verbose': False,
    'agent.service_tier': ['', 'normal', 'fast', 'auto', 'cold'],
    'display.show_reasoning': False,
    'display.resume_display': ['minimal', 'full', 'off'],
    'terminal.backend': ['local', 'docker', 'ssh', 'modal', 'singularity', 'daytona', 'vercel_sandbox'],
    'terminal.modal_mode': ['sandbox', 'function'],
    'terminal.vercel_runtime': ['node24', 'node22', 'python3.13'],
    'web.backend': ['auto', 'firecrawl', 'exa', 'tavily', 'brave-free', 'ddgs', 'searxng'],
    'browser.engine': ['auto', 'playwright', 'camofox', 'browser-use', 'browserbase'],
    'tts.provider': ['edge', 'elevenlabs', 'openai', 'xai', 'minimax', 'mistral', 'gemini', 'neutts', 'kittentts', 'piper', 'deepinfra'],
    'stt.provider': ['local', 'groq', 'openai', 'mistral', 'gemini', 'xai', 'elevenlabs'],
    'stt.local.model': ['base', 'tiny', 'small', 'medium', 'large-v3', 'turbo'],
    'stt.groq.model': ['whisper-large-v3-turbo', 'whisper-large-v3'],
    'stt.openai.model': ['whisper-1', 'gpt-4o-mini-transcribe', 'gpt-4o-transcribe', 'gpt-transcribe'],
    'stt.openai.streaming_model': ['gpt-live-transcribe', 'gpt-transcribe', 'gpt-4o-transcribe', 'gpt-4o-mini-transcribe'],
    'stt.mistral.model': ['voxtral-mini-latest', 'voxtral-mini-2602'],
    'stt.xai.model': ['grok-voice-transcribe-2.0', 'grok-voice-transcribe-1.0'],
    'stt.elevenlabs.model_id': ['scribe_v2', 'scribe_v1'],
    'stt.gemini.model': ['gemini-transcribe-1'],
    'stt.gemini.mode': ['verbatim', 'smart'],
    'voice.voice_chat_mode': ['auto', 'chained', 'gpt-live', 'grok-live', 'gemini-live', 'elevenlabs-live'],
    'voice.gpt_live.auth': ['auto', 'subscription', 'api_key'],
    'voice.grok_live.auth': ['auto', 'subscription', 'api_key'],
    'voice.gemini_live.turn_detection': ['patient', 'balanced', 'snappy'],
    'voice.elevenlabs_live.model': ['eleven_realtime_v1_mini', 'eleven_realtime_v1_max'],
    'approvals.mode': ['manual', 'smart', 'off'],
    'security.redact_secrets': True,
    'privacy.redact_pii': False,
    'memory.memory_enabled': False,
    'memory.user_profile_enabled': False,
    'memory.provider': ['builtin', 'honcho', 'mem0'],
    'checkpoints.enabled': False,
    'logging.level': ['INFO', 'DEBUG', 'WARNING', 'ERROR'],
    'delegation.reasoning_effort': ['', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'],
}
FIELDS = LIVE | PORTABLE
DEFAULTS = {key: spec[0] if isinstance(spec, list) else spec for key, spec in FIELDS.items()}
PERSONAS = {'Concise': 'Give a direct, short answer. Lead with the result.',
            'Mentor': 'Teach with a concrete example, explaining the reasoning behind the design.',
            'Reviewer': 'Prioritize concrete defects, reproducible evidence and practical fixes.'}
TIERS = ('cheap', 'mid', 'strong', 'top')
RULES = {
    'top': r'\b(why|design|plan|architect|architecture|debug|root cause|analy[sz]e|investigate|explain|trace|figure out|research)\b',
    'strong': r'\b(refactor|redesign|migrate|rewrite|large|multi[- ]file|overhaul|restructure)\b',
    'cheap': r'^(yes|no|ok|thanks|nvm|done)[.!,? ]*$',
}
_INVALID = 'Check your Config values, model IDs and personality prompts. Do not enter credentials.'
_STALE = 'Config changed in another window. Reopen Suite to use the latest settings.'
_LIMIT = 128 * 1024


def route(routes, provider, model, text):
    mapping = routes.get(provider, {})
    if not mapping.get('enabled'):
        return model, ''
    prompt = text.strip().lower()
    tier = next((name for name, pattern in RULES.items() if re.search(pattern, prompt, re.ASCII)), 'mid')
    return mapping.get(tier, model), tier


def valid_request(name, args):
    if name == 'ui.scale':
        return (args.keys() == {'percent'} and type(args['percent']) is int
                and args['percent'] in range(70, 161, 5))
    if name == 'config.save':
        return args.keys() == {'values', 'personas', 'routes', 'revision'} and isinstance(args['revision'], str)
    return name in ('config.read', 'config.schema') and not args


def _validate(raw):
    if (not isinstance(raw, dict) or raw.keys() != {'values', 'personas', 'routes'}
            or not all(isinstance(v, dict) for v in raw.values())):
        raise ProjectError(_INVALID)
    values, personas, routes = raw['values'], raw['personas'], raw['routes']
    if not values.keys() <= FIELDS.keys() or len(personas) > 24 or len(routes) > 64:
        raise ProjectError(_INVALID)
    for name, text in personas.items():
        if (not isinstance(name, str) or not re.fullmatch('[A-Za-z][A-Za-z0-9 _-]{0,39}', name)
                or not isinstance(text, str) or not text.strip() or len(text) > 4096
                or not text.replace('\n', ' ').isprintable()):
            raise ProjectError(_INVALID)
        check_private_text(name + '\n' + text)
    for key, value in values.items():
        spec = FIELDS[key]
        if key == 'display.personality':
            valid = isinstance(value, str) and (value == '' or value in personas)
        elif key == 'agent.max_turns':
            valid = type(value) is int and 1 <= value <= 100
        elif key == 'compression.threshold':
            valid = type(value) in (int, float) and 0.1 <= value <= 0.95
        elif isinstance(spec, list):
            valid = value in spec
        else:
            valid = type(value) is bool
        if not valid:
            raise ProjectError(_INVALID)
    for provider, mapping in routes.items():
        if (not isinstance(mapping, dict) or type(mapping.get('enabled')) is not bool
                or not mapping.keys() <= {*TIERS, 'enabled'} or not profile.public_route(provider, 'base')
                or mapping['enabled'] and len(mapping) == 1):
            raise ProjectError('Select at least one model before enabling Auto.')
        for tier, mid in mapping.items():
            if tier == 'enabled':
                continue
            if (not profile.public_route(provider, mid) or mid.lower() == 'auto'
                    or 'online' in mid.lower().split(':')[1:]
                    or provider == 'custom' and 'cloud' in mid.lower()):
                raise ProjectError(_INVALID)
    return {'values': DEFAULTS | values, 'personas': personas, 'routes': routes}


@contextmanager
def _locked_profile(folder):
    """studio.json may not exist yet, and replacement changes its inode."""
    for parent in reversed((folder, *folder.parents)):
        home._check(parent, directory=True)
    if os.name == 'nt':
        path = folder / 'studio.lock'
        flags = os.O_RDWR | getattr(os, 'O_BINARY', 0)
        try:
            home._check(path)
        except FileNotFoundError:
            flags |= os.O_CREAT | os.O_EXCL
    else:
        path = folder
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        if not os.path.samestat(home._check(path, directory=os.name != 'nt'), os.fstat(fd)):
            raise ProjectError(_STALE)
        _lock_save(fd)
        yield
    finally:
        os.close(fd)


class Preferences:
    """One frozen set per profile window. Fail closed on a lost update or linked file."""
    def __init__(self):
        self.path = home.active_home() / 'studio.json'
        self.version = None
        self.revision = token_hex(12)
        self.data = {'values': DEFAULTS.copy(), 'personas': PERSONAS.copy(), 'routes': {}}
        self.error = False
        try:
            text, self.version = profile._read(self.path, _LIMIT)
            self.data = _validate(json.loads(text, object_pairs_hook=profile._unique))
        except FileNotFoundError:
            pass
        except (ValueError, OSError, RecursionError):
            self.error = True

    def check(self):
        home.check_current()
        if self.error:
            raise ProjectError('Cannot read the profile’s studio.json. Check its contents and permissions.')
        try:
            version = profile._read(self.path, _LIMIT)[1]
        except FileNotFoundError:
            version = None
        except (OSError, ValueError):
            raise ProjectError(_STALE) from None
        if self.path.parent != home.active_home() or version != self.version:
            raise ProjectError(_STALE)

    def read(self):
        self.check()
        return dict(deepcopy(self.data), revision=self.revision)

    def save(self, args):
        if not valid_request('config.save', args) or self.path.parent != home.active_home():
            raise ProjectError(_STALE)
        data = _validate({key: value for key, value in args.items() if key != 'revision'})
        text = json.dumps(data, ensure_ascii=True, indent=2)
        size = len((text + '\n').encode('utf-8'))
        if size > _LIMIT:
            raise ProjectError('Config is too large. Shorten your personality prompts.')
        try:
            with _locked_profile(self.path.parent):
                if args['revision'] != self.revision:
                    raise ProjectError(_STALE)
                self.check()
                home._write(self.path, text)
                saved, version = profile._read(self.path, _LIMIT)
                if saved != text + '\n' or version[2] != size:
                    raise ProjectError(_STALE)
                self.version = version
                self.revision = token_hex(12)
                self.data = deepcopy(data)
                return self.read()
        except ProjectError:
            raise
        except (OSError, ValueError):
            raise ProjectError('Could not save Config safely. Check permissions and reopen Suite.') from None

    def state(self):
        return {**{k: self.data['values'][k] for k in LIVE}, 'revision': self.revision,
                'routes': self.data['routes'], 'rules': RULES, 'error': self.error}

    def runtime(self):
        options = self.state()
        options['instructions'] = self.data['personas'].get(options['display.personality'], '')
        return options
