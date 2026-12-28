"""Only temporary launch profiles and synthetic installer metadata."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from devtonic_suite import profile


requires_yaml = unittest.skipUnless(importlib.util.find_spec('ruamel'), 'requires Agent’s ruamel.yaml')
CONFIG = 'model:\n  provider: local-test\n  default: "org/model:small"\n'


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.root = self.home / '.devtonic'
        self.root.mkdir()
        self.path = self.root / 'config.yaml'
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='default'))

    def test_only_the_launch_profile_without_discovery_or_relative_paths(self):
        with patch('os.scandir') as scan, patch('os.open') as opened:
            self.assertEqual(profile.config_path(), self.path)
            for value in ('relative', '~/other', str(self.root / '..' / 'other'), self.root.anchor):
                os.environ['HERMES_HOME'] = value
                self.assertEqual(profile.config_path(), self.path)
            os.environ.update(HERMES_HOME='', HERMES_DATA_DIR_SUFFIX='-dev')
            self.assertEqual(profile.config_path(), self.path)
            os.environ['DEVTONIC_SUITE_PROFILE'] = '../other'
            self.assertIsNone(profile.config_path())
            opened.assert_not_called()
            scan.assert_not_called()

    def test_credential_shaped_route_ids_are_not_launch_defaults_or_public_ids(self):
        from devtonic_suite.runtime import id_text, route_defaults
        for value in ('glpat-' + 'x' * 24, 'org/ASIA' + 'X' * 16, 'org/glpat-' + 'x' * 24):
            with self.subTest(prefix=value[:4]), patch.dict(os.environ, {
                'DEVTONIC_SUITE_PROVIDER': 'demo', 'DEVTONIC_SUITE_MODEL': value,
            }):
                self.assertIsNone(profile.public_route('demo', value))
                self.assertFalse(id_text(value))
                self.assertEqual(route_defaults(), ('', ''))

    def test_missing_config_or_dependency_never_creates_or_guesses(self):
        self.assertIsNone(profile.read_route(self.path))
        self.assertFalse(self.path.exists())
        self.path.write_text(CONFIG, encoding='utf-8')
        with patch.dict(sys.modules, {'ruamel.yaml': None}), patch('os.open', side_effect=AssertionError) as opened:
            self.assertIsNone(profile.read_route(self.path))
            opened.assert_not_called()

    def test_reject_other_files_and_a_changed_profile_before_opening(self):
        self.path.write_text(CONFIG, encoding='utf-8')
        with patch('os.open', side_effect=AssertionError) as opened:
            self.assertIsNone(profile.read_route(self.home / 'config.yaml'))
            self.assertIsNone(profile.read_route(self.root / 'other.yaml'))
            os.environ['DEVTONIC_SUITE_PROFILE'] = 'other'
            self.assertIsNone(profile.read_route(self.path))
            opened.assert_not_called()

    @requires_yaml
    def test_valid_pair_only_without_loading_unrelated_values(self):
        from ruamel.yaml.constructor import SafeConstructor
        data = ('other: {provider: other, default: other, note: private}\n' + CONFIG +
                '  extra: [not, used]\nfeatures: [one, two]\n').encode('utf-8-sig')
        self.path.write_bytes(data)
        with patch.object(SafeConstructor, 'construct_object', side_effect=AssertionError), \
                patch('os.scandir', side_effect=AssertionError):
            self.assertEqual(profile.read_route(self.path),
                             (('local-test', 'org/model:small'), profile.route_version(self.path)))
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    @requires_yaml
    def test_no_implicit_types_partial_routes_substitutions_or_private_ids(self):
        for value in ('', 'provider: local', 'model: demo', 'model: {default: demo}',
                      'model: {provider: local, default: true}', 'model: {provider: 3, default: demo}',
                      'model: {provider: local, default: [demo]}', CONFIG.replace('local-test', 'a/b'),
                      CONFIG.replace('org/model:small', '${MODEL}'), CONFIG.replace('local-test', 'sk-' + 'sample'),
                      CONFIG.replace('org/model:small', 'https://invalid.example'),
                      CONFIG.replace('org/model:small', 'a' * 193), 'model: [invalid'):
            with self.subTest(value=value):
                self.path.write_text(value, encoding='utf-8')
                self.assertIsNone(profile.read_route(self.path))
        self.path.write_bytes(CONFIG.encode() + b'\xff')
        self.assertIsNone(profile.read_route(self.path))

    @requires_yaml
    def test_no_ambiguous_documents_tags_expansion_or_deep_trees(self):
        for value in (CONFIG + CONFIG, CONFIG + '  provider: changed\n', CONFIG + '---\n' + CONFIG,
                      CONFIG + 'noise: !other private', CONFIG + 'noise: !!python/name:builtins.print',
                      CONFIG + 'noise: &a [*a]', CONFIG + 'noise: ' + '[' * 100 + ']' * 100,
                      'route: &a {provider: local, default: m}\nmodel: {<<: *a}',
                      'model: {provider: local, default: m, <<: {default: changed}}'):
            with self.subTest(value=value):
                self.path.write_text(value, encoding='utf-8')
                self.assertIsNone(profile.read_route(self.path))

    def test_refuses_special_files_oversize_and_multiple_links(self):
        self.path.mkdir()
        self.assertIsNone(profile.read_route(self.path))
        self.path.rmdir()
        if hasattr(os, 'mkfifo'):
            os.mkfifo(self.path)
            self.assertIsNone(profile.read_route(self.path))
            self.path.unlink()
        self.path.write_bytes(CONFIG.encode() + b'#' + b'x' * (256 * 1024))
        self.assertIsNone(profile.read_route(self.path))
        self.path.write_text(CONFIG, encoding='utf-8')
        try:
            (self.home / 'another').hardlink_to(self.path)
        except OSError:
            self.skipTest('hard links unavailable')
        self.assertIsNone(profile.read_route(self.path))

    def test_rejects_linked_config_and_linked_ancestors(self):
        target = self.home / 'other'
        target.write_text(CONFIG, encoding='utf-8')
        try:
            self.path.symlink_to(target)
        except OSError:
            self.skipTest('symlinks unavailable')
        self.assertIsNone(profile.read_route(self.path))
        self.path.unlink()
        self.path.write_text(CONFIG, encoding='utf-8')
        alias = self.home / 'alias'
        alias.symlink_to(self.root, target_is_directory=True)
        with patch.object(Path, 'home', return_value=alias):
            self.assertIsNone(profile.read_route(profile.config_path()))

    @requires_yaml
    def test_explicit_import_returns_only_two_public_ids_from_the_standard_profile(self):
        with patch('sys.platform', 'linux'):
            source = self.home / '.hermes/config.yaml'
            source.parent.mkdir()
            source.write_text(CONFIG + 'other: private\n')
            os.environ['HERMES_HOME'] = str(self.home / 'another')
            self.assertIsNone(profile.read_route(source))
            self.assertEqual(profile.import_route(), ('local-test', 'org/model:small'))
            self.assertFalse(self.path.exists())
            source.write_text(CONFIG.replace('local-test', 'sk-' + 'x' * 32))
            self.assertIsNone(profile.import_route())


class BuildTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.launch = root / 'launch.py'
        self.launch.touch()
        self.file = root / 'build.json'
        self.metadata = {'suite': '0.1.0a1', 'python': '3.14.9+20261021', 'target': 'linux-x64',
                         'agent': '0123456789abcdef' * 2 + '01234567'}
        self.file.write_text(json.dumps(self.metadata), encoding='utf-8')
        self.enterContext(patch.object(profile, '__file__', str(root / 'devtonic_suite/profile.py')))
        self.main = SimpleNamespace(__file__=str(self.launch))
        self.runtime = SimpleNamespace(flags=SimpleNamespace(isolated=1), prefix=str(root / 'python'),
                                       modules={'__main__': self.main})
        self.enterContext(patch.object(profile, 'sys', self.runtime))

    def test_only_isolated_installed_launcher_beside_this_package(self):
        self.assertEqual(profile.agent_revision(), self.metadata['agent'])
        with patch.object(self.runtime.flags, 'isolated', 0), patch('os.open', side_effect=AssertionError):
            self.assertIsNone(profile.agent_revision())
        with patch.object(self.runtime, 'prefix', str(self.launch.parent / 'unrelated')):
            self.assertIsNone(profile.agent_revision())
        with patch.object(self.main, '__file__', 'launch.py'):
            self.assertIsNone(profile.agent_revision())
        self.launch.unlink()
        self.assertIsNone(profile.agent_revision())

    def test_malformed_duplicate_or_unbounded_metadata_is_unknown(self):
        for update in ({'agent': 'a' * 39}, {'agent': 'x' * 40}, {'agent': 123}, {'target': 'private'},
                       {'suite': []}, {'python': 'not a version'}):
            with self.subTest(update=update):
                self.file.write_text(json.dumps(self.metadata | update), encoding='utf-8')
                self.assertIsNone(profile.agent_revision())
        for content in ('{', '[]', '{"agent":"bad",' + json.dumps(self.metadata)[1:],
                        ' ' * 8192 + json.dumps(self.metadata)):
            self.file.write_text(content, encoding='utf-8')
            self.assertIsNone(profile.agent_revision())
        self.file.unlink()
        self.assertIsNone(profile.agent_revision())
