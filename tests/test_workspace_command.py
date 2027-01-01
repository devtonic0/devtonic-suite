"""The desktop must authorize a real workspace command before it can run."""
from contextlib import nullcontext
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, preferences, project_command
from devtonic_suite.desktop import Desktop
from devtonic_suite.project import Project
from devtonic_suite.tool_permissions import ToolPermissions
from devtonic_suite.workspace import Workspace


class WorkspaceCommandTests(unittest.TestCase):
    def setUp(self):
        self.user = user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        keep = {k: os.environ[k] for k in ('PATH', 'SYSTEMROOT', 'TMPDIR', 'TMP', 'TEMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, dict(keep, HOME=str(user), USERPROFILE=str(user)), clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        home.initialize()
        self.root = user / 'sample project'
        self.root.mkdir()
        self.marker = self.root / 'built.txt'
        self.project = Project(self.root)
        self.host = h = Desktop.__new__(Desktop)
        h.permissions = ToolPermissions()
        h._native = lambda fn: fn()
        h.decision = Mock(return_value=False)
        h.writing = h.code_dirty = h.modal = h.closed = h.restarting = False
        h.switching = h.signing_in = None
        h.worker = NS(studio=NS(project=self.project, config=preferences.Preferences()))
        self.session = Mock()
        self.enterContext(patch.dict(sys.modules, {'devtonic_suite.studio_agent': NS(
            StudioSession=Mock(return_value=self.session))}))
        self.enterContext(patch('devtonic_suite.connections.runtime_provider', return_value='local'))
        self.enterContext(patch.dict(sys.modules, {'agent.redact': NS(redact_sensitive_text=lambda s, **kw: s)}))
        self.ws = ws = Workspace()
        ws.options = {'suite.env_prompts': False}
        ws.project = self.project
        ws.project_access = True
        ws.approve = lambda plan, *args: h.approve_project(self.project, 'Chat', 'local', 'fixture', *args)
        self.command = 'echo built > built.txt'

    def run_tool(self, command, *, phone=False, **kwargs):
        results = []

        def ask(_):
            tools = self.ws.plan.project_tools
            results.append(tools.call('terminal', dict(command=command, **kwargs)) if tools else None)
            return 'Finished'

        self.session.ask.side_effect = ask
        self.ws.send(self.root, 'fixture', 'local', 'Build this project',
                     phone_admission=nullcontext() if phone else None, phone_work=phone)
        end = monotonic() + 10
        while self.ws.receive() is None:
            self.assertLess(monotonic(), end)
            sleep(.005)
        self.assertEqual(len(results), 1)
        return results[0]

    def full(self, enabled=True):
        self.host.permissions.set_full_access(self.project, enabled)

    def test_full_access_is_live_and_chat_only_still_has_no_tools(self):
        self.full()
        result = self.run_tool(self.command)
        self.assertTrue(result['ok'], result)
        self.assertEqual(self.marker.read_text().strip(), 'built')
        self.host.decision.assert_not_called()
        self.marker.unlink()
        self.ws.project_access = False
        self.assertIsNone(self.run_tool(self.command))
        self.ws.project_access = True
        self.full(False)
        self.assertIn('denied', self.run_tool(self.command)['error'])
        self.host.decision.assert_called_once()
        self.assertFalse(self.marker.exists())

    def test_normal_review_precedes_execution_and_remember_matches_only_exact_script(self):
        self.assertIn('denied', self.run_tool(self.command)['error'])
        self.assertFalse(self.marker.exists())
        preview = self.host.decision.call_args.args[1]
        self.assertIn(str(self.root), preview)
        self.assertIn(self.command, preview)
        self.assertIn('not a sandbox', preview)
        self.host.decision.return_value = 'always'
        self.assertTrue(self.run_tool(self.command)['ok'])
        self.marker.unlink()
        self.host.decision.reset_mock()
        self.host.decision.return_value = False
        self.assertTrue(self.run_tool(self.command)['ok'])
        self.host.decision.assert_not_called()
        self.assertFalse(self.run_tool('echo changed > built.txt')['ok'])
        self.assertEqual(self.marker.read_text().strip(), 'built')
        self.host.decision.assert_called_once()

    def test_strict_mode_separates_run_from_output_and_full_overrides_both(self):
        config = self.host.worker.studio.config
        data = config.read()
        data['values']['suite.review_tools'] = True
        config.save(data)
        self.host.decision.side_effect = [True, False]
        result = self.run_tool('echo visible')
        self.assertIn('sharing declined', result['error'])
        self.assertNotIn('visible', str(result))
        self.assertEqual(self.host.decision.call_count, 2)
        self.full()
        self.assertEqual(self.run_tool('echo visible')['output'].strip(), 'visible')
        self.assertEqual(self.host.decision.call_count, 2)

    def test_phone_saved_queue_and_ungranted_worker_do_not_inherit_a_shell(self):
        self.full()
        self.assertFalse(self.run_tool(self.command, phone=True)['ok'])
        self.ws.worker_check = lambda: None
        self.assertFalse(self.run_tool(self.command)['ok'])
        self.ws.worker_commands = True
        self.ws.gated_worker = True
        self.assertFalse(self.run_tool(self.command)['ok'])
        self.assertFalse(self.marker.exists())
        self.ws.gated_worker = False
        self.assertTrue(self.run_tool(self.command)['ok'])
        self.assertEqual(self.marker.read_text().strip(), 'built')
        self.host.decision.assert_not_called()

    @unittest.skipUnless(os.name == 'posix' and shutil.which('make', path=project_command._PATH), 'needs system Make')
    def test_make_check_reaches_the_same_project_from_chat_phone_and_workers(self):
        (self.root / 'Makefile').write_text('check:\n\t@echo checked > built.txt\n', encoding='utf-8')
        command = 'make -k check'
        self.assertIn('denied', self.run_tool(command, phone=True)['error'])
        self.assertFalse(self.marker.exists())
        self.host.decision.assert_called_once()
        self.assertIn(command, self.host.decision.call_args.args[1])
        self.host.decision.reset_mock()
        self.full()
        for mode in ('desktop', 'phone', 'local worker', 'phone worker', 'saved queue'):
            with self.subTest(mode=mode):
                if mode == 'local worker':
                    self.ws.worker_check = self.ws.worker_preflight = lambda: None
                self.ws.worker_commands = mode == 'local worker'
                self.ws.gated_worker = mode == 'saved queue'
                self.ws.worker_stage_id = '01-baseline' if self.ws.gated_worker else None
                result = self.run_tool(command, phone=mode == 'phone')
                self.assertTrue(result['ok'], result)
                self.assertEqual(result['exit_code'], 0)
                self.assertEqual(self.marker.read_text().strip(), 'checked')
                self.marker.unlink()
                if mode not in ('desktop', 'local worker'):
                    schema = next(s for s in self.ws.plan.schemas if s['name'] == 'terminal')
                    self.assertIn('make -k check', schema['description'])
                    self.assertFalse(self.run_tool(command + ' && echo bad', phone=mode == 'phone')['ok'])
                    self.assertFalse(self.marker.exists())
        self.host.decision.assert_not_called()

    @unittest.skipUnless(os.name == 'posix' and shutil.which('make', path=project_command._PATH), 'needs system Make')
    def test_phone_make_finishes_verbose_build_and_finds_local_compiler_without_inheriting_home(self):
        compiler = self.user / '.blood/bin/blood'
        compiler.parent.mkdir(parents=True)
        compiler.write_text('#!/bin/sh\nprintf "%070000d" 1\nprintf finished > built.txt\n', encoding='utf-8')
        compiler.chmod(0o755)
        (self.root / 'Makefile').write_text('check:\n\t@blood build --offline\n', encoding='utf-8')
        self.full()
        with patch.dict(os.environ, PATH=str(self.root)), \
                patch('subprocess.Popen', wraps=project_command.subprocess.Popen) as start:
            result = self.run_tool('make -k check', phone=True)
        self.assertTrue(result['ok'], result)
        self.assertTrue(result['output_withheld'])
        self.assertNotIn('00000', str(result))
        self.assertEqual(self.marker.read_text(), 'finished')
        self.assertNotEqual(start.call_args.kwargs['env']['HOME'], str(self.user))
        self.assertNotIn(str(self.root), start.call_args.kwargs['env']['PATH'].split(os.pathsep))
        self.host.decision.assert_not_called()

    def test_stop_or_root_change_while_reviewing_prevents_launch(self):
        def cancel(*_args, **_kwargs):
            self.ws.stop()
            return True

        def replace(*_args, **_kwargs):
            self.root.rename(self.user / 'old')
            self.root.mkdir()
            return True

        for change in (cancel, replace):
            self.host.decision.side_effect = change
            self.assertFalse(self.run_tool(self.command)['ok'])
            self.assertFalse(self.marker.exists())
            self.assertFalse((self.user / 'old' / self.marker.name).exists())
        self.assertEqual(self.host.decision.call_count, 2)

    def test_editor_becomes_dirty_during_native_review_disallows_launch_and_saved_rule(self):
        def change(*_args, **_kwargs):
            self.host.code_dirty = True
            return 'always'

        self.host.decision.side_effect = change
        self.assertFalse(self.run_tool(self.command)['ok'])
        self.host.decision.assert_called_once()
        self.assertFalse(self.marker.exists())
        self.assertEqual(self.host.permissions.count(self.project), 0)

    def test_shell_cannot_be_requested_as_an_option_and_dirty_editor_blocks_it(self):
        self.full()
        for extra in ({'shell': True}, {'cwd': '..'}, {'full': True}):
            self.assertFalse(self.run_tool(self.command, **extra)['ok'])
        self.host.code_dirty = True
        self.assertFalse(self.run_tool(self.command)['ok'])
        self.host.code_dirty = False
        for text in ('', '  ', 'echo bad\x00', 'echo \u202e', 'x' * 20000, 'cat .env',
                     'git restore -- ../outside', 'bash scripts/gate.sh --repair 01-demo'):
            self.assertFalse(self.run_tool(text)['ok'], text[:20])
        self.assertFalse(self.marker.exists())
        self.host.decision.assert_not_called()

    @unittest.skipUnless(os.name == 'posix' and shutil.which('make'), 'needs POSIX make')
    def test_blood_and_make_find_user_tools_without_a_shell_profile_or_inherited_keys(self):
        directory = self.user / '.blood' / 'bin'
        directory.mkdir(parents=True)
        compiler = directory / 'blood'
        compiler.write_text('#!/bin/sh\nset -eu\n'
                            'test -z "${HERMES_HOME-}${NODE_OPTIONS-}${OPENAI_API_KEY-}${LD_PRELOAD-}"\n'
                            'printf "%s\\n" "$@" > built.txt\n', encoding='utf-8')
        compiler.chmod(0o755)
        (self.root / 'Makefile').write_text('verify:\n\tblood build --offline "source file.blood"\n', encoding='utf-8')
        self.full()
        with patch.dict(os.environ, {'PATH': str(self.root) + '::/usr/bin:/bin', 'NODE_OPTIONS': 'unrelated',
                                     'OPENAI_API_KEY': 'fixture'}):
            for command in ('blood build --offline "source file.blood"', 'make verify'):
                result = self.run_tool(command)
                self.assertTrue(result['ok'], result)
                self.assertEqual(self.marker.read_text().splitlines(), ['build', '--offline', 'source file.blood'])
                self.marker.unlink()
        self.assertIn('blood build', next(s for s in self.ws.plan.schemas if s['name'] == 'terminal')['description'])
        self.host.decision.assert_not_called()

    @unittest.skipUnless(os.name == 'posix', 'POSIX shell syntax')
    def test_compound_commands_real_failures_and_large_build_logs(self):
        self.full()
        result = self.run_tool("mkdir 'my app' && cd 'my app'\nprintf ready | tr a-z A-Z")
        self.assertEqual(result.get('output'), 'READY', result)
        failure = self.run_tool('echo failed >&2; exit 23')
        self.assertFalse(failure['ok'])
        self.assertEqual(failure['exit_code'], 23)
        self.assertIn('failed', failure['output'])
        for status in (0, 7):
            result = self.run_tool(f"printf '%070000d' 1; echo done > built.txt; exit {status}")
            self.assertEqual(self.marker.read_text().strip(), 'done')
            self.marker.unlink()
            self.assertIs(result['ok'], status == 0)
            self.assertEqual(result['exit_code'], status)
            self.assertTrue(result['output_withheld'])
            self.assertNotIn('00000', str(result))

    @unittest.skipUnless(os.name == 'nt', 'Windows command line')
    def test_windows_command_preserves_nested_quotes_and_the_process_exit_status(self):
        self.full()
        result = self.run_tool('mkdir "test dir" && cd "test dir" && echo done>"a file.txt" && exit /b 9')
        self.assertEqual((self.root / 'test dir' / 'a file.txt').read_text().strip(), 'done')
        self.assertEqual(result['exit_code'], 9)
        self.assertFalse(result['ok'])

    @unittest.skipUnless(os.name == 'posix', 'POSIX process groups')
    def test_stop_terminates_shell_and_private_output_is_not_shared(self):
        self.full()
        result = self.run_tool("echo started > built.txt; printf '%s%s' pass word=fixture")
        self.assertEqual(self.marker.read_text().strip(), 'started')
        self.marker.unlink()
        self.assertTrue(result['ok'])
        self.assertEqual(result['exit_code'], 0)
        self.assertTrue(result['output_withheld'])
        self.assertNotIn('warning', result)
        self.assertNotRegex(str(result), '(?i)password|fixture|credential|revoke')
        def stop():
            end = monotonic() + 4
            while monotonic() < end and not self.marker.exists():
                sleep(.01)
            self.ws.stop()
        thread = Thread(target=stop, daemon=True)
        thread.start()
        result = self.run_tool('echo start > built.txt; sleep 6; echo late > built.txt')
        thread.join(5)
        self.assertIn('stopped', result['error'])
        self.assertEqual(self.marker.read_text().strip(), 'start')

    @unittest.skipUnless(os.name == 'posix', 'POSIX process groups')
    def test_large_output_does_not_suppress_timeout_or_claim_success(self):
        self.full()
        with patch('devtonic_suite.workspace_command._TIMEOUT', .4):
            result = self.run_tool("printf '%070000d' 1; sleep 10; touch built.txt")
        self.assertIn('timed out', result['error'])
        self.assertNotIn('exit_code', result)
        self.assertFalse(self.marker.exists())

    @unittest.skipUnless(os.name == 'posix', 'sudo is a POSIX tool')
    def test_sudo_uses_system_askpass_not_the_agent_or_a_password_pipe(self):
        self.full()
        with patch.dict(os.environ, {'DISPLAY': ':99', 'SUDO_ASKPASS': 'untrusted'}), \
                patch('devtonic_suite.workspace_command._askpass', return_value='/system/askpass'), \
                patch.object(project_command, '_posix', return_value=(0, b'')) as launch:
            self.assertTrue(self.run_tool('sudo make install')['ok'])
            argv, _, env, _ = launch.call_args.args
            self.assertIn('/usr/bin/sudo -A', argv[-1])
            self.assertNotIn('-S', argv)
            self.assertEqual(env['SUDO_ASKPASS'], '/system/askpass')
            self.assertNotIn('HERMES_HOME', env)
        self.host.decision.assert_not_called()
