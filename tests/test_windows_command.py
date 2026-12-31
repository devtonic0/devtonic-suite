"""Windows command policy on every host; real process-tree checks on Windows."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import project_command, windows_command as win
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.project_tools import ProjectTools


class _Fixture(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home), 'TMPDIR': str(self.home),
                                                 'HERMES_HOME': str(self.home / 'profile')}))
        self.root = self.home / 'repo'
        self.root.mkdir()
        self.stopped = Event()
        self.requests = []
        self.tools = ProjectTools(Project(self.root), self.approve, self.stopped)

    def approve(self, kind, summary, detail):
        self.requests.append((kind, detail))
        return True

    def run_command(self, command='python -m unittest'):
        return self.tools.call('terminal', {'command': command})


class QueueCaptureTests(_Fixture):
    def test_real_job_captures_exact_limits_and_waits_for_exit(self):
        # Use a real Win32 job on Windows, and the same fixture on POSIX.
        if os.name == 'nt':
            self.enterContext(patch.object(win, 'resolve', return_value=[sys.executable]))
        (self.root / 'test_run.py').write_text(
            'import os, sys, unittest\nfrom pathlib import Path\n'
            'class Output(unittest.TestCase):\n'
            '    def test_write(self):\n'
            '        size, code = map(int, Path("input").read_text().split())\n'
            '        sys.stdout.buffer.write(b"x" * size)\n'
            '        sys.stdout.buffer.flush()\n'
            '        with open("marker", "a") as marker: marker.write("finished")\n'
            '        os._exit(code)\n', encoding='utf-8')  # No extra unittest summary bytes.

        def run():
            return project_command.run(self.tools.project, 'python -m unittest', self.tools._ask, self.stopped,
                                       consent_read=self.fail, queue_check=True)

        marker = self.root / 'marker'
        for size, code in ((32768, 0), (32769, 0), (1048576, 23), (1048577, 0)):
            with self.subTest(size=size):
                marker.unlink(missing_ok=True)
                (self.root / 'input').write_text(f'{size} {code}')
                if size > 1048576:
                    with self.assertRaisesRegex(ProjectError, 'withheld.*1 MiB'):
                        run()
                else:
                    self.assertEqual(run(), (code, 'x' * size if size <= 32768 else None))
                    self.assertEqual(marker.read_text(), 'finished')
        self.assertEqual([kind for kind, _ in self.requests], ['terminal'] * 4)
        self.root.rename(self.home / 'released')  # No Win32 directory pin left after overflow.


class WindowsPolicyTests(_Fixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(project_command, '_WINDOWS', True))
        self.programs = self.home / 'Program Files'
        self.system = self.home / 'Windows'
        self.folders = {0x26: self.programs, 0x24: self.system, 0x1c: self.home / 'Local'}
        self.enterContext(patch.object(win, '_folder', side_effect=self.folders.__getitem__))
        self.node = self.programs / 'nodejs' / 'node.exe'
        self.cli = self.node.parent / 'node_modules/npm/bin/npm-cli.js'
        self.git = self.programs / 'Git/cmd/git.exe'
        self.python = self.programs / 'Python314/python.exe'
        for path in (self.node, self.git, self.python, self.cli, self.system / 'System32/cmd.exe'):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        self.real_run = win.WindowsJob.run
        self.start = self.enterContext(patch.object(win.WindowsJob, 'run', return_value=(0, b'fixture\r\n')))
        self.api = Mock()
        self.kernel = Mock()
        self.kernel.CreateJobObjectW.return_value = 100
        self.enterContext(patch.object(win, '_native', return_value=(self.api, self.kernel)))

    def test_approved_argv_environment_and_output(self):
        for name in ('git.exe', 'python.exe', 'node.exe', 'npm.cmd'):
            (self.root / name).touch()
        unsafe = {key: str(self.root) for key in ('PATH', 'PATHEXT', 'COMSPEC', 'SYSTEMROOT', 'ProgramFiles',
                                                 'NODE_OPTIONS', 'OPENAI_API_KEY', 'PYTHONPATH', 'GIT_CONFIG')}
        for command, expected in [('npm run build', [str(self.node), str(self.cli), '--prefix', '.', 'run', 'build']),
                                  ('node --test', [str(self.node), '--test']),
                                  ('pytest -q', [str(self.python), '-m', 'pytest', '-q']),
                                  ('git diff', [str(self.git)])]:
            with self.subTest(command=command), patch.dict(os.environ, unsafe), patch('shutil.which', side_effect=AssertionError):
                self.requests.clear()
                result = self.run_command(command)
                self.assertTrue(result['ok'], result)
                argv, cwd, env, stopped, recheck = self.start.call_args.args
                self.assertTrue(callable(recheck))
                self.assertEqual(argv[:len(expected)], expected)
                self.assertEqual(self.requests, [('terminal', json.dumps(argv)), ('output', 'fixture\n')])
                self.assertEqual(cwd, self.root)
                self.assertIs(stopped, self.stopped)
                self.assertNotIn(str(self.root), str(env))
                self.assertEqual(env['USERPROFILE'], env['TEMP'])
                self.assertEqual(env['SystemRoot'], str(self.system))
                self.assertEqual(env['PYTHONSAFEPATH'], '1')
                self.assertEqual(env['PATHEXT'], '.EXE;.CMD' if command.startswith('npm ') else '.EXE')
                self.assertEqual(env['NoDefaultCurrentDirectoryInExePath'], '1')
                self.assertNotIn('OPENAI_API_KEY', env)
                self.assertNotIn('NODE_OPTIONS', env)
                if command == 'git diff':
                    self.assertEqual(env['GIT_DIR'], '.git')
                    self.assertIn('--no-ext-diff', argv)
                    self.assertIn('--no-textconv', argv)

    def test_focused_checks_use_only_installed_git_bash_node_and_rust_toolchain(self):
        self.folders[0x28] = self.home
        bash = self.programs / 'Git/usr/bin/bash.exe'
        rust = self.home / '.rustup/toolchains/nightly-2026-08-15-x86_64-pc-windows-msvc/bin'
        for tool in (bash, rust / 'cargo.exe', rust / 'rustc.exe', rust / 'rustdoc.exe'):
            tool.parent.mkdir(parents=True, exist_ok=True)
            tool.touch()
        (self.root / 'rust-toolchain.toml').write_text('[toolchain]\nchannel = "nightly-2026-08-15"\n')
        for command, binary, script in [('bash scripts/setup-vendor.sh --check', bash, 'scripts/setup-vendor.sh'),
                                        ('node gui/test.js', self.node, 'gui/test.js'),
                                        ('cargo test', rust / 'cargo.exe', 'Cargo.toml')]:
            with self.subTest(command=command), patch('platform.machine', return_value='AMD64'):
                self.requests.clear()
                self.tools = ProjectTools(self.tools.project, self.approve, self.stopped)
                (self.root / script).parent.mkdir(parents=True, exist_ok=True)
                (self.root / script).touch()
                result = self.run_command(command)
                self.assertTrue(result['ok'], result)
                argv, cwd, env, _, recheck = self.start.call_args.args
                self.assertTrue(callable(recheck))
                self.assertEqual(argv, [str(binary), *command.split()[1:]])
                self.assertEqual([kind for kind, _ in self.requests], ['read', 'terminal', 'output'])
                self.assertEqual(json.loads(self.requests[1][1]), argv)
                self.assertEqual(cwd, self.root)
                if command.startswith('cargo '):
                    self.assertEqual(env['RUSTC'], str(rust / 'rustc.exe'))
                    self.assertEqual(env['RUSTDOC'], str(rust / 'rustdoc.exe'))
        self.start.reset_mock()
        os.link(rust / 'rustdoc.exe', self.root / 'linked.exe')
        with patch('platform.machine', return_value='AMD64'):
            self.assertFalse(self.run_command('cargo test')['ok'])
        self.start.assert_not_called()

    def test_restricted_make_uses_only_the_installed_executable_and_reviewed_makefile(self):
        (self.root / 'make.exe').touch()
        (self.root / 'Makefile').write_text('check:\n', encoding='utf-8')
        self.folders[0x2a] = self.home / 'Program Files (x86)'
        binary = self.folders[0x2a] / 'GnuWin32/bin/make.exe'
        with patch.dict(os.environ, PATH=str(self.root)):
            self.assertFalse(self.run_command('make -k check')['ok'])
            self.start.assert_not_called()
            binary.parent.mkdir(parents=True)
            binary.touch()
            result = self.run_command('make -k check')
        self.assertTrue(result['ok'], result)
        argv = self.start.call_args.args[0]
        self.assertEqual(argv[:2], [str(binary), '-f'])
        self.assertEqual(argv[2].lower(), 'makefile')
        self.assertEqual(argv[3:], ['-k', 'check'])
        self.assertEqual(self.requests[-2], ('terminal', json.dumps(argv)))

    def test_never_falls_back_to_aliases_batch_files_or_project_tools(self):
        self.node.unlink()
        for path in (self.node.with_suffix('.cmd'), self.node.parent / 'npm.cmd', self.root / 'node.exe'):
            path.touch()
        for command in ('npm test', 'npm.cmd test', 'node --test', 'cmd /c git status', 'git status & dir',
                        'powershell', 'python -c pass', 'py -m pytest', 'npm test\n', 'git.exe status'):
            self.assertIn('error', self.run_command(command), command)
        self.folders[0x26] = self.root
        (self.root / 'Git/cmd').mkdir(parents=True)
        (self.root / 'Git/cmd/git.exe').touch()
        self.assertIn('error', self.run_command('git status'))
        self.assertFalse(self.requests)
        self.start.assert_not_called()

    def test_git_for_windows_with_lfs_uses_only_a_verified_standalone_wrapper(self):
        other = self.programs / 'Git/bin/git.exe'
        other.parent.mkdir()
        other.touch()
        (self.root / 'git.exe').touch()
        with patch('shutil.which', side_effect=AssertionError), patch.dict(os.environ, PATH=str(self.root)):
            self.assertEqual(win.resolve(self.tools.project, 'git'), [str(self.git)])
            # The installer links the cmd wrapper to git-lfs.exe on NTFS.
            os.link(self.git, self.git.with_name('git-lfs.exe'))
            result = self.run_command('git diff')
            self.assertTrue(result['ok'], result)
            self.assertEqual(self.start.call_args.args[0][0], str(other))
            args = project_command._arguments('git status --short')[1]
            for path in (other, self.git, self.root / 'git.exe'):
                detail = json.dumps([str(path), *args])
                self.assertEqual(project_command.routine_command(self.tools.project, detail), path == other)
            self.start.reset_mock()
            self.requests.clear()
            os.link(other, self.root / 'alias.exe')
            self.assertFalse(self.run_command('git diff')['ok'])
            self.start.assert_not_called()
            self.assertFalse(self.requests)

    def test_default_per_user_python_and_profile_exclusion(self):
        self.python.unlink()
        local = self.folders[0x1c] / 'Python/pythoncore-3.14-64/python.exe'
        local.parent.mkdir(parents=True)
        local.touch()
        self.assertTrue(self.run_command()['ok'])
        self.assertEqual(json.loads(self.requests[0][1])[0], str(local))
        self.requests.clear()
        self.folders[0x1c] = self.home / 'profile'
        other = self.folders[0x1c] / 'Programs/Python/Python313/python.exe'
        other.parent.mkdir(parents=True)
        other.touch()
        self.assertIn('error', self.run_command())
        self.assertFalse(self.requests)

    def test_pipe_limits_inherited_writer_timeout_and_stop_never_return_partial_bytes(self):
        job = win.WindowsJob(self.tools.project)
        self.addCleanup(job.close)
        self.api.WAIT_OBJECT_0 = self.api.WaitForSingleObject.return_value = 0
        for available in (0, project_command._OUTPUT + 1):
            self.api.PeekNamedPipe.return_value = (available, 0)
            with self.assertRaisesRegex(ProjectError, 'withheld.*32 KiB' if available else 'withheld'):
                job._collect(21, 11, self.stopped)
        with patch.object(project_command, 'TIMEOUT', 0), self.assertRaisesRegex(ProjectError, 'timed out'):
            job._collect(21, 11, self.stopped)
        self.stopped.set()
        with self.assertRaisesRegex(ProjectError, 'stopped'):
            job._collect(21, 11, self.stopped)
        self.api.ReadFile.assert_not_called()

    def test_workspace_job_discards_large_logs_but_requires_eof_and_the_real_status(self):
        job = win.WindowsJob(self.tools.project)
        self.addCleanup(job.close)
        self.api.WAIT_OBJECT_0 = self.api.WaitForSingleObject.return_value = 0
        self.api.GetExitCodeProcess.return_value = 16
        self.api.ERROR_BROKEN_PIPE = 109
        eof = BrokenPipeError()
        eof.winerror = 109
        cap = project_command._OUTPUT
        self.api.PeekNamedPipe.side_effect = [(cap + 100, 0), (100, 0), eof]
        self.api.ReadFile.side_effect = [(b'x' * cap, 0), (b'x' * 100, 0)]
        self.assertEqual(job._collect(21, 11, self.stopped, drain=True), (16, None))
        self.assertEqual(self.api.ReadFile.call_count, 2)

    def test_queue_flag_does_not_relax_git_install_or_selector_output(self):
        script = self.root / project_command.QUEUE_SCRIPT
        script.parent.mkdir(parents=True)
        script.write_text('// fixture')
        self.start.return_value = (0, b'never-share\xff')
        for command in ('git diff', 'npm ci', 'node scripts/chain/queue.mjs --list',
                        'node scripts/chain/queue.mjs --next', 'node scripts/chain/queue.mjs --ready 01-baseline'):
            with self.subTest(command=command):
                self.start.reset_mock()
                with self.assertRaisesRegex(ProjectError, 'withheld'):
                    project_command.run(self.tools.project, command, self.tools._ask, self.stopped,
                                        consent_read=self.tools._consent, queue_check=True)
                self.start.assert_called_once()
                self.assertEqual(self.start.call_args.kwargs, {})

    def test_queue_check_rejects_missing_status_or_invalid_capture(self):
        for code, raw in ((None, b'\xff'), (0, None), (0, b'x' * (1024 * 1024 + 1))):
            with self.subTest(code=code, size=len(raw) if raw else None):
                self.start.return_value = (code, raw)
                with self.assertRaisesRegex(ProjectError, 'withheld'):
                    project_command.run(self.tools.project, 'node --test', self.tools._ask, self.stopped,
                                        consent_read=self.fail, queue_check=True)

    def test_queue_job_needs_eof_and_an_exit_within_the_hard_cap(self):
        self.mock_native_spawn()
        self.api.CreateProcess.return_value = (21, 22, 23, 24)
        self.kernel.ResumeThread.return_value = 1
        self.api.WAIT_OBJECT_0 = self.api.WaitForSingleObject.return_value = 0
        self.api.GetExitCodeProcess.return_value = 19
        self.api.ReadFile.side_effect = lambda reader, size: (b'x' * size, 0)
        eof = BrokenPipeError()
        self.api.ERROR_BROKEN_PIPE = eof.winerror = 109

        def run():
            return project_command.run(self.tools.project, 'npm run check', self.tools._ask, self.stopped,
                                       consent_read=self.fail, queue_check=True)

        for end in (eof, (0, 0), (1, 0)):  # Complete, inherited writer, or one byte over the cap.
            with self.subTest(end=end):
                self.api.reset_mock()
                self.api.CreatePipe.side_effect = [(11, 12), (13, 14)]
                self.api.PeekNamedPipe.side_effect = [(32 * 1024, 0)] * 32 + [end]
                if end is eof:
                    self.assertEqual(run(), (19, None))
                    self.api.GetExitCodeProcess.assert_called_once_with(21)
                else:
                    with self.assertRaisesRegex(ProjectError, 'withheld.*1 MiB' if end == (1, 0) else 'withheld'):
                        run()
                    self.api.GetExitCodeProcess.assert_not_called()
                self.api.CreateProcess.assert_called_once()
                self.assertCountEqual([call.args[0] for call in self.api.CloseHandle.call_args_list],
                                      [11, 12, 13, 14, 21, 22, 100])
                self.assertFalse(self.pins)

    def test_unavailable_job_support_fails_without_approval(self):
        self.kernel.SetInformationJobObject.return_value = 0
        self.assertIn('Windows', self.run_command()['error'])
        self.assertFalse(self.requests)
        self.api.CloseHandle.assert_called_once_with(100)
        self.start.assert_not_called()

    def test_system_files_may_have_component_store_links_but_tools_cannot(self):
        os.link(self.system / 'System32/cmd.exe', self.system / 'component')
        self.assertTrue(self.run_command()['ok'])
        self.requests.clear()
        os.link(self.cli, self.root / 'entry.js')
        self.assertIn('error', self.run_command('npm test'))
        self.assertFalse(self.requests)

    def test_job_setup_failure_closes_handle_even_on_native_exception(self):
        self.kernel.SetInformationJobObject.side_effect = OSError
        self.assertIn('Windows', self.run_command()['error'])
        self.api.CloseHandle.assert_called_once_with(100)
        self.assertFalse(self.requests)

    def test_deny_stop_or_changed_cli_never_starts(self):
        for decide in (lambda: False, lambda: self.cli.write_bytes(b'changed') and True,
                       lambda: self.stopped.set() or True):
            self.tools._approve = lambda *args: decide()
            self.assertIn('error', self.run_command('npm test'))
        self.start.assert_not_called()
        self.assertEqual(self.api.CloseHandle.call_count, 3)

    def test_directory_swap_during_executable_recheck_never_reaches_launch(self):
        versions = project_command._versions

        def swap(argv, command):
            result = versions(argv, command)
            if self.requests:
                self.root.rename(self.home / 'old')
                self.root.mkdir()
            return result

        with patch.object(project_command, '_versions', side_effect=swap):
            self.assertIn('error', self.run_command())
        self.start.assert_not_called()

    def test_directory_pin_forbids_delete_sharing_and_closes_unadopted_handle(self):
        crt = Mock()
        crt.open_osfhandle.side_effect = OSError
        self.api.CreateFile.return_value = 42
        with patch.dict(sys.modules, msvcrt=crt), self.assertRaises(OSError):
            with win._directory(self.api, self.root):
                self.fail('Cannot verify the handle')
        path, access, share, _, _, flags, _ = self.api.CreateFile.call_args.args
        self.assertEqual(path, str(self.root))
        self.assertTrue(access & 1)  # FILE_LIST_DIRECTORY, not just attribute access.
        self.assertFalse(share & 4)  # FILE_SHARE_DELETE
        self.assertTrue(flags & 0x00200000)  # FILE_FLAG_OPEN_REPARSE_POINT
        self.api.CloseHandle.assert_called_once_with(42)

    def mock_native_spawn(self):
        self.enterContext(patch.object(win.WindowsJob, 'run', self.real_run))
        self.enterContext(patch.object(os, 'set_handle_inheritable', create=True))
        self.enterContext(patch.object(subprocess, 'STARTUPINFO', create=True, side_effect=lambda **kw: kw))
        self.pins = []

        @contextmanager
        def directory(api, path):
            self.pins.append(path)
            try:
                yield path.lstat()
            finally:
                self.pins.remove(path)

        self.enterContext(patch.object(win, '_directory', side_effect=directory))

    def test_changed_inputs_or_local_stop_during_suspended_worker_check_never_resume(self):
        self.mock_native_spawn()
        self.enterContext(patch.object(win.WindowsJob, '_collect', return_value=(0, b'')))
        script = self.root / project_command.QUEUE_SCRIPT
        script.parent.mkdir(parents=True)
        script.write_text('// fixture')
        for change in ('selector', 'npm', 'system', 'stop', 'directory'):
            with self.subTest(change=change):
                self.api.reset_mock()
                self.kernel.reset_mock()
                self.api.CreatePipe.side_effect = [(11, 12), (13, 14)]
                self.api.CreateProcess.return_value = (21, 22, 23, 24)
                self.kernel.ResumeThread.return_value = 1
                self.stopped.clear()
                changed = Event()

                def race():
                    if self.kernel.AssignProcessToJobObject.called and not changed.is_set():
                        changed.set()
                        if change == 'directory':
                            self.root.rename(self.home / 'old')
                            self.root.mkdir()
                        elif change == 'stop':
                            self.stopped.set()  # Local Stop as a running journal snapshot returns.
                        elif change == 'system':
                            (self.system / 'System32/cmd.exe').write_bytes(b'changed')
                        else:
                            (self.cli if change == 'npm' else script).write_text('// replaced during wait')
                    return False

                self.stopped.is_set_now = race
                command = 'node scripts/chain/queue.mjs --list' if change == 'selector' else 'npm test'
                result = self.run_command(command)
                self.assertTrue(changed.is_set())
                self.kernel.ResumeThread.assert_not_called()
                self.api.WaitForSingleObject.assert_called_once_with(21, 2000)
                self.assertCountEqual([call.args[0] for call in self.api.CloseHandle.call_args_list],
                                      [11, 12, 13, 14, 21, 22, 100])
                self.assertFalse(self.pins)
                self.assertIn('error', result)

    def test_changed_cli_while_pinning_cannot_reach_create_process(self):
        self.mock_native_spawn()
        self.api.CreatePipe.side_effect = [(11, 12), (13, 14)]
        self.api.CreateProcess.side_effect = OSError
        subprocess.STARTUPINFO.side_effect = lambda **kw: self.cli.write_text('// changed') and kw
        result = self.run_command('npm test')
        self.assertEqual(self.cli.read_text(), '// changed')
        self.api.CreateProcess.assert_not_called()
        self.assertFalse(self.pins)
        self.assertIn('changed', result['error'])

    def test_native_spawn_is_suspended_until_bound_and_closes_all_handles(self):
        self.mock_native_spawn()
        for assigned, swapped, stopped in ((True, False, False), (False, False, False),
                                           (True, False, True), (True, True, False)):
            with self.subTest(assigned=assigned, swapped=swapped, stopped=stopped):
                self.api.reset_mock()
                self.kernel.reset_mock()
                self.requests.clear()
                order = []
                held = []
                # Remote Stop after job assignment, while the local poll still says running.
                self.stopped.is_set_now = lambda: stopped and 'assign' in order

                def create(*args):
                    held.extend(self.pins)
                    if swapped:  # Even if the filesystem didn't honor the pins, don't resume.
                        self.root.rename(self.home / 'old')
                        self.root.mkdir()
                    return 21, 22, 23, 24

                self.api.CreatePipe.side_effect = [(11, 12), (13, 14)]
                self.api.CreateProcess.side_effect = create
                self.kernel.AssignProcessToJobObject.side_effect = lambda *args: order.append('assign') or assigned
                self.kernel.ResumeThread.side_effect = lambda *args: order.append('resume') or 1
                self.api.WAIT_OBJECT_0 = self.api.WaitForSingleObject.return_value = 0
                self.api.GetExitCodeProcess.return_value = 0
                self.api.ERROR_BROKEN_PIPE = 109
                eof = BrokenPipeError()
                eof.winerror = 109
                self.api.PeekNamedPipe.side_effect = [(3, 0), eof]
                self.api.ReadFile.return_value = (b'ok\n', 0)
                result = self.run_command()
                self.assertEqual(held, list(reversed((self.root, *self.root.parents))))
                exe, text, _, _, inherit, flags, env, cwd, startup = self.api.CreateProcess.call_args.args
                self.assertEqual(exe, str(self.python))
                self.assertEqual(text, subprocess.list2cmdline(json.loads(self.requests[0][1])))
                self.assertTrue(flags & 4)  # CREATE_SUSPENDED
                settings = self.kernel.SetInformationJobObject.call_args.args
                self.assertEqual(settings[1], 9)
                self.assertEqual(settings[2]._obj.basic.flags, 0x2000)  # KILL_ON_JOB_CLOSE only.
                self.assertTrue(inherit)
                self.assertEqual(startup['lpAttributeList']['handle_list'], [startup['hStdInput'], startup['hStdOutput']])
                self.assertEqual(startup['hStdOutput'], startup['hStdError'])
                self.assertCountEqual([call.args[0] for call in self.api.CloseHandle.call_args_list],
                                      [11, 12, 13, 14, 21, 22, 100])
                self.assertFalse(self.pins)
                if assigned and not swapped and not stopped:
                    self.assertEqual(order, ['assign', 'resume'])
                    self.assertEqual(result['output'], 'ok\n')
                else:
                    self.assertEqual(order, ['assign'])
                    if stopped:
                        self.assertIn('stopped', result['error'])
                    if not assigned:
                        self.api.TerminateProcess.assert_called_once_with(21, 1)
                    self.assertIn('error', result)


@unittest.skipUnless(os.name == 'nt', 'requires real Win32 job objects')
class NativeWindowsTests(_Fixture):
    def setUp(self):
        super().setUp()
        # Hosted CI's interpreter need not be in a supported installation directory.
        resolve = win.resolve
        self.enterContext(patch.object(win, 'resolve', side_effect=lambda project, name:
                                       [sys.executable] if name == 'python3' else resolve(project, name)))
        self.script = self.root / 'test_run.py'

    def test_bundled_npm_cli_runs_a_local_cmd_shim_when_installed(self):
        try:
            argv = win.resolve(self.tools.project, 'npm')
        except ProjectError:
            self.skipTest('Node and npm not installed under Program Files')
        (self.root / 'package.json').write_text(json.dumps({'name': 'fixture', 'scripts': {'test': 'suite-shim'}}))
        shim = self.root / 'node_modules/.bin/suite-shim.cmd'
        shim.parent.mkdir(parents=True)
        shim.write_text('@node test.js\n')
        (self.root / 'test.js').write_text('console.log("npm fixture")')
        result = self.run_command('npm test')
        self.assertTrue(result['ok'], result)
        self.assertEqual(json.loads(self.requests[0][1]), [*argv, '--prefix', '.', 'test'])
        self.assertIn('npm fixture', result['output'])
        self.assertEqual(self.requests[1], ('output', result['output']))

    def test_create_process_holds_project_and_ancestor_against_rename(self):
        import _winapi
        nested = self.root / 'nested'
        nested.mkdir()
        (nested / 'test_run.py').write_text(
            "import unittest\nfrom pathlib import Path\n"
            "class Pinned(unittest.TestCase):\n"
            "    def test_cwd(self):\n"
            "        self.assertEqual(Path.cwd().name, 'nested')\n"
            "        print('pinned fixture')\n")
        self.tools = ProjectTools(Project(nested), self.approve, self.stopped)
        create = _winapi.CreateProcess

        def attempt(*args):
            for path in (nested, self.root):
                with self.assertRaises(PermissionError):
                    path.rename(path.with_name('moved'))
            return create(*args)

        with patch.object(_winapi, 'CreateProcess', side_effect=attempt) as launch:
            result = self.run_command()
        launch.assert_called_once()
        self.assertTrue(result['ok'], result)
        self.assertIn('pinned fixture', result['output'])
        self.root.rename(self.home / 'released')

    def test_approved_fixture_uses_exact_argv_and_isolated_environment(self):
        self.script.write_text(
            "import os, sys, unittest\n"
            "class Isolated(unittest.TestCase):\n"
            "    def test_environment(self):\n"
            "        self.assertEqual(sys.stdin.read(), '')\n"
            "        self.assertNotIn('NODE_OPTIONS', os.environ)\n"
            "        self.assertEqual(os.environ['USERPROFILE'], os.environ['TEMP'])\n"
            "        print('fixture passed')\n")
        with patch.dict(os.environ, {'NODE_OPTIONS': 'fixture'}):
            result = self.run_command()
        self.assertTrue(result['ok'], result)
        self.assertIn('fixture passed', result['output'])
        self.assertEqual(json.loads(self.requests[0][1]), [sys.executable, '-m', 'unittest'])
        self.assertEqual(self.requests[1], ('output', result['output']))

    def test_stop_timeout_and_overflow_kill_the_worker_and_withhold_output(self):
        import _winapi
        marker = self.root / 'ready'
        for mode in ('stop', 'timeout', 'overflow'):
            with self.subTest(mode=mode):
                self.stopped.clear()
                marker.unlink(missing_ok=True)
                self.requests.clear()
                (self.root / 'worker.py').write_text("import os,time\nfrom pathlib import Path\n"
                                                    "Path('pid').write_text(str(os.getpid()))\n"
                                                    "Path('pid').replace('ready')\ntime.sleep(20)\n")
                self.script.write_text("import subprocess,sys,time\nfrom pathlib import Path\n"
                                       "subprocess.Popen([sys.executable, 'worker.py'])\n"
                                       "while not Path('ready').exists(): time.sleep(.02)\n"
                                       f"print('x' * {100000 if mode == 'overflow' else 1}, flush=True)\ntime.sleep(20)\n")
                replies = []
                thread = Thread(target=lambda: replies.append(self.run_command()))
                with patch.object(project_command, 'TIMEOUT', 3 if mode == 'timeout' else 8):
                    thread.start()
                    try:
                        deadline = time.monotonic() + 5
                        while thread.is_alive() and time.monotonic() < deadline and not marker.exists():
                            time.sleep(.02)
                        if mode == 'stop':
                            self.stopped.set()
                        thread.join(5)
                        self.assertFalse(thread.is_alive())
                    finally:
                        self.stopped.set()
                        thread.join(3)
                expected = {'stop': 'stopped', 'timeout': 'timed out', 'overflow': 'withheld'}[mode]
                self.assertIn(expected, replies[0]['error'].lower())
                self.assertEqual([kind for kind, _ in self.requests], ['terminal'])
                pid = int(marker.read_text())
                try:
                    handle = _winapi.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
                except OSError as error:
                    self.assertEqual(error.winerror, 87)  # PID no longer exists
                else:
                    try:
                        self.assertEqual(_winapi.WaitForSingleObject(handle, 1000), _winapi.WAIT_OBJECT_0)
                    finally:
                        _winapi.CloseHandle(handle)
