"""History sharing is read-only, explicit, and never a provider context import."""
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, profile
from devtonic_suite.project import ProjectError
from devtonic_suite.studio import Studio, decode
from devtonic_suite.studio_chat import ChatController


class ElectronHistoryTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        home.initialize()
        self.root = self.user / 'work'
        self.other = self.user / 'other'
        self.root.mkdir()
        self.other.mkdir()
        self.electron = self.user / '.hermes-mission-control.json'
        self.data = {
            'chatActiveByProject': {str(self.root): 'Main'},
            'chatSessionsByProject': {str(self.root): ['One', 'Main', 'Main', 'Global']},
            'chatHistory': {
                f'{self.root}::Main': [{'who': 'user', 'text': 'hello'},
                                      {'who': 'tool', 'text': 'private tool output'},
                                      {'who': 'hermes', 'text': 'reply', 'diff': {'patch': 'private edit'}},
                                      {'who': 'hermes', 'text': 'password=withheld'},
                                      {'who': 'system', 'text': 'unsafe diagnostics'},
                                      {'who': 'hermes', 'text': '<think>not public</think>'},
                                      {'who': 'worker', 'text': 'worker internals'}],
                f'{self.root}::One': [{'who': 'user', 'text': 'other conversation'}],
                f'{self.other}::Main': [{'who': 'user', 'text': 'unrelated project'}],
                'Global': [{'who': 'hermes', 'text': 'not attributed'}],
            }, 'notion': {'token': 'outside-settings'}, 'lastProject': str(self.other),
            'chatSessions': ['Global'], 'apiKey': 'outside-key',
        }
        self.write()
        self.confirm = Mock(return_value=True)
        self.agent = Mock()
        self.host = self.open()

    def open(self):
        host = Studio(ChatController(self.agent), confirm_history=self.confirm)
        host.choose(self.root)
        self.addCleanup(host.chat.close)
        return host

    def write(self):
        self.electron.write_text(json.dumps(self.data), encoding='utf-8')

    def history(self, action, **args):
        return self.host.handle(self.host.epoch, 'history.' + action, args)

    def test_consent_required_before_first_read_and_opt_out_revokes_every_handle(self):
        def check(path, *args):
            if path == self.electron:
                self.fail('Electron was read without permission')
            return orig(path, *args)
        orig = profile._read
        self.confirm.return_value = False
        with patch.object(profile, '_read', side_effect=check):
            self.assertFalse(self.history('list')['enabled'])
            self.assertFalse(self.history('enable')['enabled'])
            self.assertFalse(self.history('list')['sessions'])
        self.confirm.assert_called_once()
        self.confirm.return_value = True
        rows = self.history('enable')['sessions']
        self.assertTrue(rows)
        self.assertFalse(self.history('disable')['enabled'])
        with self.assertRaises(ProjectError):
            self.history('open', session=rows[0]['id'])
        self.assertFalse(self.open().handle(1, 'history.list', {})['enabled'])

    def test_project_scope_active_order_transcript_safety_and_automatic_reload(self):
        before = self.electron.read_bytes()
        listing = self.history('enable')
        self.assertEqual([row['name'] for row in listing['sessions']], ['Main', 'One'])
        self.assertNotIn('hello', repr(listing))
        self.assertNotIn(str(self.root), repr(listing))
        session = listing['sessions'][0]['id']
        result = self.history('open', session=session)
        self.assertEqual(result['messages'], [{'who': 'user', 'text': 'hello'}, {'who': 'hermes', 'text': 'reply'}])
        self.assertTrue(result['omitted'])
        self.assertEqual(self.electron.read_bytes(), before)
        fresh = self.open()
        self.assertEqual(fresh.handle(1, 'history.list', {})['sessions'][0]['name'], 'Main')
        self.confirm.assert_called_once()
        self.assertEqual(self.host.state()['chat']['messages'], [])
        self.agent.assert_not_called()
        self.host.choose(self.other)
        with self.assertRaises(ProjectError):
            self.history('open', session=session)
        new = self.history('list')['sessions']
        self.assertEqual(len(new), 1)
        self.assertEqual(self.history('open', session=new[0]['id'])['messages'][0]['text'], 'unrelated project')
        self.assertNotIn('unrelated', json.dumps(self.host.state()))

    def test_refresh_paginates_and_refuses_stale_late_or_forged_selections(self):
        messages = [{'who': 'user', 'text': f'Line {i}'} for i in range(210)]
        self.data['chatHistory'][f'{self.root}::Main'] = messages
        self.write()
        key = self.history('enable')['sessions'][0]['id']
        page = self.history('open', session=key)
        seen = page['messages']
        while page['before']:
            page = self.history('open', session=key, before=page['before'])
            seen = page['messages'] + seen
        self.assertEqual(seen, messages)
        self.data['chatHistory'][f'{self.root}::Main'].append({'who': 'hermes', 'text': 'new'})
        self.write()
        with self.assertRaises(ProjectError):
            self.history('open', session=key)
        fresh = self.history('list')['sessions'][0]['id']
        self.assertEqual(self.history('open', session=fresh)['messages'][-1]['text'], 'new')
        for args in ({'session': str(self.other)}, {'session': fresh, 'before': True}, {'session': fresh, 'path': 'other'}):
            with self.assertRaises(ProjectError):
                self.history('open', **args)
        for name, args in [('history.list', {'path': 'other'}), ('history.enable', {'confirmed': True}),
                           ('history.open', {'session': '../other'}), ('history.write', {})]:
            self.assertIsNone(decode(json.dumps({'token': 'x', 'id': 1, 'epoch': 1, 'name': name, 'args': args}), 'x'))

    def test_malformed_missing_linked_and_named_profile(self):
        self.history('enable')
        self.electron.write_text('{"chatHistory":{},"chatHistory":{}}')
        with self.assertRaises(ProjectError):
            self.history('list')
        self.electron.unlink()
        self.assertFalse(self.history('list')['available'])
        if os.name == 'posix':
            self.electron.symlink_to(self.user / 'nonexistent')
            with self.assertRaises(ProjectError):
                self.history('list')
        with patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='work'):
            (self.user / '.devtonic/accounts/work').mkdir(parents=True)
            home.initialize()
            self.assertFalse(self.open().handle(1, 'history.list', {})['enabled'])
