"""Setup commands. Only public choices and connection flags cross the webview bridge."""
from threading import Event

from . import connections, home, model_catalog, profile
from .project import ProjectError


_FIELDS = {
    'setup.catalog': set(), 'setup.import': set(), 'setup.skip': set(),
    'setup.codex': set(), 'setup.cancel': set(), 'setup.key': {'provider'},
    'setup.open': {'profile', 'create'},
    'setup.save': {'provider', 'model', 'endpoint', 'id', 'version'},
}


def valid_request(name, args):
    if name == 'setup.refresh':
        return isinstance(args, dict) and args.keys() == {'source'} and args['source'] in ('public', 'codex')
    return isinstance(args, dict) and args.keys() == _FIELDS.get(name)


class Setup:
    def __init__(self, ask_key, open_browser, launch):
        self.ask_key = ask_key
        self.open_browser = open_browser
        self.launch = launch
        self.cancel = Event()
        self._catalog = None
        self._access = {'keys': [], 'codex': False}
        self._settings = home.settings()
        self._profiles = home.profiles()

    @property
    def default(self):
        _, provider, model, _ = self._settings
        return provider, model

    def use_defaults(self, settings):
        """Adopt a sibling tab's saved model choice, never an endpoint or login."""
        self._settings = True, settings['provider'], settings['model'], self._settings[3]

    def state(self):
        complete, provider, model, endpoint = self._settings
        return {'firstRun': not complete, 'profile': home.current_profile(), 'profiles': self._profiles,
                'provider': provider, 'model': model, 'endpoint': endpoint, **self._access}

    def catalog(self):
        # First requested by the webview. Keep Agent imports off the GUI thread.
        if self._catalog is None:
            catalog = connections.catalog()
            self._access = connections.status()
            self._catalog = model_catalog.with_cache(catalog)
        return self._catalog

    def refresh(self, source):
        if not self._catalog or source == 'codex' and not self._access['codex']:
            raise ProjectError('Connect the provider before refreshing its models.')
        return model_catalog.refresh(self._catalog, source)

    def _entry(self, provider):
        for entry in self.catalog():
            if provider == entry['id']:
                return entry
        raise ProjectError('Choose a provider from the list in Settings.')

    def require(self, provider, *, saving=False):
        home.check_current()
        kind = self._entry(provider)['kind']
        if (kind == 'key' and provider not in self._access['keys']
                or kind == 'codex' and not self._access['codex']
                or kind == 'local' and not saving and not self._settings[3]):
            raise ProjectError('Set up this connection in Settings before using it.')
        if self._settings != home.settings():
            raise ProjectError('This profile changed in another window. Reopen Suite to use it.')

    def handle(self, name, args, chat, locked):
        if not valid_request(name, args):
            raise ProjectError('Invalid setup action.')
        if name == 'setup.catalog':
            return self.catalog()
        if chat.blocked or locked:
            raise ProjectError('Finish the turn, queue or review before changing settings.')
        home.check_current()
        if name == 'setup.import':
            pair = profile.import_route()
            if not pair:
                raise ProjectError('No public provider and model IDs found in the standard Hermes profile.')
            return {'provider': pair[0], 'model': pair[1]}
        if name == 'setup.open':
            home.open_profile(args['profile'], args['create'], self.launch)
            self._profiles = home.profiles()
        elif name == 'setup.skip':
            home.save()
            self._settings = home.settings()
        elif name == 'setup.save':
            provider, model, endpoint = args['provider'], args['model'], args['endpoint']
            chat.check_scope(args['id'], args['version'])
            self.require(provider, saving=True)
            if not profile.public_route(provider, model):
                raise ProjectError('Enter a public model ID, not a key or URL.')
            home.save(provider, model, endpoint)
            if endpoint and endpoint != self._settings[3]:
                chat.forget_connection('custom')
            self._settings = home.settings()
            chat.default_route = self.default
            chat.handle('chat.route', {k: v for k, v in args.items() if k != 'endpoint'})
        elif name in ('setup.key', 'setup.codex'):
            if name == 'setup.key':
                provider = args['provider']
                entry = self._entry(provider)
                if entry['kind'] != 'key':
                    raise ProjectError('Choose an API key provider.')
                key = self.ask_key(entry['label'])
                if key is None:
                    return False
                connections.save_key(provider, key)
            else:
                provider = 'openai-codex'
                if not connections.sign_in(self.open_browser, self.cancel):
                    return False
            chat.forget_connection(provider)
            home.connection_changed()
            self._access = connections.status()
        else:
            # Cancellation bypasses the serialized worker in Desktop.message.
            raise ProjectError('No sign-in is running.')
        return True
