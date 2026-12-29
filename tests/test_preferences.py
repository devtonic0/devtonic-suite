"""A Suite preference is neither an arbitrary Agent config key nor a file path."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, preferences
from devtonic_suite.project import ProjectError
from devtonic_suite.setup import Setup
from devtonic_suite.studio import Studio, decode
from devtonic_suite.studio_chat import ChatController


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.folder = home.initialize()
        self.path = self.folder / 'studio.json'
        self.project = user / 'work'
        self.project.mkdir()
        self.store = preferences.Preferences()

    def test_profile_local_roundtrip_without_altering_default_route_or_credentials(self):
        before = home.revision()
        data = self.store.read()
        self.assertFalse(self.path.exists())
        self.assertFalse(data['routes'])
        self.assertEqual(data['values']['agent.tool_use_enforcement'], 'auto')
        data['values'].update({'display.personality': 'Brief', 'agent.max_turns': 4,
                               'display.show_cost': True, 'terminal.backend': 'docker'})
        data['personas']['Brief'] = 'Give short, plain answers.'
        data['routes']['openai-codex'] = {'enabled': True, 'top': 'my-pro'}
        self.store.save(data)
        again = preferences.Preferences().read()
        for key in ('values', 'routes', 'personas'):
            self.assertEqual(again[key], data[key])
        self.assertEqual(home.revision(), before)
        self.assertNotIn('plain answers', json.dumps(self.store.state()))
        self.assertNotIn('terminal.backend', self.store.runtime())
        self.assertIn('plain answers', self.store.runtime()['instructions'])
        if os.name == 'posix':
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ProjectError):
            self.store.save(data)
        with patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='other'):
            (self.folder / 'accounts' / 'other').mkdir(parents=True)
            home.initialize()
            self.assertNotIn('Brief', preferences.Preferences().read()['personas'])

    def test_exact_utf8_limit_and_one_final_lf_even_with_windows_newlines(self):
        temporary = tempfile.NamedTemporaryFile

        def windows_text_file(*args, **kwargs):
            if kwargs.get('newline') is None:
                kwargs['newline'] = '\r\n'
            return temporary(*args, **kwargs)

        data = self.store.read()
        data['personas']['Brief'] = 'Résumé\nTwo lines.'
        content = {k: v for k, v in data.items() if k != 'revision'}
        expected = (json.dumps(content, indent=2) + '\n').encode('utf-8')
        with patch.object(preferences, '_LIMIT', len(expected) - 1), self.assertRaises(ProjectError):
            self.store.save(data)
        self.assertFalse(self.path.exists())
        with patch.object(preferences, '_LIMIT', len(expected)), \
                patch.object(tempfile, 'NamedTemporaryFile', windows_text_file):
            self.store.save(data)
        self.assertEqual(self.path.read_bytes(), expected)
        self.assertEqual(preferences.Preferences().read()['personas'], data['personas'])

    def test_save_rejects_inexact_readback_even_if_json_matches(self):
        for prefix, suffix in ((b'', b''), (b'', b'\n\n'), (b'', b'\r\n'), (b'\xef\xbb\xbf', b'\n')):
            with self.subTest(prefix=prefix, suffix=suffix):
                def altered(path, text):
                    path.write_bytes(prefix + text.encode('utf-8') + suffix)

                store = preferences.Preferences()
                data = store.read()
                with patch.object(home, '_write', altered), self.assertRaises(ProjectError):
                    store.save(data)
                self.assertEqual(store.revision, data['revision'])

    @unittest.skipUnless(os.name == 'posix', 'Needs a POSIX directory lock')
    def test_busy_profile_directory_rejects_save_before_revalidation_or_write(self):
        import fcntl

        data = self.store.read()
        fd = os.open(self.folder, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with patch.object(self.store, 'check', side_effect=AssertionError), self.assertRaises(ProjectError):
            self.store.save(data)
        self.assertFalse(self.path.exists())

    def test_windows_lock_is_stable_nonblocking_and_refuses_a_hardlink(self):
        data = self.store.read()
        lock = self.folder / 'studio.lock'
        runtime = Mock(LK_NBLCK=2)
        runtime.locking.side_effect = OSError('private diagnostic')
        with patch('os.name', 'nt'), patch.dict('sys.modules', msvcrt=runtime), \
                patch.object(home, '_write', side_effect=AssertionError):
            with self.assertRaises(ProjectError) as busy:
                self.store.save(data)
            self.assertNotIn('private diagnostic', str(busy.exception))
            self.assertEqual(runtime.locking.call_args.args[1:], (runtime.LK_NBLCK, 1))
            self.assertEqual(lock.read_bytes(), b'')
            (self.folder / 'alias').hardlink_to(lock)
            with self.assertRaises(ProjectError):
                self.store.save(data)
            runtime.locking.assert_called_once()
        self.assertFalse(self.path.exists())

    def test_other_window_cannot_save_during_first_creation_replacement_or_readback(self):
        read, replace = preferences.profile._read, os.replace

        def compete(phase):
            # A fresh window sees the new inode during read-back, not a stale revision.
            with patch('os.replace', replace), patch.object(preferences.profile, '_read', read):
                other = preferences.Preferences()
                update = other.read()
                update['values']['agent.max_turns'] = 99
                with self.assertRaises(ProjectError) as conflict:
                    other.save(update)
                self.assertNotIn(str(self.folder), str(conflict.exception))
                attempts.append(phase)

        def publish(*args, **kwargs):
            compete('publish')
            replace(*args, **kwargs)

        def verify(path, limit):
            if path == self.path and attempts == ['publish']:
                compete('readback')
            return read(path, limit)

        for turns in (5, 6):
            with self.subTest(turns=turns):
                attempts = []
                store = preferences.Preferences()
                data = store.read()
                data['values']['agent.max_turns'] = turns
                with patch('os.replace', publish), patch.object(preferences.profile, '_read', verify):
                    store.save(data)
                self.assertEqual(attempts, ['publish', 'readback'])
                self.assertEqual(preferences.Preferences().read()['values']['agent.max_turns'], turns)

    def test_narrow_schema_rejects_unknown_settings_secret_pastes_and_dangerous_routes(self):
        for group, key, value in [('values', 'plugins', True), ('values', 'agent.max_turns', True),
                                  ('values', 'agent.reasoning_effort', 'something'),
                                  ('values', 'compression.threshold', 1.2), ('values', 'display.streaming', 1),
                                  ('values', 'display.personality', 'unknown'), ('personas', '..', 'test'),
                                  ('personas', 'Notes', 'password=secret'), ('personas', 'Notes', 'a' * 4097),
                                  ('routes', 'custom', {'enabled': True, 'mid': 'foo:cloud'}),
                                  ('routes', 'openrouter', {'enabled': True, 'mid': 'vendor/foo:online'}),
                                  ('routes', 'a', {'enabled': True, 'top': 'https://not-a-model'}),
                                  ('routes', 'a', {'enabled': True}), ('routes', 'a', {'enabled': 1, 'mid': 'b'}),
                                  ('routes', 'a', {'enabled': True, 'url': 'abc'}),
                                  ('routes', 'a', {'enabled': True, 'cheap': 'auto'})]:
            with self.subTest(group=group, key=key), self.assertRaises(ProjectError):
                data = self.store.read()
                data[group][key] = value
                self.store.save(data)
        self.assertFalse(self.path.exists())

    def test_stale_window_invalid_and_linked_files_fail_closed(self):
        other = preferences.Preferences()
        self.store.save(self.store.read())
        with self.assertRaises(ProjectError):
            other.save(other.read())
        self.path.write_text('{"values":{"password":"private"}}')
        self.assertNotIn('private', repr(preferences.Preferences().state()))
        with self.assertRaises(ProjectError):
            preferences.Preferences().read()
        if os.name == 'posix':
            self.path.unlink()
            target = self.folder / 'other'
            target.write_text('unrelated')
            self.path.symlink_to(target)
            with self.assertRaises(ProjectError):
                preferences.Preferences().save(self.store.read())
            self.assertEqual(target.read_text(), 'unrelated')

    def test_bridge_config_actions_scoped_to_epoch_revision_and_idle_chat(self):
        setup = Setup(Mock(), Mock(), Mock())
        studio = Studio(ChatController(Mock()), setup=setup)
        studio.choose(self.project)
        self.addCleanup(studio.chat.close)
        data = studio.handle(studio.epoch, 'config.read', {})
        def request(action, args):
            return decode(json.dumps(dict(token='test', id=3, name=action, args=args, epoch=studio.epoch)), 'test')
        self.assertIsNotNone(request('config.read', {}))
        self.assertIsNone(request('config.read', {'path': 'other'}))
        self.assertIsNone(request('config.save', {**data, 'extra': True}))
        self.assertIsNotNone(request('config.save', data))
        self.assertIsNotNone(request('ui.scale', {'percent': 115}))
        for p in (True, 0, 1000, '100', 102):
            self.assertIsNone(request('ui.scale', {'percent': p}))
        data['values']['display.show_cost'] = True
        with self.assertRaises(ProjectError):
            studio.handle(0, 'config.save', data)
        with patch.object(studio.chat.workspace, 'busy', True), self.assertRaises(ProjectError):
            studio.handle(studio.epoch, 'config.save', data)
        self.assertFalse(self.path.exists())
        version = studio.chat.state()['version']
        studio.handle(studio.epoch, 'config.save', data)
        self.assertTrue(studio.state()['config']['display.show_cost'])
        self.assertGreater(studio.chat.state()['version'], version)
        self.assertTrue(self.path.is_file())
