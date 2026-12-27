"""Tests for the narrow native/renderer boundary. No wx import or live profile needed."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import os

from devtonic_suite.project import ProjectError
from devtonic_suite.studio import Studio, decode, local_page, public_error


class BridgeTests(unittest.TestCase):
    def request(self, **changes):
        body = dict(token='window', id=7, epoch=3, name='files.list', args={'path': ''})
        return json.dumps({**body, **changes})

    def test_only_installed_document(self):
        entry = Path.cwd().resolve() / 'a folder' / 'index.html'
        self.assertTrue(local_page(entry.as_uri(), entry))
        for url in ('', 'about:blank', 'data:text/html,x', 'file://other/index.html',
                    'https://example.invalid/', entry.as_uri() + '?next=foo', entry.as_uri() + '#x',
                    entry.with_name('other.html').as_uri(), entry.as_uri() + '/../../index.html'):
            with self.subTest(url=url):
                self.assertFalse(local_page(url, entry))

    def test_message_schema_and_capability(self):
        self.assertEqual(decode(self.request(), 'window').args, {'path': ''})
        for raw in ('', '[]', '[' * 2000, self.request(token='wrong'), self.request(token='ü'),
                    self.request(id=True), self.request(id=-1), self.request(id=2**60),
                    self.request(epoch=False), self.request(name='shell'), self.request(name='choose'),
                    self.request(name='files.__dict__'), self.request(args='foo'), self.request(extra=True),
                    self.request(args={'value': float('nan')}), self.request(args={'text': 'x' * 8_000_000})):
            self.assertIsNone(decode(raw, 'window'))
        self.assertIsNone(decode(self.request(), ''))

    def test_unexpected_exceptions_never_go_to_renderer(self):
        self.assertNotIn('private', public_error(RuntimeError('private')))
        self.assertEqual(public_error(ProjectError('Choose a folder.')), 'Choose a folder.')


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.chat = Mock(blocked=False, review_result=None, active=1, turn=0, project=None)
        self.chat.state.return_value = {'id': 1, 'busy': False, 'pending': []}
        self.review = Mock()
        self.review.state.return_value = {'locked': False}
        self.studio = Studio(self.chat, agent='a' * 40)
        self.studio.review = self.review

    def test_late_action_cannot_write_to_new_project(self):
        epoch = self.studio.epoch
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, 'home', return_value=Path(tmp).resolve()):
            self.enterContext(patch.dict(os.environ, HERMES_HOME=str(Path(tmp) / 'profile')))
            root = Path(tmp).resolve() / 'source'
            root.mkdir()
            self.studio.choose(root)
            self.studio.review = self.review
            self.assertNotIn(tmp, json.dumps(self.studio.state()))
            self.assertEqual(self.studio.state()['project'], 'source')
            self.studio.files = Mock()
            with self.assertRaises(ProjectError):
                self.studio.handle(epoch, 'files.save', {})
            self.studio.files.handle.assert_not_called()

    def test_queued_turn_blocks_switch(self):
        self.chat.blocked = True
        with self.assertRaises(ProjectError):
            self.studio.choose(None)
        self.chat.reset_project.assert_not_called()

    def test_only_native_host_can_choose_root(self):
        for name in ('project.pick', 'project.choose', 'shell.exec', 'files.__dict__'):
            with self.assertRaises(ProjectError):
                self.studio.handle(self.studio.epoch, name, {'path': '/'})

    def test_review_lock_stops_new_turns_but_not_stop(self):
        self.review.state.return_value = {'locked': True}
        with self.assertRaises(ProjectError):
            self.studio.handle(self.studio.epoch, 'chat.new', {})
        with self.assertRaises(ProjectError):
            self.studio.handle(self.studio.epoch, 'files.save', {})
        self.studio.handle(self.studio.epoch, 'chat.stop', {'id': 1})
        self.chat.handle.assert_called_once_with('chat.stop', {'id': 1})

    def test_review_result_consumed_once(self):
        self.chat.review_result = (8, 'result')
        self.chat.tick.return_value = True
        self.assertTrue(self.studio.tick())
        self.studio.tick()
        self.review.receive.assert_called_once_with(self.chat, 8, 'result')
