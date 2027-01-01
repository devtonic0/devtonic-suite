"""Tab choices live with the numbered window, not the project or profile defaults."""
from copy import deepcopy
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import devtonic_suite
from devtonic_suite import home, preferences, workspace_state
from devtonic_suite.project import ProjectError
from devtonic_suite.setup import Setup
from devtonic_suite.studio import Studio
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.workspace import open_session
from devtonic_suite.workspace_store import WorkspaceStore


EFFORT = 'agent.reasoning_effort'
LOCAL = 'http://127.0.0.1:11434/v1'
BASE = {'provider': 'custom', 'model': 'base'}
PIN = {'provider': 'openai-api', 'model': 'other'}


class WorkspacePinTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.profile = home.initialize()
        home.save(**BASE, endpoint=LOCAL)
        config = preferences.Preferences()
        data = config.read()
        data['values'][EFFORT] = 'low'
        data['routes'] = {'openai-api': {'enabled': True, 'top': 'deep'}}
        config.save(data)
        self.root, self.other = user / 'one', user / 'two'
        self.root.mkdir()
        self.other.mkdir()
        self.sessions = []

    def session(self, **kwargs):
        session = Mock()
        session.ask.return_value = 'A reply.'
        self.sessions.append(session)
        return session

    def start(self, folder=None, *, remember=True, factory=None):
        setup = Setup(Mock(), Mock(), Mock())
        setup._catalog = [{'id': 'custom', 'kind': 'local'}, {'id': 'openai-api', 'kind': 'key'},
                          {'id': 'not-connected', 'kind': 'key'}]
        setup._access['keys'] = ['openai-api']
        chat = ChatController(factory or self.session, approve=Mock(return_value=True))
        studio = Studio(chat, setup=setup, store=WorkspaceStore())
        self.addCleanup(studio.close)
        if folder:
            studio.choose(folder, remember=remember)
        return studio

    def scope(self, app):
        return dict(id=app.chat.active, version=app.chat.state()['version'])

    def act(self, app, action, **args):
        return app.handle(app.epoch, 'chat.' + action, self.scope(app) | args)

    def send(self, app, text):
        self.act(app, 'send', text=text, provider=app.chat.provider, model=app.chat.model)
        deadline = monotonic() + 2
        while app.chat.workspace.busy:
            self.assertLess(monotonic(), deadline)
            app.tick()
            sleep(.002)

    def defaults(self, app, model='latest', effort='medium'):
        data = app.config.read()
        data['values'].update({EFFORT: effort, 'agent.max_turns': 19})
        app.handle(app.epoch, 'config.save', data)
        app.handle(app.epoch, 'setup.save', dict(self.scope(app), provider='custom', model=model, endpoint=LOCAL))

    def assert_choice(self, app, route, effort, pins):
        chat = app.state()['chat']
        self.assertEqual({k: chat[k] for k in BASE}, route)
        self.assertEqual(app.chat.workspace.options[EFFORT], effort)
        self.assertEqual(chat.get('effort'), effort)
        self.assertEqual(chat.get('pins'), pins)

    def test_two_slots_and_another_folder_keep_independent_pins_across_explicit_reopen_and_startup(self):
        first, second, other = self.start(self.root), self.start(self.root), self.start(self.other)
        target = first.window_key()
        self.assertEqual((first.store.slot, second.store.slot), (1, 2))
        before = home.revision(), first.config.read()
        peers = second.state(), other.state()
        self.act(first, 'pinModel', **PIN)
        self.act(first, 'effort', effort='')
        self.assertEqual((second.state(), other.state()), peers)
        self.act(second, 'effort', effort='high')
        self.assertEqual((home.revision(), first.config.read()), before)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assert_choice(first, PIN, '', dict(PIN, effort=''))
        self.assert_choice(second, BASE, 'high', {'effort': 'high'})
        self.assert_choice(other, BASE, 'low', {})
        for app in (first, second, other):
            self.act(app, 'new')
            app.close()
        reopened = self.start()
        reopened.reopen()
        self.assertEqual(reopened.project.root, self.other)
        self.assert_choice(reopened, BASE, 'low', {})
        for slot, route, effort, pins in [(2, BASE, 'high', {'effort': 'high'}), (1, PIN, '', dict(PIN, effort=''))]:
            reopened.handle(reopened.epoch, 'workspace.open', dict(id=target, slot=slot))
            self.assertEqual(reopened.store.slot, slot)
            self.assert_choice(reopened, route, effort, pins)
            self.act(reopened, 'new')
            self.assert_choice(reopened, route, effort, pins)
        self.assertFalse(self.sessions)

    def test_save_default_neither_pins_nor_rewrites_workspace_and_resets_are_independent(self):
        app = self.start(self.root)
        self.act(app, 'pinModel', **PIN)
        self.act(app, 'effort', effort='')
        with patch.object(app.store, 'save', wraps=app.store.save) as save:
            self.defaults(app)
            save.assert_not_called()
        self.assertEqual(app.state()['setup']['model'], 'latest')
        self.assertEqual(app.state()['config'][EFFORT], 'medium')
        self.assertEqual(app.chat.workspace.options['agent.max_turns'], 19)
        self.assert_choice(app, PIN, '', dict(PIN, effort=''))
        self.act(app, 'resetModel')
        self.assert_choice(app, dict(BASE, model='latest'), '', {'effort': ''})
        self.act(app, 'pinModel', **BASE)
        self.act(app, 'effort', effort=None)
        self.assert_choice(app, BASE, 'medium', BASE)
        self.act(app, 'resetModel')
        self.assert_choice(app, dict(BASE, model='latest'), 'medium', {})
        app.close()
        # No workspace open when defaults change. Old snapshots cannot turn
        # inherited IDs into a permanent, implicit pin.
        self.defaults(self.start(), 'new-default', 'minimal')
        restored = self.start(self.root)
        self.assert_choice(restored, dict(BASE, model='new-default'), 'minimal', {})
        self.act(restored, 'new')
        self.assert_choice(restored, dict(BASE, model='new-default'), 'minimal', {})

    def test_pinning_the_current_values_is_not_inheritance_even_with_an_unset_default(self):
        app = self.start(self.root)
        self.act(app, 'pinModel', **BASE)
        self.act(app, 'effort', effort='low')
        self.defaults(app)
        self.assert_choice(app, BASE, 'low', dict(BASE, effort='low'))
        app.close()
        home._store(True)
        restored = self.start(self.root)
        self.act(restored, 'new')
        self.assert_choice(restored, BASE, 'low', dict(BASE, effort='low'))
        self.act(restored, 'resetModel')
        self.assert_choice(restored, {'provider': '', 'model': ''}, 'low', {'effort': 'low'})

    def test_temporary_pins_are_cleared_on_switch_even_when_selecting_the_same_project(self):
        app = self.start(self.root, remember=False)
        with patch.object(app.store, 'save') as save:
            self.act(app, 'pinModel', **PIN)
            self.act(app, 'effort', effort='xhigh')
            self.act(app, 'close')
            self.assert_choice(app, PIN, 'xhigh', dict(PIN, effort='xhigh'))
            app.choose(self.root, remember=False)
            self.assert_choice(app, BASE, 'low', {})
            save.assert_not_called()
        self.assertFalse((self.profile / 'workspaces').exists())
        self.assertEqual(home.settings(), (True, 'custom', 'base', LOCAL))
        self.assertEqual(preferences.Preferences().read()['values'][EFFORT], 'low')

    def test_explicit_chat_route_is_preserved_but_followers_retire_sessions_and_context(self):
        app = self.start(self.root)
        first = app.chat.active
        self.send(app, 'private first prompt')
        self.act(app, 'new')
        second = app.chat.active
        self.act(app, 'route', provider='custom', model='chat-only')
        self.send(app, 'second prompt')
        self.act(app, 'new')
        self.send(app, 'third prompt')
        app.handle(app.epoch, 'workspace.view', {'drafts': {str(first): 'keep this'}})
        self.act(app, 'effort', effort='high')
        self.send(app, 'again')
        self.assertEqual(len(self.sessions), 3)
        self.act(app, 'pinModel', **PIN)
        for session in (self.sessions[0], self.sessions[2]):
            session.close.assert_called_once_with()
        self.sessions[1].close.assert_not_called()
        self.act(app, 'select', target=first)
        self.assert_choice(app, PIN, 'high', dict(PIN, effort='high'))
        self.assertEqual(app.state()['chat']['messages'][0]['text'], 'private first prompt')
        self.assertFalse(app.chat.workspace.resume_history)
        self.send(app, 'explain the change')
        self.assertEqual(app.state()['chat']['actualModel'], 'deep')
        self.sessions[3].ask.assert_called_once_with('explain the change')
        self.sessions[3].resume.assert_not_called()
        app.close()
        restored = self.start(self.root)
        self.assertEqual(restored.view['drafts'], {str(first): 'keep this'})
        self.assertFalse(restored.chat.state()['contextPairs'])
        self.act(restored, 'select', target=second)
        self.assertEqual(restored.chat.model, 'chat-only')
        self.assertTrue(restored.chat.state()['ownRoute'])
        self.assertEqual(restored.chat.workspace.options[EFFORT], 'high')
        self.act(restored, 'context')
        self.assertTrue(restored.chat.workspace.resume_history)
        self.act(restored, 'followModel')
        self.assertFalse(restored.chat.workspace.resume_history)
        self.assertFalse(restored.chat.state()['contextPairs'])
        self.assert_choice(restored, PIN, 'high', dict(PIN, effort='high'))
        self.assertEqual(len(self.sessions), 4)

    def test_legacy_snapshot_does_not_promote_a_chat_route_to_a_workspace_pin(self):
        app = self.start(self.root)
        self.act(app, 'route', **PIN)
        self.send(app, 'existing chat')
        snapshot = app.chat.snapshot()
        snapshot.pop('pins', None)
        for row in snapshot['items']:
            row.pop('ownRoute', None)
        saved, _ = workspace_state.restore({'chat': snapshot, 'view': {}})
        app.chat.reset_project(app.project)
        app.chat.restore(saved)
        self.assert_choice(app, PIN, 'low', {})
        self.assertEqual(app.state()['chat']['contextPairs'], 1)
        self.assertFalse(app.chat.workspace.resume_history)
        self.act(app, 'new')
        self.assert_choice(app, BASE, 'low', {})

    def test_profile_and_workspace_resets_do_not_retarget_an_explicit_chat(self):
        app = self.start(self.root)
        self.act(app, 'pinModel', **PIN)
        self.act(app, 'route', **BASE)
        self.send(app, 'stays here')
        self.defaults(app)
        self.act(app, 'resetModel')
        self.assert_choice(app, BASE, 'medium', {})
        self.assertTrue(app.chat.state()['ownRoute'])
        self.sessions[0].close.assert_not_called()
        self.act(app, 'new')
        self.assert_choice(app, dict(BASE, model='latest'), 'medium', {})

    def test_each_turn_of_a_reused_studio_session_receives_the_effective_effort(self):
        seen = []

        class Session:
            def __init__(self, **route):
                self._agent = NS(context_compressor=None)

            def ask(self, text):
                return self._run(text)

            def _run(self, text):
                seen.append((self, self._agent.reasoning_config, text))
                return 'Done.'

        modules = {
            'devtonic.session': NS(Session=Session, _create_agent=None),
            'agent.runtime_cwd': NS(set_session_cwd=None),
            'agent.background_review': NS(_FROZEN_TOOL_SNAPSHOT_GENERATION=1),
            'hermes_constants': NS(parse_reasoning_effort=str),
            'tools.todo_tool': NS(TODO_SCHEMA={'name': 'todo_list'}, TodoStore=list),
        }
        with (patch.dict(sys.modules, modules), patch.object(devtonic_suite, 'studio_agent', create=True),
              patch('devtonic_suite.workspace.connections.runtime_provider', return_value='custom:suite-local')):
            sys.modules.pop('devtonic_suite.studio_agent', None)
            app = self.start(self.root, factory=open_session)
            self.act(app, 'access', enabled=False)
            self.send(app, 'initial')
            for effort, prompt in [('high', 'pinned'), ('', 'model default'), (None, 'follow profile')]:
                self.act(app, 'effort', effort=effort)
                self.send(app, prompt)
        self.assertEqual([(e, text) for _, e, text in seen], [
            ('low', 'initial'), ('high', 'pinned'), ('', 'model default'), ('low', 'follow profile')])
        self.assertEqual(len({session for session, _, _ in seen}), 1)

    def test_invalid_pins_cannot_restore_a_partial_or_private_route_or_other_preferences(self):
        app = self.start(self.root)
        snapshot = {'chat': app.chat.snapshot(), 'view': {}}
        snapshot['chat']['pins'] = dict(PIN, effort='')
        workspace_state.restore(snapshot)
        for pins in (None, [], {'effort': None}, {'effort': True}, {'effort': 'unknown'}, {'provider': 'custom'},
                     {'model': 'one'}, dict(PIN, model='https://not-a-model'), dict(PIN, endpoint=LOCAL),
                     dict(PIN, model='sk-not-a-model'), {'approved': True}):
            with self.subTest(pins=pins), self.assertRaises(ProjectError):
                workspace_state.restore({'chat': dict(snapshot['chat'], pins=pins), 'view': {}})
        bad = deepcopy(snapshot)
        bad['chat']['items'][0]['ownRoute'] = 1
        with self.assertRaises(ProjectError):
            workspace_state.restore(bad)

    def test_locked_stale_or_invalid_pin_requests_cannot_save_or_change_the_runtime(self):
        app = self.start(self.root)
        self.act(app, 'effort', effort='high')
        before = app.state()
        with patch.object(app.store, 'save') as save:
            for action, args in [('pinModel', PIN), ('resetModel', {}), ('followModel', {}), ('effort', {'effort': None})]:
                name, payload = 'chat.' + action, self.scope(app) | args
                for bad in (args | {'id': app.chat.active}, dict(payload, version=0), dict(payload, id=True),
                            dict(payload, endpoint=LOCAL)):
                    with self.subTest(name=name, bad=bad), self.assertRaises(ProjectError):
                        app.handle(app.epoch, name, bad)
                with self.assertRaises(ProjectError):
                    app.handle(app.epoch - 1, name, payload)
                with patch.object(app.chat.workspace, 'busy', True), self.assertRaises(ProjectError):
                    app.handle(app.epoch, name, payload)
                with patch.object(app.chat.workspace, '_pending', ['queued']), self.assertRaises(ProjectError):
                    app.handle(app.epoch, name, payload)
                with patch.object(app.review, 'state', return_value={'locked': True}), self.assertRaises(ProjectError):
                    app.handle(app.epoch, name, payload)
            for bad in ('inherit', 'bad', [], True, {}):
                with self.assertRaises(ProjectError):
                    self.act(app, 'effort', effort=bad)
            for bad in (dict(BASE, model='sk-not-a-model'), dict(BASE, provider='not-connected')):
                with self.assertRaises(ProjectError):
                    self.act(app, 'pinModel', **bad)
            self.assertEqual(app.state(), before)
            self.assertEqual(app.chat.workspace.options[EFFORT], 'high')
            save.assert_not_called()

    def test_background_worker_does_not_lock_the_next_chat_or_change_its_own_launch_settings(self):
        from devtonic_suite.worker_chains import Chains
        app = self.start(self.root)
        self.act(app, 'effort', effort='high')
        app.chains = Chains(self.root, Mock(return_value=True), Mock())
        app.chains.bind(app.project)
        with patch.object(app.chains, 'spawn') as launch:
            run = app.chains.start(app, ['Read the public notes'])
        with app.chains.store.claim(run):
            self.act(app, 'effort', effort='')
            self.act(app, 'pinModel', **PIN)
            self.assert_choice(app, PIN, '', dict(PIN, effort=''))
            self.assertEqual(launch.call_args.args[2:4], (BASE['provider'], BASE['model']))
            self.assertEqual(launch.call_args.kwargs['effort'], 'high')
            self.assertEqual(app.config.read()['values'][EFFORT], 'low')
            app.chains.store.complete_step(run, 'Checked')

    def test_save_failure_is_not_reported_as_a_persisted_pin(self):
        app = self.start(self.root)
        with patch.object(app.store, 'save', side_effect=OSError('private detail')):
            with self.assertRaisesRegex(ProjectError, 'Workspace not saved'):
                self.act(app, 'effort', effort='high')
        self.assertNotIn('private detail', str(app.state()))
        self.assertTrue(app.warning)
        self.assertEqual(app.config.read()['values'][EFFORT], 'low')
