"""Profile isolation must hold before loading any part of the embedded Agent."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtonic_suite import home, profile
from devtonic_suite.project import ProjectError
from devtonic_suite.runtime import route_defaults
from devtonic_suite.usage import usage_path


class HomeTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.user / '.devtonic'
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        self.enterContext(patch.dict(os.environ, {
            'HERMES_HOME': str(self.user / 'other'), 'HERMES_DATA_DIR_SUFFIX': '-old',
            'CODEX_HOME': str(self.user / 'cli'), 'HERMES_IGNORE_USER_CONFIG': '1',
            'HERMES_SESSION_ID': 'other', 'OPENAI_API_KEY': 'not-a-key',
            'ANTHROPIC_AUTH_TOKEN': 'not-a-key', 'FOO_CUSTOM_SECRET': 'not-a-key',
            'OPENAI_BASE_URL': 'https://example.invalid/', 'DISPLAY': ':99',
        }, clear=True))

    def test_first_launch_has_no_external_credentials_even_with_inherited_environment(self):
        self.assertEqual(home.initialize(), self.root)
        self.assertEqual(Path(os.environ['HERMES_HOME']), self.root)
        self.assertEqual(os.environ['DISPLAY'], ':99')
        self.assertEqual(os.environ['HERMES_DISABLE_LAZY_INSTALLS'], '1')
        for name in ('HERMES_DATA_DIR_SUFFIX', 'HERMES_IGNORE_USER_CONFIG', 'HERMES_SESSION_ID',
                     'OPENAI_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CODEX_HOME', 'FOO_CUSTOM_SECRET',
                     'OPENAI_BASE_URL'):
            self.assertNotIn(name, os.environ)
        self.assertEqual(profile.config_path(), self.root / 'config.yaml')
        self.assertEqual(usage_path(), self.root / 'usage.db')
        data = json.loads(profile.config_path().read_text())
        self.assertIs(data['auth']['adopt_external_logins'], False)
        self.assertFalse(data.get('model'))
        self.assertEqual(route_defaults(), ('', ''))
        self.assertEqual(list(self.user.iterdir()), [self.root])
        if os.name == 'posix':
            self.assertEqual(self.root.stat().st_mode & 0o077, 0)
            self.assertEqual(profile.config_path().stat().st_mode & 0o077, 0)

    def test_new_windows_are_separate_agent_roots_and_persist_only_on_success(self):
        home.initialize()
        home.save('custom', 'demo', 'http://127.0.0.1:11434/v1')
        self.assertEqual(home.profiles(), ['default'])
        with self.assertRaises(ProjectError):
            home.open_profile('missing', False, self.fail)
        with self.assertRaises(ProjectError):
            home.open_profile('draft', True, lambda _: False)
        self.assertFalse((self.root / 'active').exists())
        started = []
        home.open_profile('work-2', True, lambda name: not started.append(name))
        self.assertEqual(started, ['work-2'])
        self.assertEqual(home.active_home(), self.root)
        self.assertIn('work-2', home.profiles())
        with self.assertRaises(ProjectError):
            home.open_profile('work-2', True, self.fail)
        os.environ.pop('DEVTONIC_SUITE_PROFILE')
        self.assertEqual(home.initialize(), self.root / 'accounts/work-2')
        self.assertEqual(home.settings(), (False, '', '', ''))
        self.assertEqual(usage_path(), self.root / 'accounts/work-2/usage.db')
        self.assertEqual(route_defaults(), ('', ''))
        home.save()
        home.open_profile('default', False, lambda _: True)
        os.environ.pop('DEVTONIC_SUITE_PROFILE')
        home.initialize()
        self.assertEqual(home.settings(), (True, 'custom', 'demo', 'http://127.0.0.1:11434/v1'))
        self.assertEqual(route_defaults(), ('custom', 'demo'))
        home.save('openai', 'example', '')
        self.assertNotIn('base_url', json.loads(profile.config_path().read_text())['model'])
        self.assertEqual(home.settings()[3], 'http://127.0.0.1:11434/v1')
        self.assertEqual(json.loads(profile.config_path().read_text())['providers'],
                         {'suite-local': {'base_url': 'http://127.0.0.1:11434/v1'}})
        self.assertIs(json.loads(profile.config_path().read_text())['auth']['adopt_external_logins'], False)

    def test_rejects_non_local_endpoints_and_invalid_names(self):
        home.initialize()
        for endpoint in ('http://localhost:1234/v1', 'http://[::1]:8080/v1', 'http://127.0.0.1:1/v1'):
            home.save('custom', 'demo', endpoint)
        for endpoint in ('', 'http://localhost/v1', 'http://127.0.0.1:99999/v1', 'http://[::1]:0/v1',
                         'http://localhost:42@other/v1', 'http://localhost:80/v1?test', 'http://example.com:80/v1'):
            with self.assertRaises(ProjectError):
                home.save('custom', 'demo', endpoint)
        for value in (None, '', 'Default', 'default', '../other', 'other/foo', 'other\\foo', 'a' * 33,
                      'con', 'lpt1', 'com5', 'prn', 'aux', 'nul', '.hidden', '123'):
            with self.assertRaises(ProjectError):
                home.open_profile(value, True, self.fail)
        with self.assertRaises(ProjectError):
            home.save('openai', 'demo', 'http://localhost:1234/v1')
        with self.assertRaises(ProjectError):
            home.save('openai', 'sk-' + 'x' * 40, '')

    def test_missing_named_profile_and_unsafe_configuration_fail_closed(self):
        home.initialize()
        with patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='not-here'), self.assertRaises(ProjectError):
            home.initialize()
        for data in ('{', '{"auth":{"adopt_external_logins":true}}', '{}',
                     '{"auth":{"adopt_external_logins":false},"model":{"base_url":"http://other"}}'):
            profile.config_path().write_text(data)
            with self.assertRaises(ProjectError):
                home.initialize()
            self.assertEqual(profile.config_path().read_text(), data)

    def test_runtime_does_not_load_external_plugins_or_managed_overrides(self):
        home.initialize()
        home.check_runtime()
        with patch.object(home, '_MANAGED', self.user), self.assertRaises(ProjectError):
            home.check_runtime()
        (self.root / 'plugins').mkdir()
        with self.assertRaises(ProjectError):
            home.check_runtime()

    def test_profile_child_must_signal_startup_inside_the_private_root(self):
        home.initialize()
        with home.startup_signal() as (name, ready):
            self.assertFalse(ready())
            os.environ['DEVTONIC_SUITE_WINDOW'] = name
            home.initialize()
            home.notify_started()
            self.assertTrue(ready())
            self.assertNotIn('DEVTONIC_SUITE_WINDOW', os.environ)
        self.assertFalse(ready())

    def test_profile_and_credential_store_links_are_not_followed(self):
        target = self.user / 'unrelated'
        target.mkdir()
        try:
            self.root.symlink_to(target, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')
        with self.assertRaises(ProjectError):
            home.initialize()
        self.assertFalse(list(target.iterdir()))
        self.root.unlink()
        home.initialize()
        (self.root / 'accounts').mkdir(exist_ok=True)
        (self.root / 'accounts/alias').symlink_to(target, target_is_directory=True)
        self.assertEqual(home.profiles(), ['default'])
        with self.assertRaises(ProjectError):
            home.open_profile('alias', False, self.fail)
        (self.root / 'auth.json').symlink_to(target / 'missing')
        with self.assertRaises(ProjectError):
            home.initialize()
        self.assertFalse(list(target.iterdir()))
