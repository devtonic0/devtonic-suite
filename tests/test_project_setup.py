"""Only an explicit setup action may turn a project into a shared tracker."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from devtonic_suite import mission
from devtonic_suite.project import MISSION_FILE, PROGRESS_FILE, ProjectError
from devtonic_suite.studio import Studio, decode
from devtonic_suite.studio_chat import ChatController


class ProjectSetupTests(TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.root = home / 'sample'
        self.root.mkdir()
        self.path = self.root / MISSION_FILE
        self.backlog = self.root / PROGRESS_FILE
        self.host = Studio(ChatController(Mock()))
        self.addCleanup(self.host.close)
        self.host.choose(self.root)

    def call(self, name, **args):
        return self.host.handle(self.host.epoch, name, args)

    def preview(self):
        proposal = mission.starter() | {
            'notes': 'Python project',
            'todos': [{'id': 'a', 'text': 'Run checks', 'done': False},
                      {'id': 'b', 'text': 'Review app.py', 'done': False}],
            'features': [{'name': 'Workspace', 'desc': 'Source', 'status': 'building'}],
            'architecture': {'layers': [{'name': 'App', 'items': [{'name': 'CLI'}]}]},
            'clusterShort': {'src': 'Source'}, 'clusterInfo': {'src': 'Python modules'},
        }
        scanner = SimpleNamespace(scan_project=Mock(return_value=proposal))
        with patch.dict(sys.modules, {'devtonic_suite.project_scan': scanner}):
            view = self.call('mission.load')
            return self.call('mission.scan', revision=view['revision'])

    def test_explicit_scan_is_read_only_until_confirmed_and_carries_the_standalone_backlog(self):
        self.backlog.write_text(json.dumps({'version': 1, 'items': [{'title': 'Run checks', 'done': True}]}))
        before = self.backlog.read_bytes()
        preview = self.preview()
        self.assertFalse(self.path.exists())
        self.assertTrue(preview['changed'])
        self.assertFalse(preview['updating'])
        self.assertEqual(preview['copied'], 1)
        self.assertEqual([t['title'] for t in preview['tasks']], ['Run checks', 'Review app.py'])
        self.assertEqual(preview['layers'][0]['items'][0]['name'], 'CLI')
        self.assertIsNone(decode(json.dumps(dict(id=1, token='test', epoch=1, name='mission.applyScan',
                                                args={'preview': preview['preview'], 'path': 'elsewhere'})), 'test'))
        # Renderer changes cannot mutate or replace the host-held proposal.
        preview['tasks'].clear()
        saved = self.call('mission.applyScan', preview=preview['preview'])
        self.assertEqual(saved['source'], MISSION_FILE)
        self.assertEqual(saved['upNext'], ['Review app.py'])
        self.assertEqual(saved['tasksRevision'], self.call('progress.load')['revision'])
        self.assertEqual(self.backlog.read_bytes(), before)
        self.assertEqual(self.call('progress.load')['items'][0]['done'], True)
        self.assertEqual(json.loads(self.path.read_bytes())['clusterShort']['src'], 'Source')
        with self.assertRaises(ProjectError):
            self.call('mission.applyScan', preview=preview['preview'])

    def test_rescan_is_additive_repeated_scan_is_a_noop_and_private_fields_never_leave_the_host(self):
        current = {'notes': 'My notes', 'custom': {'data': 'hidden'}, 'clusterShort': {'src': 'My label'},
                   'todos': [{'id': 'b', 'text': 'Run checks', 'done': True, 'extra': 12}],
                   'phases': [{'name': 'Ship', 'id': 41, 'status': 'active'}],
                   'features': [{'name': 'Workspace', 'detail': 'My feature'}],
                   'architecture': {'extra': 5, 'layers': [{'name': 'App', 'items': [{'name': 'UI'}]}]}}
        self.path.write_bytes(json.dumps(current, indent=2).replace('\n', '\r\n').encode('utf-8-sig'))
        before = self.path.read_bytes()
        preview = self.preview()
        self.assertEqual(before, self.path.read_bytes())
        self.assertTrue(preview['updating'])
        self.assertEqual(preview['phases'], [])
        self.assertEqual(preview['features'], [])
        self.assertEqual(preview['tasks'], [{'title': 'Review app.py', 'done': False}])
        self.assertNotIn('hidden', str(preview))
        self.call('mission.applyScan', preview=preview['preview'])
        after = self.path.read_bytes()
        self.assertTrue(after.startswith(b'\xef\xbb\xbf{\r\n'))
        saved = json.loads(after)
        for key in ('notes', 'phases', 'features', 'custom', 'clusterShort'):
            self.assertEqual(saved[key], current[key])
        self.assertEqual(saved['todos'][0], current['todos'][0])
        self.assertNotEqual(saved['todos'][1]['id'], 'b')
        self.assertEqual(saved['architecture']['extra'], 5)
        self.assertEqual(saved['architecture']['layers'][0]['items'], [{'name': 'UI'}, {'name': 'CLI'}])
        self.assertFalse(self.preview()['changed'])
        self.assertEqual(after, self.path.read_bytes())

    def test_preview_is_scoped_to_the_exact_config_backlog_folder_and_review_state(self):
        first = self.preview()
        second = self.preview()
        with self.assertRaises(ProjectError):
            self.call('mission.applyScan', preview=first['preview'])
        self.backlog.write_text('{"version":1,"items":[]}')
        with self.assertRaises(ProjectError):
            self.call('mission.applyScan', preview=second['preview'])
        self.assertFalse(self.path.exists())
        another = self.preview()
        self.path.write_text('{}')
        with self.assertRaises(ProjectError):
            self.call('mission.applyScan', preview=another['preview'])
        preview = self.preview()
        self.path.write_text('{"extra":1}')
        with self.assertRaises(ProjectError):
            self.call('mission.applyScan', preview=preview['preview'])
        preview = self.preview()
        with patch.object(self.host.review, 'state', return_value={'locked': True}):
            with self.assertRaisesRegex(ProjectError, 'review'):
                self.call('mission.applyScan', preview=preview['preview'])
        self.host.choose(self.root)
        with self.assertRaises(ProjectError):
            self.call('mission.applyScan', preview=preview['preview'])
        self.assertEqual(json.loads(self.path.read_bytes()), {'extra': 1})

    def test_scan_never_shadows_an_existing_or_newly_arrived_legacy_config(self):
        preview = self.preview()
        old = self.root / '.hermes' / 'mission.json'
        old.parent.mkdir()
        old.write_text('{"notes":"Legacy"}')
        with self.assertRaises(ProjectError):
            self.call('mission.applyScan', preview=preview['preview'])
        with self.assertRaisesRegex(ProjectError, 'legacy'):
            self.preview()
        self.assertFalse(self.path.exists())
        self.assertEqual(json.loads(old.read_bytes())['notes'], 'Legacy')

    def test_real_scan_and_rescan_feed_the_same_tracker_across_reopen(self):
        (self.root / 'main.py').write_text('print(1)\n')
        readme = self.root / 'README.md'
        readme.write_text('# Example\n- [x] Scaffold project\n- [ ] Add login\n')
        proposal = self.call('mission.scan', revision=self.call('mission.load')['revision'])
        self.assertFalse(self.path.exists())
        saved = self.call('mission.applyScan', preview=proposal['preview'])
        self.assertEqual((saved['done'], saved['count'], saved['upNext']), (1, 2, ['Add login']))
        self.assertTrue(saved['features'] and saved['phases'])
        old = json.loads(self.path.read_bytes())['todos']
        readme.write_text('# Example\n- [ ] Scaffold project\n- [ ] Add login\n- [ ] Test login\n')
        more = self.call('mission.scan', revision=saved['revision'])
        self.assertEqual(more['tasks'], [{'title': 'Test login', 'done': False}])
        self.call('mission.applyScan', preview=more['preview'])
        self.host.choose(self.root)
        self.assertEqual(json.loads(self.path.read_bytes())['todos'][:2], old)
        self.assertEqual(self.call('mission.load')['upNext'], ['Add login', 'Test login'])
        self.assertEqual(self.call('progress.load')['items'][-1]['title'], 'Test login')

    def test_tracker_file_changes_notify_open_panes_without_chat_completion_or_focus_change(self):
        with patch('devtonic_suite.mission.monotonic', return_value=mission.monotonic() + 2) as clock:
            self.host.tick()
            version = self.host.state()['trackerVersion']
            for text in ('{}', '{"todos":[{"text":"One"}]}', None):
                if text is None:
                    self.path.unlink()
                else:
                    self.path.write_text(text)
                clock.return_value += 2
                self.assertTrue(self.host.tick())
                self.assertGreater(self.host.state()['trackerVersion'], version)
                version = self.host.state()['trackerVersion']
                clock.return_value += 2
                self.assertFalse(self.host.tick())

    def test_shared_setup_starts_with_editable_phases_and_an_electron_document(self):
        view = self.call('mission.load')
        self.assertFalse(self.path.exists())
        self.call('mission.create', revision=view['revision'])
        saved = json.loads(self.path.read_bytes())
        self.assertEqual([p['name'] for p in saved['phases']], ['Plan', 'Build', 'Verify', 'Ship'])
        self.assertEqual([p['status'] for p in saved['phases']], ['active', 'pending', 'pending', 'pending'])
        self.assertEqual(len({p['id'] for p in saved['phases']}), 4)
        self.assertEqual(saved['architecture'], {'layers': []})
        self.assertEqual(saved['features'], [])
        self.assertEqual(saved['todos'], [])
        self.assertEqual(self.call('progress.load')['source'], MISSION_FILE)
        self.assertFalse(self.backlog.exists())

    def test_first_desktop_progress_save_can_create_the_shared_config_without_a_second_backlog(self):
        progress = self.call('progress.load')
        rows = [{'title': 'Check the release', 'done': False}, {'title': 'Check the release', 'done': True}]
        args = dict(revision=progress['revision'], items=rows, createShared=True)
        with self.assertRaises(ProjectError):
            self.call('progress.save', **(args | {'createShared': 1}))
        with self.assertRaises(ProjectError):
            self.call('progress.save', **(args | {'items': [{'title': 'x', 'done': 1}]}))
        self.assertFalse(self.path.exists())
        saved = self.call('progress.save', **args)
        self.assertEqual(saved['source'], MISSION_FILE)
        self.assertEqual(len({row['id'] for row in json.loads(self.path.read_bytes())['todos']}), 2)
        self.assertFalse(self.backlog.exists())
        saved['items'][0]['done'] = True
        self.call('progress.save', items=saved['items'], revision=saved['revision'])
        self.host.choose(self.root)
        self.assertEqual(self.call('mission.load')['done'], 2)
        self.assertEqual(self.call('progress.load')['items'], saved['items'])

    def test_first_save_cannot_silently_migrate_or_replace_an_arriving_file(self):
        progress = self.call('progress.load')
        args = dict(revision=progress['revision'], items=[{'title': 'Task', 'done': True}], createShared=True)
        for name in (PROGRESS_FILE, '.hermes/mission.json', MISSION_FILE):
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_text('{}')
            with self.assertRaises(ProjectError):
                self.call('progress.save', **args)
            self.assertEqual(path.read_text(), '{}')
            path.unlink()
            self.assertFalse(self.path.exists())

    def test_first_save_destination_is_bound_to_the_loaded_progress_snapshot(self):
        fresh = self.call('progress.load')
        self.assertTrue(fresh['createShared'])
        old = self.root / '.hermes' / 'mission.json'
        old.parent.mkdir()
        old.write_text('{}')
        items = [{'title': 'Keep draft', 'done': False}]
        self.call('mission.load')
        for flags in ({'createShared': True}, {}):
            with self.assertRaisesRegex(ProjectError, 'changed'):
                self.call('progress.save', revision=fresh['revision'], items=items, **flags)
        legacy = self.call('progress.load')
        self.assertFalse(legacy['createShared'])
        old.unlink()
        with self.assertRaisesRegex(ProjectError, 'changed'):
            self.call('progress.save', revision=legacy['revision'], items=items)
        self.assertFalse(self.backlog.exists() or self.path.exists())

    def test_first_publication_rechecks_copied_sources_after_staging(self):
        old = self.root / '.hermes' / 'mission.json'
        old.parent.mkdir()
        changed = '{"version":1,"items":[{"title":"New work","done":false}]}'
        rows = [{'title': 'Draft', 'done': False}]
        for action, source, content in [('progress.save', old, '{}'), ('progress.save', self.backlog, changed),
                                        ('mission.applyScan', self.backlog, changed), ('mission.applyScan', old, '{}'),
                                        ('mission.create', self.backlog, changed), ('mission.create', old, '{"notes":"New"}')]:
            with self.subTest(action=action, source=source.name):
                if action == 'progress.save':
                    args = dict(revision=self.call('progress.load')['revision'], createShared=True, items=rows)
                else:
                    if source == self.backlog:
                        source.write_text('{"version":1,"items":[]}')
                    elif action == 'mission.create':
                        source.write_text('{"notes":"Old"}')
                    args = (dict(preview=self.preview()['preview']) if action == 'mission.applyScan'
                            else dict(revision=self.call('mission.load')['revision']))
                with patch('os.fsync', side_effect=lambda _: source.write_text(content)):
                    with self.assertRaisesRegex(ProjectError, 'changed'):
                        self.call(action, **args)
                self.assertFalse(self.path.exists())
                self.assertEqual(source.read_text(), content)
                source.unlink()

    def test_implicit_suite_backlog_save_cannot_publish_under_an_arriving_shared_config(self):
        before = '{"version":1,"items":[]}'
        self.backlog.write_text(before)
        revision = self.call('progress.load')['revision']
        with patch('os.fsync', side_effect=lambda _: self.path.write_text('{}')):
            with self.assertRaisesRegex(ProjectError, 'appeared'):
                self.call('progress.save', revision=revision, items=[{'title': 'Later', 'done': False}])
        self.assertEqual(self.backlog.read_text(), before)

    def test_stopping_an_approved_tracker_edit_leaves_the_original_bytes(self):
        self.path.write_bytes(b'{"todos": []}\n')
        project = self.host.project.for_tools()
        original = project.read_mission()
        stop = Event()
        stop.set()
        with self.assertRaisesRegex(ProjectError, 'stopped'):
            project.save_mission(original, '{"notes": "replaced"}', stopped=stop)
        self.assertEqual(self.path.read_bytes(), b'{"todos": []}\n')

    def test_a_reviewed_tracker_edit_cannot_fall_back_to_the_local_metadata_policy(self):
        self.path.write_bytes(b'{}')
        project = self.host.project.for_tools()
        with patch('devtonic_suite.project.review_writes_supported', return_value=False):
            with self.assertRaisesRegex(ProjectError, 'verify file permissions'):
                project.save_mission(project.read_mission(), '{"todos": []}', reviewed=True)
        self.assertEqual(self.path.read_bytes(), b'{}')
