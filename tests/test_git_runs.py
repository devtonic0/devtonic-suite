"""Native turn reviews. Disposable profiles, no Git, child, provider or selector."""
from contextlib import contextmanager, nullcontext
from importlib.util import find_spec
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import git_runs, home, preferences, project_command, worker_runner, workspace_state
from devtonic_suite.desktop import Desktop
from devtonic_suite.phone_actions import _messages
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.worker_store import WorkerStore


class GitRunsTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        keep = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, keep, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.profile = home.initialize()
        self.root = self.user / 'project'
        self.root.mkdir()
        self.project = Project(self.root)
        self.session = Mock()
        self.enterContext(patch.dict(sys.modules, {
            'agent.redact': NS(redact_sensitive_text=lambda text, **kw: text),
            'devtonic_suite.studio_agent': NS(StudioSession=Mock(return_value=self.session)),
        }))
        self.enterContext(patch('devtonic_suite.connections.runtime_provider', return_value='local'))
        self.enterContext(patch('devtonic_suite.workspace.accounting')).turn_stats.return_value = None
        self.child = self.enterContext(patch('subprocess.Popen', side_effect=AssertionError))
        self.addCleanup(self.child.assert_not_called)
        self.configure_chat(ChatController(approve=Mock(return_value=True)))
        self.calls = []

    def configure_chat(self, chat):
        self.chat = chat
        self.addCleanup(self.chat.close)
        self.chat.default_route = ('local', 'demo')
        self.chat.configure({'suite.env_prompts': False})
        self.chat.reset_project(self.project)

    def tool(self, name, **args):
        _, plan = self.session.configure.call_args.args
        function = NS(name=name, arguments=json.dumps(args))
        plan.execute(NS(tool_calls=[NS(id=str(len(self.calls)), function=function)]), self.calls, 'turn')
        return json.loads(self.calls[-1]['content'])

    def send(self, prompt='Do it', **kwargs):
        self.chat.handle('chat.send', dict(id=self.chat.active, provider='local', model='demo', text=prompt), **kwargs)

    def drain(self):
        deadline = monotonic() + 5
        while self.chat.workspace.busy:
            self.assertLess(monotonic(), deadline)
            self.chat.tick()
            sleep(.002)
        return self.chat.state()['messages']

    def edit(self, text):
        self.tool('read_file', path='main.py')
        self.tool('write_file', path='main.py', content=text)
        return 'Updated.'

    def test_public_reply_only_carries_an_opaque_receipt_across_restore(self):
        path = self.root / 'main.py'
        path.write_bytes(b'dirty baseline\n')
        self.session.ask.side_effect = lambda _: self.edit('new disk text\n')
        self.send()
        messages = self.drain()
        self.assertEqual(path.read_bytes(), b'new disk text\n')
        self.assertEqual(messages[-1]['text'], 'Updated.')
        self.assertIn('gitRun', messages[-1])
        run = messages[-1]['gitRun']
        self.assertRegex(run, r'^[0-9a-f]{32}$')
        self.assertNotIn(run, json.dumps(self.calls) + repr(self.session.ask.call_args_list))
        self.assertNotIn(run, json.dumps(_messages(messages)))
        self.assertNotIn(run, repr(workspace_state.context_for(self.chat._chat)))
        self.assertNotRegex(json.dumps(self.chat.state()), 'main.py|dirty baseline|new disk text')
        historical = git_runs.review(self.project, run)
        file, = historical['files']
        self.assertEqual((file['path'], file['status']), ('main.py', 'M'))
        self.assertIn('-dirty baseline\n+new disk text\n', file['diff'])
        self.assertFalse(file['limited'] or historical['limited'])
        path.write_bytes(b'edited after reply\n')
        file['diff'] = 'not the original'
        self.assertNotIn('not the original', repr(git_runs.review(self.project, run)))
        # A temporary chat has no private on-disk patch. Saving history is the opt-in.
        self.assertFalse((self.profile / 'git-runs').exists())
        snapshot = self.chat.snapshot()
        self.assertNotRegex(json.dumps(snapshot), 'main.py|dirty baseline|new disk text')
        saved, _ = workspace_state.restore({'chat': snapshot, 'view': {}})
        reopened = Project(self.root)
        self.chat.reset_project(reopened)
        self.chat.restore(saved)
        self.assertEqual(self.chat.state()['messages'][-1]['gitRun'], run)
        self.assertEqual(self.chat._chat.restored, [('user', 'Do it'), ('assistant', 'Updated.')])
        with patch.object(Project, 'read', side_effect=AssertionError):
            restored = git_runs.review(reopened, run)
        self.assertIn('-dirty baseline\n+new disk text\n', restored['files'][0]['diff'])
        self.assertNotIn('edited after reply', repr(restored))

    def test_an_approved_shell_command_also_captures_the_change_without_saving_the_command(self):
        path = self.root / 'harvest.md'
        path.write_text('initial notes')

        def ask(_):
            if self.chat._approve(self.chat.workspace.plan, 'shell', 'Build project?', 'make docs'):
                path.write_text('updated notes')
            return 'Complete.'

        self.session.ask.side_effect = ask
        self.send()
        receipt = git_runs.review(self.project, self.drain()[-1]['gitRun'])
        self.assertIn('+updated notes', receipt['files'][0]['diff'])
        self.assertNotIn('make docs', repr(receipt))

    def native_chat(self):
        # Take the real desktop's chat callbacks, stopping before any window or worker starts.
        host = Desktop.__new__(Desktop)
        wx = NS(html2=NS(), CallAfter=lambda task: task())
        with (patch.dict(sys.modules, {'wx': wx, 'wx.html2': wx.html2}),
              patch('devtonic_suite.desktop.Studio', side_effect=StopIteration) as studio,
              self.assertRaises(StopIteration)):
            host.__init__(self.user, updates=Mock())
        self.configure_chat(studio.call_args.args[0])
        host.worker = NS(studio=NS(project=self.project, config=preferences.Preferences()))
        host.decision = Mock(return_value=True)
        return host

    def native_command(self, command):
        host = self.native_chat()

        def ask(_):
            self.tool('terminal', command=command)
            return 'Complete.'

        self.session.ask.side_effect = ask
        return host

    def assert_editor_refusal(self):
        result = json.loads(self.calls[-1]['content'])
        self.assertFalse(result['ok'], result)
        self.assertIn('Save your open edits', result['error'])

    def check_command_guard(self, command, expected_kind, *, phone=False):
        host = self.native_command(command)
        marker = self.root / 'launched.txt'
        begin = git_runs.Capture.begin

        def capture(review, kind, detail):
            begin(review, kind, detail)
            if phase == 'capture':
                host.code_dirty = True

        def prepare(project):
            if phase == 'launch':  # Approval and Git capture have both returned.
                host.writing = True
            return self.user

        def launch(*args, **kwargs):
            marker.write_bytes(b'launched')
            return 0, b'OK'

        phases = ('clean', 'launch') if phone else ('clean', 'capture', 'launch')
        for phase in phases:
            full = phase == 'launch'
            with (self.subTest(phase=phase, full=full),
                  patch.object(project_command, '_argv', return_value=[sys.executable, '--prefix', '.', 'ci']),
                  patch.object(git_runs.Capture, 'begin', autospec=True, side_effect=capture) as review,
                  patch.object(project_command, '_scratch', side_effect=prepare) as scratch,
                  patch.object(project_command, '_posix', side_effect=launch) as start):
                marker.unlink(missing_ok=True)
                host.writing = host.code_dirty = False
                host.decision.reset_mock()
                host.permissions.set_full_access(self.project, full)
                self.send(phone_admission=nullcontext() if phone else None, phone_work=phone)
                answer = self.drain()[-1]
                result = json.loads(self.calls[-1]['content'])
                if phone:
                    review.assert_not_called()
                else:
                    review.assert_called_once()
                    self.assertEqual(review.call_args.args[1], expected_kind)
                self.assertEqual(marker.exists(), phase == 'clean')
                self.assertEqual(start.call_count, int(phase == 'clean'))
                self.assertEqual(scratch.call_count, int(phase != 'capture'))
                self.assertEqual(host.decision.call_count, int(not full))
                self.assertIs(result['ok'], phase == 'clean', result)
                self.assertEqual('gitRun' in answer, phase == 'clean' and not phone)

    @unittest.skipUnless(os.name == 'posix', 'POSIX launch boundary')
    def test_builtin_rechecks_editor_after_capture_and_at_launch(self):
        self.check_command_guard('npm ci', 'terminal')

    @unittest.skipUnless(os.name == 'posix', 'POSIX launch boundary')
    def test_phone_work_keeps_the_builtin_launch_guard_without_git_capture(self):
        self.check_command_guard('npm ci', 'terminal', phone=True)

    @unittest.skipUnless(os.name == 'posix' and find_spec('devtonic_suite.workspace_command'), 'desktop shell')
    def test_shell_rechecks_editor_after_capture_and_at_launch(self):
        self.check_command_guard('echo launched > launched.txt', 'shell')

    @unittest.skipUnless(os.name == 'posix', 'POSIX launch boundary')
    def test_editor_change_during_final_script_validation_prevents_dispatch(self):
        (self.root / 'main.js').write_bytes(b'// fixture')
        host = self.native_command('node --check main.js')
        host.permissions.set_full_access(self.project, True)
        matches = project_command._matches

        def recheck(*args):
            valid = matches(*args)
            host.code_dirty = True
            return valid

        with (patch.object(project_command, '_argv', return_value=[sys.executable, '--check', 'main.js']),
              patch.object(project_command, '_matches', recheck),
              patch.object(project_command, '_posix', return_value=(0, b'OK')) as start):
            self.send()
            self.drain()
        self.assertTrue(host.code_dirty)
        start.assert_not_called()
        host.decision.assert_not_called()
        self.assert_editor_refusal()

    @unittest.skipUnless(os.name == 'posix', 'POSIX launch boundary')
    def test_editor_change_or_stop_while_binding_cwd_prevents_popen(self):
        host = self.native_command('npm ci')
        host.permissions.set_full_access(self.project, True)
        bind = project_command._posix_cwd

        @contextmanager
        def hold(fd):
            with bind(fd) as cwd:
                entered.set()
                proceed.wait(3)
                yield cwd

        for change in ('editor', 'stop'):
            with (self.subTest(change=change),
                  patch.object(project_command, '_argv', return_value=[sys.executable, '--prefix', '.', 'ci']),
                  patch.object(project_command, '_posix_cwd', hold)):
                entered, proceed = Event(), Event()
                host.writing = False
                self.send()
                try:
                    self.assertTrue(entered.wait(2))
                    if change == 'editor':
                        host.writing = True
                    else:
                        self.chat.handle('chat.stop', {'id': self.chat.active})
                finally:
                    proceed.set()
                self.drain()
                self.child.assert_not_called()
                host.decision.assert_not_called()
                if change == 'editor':
                    self.assert_editor_refusal()
                else:
                    self.assertEqual(self.chat.state()['status'], 'Stopped')

    def test_windows_job_cannot_resume_if_editor_changes_while_suspended(self):
        for phase in ('clean', 'assigned', 'recheck'):
            with self.subTest(phase=phase):
                self.check_windows_command_guard(phase)

    def check_windows_command_guard(self, phase):
        from devtonic_suite import windows_command as win
        host = self.native_command('npm ci')
        host.permissions.set_full_access(self.project, True)
        for name in ('System32/cmd.exe', 'nodejs/node.exe', 'nodejs/node_modules/npm/bin/npm-cli.js'):
            path = self.user / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        api, kernel = Mock(), Mock()
        api.CreatePipe.side_effect = [(11, 12), (13, 14)]
        api.CreateProcess.return_value = (21, 22, 23, 24)
        kernel.ResumeThread.return_value = 1
        versions = project_command._versions

        def assigned(*args):
            if phase == 'assigned':
                host.code_dirty = True
            return True

        def recheck(*args):
            current = versions(*args)
            if phase == 'recheck' and kernel.AssignProcessToJobObject.called:
                host.code_dirty = True
            return current

        kernel.AssignProcessToJobObject.side_effect = assigned
        with (patch.object(project_command, '_WINDOWS', True),
              patch.object(project_command, '_versions', recheck),
              patch.object(win, '_folder', return_value=self.user),
              patch.object(win, '_native', return_value=(api, kernel)),
              patch.object(win, '_directory', lambda api, path: nullcontext(path.lstat())),
              patch.object(os, 'set_handle_inheritable', create=True),
              patch('subprocess.STARTUPINFO', create=True),
              patch.object(win.WindowsJob, '_collect', return_value=(0, b'OK')) as collect):
            self.send()
            self.drain()
        kernel.AssignProcessToJobObject.assert_called_once()
        api.WaitForSingleObject.assert_called_once_with(21, 2000)
        host.decision.assert_not_called()
        if phase == 'clean':
            kernel.ResumeThread.assert_called_once_with(22)
            result = json.loads(self.calls[-1]['content'])
            self.assertTrue(result['ok'], result)
        else:
            self.assertTrue(host.code_dirty)
            kernel.ResumeThread.assert_not_called()
            collect.assert_not_called()
            self.assert_editor_refusal()

    def test_editor_change_during_final_parent_validation_prevents_create_and_replace(self):
        from devtonic_suite import project
        host = self.native_chat()
        host.permissions.set_full_access(self.project, True)
        path = self.root / 'main.py'
        stat = project._Folder.stat

        def recheck(folder, name):
            info = stat(folder, name)
            if name == '.' and any(self.root.glob('.suite-*')):
                host.code_dirty = True  # Staged and synced, rechecking the pinned parent.
            return info

        def ask(_):
            if existing:
                self.tool('read_file', path=path.name)
            self.tool('write_file', path=path.name, content='new')
            return 'Complete.'

        self.session.ask.side_effect = ask
        for existing in (False, True):
            with self.subTest(existing=existing), patch.object(project._Folder, 'stat', recheck):
                if existing:
                    path.write_bytes(b'original')
                host.code_dirty = False
                self.send()
                answer = self.drain()[-1]
                self.assertTrue(host.code_dirty)
                self.assertEqual(path.read_bytes() if path.exists() else None, b'original' if existing else None)
                self.assertFalse(list(self.root.glob('.suite-*')))
                self.assertNotIn('gitRun', answer)
                host.decision.assert_not_called()
                self.assert_editor_refusal()

    def command(self, action):
        def run(project, command, ask, stopped, *, consent_read):
            ask('terminal', 'Install dependencies?', '["npm","ci"]')
            action()
            return 0, 'OK'

        def ask(_):
            self.tool('terminal', command='npm ci')
            return 'Complete.'

        with patch('devtonic_suite.project_command.run', run):
            self.session.ask.side_effect = ask
            self.send()
            answer = self.drain()[-1]
        self.assertTrue(json.loads(self.calls[-1]['content'])['ok'])
        self.assertIn('gitRun', answer)
        return answer['gitRun']

    def test_command_captures_disk_even_when_clean_again_and_does_not_infer_from_git(self):
        first, second = self.root / 'first', self.root / 'second'
        first.mkdir()
        second.mkdir()
        (first / 'main.py').write_bytes(b'dirty\n')
        (first / 'unchanged.py').write_bytes(b'unrelated\n')
        (second / 'old').mkdir()
        (second / 'old/gone.txt').write_bytes(b'old\n')

        def mutate():
            (first / 'main.py').write_bytes(b'clean again\n')
            (first / 'empty.txt').touch()
            (second / 'old/gone.txt').unlink()
            (second / 'old').rmdir()
            (second / 'new').mkdir()
            (second / 'new/added.py').write_bytes(b'committed version\n')

        run = self.command(mutate)
        self.assertNotIn('committed version', json.dumps(self.chat.state()) + repr(self.calls))
        files = git_runs.review(self.project, run)['files']
        self.assertEqual([(f['path'], f['status']) for f in files], [
            ('first/empty.txt', 'A'), ('first/main.py', 'M'),
            ('second/new/added.py', 'A'), ('second/old/gone.txt', 'D')])
        self.assertIn('-dirty\n+clean again', files[1]['diff'])
        self.assertIn('+committed version', files[2]['diff'])
        self.assertIn('-old', files[3]['diff'])

    def test_private_content_on_either_side_is_not_a_creation_or_deletion(self):
        (self.root / 'previous.py').write_bytes(b'password=fixture')
        (self.root / 'now.py').write_bytes(b'ordinary')
        (self.root / 'binary.txt').write_bytes(b'\0')
        (self.root / 'target').mkdir()
        (self.root / 'kubeconfig').mkdir()
        (self.root / 'large.txt').write_bytes(b'x' * 300000)
        outside = self.user / 'outside'
        outside.write_bytes(b'private fixture string')
        os.link(outside, self.root / 'alias.py')
        (self.root / 'was-safe.py').write_bytes(b'text')

        def mutate():
            for name in ('previous.py', 'binary.txt', 'large.txt', 'private.key', 'target/out.js',
                         'kubeconfig/path.py', '.env', 'devtonic.config.json', 'devtonic-progress.json'):
                (self.root / name).write_bytes(b'private fixture string')
            (self.root / 'hidden.js').write_text('untrusted\u202e fixture string', encoding='utf-8')
            (self.root / 'now.py').write_bytes(b'api_key=fixture')
            (self.root / 'alias.py').unlink()
            (self.root / 'alias.py').write_bytes(b'different')
            (self.root / 'was-safe.py').unlink()
            os.link(outside, self.root / 'was-safe.py')
            (self.root / 'visible.py').write_bytes(b'public')

        run = self.command(mutate)
        self.chat.snapshot()
        review = git_runs.review(Project(self.root), run)
        self.assertEqual([item['path'] for item in review['files']], ['visible.py'])
        for entry in (self.profile / 'git-runs').iterdir():
            self.assertNotIn(b'fixture', entry.read_bytes())
            self.assertNotIn(b'previous.py', entry.read_bytes())

    def test_queued_turns_use_independent_baselines_and_a_noop_has_no_receipt(self):
        (self.root / 'main.py').write_bytes(b'zero\n')
        self.session.ask.side_effect = lambda text: self.edit(text + '\n') if text != 'nothing' else 'No edits.'
        for prompt in ('one', 'two', 'nothing'):
            self.send(prompt)
        first, second, last = [m for m in self.drain() if m['who'] == 'hermes']
        self.assertIn('gitRun', first)
        self.assertIn('gitRun', second)
        self.assertNotIn('gitRun', last)
        self.assertNotEqual(first['gitRun'], second['gitRun'])
        self.assertIn('-zero\n+one', git_runs.review(self.project, first['gitRun'])['files'][0]['diff'])
        self.assertIn('-one\n+two', git_runs.review(self.project, second['gitRun'])['files'][0]['diff'])

    def test_direct_edits_only_open_reviewed_paths_and_survive_an_excluded_edit(self):
        (self.root / 'main.py').write_bytes(b'old\n')
        (self.root / 'target').mkdir()

        def ask(_):
            self.edit('middle\n')
            self.tool('write_file', path='target/generated.js', content='generated')
            return self.edit('new\n')

        with patch.object(git_runs, '_Inventory', side_effect=AssertionError) as scan:
            self.session.ask.side_effect = ask
            self.send()
            reply = self.drain()[-1]
        scan.assert_not_called()
        self.assertTrue(all(json.loads(row['content'])['ok'] for row in self.calls))
        self.assertIn('gitRun', reply)
        item, = git_runs.review(self.project, reply['gitRun'])['files']
        self.assertIn('-old\n+new', item['diff'])

    def test_command_expands_a_narrow_baseline_only_once(self):
        path = self.root / 'main.py'
        path.write_bytes(b'original\n')

        def run(project, command, ask, stopped, *, consent_read):
            ask('terminal', 'Install dependencies?', '["npm","ci"]')
            path.write_bytes(b'from command\n')
            (self.root / 'extra.py').write_bytes(b'also changed\n')
            return 0, 'OK'

        def ask(_):
            self.edit('middle\n')
            for _ in range(2):
                self.tool('terminal', command='npm ci')
            return 'Complete.'

        with (patch('devtonic_suite.project_command.run', run),
              patch.object(git_runs, '_Inventory', wraps=git_runs._Inventory) as scans):
            self.session.ask.side_effect = ask
            self.send()
            reply = self.drain()[-1]
        self.assertEqual(scans.call_count, 2)
        first, second = git_runs.review(self.project, reply['gitRun'])['files']
        self.assertEqual((first['path'], first['status']), ('extra.py', 'A'))
        self.assertIn('-original\n+from command', second['diff'])

    def test_coarse_stat_collision_does_not_hide_a_same_size_command_change(self):
        from devtonic_suite import project
        path = self.root / 'main.py'
        path.write_bytes(b'first\n')
        date = path.stat().st_mtime_ns

        def change():
            path.write_bytes(b'other\n')
            os.utime(path, ns=(date, date))

        version = project._version

        def coarse(info):
            return *version(info)[:-2], 0, info.st_mode

        with patch.object(project, '_version', coarse), patch.object(git_runs, '_version', coarse):
            run = self.command(change)
        self.assertIn('-first\n+other', git_runs.review(self.project, run)['files'][0]['diff'])

    def test_route_is_still_rechecked_after_snapshot_io_before_tool_can_write(self):
        path = self.root / 'main.py'
        path.write_bytes(b'old')
        scope = git_runs._scope

        def change(project):
            self.chat.check_connection.side_effect = ProjectError('Connection changed.')
            return scope(project)

        self.chat.check_connection = Mock()
        with patch.object(git_runs, '_scope', change):
            self.session.ask.side_effect = lambda _: self.edit('unexpected')
            self.send()
            rows = self.drain()
        self.assertEqual(path.read_bytes(), b'old')
        self.assertNotIn('gitRun', repr(rows))

    def test_no_snapshot_discovery_on_phone_chat_only_reads_noops_or_denials(self):
        path = self.root / 'main.py'
        path.write_bytes(b'initial')

        def ask(text):
            if text in ('phone work', 'declined'):
                return self.edit(text)
            if text == 'read':
                self.tool('read_file', path='main.py')
            return 'No edits.'

        self.session.ask.side_effect = ask
        with patch.object(git_runs, '_scope', side_effect=AssertionError) as check:
            self.send('phone chat', phone_admission=nullcontext())
            self.drain()
            self.send('phone work', phone_admission=nullcontext(), phone_work=True)
            self.drain()
            self.assertEqual(path.read_bytes(), b'phone work')
            self.send('read')
            self.drain()
            self.chat.approve.side_effect = lambda *args: args[4] != 'edit'
            self.send('declined')
            self.drain()
            self.assertIn('denied', self.calls[-1]['content'])
            self.send('idle')
            self.drain()
            self.chat.handle('chat.access', dict(id=self.chat.active, version=self.chat.state()['version'], enabled=False))
            self.send('chat only')
            messages = self.drain()
            check.assert_not_called()
        self.assertEqual(path.read_bytes(), b'phone work')
        self.assertNotIn('gitRun', repr(messages))

    def test_stop_during_capture_cannot_apply_the_edit_or_publish_a_receipt(self):
        path = self.root / 'main.py'
        path.write_bytes(b'initial')
        entered, proceed = Event(), Event()
        scope = git_runs._scope

        def hold(project):
            entered.set()
            proceed.wait(3)
            return scope(project)

        with patch.object(git_runs, '_scope', hold):
            self.session.ask.side_effect = lambda _: self.edit('not applied')
            self.send()
            try:
                self.assertTrue(entered.wait(2))
                self.chat.handle('chat.stop', {'id': self.chat.active})
            finally:
                proceed.set()
            self.assertNotIn('gitRun', repr(self.drain()))
        self.assertEqual(self.chat.state()['status'], 'Stopped')
        self.assertEqual(path.read_bytes(), b'initial')
        self.assertFalse((self.profile / 'git-runs').exists())

    def test_replaced_root_during_a_command_cannot_receive_a_review(self):
        def replace():
            (self.root / 'main.py').write_bytes(b'new')
            self.root.rename(self.user / 'prior')
            self.root.mkdir()

        def ask(_):
            self.tool('terminal', command='npm ci')
            return 'Command attempted.'

        def run(project, command, authorize, stopped, *, consent_read):
            authorize('terminal', 'Install dependencies?', '["npm","ci"]')
            replace()
            return 0, 'OK'

        with patch('devtonic_suite.project_command.run', run):
            self.session.ask.side_effect = ask
            self.send()
            self.assertNotIn('gitRun', repr(self.drain()))
        self.assertIn('error', self.calls[-1]['content'])
        self.assertFalse((self.profile / 'git-runs').exists())

    def test_caps_and_unreadable_listings_never_fabricate_an_addition_or_deletion(self):
        (self.root / 'main.py').write_bytes(b'original\n')
        (self.root / 'sub').mkdir()
        (self.root / 'sub/control').touch()
        (self.root / 'sub/other').touch()

        def change():
            (self.root / 'sub/third').touch()
            (self.root / 'sub/fourth').touch()
            (self.root / 'main.py').write_bytes(b'updated\n')
            (self.root / 'many.txt').write_bytes(b'line\n' * 4000)

        with patch.object(git_runs, 'MAX_ENTRIES', 3):
            run = self.command(change)
        snapshot = git_runs.review(self.project, run)
        self.assertTrue(snapshot['limited'])
        self.assertIn(dict(path='many.txt', status='A', diff='', limited=True), snapshot['files'])
        self.assertNotIn('control', repr(snapshot))
        self.assertNotIn('other', repr(snapshot))

    def test_disk_store_is_private_bounded_and_corruption_never_falls_back_to_disk_text(self):
        path = self.root / 'main.py'
        with patch.object(git_runs, '_KEEP', 1):
            run = self.command(lambda: path.write_bytes(b'first\n'))
            self.chat.snapshot()
            second = self.command(lambda: path.write_bytes(b'second\n'))
            self.chat.snapshot()
        area = self.profile / 'git-runs'
        record, = area.glob('*.json')
        if os.name == 'posix':
            self.assertEqual(area.stat().st_mode & 0o777, 0o700)
            self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        path.write_bytes(b'live text must not be served')
        self.assertIn('+second', repr(git_runs.review(self.project, second)))
        record.write_bytes(record.read_bytes().replace(b'second', b'broken'))
        with patch.object(Project, 'read', side_effect=AssertionError) as read:
            for bad in (run, second, second.upper(), 3, {}, '../escape', 'a' * 31):
                with self.subTest(run=bad), self.assertRaises(ProjectError) as error:
                    git_runs.review(self.project, bad)
                self.assertEqual(str(error.exception), git_runs._MISSING)
            read.assert_not_called()

    def test_project_and_profile_changes_cannot_inherit_even_a_valid_disk_receipt(self):
        run = self.command(lambda: (self.root / 'new.md').write_bytes(b'content'))
        self.chat.snapshot()
        self.assertTrue(git_runs.review(Project(self.root), run)['files'])
        with patch.dict(os.environ, HERMES_HOME=str(self.user / 'other')), self.assertRaises(ProjectError):
            git_runs.review(self.project, run)
        self.root.rename(self.user / 'prior')
        self.root.mkdir()
        for project in (self.project, Project(self.root), Project(self.user / 'prior')):
            with self.assertRaises(ProjectError):
                git_runs.review(project, run)

    def test_unavailable_review_storage_never_disrupts_chat_or_retries_on_idle_saves(self):
        run = self.command(lambda: (self.root / 'new.md').write_bytes(b'content'))
        with patch.object(git_runs._Store, 'save', side_effect=OSError('private detail')) as save:
            for _ in range(2):
                self.assertNotIn('private detail', repr(self.chat.snapshot()))
            self.assertEqual(save.call_count, 1)
        self.assertTrue(git_runs.review(self.project, run)['files'])
        with self.assertRaises(ProjectError):
            git_runs.review(Project(self.root), run)

    @unittest.skipUnless(os.name == 'posix', 'unprivileged symlink fixture')
    def test_linked_project_path_and_redirected_store_never_disclose_or_write_outside_scope(self):
        (self.root / 'src').mkdir()
        (self.root / 'src/file.py').write_bytes(b'old')
        outside = self.user / 'other'
        outside.mkdir()
        (outside / 'file.py').write_bytes(b'not project content')

        def change():
            (self.root / 'src').rename(self.user / 'moved')
            (self.root / 'src').symlink_to(outside, target_is_directory=True)
            (self.root / 'created.py').touch()

        run = self.command(change)
        (self.profile / 'git-runs').symlink_to(self.root, target_is_directory=True)
        self.chat.snapshot()
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['created.py', 'src'])
        item, = git_runs.review(self.project, run)['files']
        self.assertEqual(item['path'], 'created.py')
        with self.assertRaises(ProjectError):
            git_runs.review(Project(self.root), run)

    def test_verified_read_only_command_does_not_open_a_capture_window(self):
        from devtonic_suite import project_command
        _, args, _ = project_command._arguments('git status --short')
        command = ['fixture', *args]

        def run(project, name, ask, stopped, *, consent_read):
            ask('terminal', 'Inspect?', json.dumps(command))
            return 0, 'OK'

        def ask(_):
            self.tool('terminal', command='git status --short')
            return 'Inspected.'

        with (patch.object(project_command, 'run', run), patch.object(project_command, '_argv', return_value=command),
              patch.object(git_runs, '_scope', side_effect=AssertionError) as check):
            self.session.ask.side_effect = ask
            self.send()
            self.assertNotIn('gitRun', repr(self.drain()))
            self.assertTrue(json.loads(self.calls[-1]['content'])['ok'])
            check.assert_not_called()

    def test_restore_refuses_malformed_receipts_and_ids_on_other_messages(self):
        for row in (dict(who='user', text='ask'), dict(who='hermes', text='reply')):
            row['gitRun'] = 'a' * 32
            if row['who'] == 'hermes':
                self.assertEqual(workspace_state.messages_for_disk([row]), [row])
            for value in ((None, {}, 3, 'A' * 32, 'a' * 33, '../snapshot') if row['who'] == 'hermes' else (row['gitRun'],)):
                snapshot = self.chat.snapshot()
                snapshot['items'][0]['messages'] = [dict(row, gitRun=value)]
                with self.subTest(value=value), self.assertRaises(ProjectError):
                    workspace_state.restore({'chat': snapshot, 'view': {}})

    def test_stop_during_worker_baseline_prevents_first_dispatch(self):
        store = WorkerStore(self.project)
        steps = ['First stage']
        run = store.reserve('local', 'demo', steps)
        before = git_runs.Capture.begin

        def stop(capture):
            before(capture)
            WorkerStore(self.project).control(run, 'stop')

        with patch.object(git_runs.Capture, 'begin', stop), patch.object(worker_runner, '_stage') as dispatch:
            worker_runner.execute(store, run, steps, Mock(), route=['local', 'demo'])
        dispatch.assert_not_called()
        row, = store.rows()
        self.assertEqual((row['status'], row['results']), ('stopped', []))

    def test_one_approved_chain_gets_one_review_before_delivery_without_changing_handoffs(self):
        path = self.root / 'main.py'
        path.write_bytes(b'pre-existing local work\n')
        steps = ['First stage', 'Second stage']
        store = WorkerStore(self.project)
        run = store.reserve('local', 'demo', steps)
        prompts, available = [], []
        complete = store.complete_step

        def stage(_store, ident, row, prompt, *args):
            prompts.append(prompt)
            path.write_text('middle' if len(prompts) == 1 else 'final contents', encoding='utf-8')
            return 'Public handoff.'

        def complete_step(*args, **kwargs):
            if len(prompts) == 2:
                available.append((self.profile / 'git-runs').is_dir())
            return complete(*args, **kwargs)

        with (patch.object(worker_runner, '_stage', stage), patch.object(store, 'complete_step', complete_step)):
            worker_runner.execute(store, run, steps, Mock(), route=['local', 'demo'])
        row, = store.rows()
        self.assertEqual((row['id'], row['status'], row['results']), (run, 'done', ['Public handoff.'] * 2))
        self.assertNotIn(run, repr(prompts))
        self.assertNotRegex(repr(prompts) + repr(row), 'main.py|final contents|middle|pre-existing')
        self.assertEqual(available, [True])
        path.unlink()
        file, = git_runs.review(Project(self.root), run)['files']
        self.assertIn('-pre-existing local work', file['diff'])
        self.assertIn('+final contents', file['diff'])
        self.assertNotIn('middle', file['diff'])
        self.assertEqual(len(list((self.profile / 'git-runs').glob('*.json'))), 1)
        self.session.ask.assert_not_called()

    def test_early_worker_stop_and_failure_keep_the_partial_changes_not_a_stage_id(self):
        store = WorkerStore(self.project)
        steps = ['First', 'Do not start']
        for status in ('stopped', 'failed'):
            with self.subTest(status=status):
                run = store.reserve('local', 'demo', steps)

                def stop(*args):
                    (self.root / 'partial.md').write_text(status, encoding='utf-8')
                    if status == 'failed':
                        raise ProjectError('Stage unavailable.')
                    store.control(run, 'stop')
                    return 'Discard this answer.'

                with patch.object(worker_runner, '_stage', side_effect=stop) as stage:
                    worker_runner.execute(store, run, steps, Mock(), route=['local', 'demo'])
                stage.assert_called_once()
                row = store.rows()[0]
                self.assertEqual((row['status'], row['results']), (status, []))
                self.assertTrue((self.profile / 'git-runs').is_dir())
                self.assertIn('+' + status, git_runs.review(self.project, run)['files'][0]['diff'])
