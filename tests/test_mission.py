"""Shared Electron project documents must survive edits from either desktop."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from devtonic_suite.project import ProjectError, PROGRESS_FILE
from devtonic_suite.studio import Studio, decode
from devtonic_suite.studio_chat import ChatController


class MissionTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.root = self.home / 'project'
        self.root.mkdir()
        self.path = self.root / 'devtonic.config.json'
        self.old = self.root / PROGRESS_FILE
        self.data = {
            'notes': '# Plan\nHello', 'extra': {'internal': 'not in renderer'},
            'todos': [{'text': 'same', 'id': 'old', 'done': False},
                      {'text': 'same', 'id': 42, 'done': False, 'tag': 'internal-only'}],
            'phases': [{'name': 'Build', 'status': 'active', 'id': 'build', 'meta': 123}],
            'architecture': {'layers': [{'name': 'App', 'items': [{'name': 'Web', 'purpose': 'UI',
                               'color': '#abcdef', 'refs': [{'file': 'ui/App.jsx', 'line': 21}]}]}]},
            'features': [{'name': 'Chat', 'status': 'live', 'stack': ['JS'], 'desc': 'Talk',
                          'flow': [{'title': 'Send', 'file': 'chat.py'}], 'refs': [{'file': '../.env'}]}],
        }
        self.write()
        self.host = Studio(ChatController(Mock()))
        self.addCleanup(self.host.chat.close)
        self.host.choose(self.root)

    def write(self):
        self.path.write_bytes(json.dumps(self.data, indent=2).replace('\n', '\r\n').encode('utf-8-sig'))

    def call(self, name, **args):
        return self.host.handle(self.host.epoch, name, args)

    def test_project_document_is_not_a_general_file_or_a_chat_attachment(self):
        for name in ['devtonic.config.json', '.hermes/mission.json']:
            with self.assertRaises(ProjectError):
                self.call('files.open', path=name)
        before = self.path.read_bytes()
        view = self.call('mission.load')
        self.assertEqual(view['source'], 'devtonic.config.json')
        self.assertEqual(view['notes'], '# Plan\nHello')
        self.assertEqual(view['phases'][0]['status'], 'active')
        self.assertEqual(view['layers'][0]['items'][0]['refs'][0]['line'], 21)
        self.assertEqual(view['features'][0]['flow'][0]['file'], 'chat.py')
        self.assertEqual(view['features'][0]['stack'], ['JS'])
        for secret in ('not in renderer', 'internal-only', '../.env', str(self.root)):
            self.assertNotIn(secret, json.dumps(view))
        self.assertNotIn('Hello', json.dumps(self.host.state()))
        self.assertEqual(before, self.path.read_bytes())

    def test_progress_targets_shared_file_preserves_ids_metadata_order_and_separate_suite_backlog(self):
        self.old.write_text(json.dumps({'version': 1, 'items': [{'title': 'Suite', 'done': False}]}))
        old = self.old.read_bytes()
        first = self.call('progress.load')
        self.assertEqual(first['source'], self.path.name)
        self.assertTrue(first['hasSuite'])
        self.assertEqual([item['title'] for item in first['items']], ['same', 'same'])
        self.assertNotIn('internal-only', str(first))
        keep = first['items'][1] | {'done': True, 'title': 'renamed'}
        self.call('progress.save', revision=first['revision'], items=[keep, {'title': 'third', 'done': False}])
        saved = json.loads(self.path.read_bytes())
        self.assertEqual(saved['todos'][0], dict(text='renamed', done=True, tag='internal-only', id=42))
        self.assertTrue(saved['todos'][1]['id'])
        self.assertEqual(saved | {'todos': []}, self.data | {'todos': []})
        self.assertTrue(self.path.read_bytes().startswith(b'\xef\xbb\xbf{\r\n'))
        self.assertEqual(old, self.old.read_bytes())
        self.assertEqual(self.call('progress.load', source='suite')['items'][0]['title'], 'Suite')

    def test_notes_phases_and_tasks_merge_unrelated_edits_but_detect_same_section_conflicts(self):
        start = self.call('mission.load')
        tasks = self.call('progress.load')
        self.call('mission.notes', revision=start['notesRevision'], notes='Updated notes')
        self.call('mission.phases', revision=start['phasesRevision'], phases=[
            start['phases'][0] | {'status': 'done'}, {'name': 'Ship', 'status': 'active'}])
        rows = tasks['items']
        rows[1]['done'] = True
        latest = self.call('progress.save', revision=tasks['revision'], items=rows)
        data = json.loads(self.path.read_bytes())
        self.assertEqual(data['notes'], 'Updated notes')
        self.assertEqual(data['phases'][0], self.data['phases'][0] | {'status': 'done'})
        self.assertTrue(data['phases'][1]['id'])
        self.assertTrue(data['todos'][1]['done'])
        view = self.call('mission.load')
        self.data['notes'] = 'newer'
        self.write()
        for action, args in [('mission.notes', dict(notes='stale', revision=view['notesRevision'])),
                             ('mission.phases', dict(phases=[], revision=view['phasesRevision'])),
                             ('progress.save', dict(items=rows, revision=latest['revision']))]:
            with self.assertRaisesRegex(ProjectError, 'changed'):
                self.call(action, **args)
        self.assertEqual(json.loads(self.path.read_bytes()), self.data)

    def test_no_confused_scope_or_injected_fields(self):
        view = self.call('mission.load')
        old = self.path.read_bytes()
        for row in ({'name': 'x', 'status': 'done', 'path': '../'}, {'name': 'x', 'status': 'bogus'},
                    {'name': 'x', 'status': 'active', 'index': True}):
            with self.assertRaises(ProjectError):
                self.call('mission.phases', revision=view['phasesRevision'], phases=[row])
        for args in ({'notes': 'password=secret'}, {'notes': 'ok', 'path': 'other'}):
            with self.assertRaises(ProjectError):
                self.call('mission.notes', revision=view['notesRevision'], **args)
        with patch.object(self.host.review, 'state', return_value={'locked': True}), self.assertRaises(ProjectError):
            self.call('mission.notes', revision=view['notesRevision'], notes='late')
        epoch = self.host.epoch
        self.host.choose(self.root)
        with self.assertRaises(ProjectError):
            self.host.handle(epoch, 'mission.notes', {'revision': view['notesRevision'], 'notes': 'late'})
        self.assertEqual(old, self.path.read_bytes())
        for args in ({}, {'path': 'other'}):
            raw = json.dumps(dict(id=2, token='view', epoch=epoch, name='mission.load', args=args))
            self.assertEqual(decode(raw, 'view') is not None, not args)

    def test_auto_backlog_cannot_overwrite_a_config_created_during_an_edit(self):
        self.path.unlink()
        loaded = self.call('progress.load')
        self.write()
        with self.assertRaisesRegex(ProjectError, 'appeared'):
            self.call('progress.save', revision=loaded['revision'], items=[])
        self.assertFalse(self.old.exists())
        self.assertEqual(self.call('progress.load')['source'], 'devtonic.config.json')

    def test_bad_or_linked_config_never_silently_creates_another_file(self):
        for text in ('[]', '{', '{"todos":[],"todos":[]}', '{"todos":[{"text":"password=bad"}]}',
                     '{"todos":[{"text":"bad","done":1}]}'):
            self.path.write_text(text)
            with self.assertRaises(ProjectError):
                self.call('progress.load')
            self.assertFalse(self.old.exists())
        if os.name == 'posix':
            self.path.unlink()
            self.path.symlink_to(self.home / 'missing')
            with self.assertRaises(ProjectError):
                self.call('mission.load')

    def test_legacy_is_copied_only_on_explicit_migration_and_new_config_wins(self):
        legacy = self.root / '.hermes' / 'mission.json'
        legacy.parent.mkdir()
        self.path.rename(legacy)
        before = legacy.read_bytes()
        view = self.call('mission.load')
        self.assertEqual(view['source'], '.hermes/mission.json')
        self.assertFalse(self.path.exists())
        self.call('mission.create', revision=view['revision'])
        self.assertEqual(json.loads(self.path.read_bytes()), self.data)
        self.assertEqual(legacy.read_bytes(), before)
        self.assertEqual(self.call('mission.load')['source'], self.path.name)
        with self.assertRaises(ProjectError):
            self.call('mission.create', revision=view['revision'])

    def test_new_shared_file_starts_with_saved_tasks_and_preserves_old_file(self):
        self.path.unlink()
        self.old.write_text('{"version":1,"items":[{"title":"Suite","done":true}]}')
        before = self.old.read_bytes()
        start = self.call('mission.load')
        self.assertFalse(start['source'])
        self.call('mission.create', revision=start['revision'])
        self.assertEqual(json.loads(self.path.read_bytes())['todos'][0]['text'], 'Suite')
        self.assertEqual(before, self.old.read_bytes())
