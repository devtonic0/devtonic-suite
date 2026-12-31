"""Real short-lived processes in disposable projects. No account or build commands."""
import errno
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import tempfile
from textwrap import indent
from threading import Event, Thread
import time
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import project_command
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.project_tools import ProjectTools


_NPM = os.name == 'posix' and all(shutil.which(tool, path=project_command._PATH) for tool in ('npm', 'node'))


class QueueCheckPolicyTests(unittest.TestCase):
    def test_only_admitted_focused_checks_support_status_without_output(self):
        supported = ('make', 'make -k check', 'make -j2 test', 'make -j 2 -k verify', 'make build check',
                     'cargo test', 'cargo check --quiet', 'cargo build --manifest-path api/Cargo.toml',
                     'npm test', 'npm run test:unit', 'npm run lint', 'npm run build', 'npm run typecheck',
                     'pytest -q', 'python -m unittest', 'python3 -m unittest discover -s tests -v',
                     'node --test', 'node --test tests/one.mjs', 'node --check scripts/chain/queue.mjs',
                     'node gui/test.js', 'bash scripts/setup-vendor.sh --check')
        excluded = ('make --version', 'make -j', 'make -j0', 'make -j33 check', 'make -C .. check',
                    'make -f other', 'make --eval=check:', 'make test=1', 'make check && make build',
                    'npm ci', 'git status', 'git diff --check', 'git restore -- src/file.txt',
                    'node scripts/chain/queue.mjs --list', 'node scripts/chain/queue.mjs --next',
                    'node scripts/chain/queue.mjs --ready 01-baseline', 'node --test scripts/chain/queue.mjs',
                    'node --check ../other.js', 'node gui/test.js --extra', 'cargo test -- --list',
                    'npm test; ls', 'python -m pip', 'bash scripts/gate.sh --check', None, ['npm', 'test'])
        with patch.object(project_command, '_argv', side_effect=AssertionError):
            for command in (*supported, *excluded):
                with self.subTest(command=command):
                    self.assertIs(project_command.queue_check_supported(command), command in supported)


@unittest.skipUnless(os.name == 'posix' and (sys.platform == 'darwin' or hasattr(os, 'waitid')
                                             and hasattr(os, 'WNOWAIT')), 'requires POSIX process groups')
class ProjectCommandTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home), 'HERMES_HOME': str(self.home / '.suite'),
                                                'TMPDIR': str(self.home)}))
        self.root = self.home / 'repo'
        self.root.mkdir()
        self.script = self.root / 'test_run.py'
        self.stopped = Event()
        self.requests = []
        self.decide = lambda kind: True
        self.tools = ProjectTools(Project(self.root), self.approve, self.stopped)

    def approve(self, kind, summary, detail):
        self.requests.append((kind, summary, detail))
        return self.decide(kind)

    @property
    def kinds(self):
        return [kind for kind, _, _ in self.requests]

    def run_command(self, command='python -m unittest'):
        return self.tools.call('terminal', {'command': command})

    def write_case(self, body):
        # Empty discovery exits with status 5 on newer Python versions.
        self.script.write_text('import unittest\nclass Fixture(unittest.TestCase):\n    def test_run(self):\n'
                               + indent(body, '        '), encoding='utf-8')

    def test_no_nonreaping_wait_support_fails_before_consent(self):
        with patch.object(os, 'waitid', None, create=True), patch.object(select, 'kqueue', None, create=True):
            self.assertIn('wait', self.run_command()['error'])
        self.assertFalse(self.requests)

    def test_darwin_kqueue_fallback_keeps_leader_waitable_until_cleanup(self):
        queue = Mock()
        queue.control.side_effect = [[], [], [object()]]
        with patch.object(sys, 'platform', 'darwin'), patch.object(os, 'waitid', None, create=True), \
                patch.multiple(select, create=True, kqueue=Mock(return_value=queue), kevent=Mock(),
                               KQ_FILTER_PROC=-5, KQ_EV_ADD=1, KQ_NOTE_EXIT=2):
            with project_command._exit_probe(1234) as exited:
                self.assertFalse(exited())
                self.assertTrue(exited())
                self.assertTrue(exited())  # Drain all buffered output after a one-shot notification.
            select.kevent.assert_called_once_with(1234, filter=-5, flags=1, fflags=2)
            queue.close.assert_called_once()

    def test_only_darwin_lone_zombie_allows_killpg_eperm_and_always_reaps(self):
        for platform, error, leader, members, allowed in (
                ('darwin', errno.EPERM, ProcessLookupError, [1234], True),
                ('darwin', errno.EPERM, 1234, [1234], False),
                ('darwin', errno.EPERM, ProcessLookupError, [5678, 1234], False),
                ('darwin', errno.EPERM, ProcessLookupError, [5678], False),
                ('darwin', errno.EPERM, ProcessLookupError, [], False),
                ('darwin', errno.EACCES, ProcessLookupError, [1234], False),
                ('linux', errno.EPERM, ProcessLookupError, [1234], False)):
            process = Mock(pid=1234, returncode=2)

            def deny(pgid, sig):
                process.wait.assert_not_called()
                process.poll.assert_not_called()
                raise PermissionError(error, 'group signal denied')

            def list_group(pgid, buffer, size):
                self.assertEqual(pgid, process.pid)
                self.assertGreaterEqual(size, 8)  # Room to distinguish a second member.
                buffer[:len(members)] = members
                return len(members)

            with (
                self.subTest(platform=platform, error=error, leader=leader, members=members),
                patch.object(sys, 'platform', platform), patch.object(project_command, '_posix_cwd'),
                patch('subprocess.Popen', return_value=process), patch.object(project_command, '_collect', return_value=b'out'),
                patch.object(os, 'killpg', side_effect=deny) as kill, patch.object(os, 'getpgid', side_effect=[leader]),
                patch('ctypes.CDLL') as library,
            ):
                library.return_value.proc_listpgrppids.side_effect = list_group
                if allowed:
                    self.assertEqual(project_command._posix([], 3, {}, self.stopped), (2, b'out'))
                else:
                    with self.assertRaises(PermissionError):
                        project_command._posix([], 3, {}, self.stopped)
                kill.assert_called_once_with(process.pid, signal.SIGKILL)
                process.stdout.close.assert_called_once()
                process.wait.assert_called_once_with(timeout=2)

    @unittest.skipUnless(sys.platform == 'darwin', 'requires macOS EVFILT_PROC')
    def test_darwin_native_exit_notification_without_waitid(self):
        self.write_case("print('darwin fixture')\n")
        # Project._folder deliberately hides OS errors. Keep only the failing
        # function, line and errno for the native test, never paths or output.
        posix = project_command._posix
        failures = []

        def diagnose(*args):
            try:
                return posix(*args)
            except OSError as error:
                tb = error.__traceback__
                while tb.tb_next:
                    tb = tb.tb_next
                failures.append((tb.tb_frame.f_code.co_name, tb.tb_lineno, error.errno))
                raise

        with patch.object(os, 'waitid', None, create=True), patch.object(project_command, '_posix', diagnose):
            result = self.run_command()
        self.assertFalse(failures, failures)
        self.assertTrue(result['ok'], result)
        self.assertIn('darwin fixture', result['output'])

    def test_darwin_unverified_thread_directory_is_cleared_without_launching(self):
        change = Mock(return_value=0)  # Reports success but '.' is not the approved directory.
        with patch.object(sys, 'platform', 'darwin'), patch('ctypes.CDLL') as library, \
                patch('subprocess.Popen', side_effect=OSError) as start:
            library.return_value.pthread_fchdir_np = change
            setattr(library.return_value, '__pthread_fchdir', change)
            result = self.run_command()
        self.assertIn('error', result)
        start.assert_not_called()
        self.assertEqual(len(change.call_args_list), 2)
        self.assertGreaterEqual(change.call_args_list[0].args[0], 0)
        change.assert_called_with(-1)

    def test_darwin_missing_native_directory_binding_never_falls_back_to_path(self):
        with patch.object(sys, 'platform', 'darwin'), patch('ctypes.CDLL', side_effect=OSError), \
                patch('subprocess.Popen', side_effect=OSError) as start:
            self.assertIn('error', self.run_command())
        start.assert_not_called()

    def test_renaming_project_at_spawn_cannot_redirect_the_child(self):
        before = Path.cwd()
        old = self.home / 'old'
        marker = "from pathlib import Path\nPath('ran').touch()\n"
        self.script.write_text(marker, encoding='utf-8')
        launch = subprocess.Popen

        def swap(*args, **options):
            self.root.rename(old)
            self.root.mkdir()
            self.script.write_text(marker, encoding='utf-8')
            return launch(*args, **options)

        with patch('subprocess.Popen', side_effect=swap) as start:
            result = self.run_command()
        self.assertFalse((self.root / 'ran').exists())
        self.assertTrue((old / 'ran').exists(), result)
        self.assertNotIn('preexec_fn', start.call_args.kwargs)
        self.assertEqual(Path.cwd(), before)
        self.assertEqual(self.kinds, ['terminal'])  # No output after the root changed.

    def test_edit_then_test_with_clean_environment_exact_argv_and_separate_output(self):
        source = '''import os, sys, unittest
from pathlib import Path
class TestFixture(unittest.TestCase):
    def test_environment(self):
        self.assertTrue(Path('test_run.py').is_file())
        self.assertEqual(sys.stdin.read(), '')
        for name in ('OPENAI_API_KEY', 'HERMES_HOME', 'NODE_OPTIONS', 'PYTHONPATH', 'LD_LIBRARY_PATH', 'SSH_AUTH_SOCK'):
            self.assertNotIn(name, os.environ)
        self.assertFalse((Path.home() / 'private').exists())
        print('fixture succeeded')
'''
        self.script.write_text(source.replace('succeeded', 'pending'), encoding='utf-8')
        (self.home / 'private').touch()
        self.tools.call('read_file', {'path': self.script.name})
        result = self.tools.call('edit_file', {'path': self.script.name, 'old_string': 'pending', 'new_string': 'succeeded'})
        self.assertTrue(result['ok'], result)
        before = Path.cwd()
        with patch.dict(os.environ, {'PATH': str(self.root), 'OPENAI_API_KEY': 'fake-test-value',
                                    'NODE_OPTIONS': 'fixture', 'PYTHONPATH': 'fixture', 'SSH_AUTH_SOCK': 'fixture',
                                    'LD_LIBRARY_PATH': 'fixture'}), patch('subprocess.Popen', wraps=subprocess.Popen) as start:
            result = self.run_command()
            self.assertEqual(os.environ['PATH'], str(self.root))
        self.assertEqual(Path.cwd(), before)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['exit_code'], 0)
        self.assertIn('fixture succeeded', result['output'])
        self.assertEqual(self.kinds, ['read', 'edit', 'terminal', 'output'])
        self.assertEqual(result['output'], self.requests[-1][2])
        argv = json.loads(self.requests[-2][2])
        self.assertEqual(argv, list(start.call_args.args[0]))
        self.assertTrue(Path(argv[0]).is_absolute())
        self.assertEqual(argv[1:], ['-m', 'unittest'])
        self.assertNotIn('fake-test-value', str((self.requests, result)))
        self.assertNotIn(str(self.home), start.call_args.kwargs['env']['PATH'])
        self.assertEqual(start.call_args.kwargs['stdin'], subprocess.DEVNULL)
        self.assertFalse(start.call_args.kwargs.get('shell'))
        self.assertTrue(start.call_args.kwargs['start_new_session'])
        for warning in ('privileges', 'project scripts', 'other files', 'not a sandbox'):
            self.assertIn(warning, self.requests[-2][1].lower())

    def test_exact_command_set_never_approves_a_shell_or_injection(self):
        self.decide = lambda kind: False
        with patch('subprocess.Popen', side_effect=AssertionError) as start:
            for command in ('git status', 'git diff --stat', 'git diff', 'pytest -q', 'python -m unittest',
                            'python3 -m unittest discover -s tests', 'npm test', 'npm run build'):
                if command.startswith('npm') and not _NPM:
                    continue
                with self.subTest(command=command):
                    self.requests.clear()
                    self.assertIn('error', self.run_command(command))
                    self.assertEqual(self.kinds, ['terminal'])
                    self.assertIn(command, self.requests[0][1])
            self.requests.clear()
            for command in ('sh', '/usr/bin/git status', 'python -c print(0)', 'python ./script.py', 'python -m pip',
                            'npm test\n', 'npm test; ls', 'npm test -- --watch', 'npm run deploy', 'npx test',
                            'npm install', 'sudo make', 'git push', 'git clean', 'git diff --output=x',
                            'git -c user.name=bad status', 'pytest --basetemp=src', 'pytest ../../outside',
                            'pytest -p plugin', 'pytest\u202e', 'git\tstatus', 'git status\x00', 'git status | cat',
                            ['npm', 'test'], None, False, 'x' * 10000):
                self.assertIn('error', self.run_command(command), command)
            self.assertIn('error', self.tools.call('terminal', {'command': 'npm test', 'cwd': '..'}))
            self.assertEqual(self.requests, [])
            start.assert_not_called()

    @unittest.skipUnless(shutil.which('node', path=project_command._PATH), 'needs system Node')
    def test_exact_node_test_file_syntax_check_and_fixed_selector_in_an_isolated_project(self):
        folder = self.root / 'scripts/chain'
        folder.mkdir(parents=True)
        # These are inert fixtures, not a dispatcher or an actual queue.
        (folder / 'queue.test.mjs').write_text("import test from 'node:test'; test('fixture passed', () => {});\n")
        (folder / 'queue.mjs').write_text("console.log('fixture ' + process.argv[2]);\n")
        for command, output in [('node --test scripts/chain/queue.test.mjs', 'fixture passed'),
                                ('node --check scripts/chain/queue.mjs', ''),
                                ('node scripts/chain/queue.mjs --list', 'fixture --list'),
                                ('node scripts/chain/queue.mjs --next', 'fixture --next')]:
            with self.subTest(command=command):
                self.requests.clear()
                result = self.run_command(command)
                self.assertTrue(result['ok'], result)
                self.assertIn(output, result['output'])
                self.assertEqual(self.kinds[-2:], ['terminal', 'output'])
                self.assertEqual(json.loads(self.requests[-2][2])[1:], command.split()[1:])

    @unittest.skipUnless(shutil.which('node', path=project_command._PATH), 'needs system Node')
    def test_focused_gui_and_ready_commands_are_exact_and_reviewed(self):
        for command in ('node gui/test.js', 'node scripts/chain/queue.mjs --ready 01-baseline',
                        'node scripts/chain/queue.mjs --ready 32-final-check'):
            with self.subTest(command=command):
                self.requests.clear()
                self.tools = ProjectTools(self.tools.project, self.approve, self.stopped)
                script = self.root / command.split()[1]
                script.parent.mkdir(parents=True, exist_ok=True)
                script.write_text("console.log(JSON.stringify(process.argv.slice(2)));\n")
                result = self.run_command(command)
                self.assertTrue(result['ok'], result)
                self.assertEqual(self.kinds, ['read', 'terminal', 'output'])
                self.assertEqual(json.loads(self.requests[1][2])[1:], command.split()[1:])
                self.assertEqual(json.loads(result['output']), command.split()[2:])
                if '--ready' in command:
                    self.assertIn('project-supplied', self.requests[1][1])

    @unittest.skipUnless(shutil.which('node', path=project_command._PATH), 'needs system Node')
    def test_gated_ready_only_runs_for_the_exact_assigned_stage(self):
        script = self.root / 'scripts/chain/queue.mjs'
        script.parent.mkdir(parents=True)
        marker = self.root / 'ran'
        script.write_text("import {writeFileSync} from 'node:fs'; writeFileSync('ran', process.argv[3]);\n")
        command = 'node scripts/chain/queue.mjs --ready 01-baseline'
        for stage in ('01-baseline', '01-base', '02-baseline', None):
            with self.subTest(stage=stage):
                marker.unlink(missing_ok=True)
                self.requests.clear()
                self.tools = ProjectTools(self.tools.project, self.approve, self.stopped, gated=True, stage_id=stage)
                result = self.run_command(command)
                if stage == '01-baseline':
                    self.assertTrue(result['ok'], result)
                    self.assertEqual(marker.read_text(), stage)
                    self.assertEqual(self.kinds, ['read', 'terminal', 'output'])
                else:
                    self.assertFalse(result['ok'])
                    self.assertFalse(marker.exists())
                    self.assertFalse(self.requests)

    @unittest.skipUnless(shutil.which('bash', path=project_command._PATH), 'needs system Bash')
    def test_focused_vendor_check_does_not_inherit_shell_startup_or_share_declined_output(self):
        script = self.root / 'scripts/setup-vendor.sh'
        script.parent.mkdir()
        script.write_text('[[ $# == 1 && $1 == --check && -z $BASH_ENV && -z $HERMES_HOME ]] || exit 2\n'
                          'echo checked > marker\necho unshared\n')
        startup = self.home / 'startup'
        startup.write_text('touch inherited\n')
        command = 'bash scripts/setup-vendor.sh --check'
        self.decide = lambda kind: kind == 'read'
        self.assertIn('denied', self.run_command(command)['error'])
        self.assertFalse((self.root / 'marker').exists())
        self.decide = lambda kind: kind != 'output'
        with patch.dict(os.environ, BASH_ENV=str(startup), PATH=str(self.root)):
            result = self.run_command(command)
        self.assertEqual(self.kinds, ['read', 'terminal', 'terminal', 'output'])
        self.assertEqual(json.loads(self.requests[-2][2])[1:], command.split()[1:])
        self.assertEqual((self.root / 'marker').read_text(), 'checked\n')
        self.assertFalse((self.root / 'inherited').exists())
        self.assertIn('declined', result['error'])
        self.assertNotIn('unshared', str(result))

    @unittest.skipUnless(shutil.which('make', path=project_command._PATH), 'needs system Make')
    def test_make_pins_the_selected_file_and_uses_clean_argv_not_a_shell(self):
        (self.root / 'Makefile').write_text('check:\n\t@echo checked\n', encoding='utf-8')
        def decide(kind):
            if kind == 'terminal':
                (self.root / 'GNUmakefile').write_text('check:\n\t@echo unexpected\n', encoding='utf-8')
            return True
        self.decide = decide
        with patch.dict(os.environ, MAKEFLAGS='--version', MAKEFILES='not-used', PATH=str(self.root)), \
                patch('subprocess.Popen', wraps=subprocess.Popen) as launch:
            result = self.run_command('make -k check')
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['output'].strip(), 'checked')
        self.assertEqual(self.kinds, ['read', 'terminal', 'output'])
        argv = json.loads(self.requests[1][2])
        self.assertEqual(argv[1], '-f')
        self.assertEqual(argv[2].lower(), 'makefile')
        self.assertEqual(argv[3:], ['-k', 'check'])
        self.assertEqual(launch.call_args.args[0], argv)
        self.assertFalse(launch.call_args.kwargs['shell'])
        self.assertFalse({'MAKEFLAGS', 'MAKEFILES'} & launch.call_args.kwargs['env'].keys())
        self.decide = lambda kind: True
        self.assertEqual(self.run_command('make -j2 check')['output'].strip(), 'unexpected')

    @unittest.skipUnless(shutil.which('make', path=project_command._PATH), 'needs system Make')
    def test_make_distinguishes_a_missing_makefile_and_keeps_going_after_failure(self):
        self.assertIn('Makefile', self.run_command('make')['error'])
        self.assertEqual(self.kinds, ['read'])
        (self.root / 'Makefile').write_text('check: failed later\nfailed:\n\t@false\nlater:\n\t@echo finished > marker\n')
        result = self.run_command('make -k check')
        self.assertFalse(result['ok'])
        self.assertNotEqual(result['exit_code'], 0)
        self.assertEqual((self.root / 'marker').read_text().strip(), 'finished')
        self.assertEqual(self.kinds, ['read', 'terminal', 'output'])

    def test_make_rejects_overrides_substitutions_and_paths_before_any_consent(self):
        for command in ('make -C sub', 'make --file=x', 'make -f -', 'make --eval=foo', 'make -j',
                        'make -j0', 'make -j 33', 'make -j2 -j2', 'make x=abc', 'make VAR:=x', 'make .env',
                        'make ../outside', 'make path/target', 'make check.gate', 'make check;echo',
                        'make $(echo foo)', 'make `echo`', 'make check\n', 'make -- check', 'make check > file'):
            with self.subTest(command=command):
                self.assertFalse(self.run_command(command)['ok'])
                self.assertEqual(self.requests, [])

    def test_focused_script_changes_and_links_never_cross_approval(self):
        for command in ('make -k check', 'bash scripts/setup-vendor.sh --check', 'node gui/test.js',
                        'node scripts/chain/queue.mjs --ready 01-baseline'):
            if not shutil.which(command.split()[0], path=project_command._PATH):
                continue
            with self.subTest(command=command), patch('subprocess.Popen', side_effect=AssertionError) as start:
                self.requests.clear()
                self.tools = ProjectTools(self.tools.project, self.approve, self.stopped)
                script = self.root / ('Makefile' if command.startswith('make ') else command.split()[1])
                script.parent.mkdir(parents=True, exist_ok=True)
                script.write_text('original')
                self.decide = lambda kind: kind == 'read' or bool(script.write_text('replacement'))
                self.assertIn('changed', self.run_command(command)['error'])
                self.assertEqual(self.kinds, ['read', 'terminal'])
                script.unlink()
                script.symlink_to(self.home / 'outside')
                self.assertFalse(self.run_command(command)['ok'])
                self.assertEqual(self.kinds, ['read', 'terminal'])
                start.assert_not_called()

    def test_focused_commands_do_not_open_other_script_paths_shells_or_gate_actions(self):
        invalid = ('bash -c true', 'bash scripts/gate.sh --check', 'bash ./scripts/setup-vendor.sh --check',
                   'bash scripts/setup-vendor.sh', 'bash scripts/setup-vendor.sh --check; true',
                   'bash scripts/setup-vendor.sh --check\n', 'sh scripts/setup-vendor.sh --check',
                   'node gui/test.js --flag', 'node ./gui/test.js', 'node other/test.js',
                   'node scripts/chain/driver.py', 'node scripts/chain/queue.mjs --gate 01-one',
                   'node scripts/chain/queue.mjs --receipt 01-one')
        stages = ('00-a', '33-a', '1-a', '001-a', '01-', '01-2', '01-A', '01-a2', '01-a_b', '01-../a',
                  '01-a: title', '01-a.gate', '01-a --next', '01-a\n', '01-a;echo', ' 01-a', '01-a ', '')
        for command in (*invalid, *('node scripts/chain/queue.mjs --ready ' + stage for stage in stages)):
            with self.subTest(command=command):
                self.assertFalse(self.run_command(command)['ok'])
                self.assertFalse(self.requests)

    def test_node_selector_does_not_enable_arbitrary_scripts_flags_globs_or_private_paths(self):
        with patch('subprocess.Popen', side_effect=AssertionError) as start:
            for args in ('--test .env.js', '--test ../other.test.js', '--test ./dir/test.js', '--test \\tmp\\a.js',
                         '--test a.test.mjs;echo', '--test --eval', '--test test/*.test.js', '--check -f.js',
                         '--test a.test.js\n', '--test /other.js', '--eval x', '--require a.js', 'script.js',
                         'scripts/chain/driver.py --next', 'scripts/chain/queue.mjs --start',
                         '--test scripts/chain/dispatcher.mjs', '--test scripts/chain/queue.mjs',
                         'scripts/chain/queue.mjs --list && true', 'scripts/chain/queue.mjs --next\n'):
                self.assertFalse(self.run_command('node ' + args)['ok'], args)
            self.assertEqual(self.requests, [])
            start.assert_not_called()

    @unittest.skipUnless(shutil.which('node', path=project_command._PATH), 'needs system Node')
    def test_changed_script_or_symlink_cannot_cross_command_approval(self):
        target = self.root / 'sample.test.js'
        target.write_text('// original')
        def replace(kind):
            if kind == 'terminal':
                target.write_text('// changed before execution')
            return True
        self.decide = replace
        with patch('subprocess.Popen', side_effect=AssertionError) as start:
            self.assertIn('changed', self.run_command('node --test sample.test.js')['error'].lower())
            self.assertEqual(self.kinds, ['read', 'terminal'])
            self.requests.clear()
            target.unlink()
            target.symlink_to(self.home / 'outside')
            self.assertIn('error', self.run_command('node --test sample.test.js'))
            self.assertFalse(self.requests)
            start.assert_not_called()

    def rust_fixture(self, channel='stable'):
        # Use short-lived programs to test discovery and the exact argv even on CI without Rust.
        self.enterContext(patch('platform.machine', return_value='x86_64'))
        target = 'apple-darwin' if sys.platform == 'darwin' else 'unknown-linux-gnu'
        folder = self.home / '.rustup/toolchains' / f'{channel}-x86_64-{target}/bin'
        folder.mkdir(parents=True)
        for name in ('cargo', 'rustc', 'rustdoc'):
            tool = folder / name
            tool.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            tool.chmod(0o700)
        (self.root / 'Cargo.toml').write_text('[workspace]\n')
        return folder

    def test_cargo_commands_use_the_installed_pinned_toolchain_and_clean_environment(self):
        stable = self.rust_fixture()
        pinned = self.rust_fixture('nightly-2026-08-15')
        (self.root / 'programs').mkdir()
        (self.root / 'programs/Cargo.toml').write_text('[workspace]\n')
        config = self.root / 'rust-toolchain.toml'
        hostile = {key: str(self.root) for key in ('PATH', 'CARGO_HOME', 'RUSTUP_HOME', 'RUSTUP_TOOLCHAIN',
                                                   'RUSTC', 'RUSTDOC', 'RUSTC_WRAPPER', 'CARGO_REGISTRY_TOKEN')}
        for command, channel, tools in [
                ('cargo test', None, stable), ('cargo check', 'stable', stable),
                ('cargo build', 'nightly-2026-08-15', pinned), ('cargo build --quiet', None, stable),
                ('cargo test --quiet', 'nightly-2026-08-15', pinned), ('cargo check --quiet', None, stable),
                ('cargo test --manifest-path programs/Cargo.toml', 'nightly-2026-08-15', pinned),
                ('cargo check --quiet --manifest-path programs/Cargo.toml', None, stable),
                ('cargo build --manifest-path programs/Cargo.toml --quiet', None, stable)]:
            with self.subTest(command=command), patch.dict(os.environ, hostile), \
                    patch('subprocess.Popen', wraps=subprocess.Popen) as start:
                self.requests.clear()
                self.tools = ProjectTools(self.tools.project, self.approve, self.stopped, gated=bool(channel))
                if channel:
                    config.write_text(f'[toolchain]\nchannel = "{channel}"\nprofile = "minimal"\n')
                else:
                    config.unlink(missing_ok=True)
                result = self.run_command(command)
                self.assertTrue(result['ok'], result)
                self.assertEqual(self.kinds, ['read', 'terminal', 'output'])
                self.assertEqual(result['output'].splitlines(), command.split()[1:])
                argv = json.loads(self.requests[1][2])
                self.assertEqual(argv, [str(tools / 'cargo'), *command.split()[1:]])
                self.assertEqual(start.call_args.args[0], argv)
                env = start.call_args.kwargs['env']
                self.assertEqual(env['RUSTC'], str(tools / 'rustc'))
                self.assertEqual(env['RUSTDOC'], str(tools / 'rustdoc'))
                self.assertEqual(env['HOME'], env['TMPDIR'])
                self.assertNotEqual(env['HOME'], str(self.home))
                self.assertNotIn(str(self.root), str(env))
                self.assertNotIn('HERMES_HOME', env)
                self.assertNotIn('CARGO_REGISTRY_TOKEN', env)

    def test_focused_commands_do_not_probe_files_after_read_denial(self):
        self.decide = lambda kind: False
        with patch.object(self.tools.project, 'read', wraps=self.tools.project.read) as read:
            for command in ('cargo test', 'node gui/test.js', 'bash scripts/setup-vendor.sh --check',
                            'node scripts/chain/queue.mjs --ready 01-baseline'):
                self.assertIn('denied', self.run_command(command)['error'])
            read.assert_not_called()
            self.assertEqual(self.kinds, ['read'])

    def test_cargo_never_discovers_an_enclosing_or_linked_manifest(self):
        self.rust_fixture()
        (self.root / 'Cargo.toml').rename(self.home / 'Cargo.toml')
        with patch('subprocess.Popen', side_effect=AssertionError) as start:
            self.assertFalse(self.run_command('cargo test')['ok'])
            (self.root / 'Cargo.toml').symlink_to(self.home / 'Cargo.toml')
            self.assertFalse(self.run_command('cargo test')['ok'])
            self.assertEqual(self.kinds, ['read'])
            start.assert_not_called()

    def test_only_unpinned_cargo_can_use_a_complete_trusted_system_installation(self):
        system = self.home / 'system'
        self.rust_fixture().rename(system)
        with patch.object(project_command, '_PATH', str(system)):
            result = self.run_command('cargo check')
            self.assertTrue(result['ok'], result)
            self.assertEqual(json.loads(self.requests[1][2]), [str(system / 'cargo'), 'check'])
            config = self.root / 'rust-toolchain.toml'
            config.write_text('[toolchain]\nchannel = "nightly-2025-04-01"\n')
            self.assertIn('toolchain', self.run_command('cargo check')['error'])
            config.unlink()
            (system / 'rustdoc').chmod(0o777)
            self.assertIn('toolchain', self.run_command('cargo check')['error'])
            self.assertEqual(self.kinds, ['read', 'terminal', 'output'])

    def test_cargo_rejects_nonliteral_manifests_options_and_subcommands_before_approval(self):
        for tail in ('run', 'fmt', 'install', '+nightly test', '--config x test', 'test -- --list',
                     'check --quiet --quiet', 'test --quiet\n', 'test; ls', 'build  --quiet', 'test -p name',
                     'test --manifest-path', 'test --manifest-path programs/Cargo.toml --release',
                     'test --manifest-path programs/Cargo.toml --manifest-path Cargo.toml',
                     'test --manifest-path ./Cargo.toml', 'test --manifest-path /Cargo.toml',
                     'test --manifest-path ../Cargo.toml', 'test --manifest-path foo//Cargo.toml',
                     'test --manifest-path .git/Cargo.toml', 'test --manifest-path .env/Cargo.toml',
                     'test --manifest-path credentials/Cargo.toml', 'test --manifest-path other.toml',
                     'test --manifest-path C:\\repo\\Cargo.toml', 'test --manifest-path scripts/gate.sh'):
            with self.subTest(tail=tail):
                self.assertFalse(self.run_command('cargo ' + tail)['ok'])
                self.assertFalse(self.requests)

    def test_cargo_pin_never_launches_rustup_or_falls_back_to_another_toolchain(self):
        self.rust_fixture()
        self.rust_fixture('nightly-2025-02-30')  # A directory name alone does not make this a real channel.
        config = self.root / 'rust-toolchain.toml'
        with patch('subprocess.Popen', side_effect=AssertionError) as start:
            for setting in ('channel = "nightly-1999-01-01"', 'channel = "nightly-2025-02-30"',
                            'channel = "../../outside"',
                            'path = "local"', 'channel = "stable"\npath = "local"',
                            'channel = []', 'channel = "stable/../../"', 'not TOML'):
                config.write_text('[toolchain]\n' + setting + '\n')
                with self.subTest(setting=setting):
                    self.assertIn('toolchain', self.run_command('cargo test')['error'].lower())
            config.unlink()
            config.symlink_to(self.home / 'outside')
            self.assertFalse(self.run_command('cargo test')['ok'])
            self.assertEqual(self.kinds, ['read'])
            start.assert_not_called()

    def test_cargo_rechecks_manifest_toolchain_pin_and_all_binaries_after_approval(self):
        folder = self.rust_fixture()
        config = self.root / 'rust-toolchain.toml'
        # Both creating a previously absent pin and replacing it with identical bytes must block launch.
        for path in (config, config, self.root / 'Cargo.toml', folder / 'cargo', folder / 'rustc', folder / 'rustdoc'):
            with self.subTest(path=path.name), patch('subprocess.Popen', side_effect=AssertionError) as start:
                self.requests.clear()
                self.tools = ProjectTools(self.tools.project, self.approve, self.stopped)
                def replace(kind):
                    if kind == 'terminal':
                        source = self.home / 'replacement'
                        source.write_text('[toolchain]\nchannel = "stable"\n')
                        source.chmod(0o700)
                        source.replace(path)
                    return True
                self.decide = replace
                self.assertIn('changed', self.run_command('cargo test')['error'].lower())
                self.assertEqual(self.kinds, ['read', 'terminal'])
                start.assert_not_called()

    def test_cargo_inputs_changed_during_the_worker_check_never_reach_dispatch(self):
        folder = self.rust_fixture()
        pin = self.root / 'rust-toolchain.toml'
        for path in (pin, pin, self.root / 'Cargo.toml', folder / 'rustc'):
            with self.subTest(path=path.name), patch.object(project_command, '_posix', return_value=(0, b'')) as start:
                def change():
                    replacement = self.home / 'replacement'
                    replacement.write_text('[toolchain]\nchannel = "stable"\n')
                    replacement.chmod(0o700)
                    replacement.replace(path)
                    return False

                self.stopped.is_set_now = Mock(side_effect=change)
                result = self.run_command('cargo check')
                self.stopped.is_set_now.assert_called()
                start.assert_not_called()
                self.assertIn('changed', result['error'])

    def test_cargo_excludes_linked_project_or_profile_tools_and_does_not_follow_parent_path(self):
        folder = self.rust_fixture()
        (self.root / 'rust-toolchain.toml').write_text('[toolchain]\nchannel = "stable"\n')
        target = folder / 'rustc'
        fake = self.root / 'rustc'
        target.rename(fake)
        with patch('subprocess.Popen', side_effect=AssertionError) as start, patch.dict(os.environ, PATH=str(self.root)):
            target.symlink_to(fake)
            self.assertFalse(self.run_command('cargo test')['ok'])
            target.unlink()
            os.link(fake, target)
            self.assertFalse(self.run_command('cargo test')['ok'])
            target.unlink()
            fake.rename(target)
            with patch.dict(os.environ, DEVTONIC_SUITE_EXCLUDE=str(folder)):
                self.tools = ProjectTools(Project(self.root), self.approve, self.stopped)
                self.assertFalse(self.run_command('cargo test')['ok'])
            self.tools = ProjectTools(Project(self.root), self.approve, self.stopped)
            folder.rename(self.root / 'bin')
            folder.symlink_to(self.root / 'bin', target_is_directory=True)
            self.assertFalse(self.run_command('cargo test')['ok'])
            self.assertEqual(self.kinds, ['read'] * 3)
            start.assert_not_called()

    def test_private_runtime_temp_does_not_prevent_commands_or_get_used_as_a_scratch_root(self):
        self.write_case("print('safe fixture')\n")
        private = self.home / '.suite'
        private.mkdir()
        # Use a disposable system-temp stand-in; no probing inside the excluded folder.
        with patch.dict(os.environ, TMPDIR=str(private), TEMP=str(private), TMP=str(private)), \
                patch.object(tempfile, 'tempdir', str(private)), \
                patch('devtonic_suite.studio_git._SYSTEM_TEMP', self.home, create=True):
            result = self.run_command()
        self.assertTrue(result['ok'], result)
        self.assertIn('safe fixture', result['output'])
        self.assertEqual(list(private.iterdir()), [])

    def test_every_command_and_every_output_has_a_fresh_decision(self):
        self.write_case("from pathlib import Path\nPath('ran').touch()\nprint('unshared fixture')\n")
        marker = self.root / 'ran'
        self.decide = lambda kind: False
        self.assertIn('error', self.run_command())
        self.assertFalse(marker.exists())
        self.decide = lambda kind: kind == 'terminal'
        denied = self.run_command()
        self.assertTrue(marker.exists())
        self.assertIn('error', denied)
        self.assertNotIn('unshared fixture', str(denied))
        self.decide = lambda kind: True
        self.assertIn('unshared fixture', self.run_command()['output'])
        self.assertEqual(self.kinds, ['terminal', 'terminal', 'output', 'terminal', 'output'])

    def test_malformed_private_or_truncated_streams_are_never_shown_or_shared(self):
        for expression in ("b'api_' + b'key=fixture'", "b'Bearer ' + b'fixture'", "b'sk-' + b'x' * 30",
                           "b'npm_' + b'x' * 36", "b'pypi-' + b'x' * 40",
                           "b'\\x1b[31mfixture'", "b'\\xff'", "b'x' * 200000"):
            self.requests.clear()
            self.script.write_text(f"import os\nos.write(2, b'never-show ' + {expression})\n", encoding='utf-8')
            result = self.run_command()
            self.assertIn('error', result)
            self.assertEqual(self.kinds, ['terminal'])
            self.assertNotIn('never-show', str((self.requests, result)))

    def queue_check(self, command='python -m unittest'):
        return project_command.run(self.tools.project, command, self.tools._ask, self.stopped,
                                   consent_read=self.tools._consent, queue_check=True)

    @unittest.skipUnless(shutil.which('node', path=project_command._PATH), 'needs system Node')
    def test_noisy_queue_check_waits_for_one_real_exit_and_never_returns_a_prefix(self):
        script = self.root / 'gui/test.js'
        script.parent.mkdir()
        marker = self.root / 'finished'
        for size, code in ((32 * 1024, 0), (32 * 1024 + 1, 0), (1024 * 1024, 23), (1024 * 1024 + 1, 0)):
            with self.subTest(size=size), patch('subprocess.Popen', wraps=subprocess.Popen) as start:
                marker.unlink(missing_ok=True)
                script.write_text(f"process.stdout.write('x'.repeat({size}), () => {{\n"
                                  "  require('node:fs').appendFileSync('finished', 'once');\n"
                                  f"  process.exitCode = {code};\n}});\n")
                if size > 1024 * 1024:
                    with self.assertRaisesRegex(ProjectError, 'withheld.*1 MiB'):
                        self.queue_check('node gui/test.js')
                else:
                    result = self.queue_check('node gui/test.js')
                    self.assertEqual(marker.read_text(), 'once')
                    self.assertEqual(result, (code, 'x' * size if size <= 32 * 1024 else None))
                start.assert_called_once()
        self.assertEqual(self.kinds, ['read'] + ['terminal'] * 4)

    def test_queue_only_withholds_complete_noisy_or_malformed_unittest_output(self):
        for expression in ("b'x' * 200000", "b'never-share\\xff'"):
            with self.subTest(expression=expression):
                self.write_case(f"import sys\nsys.stderr.buffer.write({expression})\nsys.stderr.flush()\n"
                                "self.fail('expected fixture failure')\n")
                self.assertIn('withheld', self.run_command()['error'])
                self.assertEqual(self.queue_check(), (1, None))
        self.assertEqual(self.kinds, ['terminal'] * 4)

    def test_queue_check_still_honors_stop_and_timeout_after_noisy_eof(self):
        self.write_case("from pathlib import Path\nimport os, time\nprint('x' * 200000, flush=True)\n"
                        "os.close(1)\nos.close(2)\nPath('written').touch()\ntime.sleep(10)\n")
        written = self.root / 'written'
        with patch.object(self.stopped, 'is_set', side_effect=written.exists):
            with self.assertRaisesRegex(ProjectError, 'stopped'):
                self.queue_check()
        written.unlink()

        def clock():  # Expire the deadline only once the real child has closed the pipe.
            return time.monotonic() + (project_command.TIMEOUT if written.exists() else 0)

        with patch.object(project_command, 'monotonic', side_effect=clock):
            with self.assertRaisesRegex(ProjectError, 'timed out'):
                self.queue_check()
        self.assertTrue(written.exists())
        self.assertEqual(self.kinds, ['terminal', 'terminal'])

    def test_nonzero_exit_still_offers_checked_diagnostics(self):
        self.script.write_text("import sys\nprint('fixture failure', file=sys.stderr, flush=True)\n"
                               "import os\nos._exit(2)\n", encoding='utf-8')
        result = self.run_command()
        self.assertEqual(self.kinds, ['terminal', 'output'])
        self.assertEqual(result['exit_code'], 2)
        self.assertEqual(result['output'], 'fixture failure\n')
        self.assertFalse(result['ok'])

    def test_swapped_executable_is_not_launched_after_approval(self):
        original = self.home / 'python3'
        original.touch(mode=0o700)
        def swap(kind):
            other = self.home / 'other'
            other.touch(mode=0o700)
            other.replace(original)
            return True
        self.decide = swap
        with patch('devtonic_suite.project_command._PATH', str(self.home)), \
                patch('subprocess.Popen', side_effect=AssertionError) as start:
            self.assertIn('error', self.run_command())
            self.assertEqual(self.kinds, ['terminal'])
            start.assert_not_called()

    def git(self, *args):
        executable = shutil.which('git', path=project_command._PATH)
        if not executable:
            self.skipTest('needs local Git')
        subprocess.run([executable, '-c', 'user.name=Fixture', '-c', 'user.email=a@example.org', *args],
                       cwd=self.root, env=project_command._environment(str(self.home), False),
                       check=True, capture_output=True, timeout=5)

    def routine_only(self, kind):
        return kind == 'output' or project_command.routine_command(self.tools.project, self.requests[-1][2])

    def test_restore_cannot_modify_queue_controls_or_receipts_even_outside_a_queue(self):
        self.git('init', '-q', '--template=')
        protected = ('docs/chain/status/repair-01-baseline.md.gate', 'other.GATE', 'scripts/chain/queue.mjs',
                     'scripts/chain/Driver.py', 'scripts/gate.sh', 'docs/chain/repairs.md')
        ordinary = 'docs/chain/status/repair-01-baseline.md'
        for name in (*protected, ordinary):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'indexed\n')
        self.git('add', '--', *protected, ordinary)
        for name in (*protected, ordinary):
            (self.root / name).write_bytes(b'local edit\n')

        for name in protected:
            with self.subTest(name=name), patch('subprocess.Popen', wraps=subprocess.Popen) as spawn:
                self.requests.clear()
                result = self.run_command('git restore -- ' + name)
                self.assertEqual((self.root / name).read_bytes(), b'local edit\n')
                self.assertFalse(result['ok'])
                self.assertFalse(self.requests)
                spawn.assert_not_called()
        self.requests.clear()
        self.tools = ProjectTools(self.tools.project, self.approve, self.stopped)
        self.assertTrue(self.run_command('git restore -- ' + ordinary)['ok'])
        self.assertEqual((self.root / ordinary).read_bytes(), b'indexed\n')
        self.assertEqual(self.kinds, ['read', 'terminal', 'output'])

    def test_restore_rechecks_index_and_target_after_the_last_worker_wait(self):
        self.git('init', '-q', '--template=')
        index = self.root / '.git/index'
        for path in (self.script, index):
            with self.subTest(changed=path.name):
                self.script.write_bytes(b'indexed\n')
                self.git('add', '--', self.script.name)
                self.script.write_bytes(b'draft\n')
                probes = []
                launch = project_command._posix

                def intercept(argv, *args):
                    if 'ls-files' not in argv:
                        return 0, b''  # Never actually restore a stale target.
                    probes.append(argv)
                    return launch(argv, *args)

                def change():
                    if len(probes) == 2:
                        path.write_bytes(b'newer\n')
                    return False

                self.stopped.is_set_now = change
                with patch.object(project_command, '_posix', side_effect=intercept) as start:
                    result = self.run_command('git restore -- ' + self.script.name)
                self.assertEqual(path.read_bytes(), b'newer\n')
                self.assertEqual(len(probes), 2)
                self.assertEqual(start.call_count, 2, 'dispatched restore after the approved input changed')
                self.assertFalse(result['ok'])

    def test_git_inspection_rechecks_local_object_store_after_the_worker_wait(self):
        self.git('init', '-q', '--template=')
        link = self.root / '.git/objects/info/alternates'
        self.stopped.is_set_now = lambda: link.touch()
        with patch.object(project_command, '_posix', return_value=(0, b'')) as start:
            result = self.run_command('git status')
        self.assertTrue(link.exists())
        start.assert_not_called()
        self.assertFalse(result['ok'])

    def test_git_diff_check_cannot_print_a_private_line_before_command_approval(self):
        self.git('init', '-q', '--template=')
        private = self.root / '.env'
        private.write_bytes(b'first\n')
        self.git('add', '.env')
        private.write_bytes(b'disposable fixture line  \n')
        self.decide = self.routine_only
        with patch('subprocess.Popen', wraps=subprocess.Popen) as start:
            denied = self.run_command('git diff --check')
            self.assertNotIn('disposable fixture line', str((denied, self.requests)))
            self.assertIn('denied', denied['error'])
            self.assertEqual(self.kinds, ['terminal'])
            start.assert_not_called()
        self.decide = lambda kind: True
        self.assertIn('+disposable fixture line', self.run_command('git diff --check')['output'])

    def test_git_inspections_use_real_head_and_index_without_running_project_filters(self):
        self.git('init', '-q', '-b', 'topic/test', '--template=')
        work = self.root / 'work.txt'
        work.write_bytes(b'first\n')
        (self.root / 'staged.txt').write_bytes(b'original\n')
        (self.root / '.env').write_bytes(b'before\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'baseline')
        (self.root / 'staged.txt').write_bytes(b'original\nadded\n')
        self.git('add', 'staged.txt')
        work.write_bytes(b'later\n')
        os.utime(work, (1, 1))  # Same length, changed mtime: status needs to compare contents.
        (self.root / '.env').write_bytes(b'disposable fixture line  \n')
        # Even a successful --stat can echo invalid attributes on stderr.
        (self.root / '.gitattributes').write_bytes(b'*.txt filter=fixture\n*.txt +fixture-attribute\n')
        self.git('config', 'filter.fixture.clean', 'touch filter-ran; cat')
        marker = self.root / 'filter-ran'
        index = self.root / '.git/index'
        before = index.read_bytes(), index.stat().st_mtime_ns
        self.decide = self.routine_only
        for command, expected in [('git status', 'work.txt'), ('git status --short', ' M work.txt'),
                                  ('git status -sb', '## topic/test'), ('git status --porcelain', 'M  staged.txt'),
                                  ('git diff --stat', 'work.txt'), ('git diff --name-only', 'work.txt'),
                                  ('git diff --cached --stat', 'staged.txt')]:
            with self.subTest(command=command), patch('subprocess.Popen', wraps=subprocess.Popen) as start:
                marker.unlink(missing_ok=True)
                self.requests.clear()
                result = self.run_command(command)
                self.assertFalse(marker.exists())
                self.assertTrue(result['ok'], result)
                self.assertIn(expected, result['output'])
                self.assertNotIn('disposable fixture line', str((result, self.requests)))
                self.assertNotIn('fixture-attribute', str((result, self.requests)))
                if '--cached' in command:
                    self.assertNotIn('work.txt', result['output'])
                    self.assertIn('1 insertion', result['output'])
                self.assertEqual(start.call_args.args[0], json.loads(self.requests[0][2]))
                self.assertNotEqual(start.call_args.kwargs['env']['GIT_DIR'], '.git')
                self.assertEqual((index.read_bytes(), index.stat().st_mtime_ns), before)

    def test_invalid_index_never_returns_git_diagnostics_as_metadata(self):
        self.git('init', '-q', '--template=')
        (self.root / '.git/index').write_bytes(b'invalid index')
        self.decide = self.routine_only
        result = self.run_command('git status')
        self.assertFalse(result['ok'])
        self.assertNotIn('output', result)
        self.assertEqual(self.kinds, ['terminal'])

    def test_git_inspections_refuse_missing_gitfile_and_shared_object_stores_without_launch(self):
        self.git('init', '-q', '--template=')
        meta = self.root / '.git'
        parent = self.home / '.git'
        meta.rename(parent)
        self.decide = self.routine_only
        for case in ('missing', 'gitfile', 'alternates'):
            if case == 'gitfile':
                meta.write_bytes(b'gitdir: ../.git\n')
            elif case == 'alternates':
                meta.unlink()
                parent.rename(meta)
                (meta / 'objects/info/alternates').write_bytes(b'../other\n')
            for command in ('git status', 'git diff --stat'):
                with self.subTest(case=case, command=command), patch('subprocess.Popen', wraps=subprocess.Popen) as start:
                    self.requests.clear()
                    result = self.run_command(command)
                    start.assert_not_called()
                    self.assertFalse(result['ok'])
                    self.assertEqual(self.kinds, ['terminal'])
                    if case in ('missing', 'gitfile'):
                        self.assertIn('standalone', result['error'])

    def test_reviewed_git_does_not_discover_an_enclosing_repository(self):
        for command in ('git diff', 'git diff --check'):
            with self.subTest(command=command), patch('subprocess.Popen', wraps=subprocess.Popen) as start:
                result = self.run_command(command)
                self.assertEqual(start.call_args.kwargs['env']['GIT_DIR'], '.git')
                self.assertIn('not a git repository', result['output'].lower())
                self.assertNotEqual(result['exit_code'], 0)

    def test_stop_or_root_swap_at_the_dialog_never_starts_a_process(self):
        self.decide = lambda kind: self.stopped.set() or True
        with patch('subprocess.Popen', side_effect=AssertionError) as start:
            self.assertIn('error', self.run_command())
            self.stopped.clear()
            def swap(kind):
                self.root.rename(self.home / 'old')
                self.root.mkdir()
                return True
            self.decide = swap
            self.assertIn('error', self.run_command())
            self.assertEqual(self.kinds, ['terminal', 'terminal'])
            start.assert_not_called()

    def test_root_swap_during_the_worker_wait_does_not_dispatch_in_the_old_folder(self):
        def swap():
            self.root.rename(self.home / 'old')
            self.root.mkdir()
            return False

        self.stopped.is_set_now = swap
        with patch.object(project_command, '_posix', return_value=(0, b'')) as start:
            result = self.run_command()
        self.assertTrue((self.home / 'old').is_dir())
        start.assert_not_called()
        self.assertFalse(result['ok'])

    def test_worker_stop_during_executable_recheck_still_prevents_dispatch(self):
        requested = Event()
        self.stopped.is_set_now = requested.is_set
        versions = project_command._versions

        def race(*args):
            if self.requests:
                requested.set()  # Only a fresh journal check sees this Stop.
            return versions(*args)

        with (patch.object(project_command, '_versions', side_effect=race),
              patch.object(project_command, '_posix', return_value=(0, b'')) as start):
            result = self.run_command()
        self.assertTrue(requested.is_set())
        start.assert_not_called()
        self.assertIn('stopped', result['error'])

    def test_stop_during_output_does_not_share_the_result(self):
        self.write_case("print('unshared fixture')\n")
        self.decide = lambda kind: kind == 'terminal' or not self.stopped.set()
        result = self.run_command()
        self.assertEqual(self.kinds, ['terminal', 'output'])
        self.assertIn('error', result)
        self.assertNotIn('unshared fixture', str(result))

    def test_timeout_is_bounded_and_does_not_release_partial_output(self):
        self.script.write_text("import time\nprint('never-show', flush=True)\ntime.sleep(10)\n", encoding='utf-8')
        with patch('devtonic_suite.project_command.TIMEOUT', 0.25):
            started = time.monotonic()
            result = self.run_command()
            self.assertLess(time.monotonic() - started, 4)
        self.assertIn('timed out', result['error'])
        self.assertNotIn('never-show', str(result))
        self.assertEqual(self.kinds, ['terminal'])

    def test_stop_kills_the_process_group_including_inheriting_children(self):
        import fcntl
        (self.root / 'worker.py').write_text('''import time, fcntl
from pathlib import Path
with open('lock', 'w') as file:
    fcntl.flock(file, fcntl.LOCK_EX)
    Path('ready').touch()
    time.sleep(15)
''', encoding='utf-8')
        self.script.write_text("import sys, subprocess\nsubprocess.run([sys.executable, 'worker.py'])\n", encoding='utf-8')
        replies = []
        thread = Thread(target=lambda: replies.append(self.run_command()))
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while thread.is_alive() and time.monotonic() < deadline and not (self.root / 'ready').exists():
                time.sleep(0.02)
            self.assertTrue((self.root / 'ready').exists())
        finally:
            self.stopped.set()
            thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertIn('error', replies[0])
        self.assertEqual(self.kinds, ['terminal'])
        with (self.root / 'lock').open() as file:
            # The worker may not have been scheduled to receive its signal yet.
            deadline = time.monotonic() + 1
            while True:
                try:
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        self.fail('Worker still holds the lock after Stop')
                    time.sleep(0.01)

    @unittest.skipUnless(_NPM, 'needs Node and npm on the system path')
    def test_npm_test_with_a_disposable_script_and_no_provider_environment(self):
        (self.root / 'package.json').write_text(json.dumps({'name': 'sample', 'scripts': {'test': 'node test.js'}}),
                                               encoding='utf-8')
        (self.root / 'test.js').write_text('if (process.env.OPENAI_API_KEY) process.exit(1); console.log("npm fixture")',
                                          encoding='utf-8')
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'fake-test-value'}):
            result = self.run_command('npm test')
        self.assertTrue(result['ok'], result)
        self.assertIn('npm fixture', result['output'])
        self.assertEqual(self.kinds, ['terminal', 'output'])
