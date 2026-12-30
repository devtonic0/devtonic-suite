"""End-to-end workspace commands with an isolated home and no external accounts."""
import json
import os
from pathlib import Path
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home
from devtonic_suite.desktop import Desktop
from devtonic_suite.project import ProjectError
from devtonic_suite.setup import Setup
from devtonic_suite.studio import Studio, decode
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.workspace import Workspace


LOCAL = 'http://127.0.0.1:11434/v1'
CATALOG = [dict(id='custom', kind='local', label='Local', models=[]),
           dict(id='openai-api', kind='key', label='OpenAI', models=['demo']),
           dict(id='openai-codex', kind='codex', label='ChatGPT', models=['test'])]


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.root = home.initialize()
        self.key = Mock(return_value='fixture-only-value')
        self.browser = Mock(return_value=True)
        self.launch = Mock(return_value=True)
        self.access = {'keys': [], 'codex': False}
        self.api = self.enterContext(patch('devtonic_suite.setup.connections'))
        self.api.catalog.return_value = CATALOG
        self.api.status.side_effect = lambda: self.access.copy()
        self.api.save_key.side_effect = lambda provider, _: self.access.update(keys=[provider])
        self.session = Mock()
        self.host = Setup(self.key, self.browser, self.launch)
        self.chat = ChatController(lambda **kwargs: self.session)
        self.addCleanup(self.chat.close)
        self.studio = Studio(self.chat, setup=self.host)

    def call(self, name, **args):
        return self.studio.handle(self.studio.epoch, 'setup.' + name, args)

    def scope(self, provider='custom', model='demo'):
        return dict(id=self.chat.active, version=self.chat.state()['version'], provider=provider, model=model)

    def test_first_run_and_skip_are_persistent_without_importing_or_opening_anything(self):
        with patch('devtonic_suite.profile.import_route', return_value=('openai-api', 'demo')) as read:
            self.assertEqual(self.call('catalog'), CATALOG)
            self.assertEqual(self.studio.state()['setup'], {
                'firstRun': True, 'profile': 'default', 'profiles': ['default'], 'keys': [],
                'codex': False, 'provider': '', 'model': '', 'endpoint': '',
            })
            read.assert_not_called()
            self.assertEqual(self.call('import'), {'provider': 'openai-api', 'model': 'demo'})
            self.assertTrue(self.call('skip'))
        self.assertFalse(self.studio.state()['setup']['firstRun'])
        self.assertEqual(home.settings(), (True, '', '', ''))
        self.assertFalse(Setup(self.key, self.browser, self.launch).state()['firstRun'])
        self.key.assert_not_called()
        self.browser.assert_not_called()
        self.api.save_key.assert_not_called()

    def test_a_saved_route_applies_immediately_but_a_chat_override_is_not_the_next_default(self):
        project = self.user / 'work'
        project.mkdir()
        self.studio.choose(project)
        before = self.scope()
        self.assertTrue(self.call('save', **before, endpoint=LOCAL))
        self.assertEqual((self.chat.provider, self.chat.model), ('custom', 'demo'))
        self.assertFalse(self.studio.state()['setup']['firstRun'])
        self.studio.handle(1, 'chat.route', self.scope(model='other'))
        self.assertEqual(self.chat.model, 'other')
        with self.assertRaises(ProjectError):
            self.call('save', **before, endpoint='http://localhost:9999/v1')
        self.assertEqual(home.settings(), (True, 'custom', 'demo', LOCAL))
        self.studio.handle(1, 'chat.new', {'id': self.chat.active})
        self.assertEqual(self.chat.model, 'demo')
        self.chat.workspace._session = self.session
        self.chat.workspace._key = (project, 'demo', 'custom')
        self.call('save', **self.scope(), endpoint='http://localhost:9999/v1')
        self.session.close.assert_called_once()

    def worker_projects(self):
        from devtonic_suite.worker_chains import Chains
        from devtonic_suite.worker_store import WorkerStore
        self.call('save', **self.scope(), endpoint=LOCAL)
        self.studio.chains = Chains(self.user, Mock(), Mock())
        project = self.user / 'work'
        project.mkdir()
        self.studio.choose(project)
        other = self.user / 'other'
        other.mkdir()
        return WorkerStore(self.studio.project), other

    def test_active_worker_protects_profile_changes_in_other_windows_but_not_chat_routes(self):
        from devtonic_suite.worker_store import WorkerStore
        store, other = self.worker_projects()
        run = store.reserve('custom', 'demo', ['Fixture'])
        original = home.revision()
        data = self.studio.handle(self.studio.epoch, 'config.read', {})
        data['values']['display.personality'] = 'Reviewer'
        # A journal reservation is not permission to start a process.
        with self.assertRaisesRegex(ProjectError, 'worker chain'):
            self.call('save', **self.scope(model='changed'), endpoint=LOCAL)
        child = WorkerStore(store.project)
        del store
        self.studio.choose(other)
        self.studio.handle(self.studio.epoch, 'chat.route', self.scope(model='chat-only'))
        self.assertEqual(self.chat.model, 'chat-only')

        def protected():
            for action, args in [('config.save', data), ('setup.save', {**self.scope(model='changed'), 'endpoint': LOCAL}),
                                 ('setup.skip', {}), ('setup.codex', {}), ('setup.key', {'provider': 'openai-api'})]:
                with self.subTest(action=action), self.assertRaisesRegex(ProjectError, 'worker chain'):
                    self.studio.handle(self.studio.epoch, action, args)
            self.key.assert_not_called()
            self.api.save_key.assert_not_called()
            self.api.sign_in.assert_not_called()
            self.assertEqual(home.revision(), original)
            self.assertEqual(home.settings(), (True, 'custom', 'demo', LOCAL))
            self.assertFalse((self.root / 'studio.json').exists())

        protected()  # Other project, no parent or child lease alive.
        second = self.studio.chains.store
        parallel = second.reserve('custom', 'demo', ['Other'])
        with child.claim(run):
            with second.claim(parallel):
                second.complete_step(parallel, 'Verified')
            protected()
            child.complete_step(run, 'Verified')
        self.studio.handle(self.studio.epoch, 'config.save', data)
        self.assertTrue(self.call('save', **self.scope(model='changed'), endpoint=LOCAL))
        self.assertEqual(home.settings(), (True, 'custom', 'changed', LOCAL))

    def test_other_project_recovers_after_unclaimed_launch_without_polling_origin(self):
        store, other = self.worker_projects()
        self.studio.choose(other)
        for outcome in ('failed', 'stopped', 'interrupted'):
            with self.subTest(outcome=outcome):
                run = store.reserve('custom', 'demo', ['Fixture'])
                started = store.rows()[0]['started']
                if outcome == 'failed':
                    store.fail(run, 'No child')
                elif outcome == 'stopped':
                    store.control(run, 'stop')
                elapsed = 60 if outcome == 'interrupted' else 0
                # Even a full journal must have room to retire an expired reservation.
                journal, = (self.root / 'workers').glob('v2-*.json')
                with (patch('devtonic_suite.worker_store.time', return_value=started + elapsed),
                      patch('devtonic_suite.worker_store._LIMIT', journal.stat().st_size)):
                    self.assertTrue(self.call('save', **self.scope(), endpoint=LOCAL))
                self.assertEqual(store.rows()[0]['status'], outcome)
                with self.assertRaises(ProjectError), store.claim(run):
                    self.fail('late launch after settings changed')

    def test_other_project_cannot_reserve_mid_save_or_during_sign_in(self):
        store, other = self.worker_projects()
        self.studio.choose(other)
        write = home._write

        def competing_launch(*args):
            self.assertEqual(store.rows(), [])  # Sign-in must not hold the catalog.
            with self.assertRaisesRegex(ProjectError, 'being changed'):
                store.reserve('custom', 'demo', ['Fixture'])
            self.assertEqual(store.rows(), [])
            return False

        def save(*args):
            competing_launch()
            write(*args)

        self.api.sign_in.side_effect = competing_launch
        self.assertFalse(self.call('codex'))
        with patch.object(home, '_write', side_effect=save):
            data = self.studio.handle(self.studio.epoch, 'config.read', {})
            self.studio.handle(self.studio.epoch, 'config.save', data)
            self.assertTrue(self.call('save', **self.scope(), endpoint=LOCAL))
        self.assertTrue(store.reserve('custom', 'demo', ['Fixture']))

    def test_final_launch_check_excludes_a_config_writer_before_reservation(self):
        # Bind the real project when the chat opens, just as the desktop does.
        self.chat.approve = Mock()
        store, other = self.worker_projects()
        chains = self.studio.chains
        chains.confirm.return_value = True
        writer = Studio(ChatController(factory=Mock()), setup=self.host, chains=type(chains)(self.user, Mock(), Mock()))
        self.addCleanup(writer.close)
        writer.choose(other)
        data = writer.config.read()
        data['values']['display.personality'] = 'Reviewer'
        check = self.chat.check_connection

        def compete(provider):
            check(provider)
            if chains.confirm.called:
                with self.assertRaisesRegex(ProjectError, 'worker chain'):
                    writer.handle(writer.epoch, 'config.save', data)

        with patch.object(self.chat, 'check_connection', side_effect=compete) as checked, patch.object(chains, 'spawn'):
            run = chains.start(self.studio, ['Fixture'])
        self.assertEqual(checked.call_count, 2)
        self.assertFalse((self.root / 'studio.json').exists())
        self.assertEqual(store.rows()[0]['id'], run)

    def test_worker_profile_lease_allows_other_projects_and_releases_on_error(self):
        from devtonic_suite.worker_profile import profile_access
        with profile_access():
            with profile_access():
                with self.assertRaisesRegex(ProjectError, 'worker chain'), profile_access(changing=True):
                    self.fail('writer bypassed the active readers')
            with self.assertRaisesRegex(ProjectError, 'worker chain'), profile_access(changing=True):
                self.fail('first reader lost its lease')
        with self.assertRaisesRegex(ProjectError, 'being changed'), profile_access(changing=True), profile_access():
            self.fail('new reader raced a writer')
        with profile_access():
            home.check_current()

    def test_secret_never_comes_from_or_returns_to_renderer_and_replacing_retires_sessions(self):
        with self.assertRaises(ProjectError):
            self.call('key', provider='openai-api', key='renderer')
        with self.assertRaises(ProjectError):
            self.call('key', provider='openai-codex')
        self.key.assert_not_called()
        self.key.return_value = None
        self.assertFalse(self.call('key', provider='openai-api'))
        self.api.save_key.assert_not_called()
        self.key.return_value = 'fixture-only-value'
        self.assertTrue(self.call('key', provider='openai-api'))
        self.api.save_key.assert_called_once_with('openai-api', 'fixture-only-value')
        self.assertTrue(self.call('save', **self.scope('openai-api'), endpoint=''))
        self.chat.workspace._session = self.session
        self.chat.workspace._key = (self.user, 'demo', 'openai-api')
        self.call('key', provider='openai-api')
        self.session.close.assert_called_once()
        self.assertNotIn('fixture-only-value', json.dumps(self.studio.state()))
        self.assertNotIn('fixture-only-value', (self.root / 'config.yaml').read_text())

    def test_account_required_for_save_route_and_send_and_no_implicit_local_route(self):
        for provider in ('custom', 'openai-api', 'openai-codex', 'unknown'):
            with self.assertRaises(ProjectError):
                self.call('save', **self.scope(provider), endpoint='')
            for action in ('chat.route', 'chat.send'):
                with self.assertRaises(ProjectError):
                    self.studio.handle(0, action, self.scope(provider))
        self.assertFalse(home.settings()[0])
        self.assertFalse(self.session.ask.called)

    def test_codex_cancellation_and_success_are_distinct(self):
        def sign_in(browser, cancel):
            self.assertIs(browser, self.browser)
            self.assertIsInstance(cancel, Event)
            self.access.update(codex=True)
            return True
        self.api.sign_in.return_value = False
        self.assertFalse(self.call('codex'))
        self.assertFalse(self.studio.state()['setup']['codex'])
        self.api.sign_in.side_effect = sign_in
        self.assertTrue(self.call('codex'))
        self.assertTrue(self.studio.state()['setup']['codex'])
        self.assertTrue(self.call('save', **self.scope('openai-codex'), endpoint=''))

    def test_guard_and_profile_switch(self):
        with patch.object(self.studio.review, 'state', return_value={'locked': True}):
            with self.assertRaises(ProjectError):
                self.call('key', provider='openai-api')
        self.chat.workspace.busy = True
        try:
            with self.assertRaises(ProjectError):
                self.call('codex')
        finally:
            self.chat.workspace.busy = False
        self.api.sign_in.assert_not_called()
        self.key.assert_not_called()
        with self.assertRaises(ProjectError):
            self.call('open', profile='demo', create=True, path='other')
        self.assertTrue(self.call('open', profile='demo', create=True))
        self.launch.assert_called_once_with('demo')
        self.assertEqual(self.studio.state()['setup']['profiles'], ['default', 'demo'])
        self.assertEqual(home.active_home(), self.root)

    def test_chat_only_choice_does_not_fill_an_unset_default(self):
        project = self.user / 'work'
        project.mkdir()
        self.call('skip')
        self.call('key', provider='openai-api')
        self.studio.choose(project)
        self.studio.handle(1, 'chat.route', self.scope('openai-api'))
        self.studio.handle(1, 'chat.new', {'id': self.chat.active})
        self.assertEqual((self.chat.provider, self.chat.model), ('', ''))

    def test_connection_changes_in_another_window_stop_queued_sends(self):
        self.call('save', **self.scope(), endpoint=LOCAL)
        project = self.user / 'work'
        project.mkdir()
        self.studio.choose(project)
        ws = self.chat.workspace
        ws._session = self.session
        ws._key = (project, 'demo', 'custom')
        ws._pending = ['waiting']
        config = self.root / 'config.yaml'
        other = self.root / 'new'
        other.write_bytes(config.read_bytes())
        other.replace(config)
        with self.assertRaisesRegex(ProjectError, 'profile changed'):
            self.chat._next()
        self.assertEqual(ws.pending, ('waiting',))
        self.assertTrue(ws.paused)
        self.session.close.assert_called_once()
        self.session.ask.assert_not_called()
        with self.assertRaisesRegex(ProjectError, 'profile changed'):
            self.studio.handle(1, 'chat.resume', self.scope())

    def test_credential_update_invalidates_other_windows_even_with_same_defaults(self):
        self.call('key', provider='openai-api')
        self.call('save', **self.scope('openai-api'), endpoint='')
        first = home.revision()
        self.call('key', provider='openai-api')
        self.assertNotEqual(first, home.revision())
        self.assertEqual(home.settings(), (True, 'openai-api', 'demo', ''))

    def test_only_known_setup_actions_and_no_renderer_urls_or_secrets(self):
        def request(name, **args):
            return decode(json.dumps(dict(token='window', id=1, epoch=0, name='setup.' + name, args=args)), 'window')
        self.assertIsNotNone(request('cancel'))
        self.assertIsNotNone(request('key', provider='openai-api'))
        self.assertIsNone(request('shell'))
        self.assertIsNone(request('key', provider='openai-api', value='fixture'))
        self.assertIsNone(request('codex', url='https://example.invalid/'))

    def test_native_oauth_bridge_does_not_accept_arbitrary_urls(self):
        host = Desktop.__new__(Desktop)
        host.wx = SimpleNamespace(LaunchDefaultBrowser=Mock(return_value=True), CallAfter=lambda f: f())
        host.closed = False
        for url in ('file:///test', 'https://auth.openai.com.invalid/oauth/authorize?x',
                    'https://auth.openai.com@other/oauth/authorize?x', 'https://example.com/'):
            self.assertFalse(host.open_browser(url))
        host.wx.LaunchDefaultBrowser.assert_not_called()
        self.assertTrue(host.open_browser('https://auth.openai.com/oauth/authorize?test=1'))
        host.wx.LaunchDefaultBrowser.assert_called_once()

    def test_shared_dispatch_refuses_ambient_providers_and_retired_accounts(self):
        from devtonic_suite import connections
        with patch.object(connections, 'status', return_value={'keys': [], 'codex': False}):
            for provider in ('custom', 'auto', 'bedrock', 'openai-api', 'openai-codex', 'custom:other'):
                ws = Workspace()
                ws._session = self.session
                ws._ask((self.user, 'demo', provider), 'never send', None)
                self.assertEqual(ws.receive()[0], 'error')
                self.assertIsNone(ws._session)
            self.session.ask.assert_not_called()

    def test_local_and_cloud_runtime_destinations_are_distinct(self):
        from devtonic_suite import connections
        home.save('custom', 'demo', LOCAL)
        with patch.object(connections, 'status', return_value={'keys': ['openrouter'], 'codex': True}):
            self.assertEqual(connections.runtime_provider('custom', 'demo'), 'custom:suite-local')
            self.assertEqual(connections.runtime_provider('openrouter', 'demo'), 'openrouter')
            self.assertEqual(connections.runtime_provider('openai-codex', 'demo'), 'openai-codex')
            with self.assertRaises(ProjectError):
                connections.runtime_provider('custom', 'demo:online')
