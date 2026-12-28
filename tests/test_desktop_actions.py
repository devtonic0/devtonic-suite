"""Native actions require a fresh project and an explicit, trusted confirmation."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import desktop, studio
from devtonic_suite.project import Project, ProjectError


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.root = self.home / 'test folder'
        self.root.mkdir()
        self.project = Project(self.root)
        self.host = desktop.Desktop.__new__(desktop.Desktop)
        self.host.__dict__.update(ready=True, closed=False, modal=False, entry=self.home / 'index.html',
                                  token='ui', view=Mock(), state={'epoch': 2}, pending=set(), worker=Mock(),
                                  writing=False, signing_in=None, confirm=Mock(return_value=False), reply=Mock(), wx=Mock())
        self.host.worker.studio.project = self.project
        self.host.view.GetCurrentURL.return_value = self.host.entry.as_uri()

    def request(self, name, args, epoch=2):
        raw = json.dumps(dict(token='ui', id=8, epoch=epoch, name=name, args=args))
        event = Mock()
        event.GetString.return_value = raw
        self.host.message(event)
        return studio.decode(raw, 'ui')

    def test_only_read_only_git_shapes_are_routable(self):
        self.assertIsNotNone(self.request('git.status', {}))
        self.assertIsNotNone(self.request('git.diff', {'group': 'staged', 'path': 'app.py', 'snapshot': 'id'}))
        for name in ['git.commit', 'git.exec', 'git.config']:
            self.assertIsNone(self.request(name, {}))
        instance = studio.Studio()
        instance.choose(self.root)
        self.assertEqual(instance.handle(1, 'git.status', {}), {'state': 'no-repo'})
        instance.choose(None)
        with self.assertRaises(ProjectError):
            instance.handle(1, 'git.status', {})

    def test_terminal_requires_consent_and_never_takes_a_path_or_command(self):
        with patch('subprocess.Popen') as spawn:
            for args in ({'path': '/'}, {'command': 'date'}, {'url': 'https://example.org'}):
                self.assertIsNone(self.request('ui.terminal', args))
            self.request('ui.terminal', {}, epoch=1)
            self.host.confirm.assert_not_called()
            self.request('ui.terminal', {})
            self.assertIn(str(self.root), self.host.confirm.call_args.args[0])
            self.host.confirm.return_value = True
            self.root.rename(self.home / 'moved')
            self.root.mkdir()
            self.request('ui.terminal', {})
            spawn.assert_not_called()
            self.assertIn('error', self.host.reply.call_args.kwargs)

    def test_openers_receive_only_the_host_folder(self):
        from devtonic_suite import desktop_actions as actions
        for platform in ('linux', 'darwin', 'win32'):
            with self.subTest(platform=platform), patch.object(actions.sys, 'platform', platform), \
                    patch.object(actions.subprocess, 'Popen') as spawn, \
                    patch.object(actions.subprocess, 'CREATE_NEW_CONSOLE', 16, create=True):
                self.host.confirm.return_value = True
                self.request('ui.terminal', {})
                self.assertTrue(spawn.called)
                args, options = spawn.call_args
                self.assertNotIn('shell', options)
                self.assertFalse({'HERMES_HOME', 'OPENAI_API_KEY', 'LD_LIBRARY_PATH'} & options['env'].keys())
                self.assertIsInstance(args[0], list)
                self.assertTrue(str(self.root) in ' '.join(args[0]) or options.get('cwd') == self.root)
                self.request('ui.reveal', {})
                self.assertEqual(spawn.call_count, 2)

    def test_links_require_confirmation_and_cannot_launch_files_or_custom_protocols(self):
        good = 'https://example.org/docs?page=2#release'
        for url in ('file:///tmp/a', 'example.org', 'javascript:alert(0)', 'https://user:pass@example.org',
                    'http://x:bad', 'https://x\\@example.org', '//x', 'http://x\n', 'https://a b',
                    'https://x/%0D%0a', 'https://x/' + 'a' * 2080, None, []):
            self.assertIsNone(self.request('ui.link', {'url': url}))
        self.host.confirm.assert_not_called()
        self.request('ui.link', {'url': good})
        self.host.wx.LaunchDefaultBrowser.assert_not_called()
        self.assertIn(good, self.host.confirm.call_args.args[0])
        self.host.confirm.return_value = True
        self.request('ui.link', {'url': good})
        self.host.wx.LaunchDefaultBrowser.assert_called_once_with(good)
        self.host.worker.jobs.put.assert_not_called()
