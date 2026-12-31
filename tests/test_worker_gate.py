"""No live projects: exercise the installed command path with disposable selectors and gates."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, preferences, project_command, worker_gate, worker_queue, worker_runner, workspace_store
from devtonic_suite.project import Project, ProjectError, _Folder
from devtonic_suite.project_tools import ProjectTools
from devtonic_suite.worker_store import WorkerStore
from devtonic_suite.workspace import _WorkerStop


_SELECTOR = '''import {existsSync, readFileSync} from 'node:fs';
const [mode, id] = process.argv.slice(2);
const rows = ['01-baseline: Baseline', '02-second: Second'];
const keys = rows.map(x => x.split(':')[0]);
const report = k => 'docs/chain/status/repair-' + k + '.md';
const receipt = k => report(k) + '.gate';
const stamp = k => k === keys[0] ? 'a'.repeat(64) : 'b'.repeat(64);
const done = k => existsSync(receipt(k)) && readFileSync(receipt(k), 'utf8').trim() === stamp(k);
const n = keys.filter(done).length;
const ready = existsSync(report(keys[n]));
if (mode === '--list') {
  console.log(n + '/2 gated');
  rows.forEach((row,i) => console.log((i<n ? 'passed' : i>n ? 'waiting' : ready ? 'needs gate' : 'blocked')+'  '+row));
} else if (mode === '--next' && n < 2) console.log('## '+rows[n]);
else if (mode === '--ready' && ready && keys[n] === id) console.log(stamp(id));
else process.exit(2);
'''
_GATE = '''set -eu
if [ "$#" = 0 ]; then echo 'PASS  diagnostic'; exit 0; fi
[[ "$#" = 2 && "$1" = --repair ]]
node scripts/chain/queue.mjs --ready "$2" >"docs/chain/status/repair-$2.md.gate"
'''


@unittest.skipUnless(sys.platform in ('linux', 'darwin') and all(
    shutil.which(s, path=project_command._PATH) for s in ('bash', 'node')), 'requires POSIX Bash and Node')
class WorkerGateTests(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=base))
        self.enterContext(patch('tempfile.tempdir', str(base)))
        self.enterContext(patch.dict(os.environ, {'HOME': str(base), 'TMPDIR': str(base),
                                                 'PATH': project_command._PATH}, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        home.initialize()
        home.save('custom', 'demo', 'http://127.0.0.1:12345/v1')
        self.root = base / 'Sample project'
        self.status = self.root / 'docs/chain/status'
        self.status.mkdir(parents=True)
        self.selector = self.root / 'scripts/chain/queue.mjs'
        self.selector.parent.mkdir(parents=True)
        self.selector.write_text(_SELECTOR)
        self.gate = self.root / 'scripts/gate.sh'
        self.gate.write_text(_GATE)
        self.project = Project(self.root)
        self.store = WorkerStore(self.project)
        self.run_id = self.store.reserve('custom', 'demo', ['Read queue'])
        self.calls, self.checks = [], []
        self.allow = lambda: True
        self.enterContext(patch.dict(sys.modules, {'agent.redact': Mock(redact_sensitive_text=lambda s, **kw: s)}))

    def decision(self, kind, summary, detail):
        if kind == 'gate':
            self.checks.append(json.loads(detail)[1:])
            return self.allow()
        return True

    def report(self, key):
        (self.status / f'repair-{key}.md').write_text('STATUS: DONE\n')

    def disposable(self, *tracked):
        (self.root / '.devnet').mkdir(exist_ok=True)
        for args in (('init', '-q'), ('add', '--', *tracked)):
            subprocess.run(['git', *args], cwd=self.root, check=True)

    def stage(self, store, run, row, prompt, config, approve, ws):
        self.calls.append(ws.worker_stage_id)
        self.report(ws.worker_stage_id)
        return 'Ready for verification.'

    def execute(self, *, stage=None, approve=None):
        def stop_wait(_):
            # A regression must not leave a CI test waiting on a 24-hour gate.
            row = self.store.rows()[0]
            if row['status'] == 'gate':
                self.store.control(self.run_id, 'stop')
            else:
                sleep(.01)
        with patch.object(worker_runner, '_stage', side_effect=stage or self.stage), \
                patch.object(worker_runner, 'sleep', side_effect=stop_wait):
            worker_runner.execute(self.store, self.run_id, None, approve or self.decision,
                                  route=['custom', 'demo'], workspace=Mock)
        return self.store.rows()[0]

    def test_blocked_first_stage_runs_then_each_real_receipt_unlocks_one_worker(self):
        row = self.execute()
        self.assertEqual((row['status'], row['detail']), ('done', ''))
        self.assertEqual(self.calls, ['01-baseline', '02-second'])
        self.assertEqual(self.checks, [['scripts/gate.sh', '--repair', k] for k in self.calls])
        self.assertEqual(len(row['results']), 2)
        self.assertEqual(len(list(self.status.glob('*.gate'))), 2)

    def test_disposable_gate_needs_a_status_folder_before_spending_a_worker_turn(self):
        (self.root / '.devnet').mkdir()
        self.status.rmdir()
        row = self.execute()
        self.assertEqual((row['status'], self.calls, self.checks), ('failed', [], []))
        self.assertIn('docs/chain/status', row['detail'])
        self.assertFalse(self.status.exists())
        with self.assertRaisesRegex(ProjectError, 'docs/chain/status'):
            worker_gate.run_gate(self.project, self.decision, Event())
        self.assertFalse(self.checks)

    def test_disposable_gate_rechecks_status_after_next_output_approval(self):
        (self.root / '.devnet').mkdir()
        decisions = []

        def approve(kind, summary, detail):
            if '--next' in summary:
                decisions.append(kind)
                if kind == 'output':
                    self.status.rmdir()
            return self.decision(kind, summary, detail)

        row = self.execute(approve=approve)
        self.assertEqual(decisions, ['terminal', 'output'])
        self.assertFalse(self.status.exists())
        self.assertEqual((row['status'], self.calls, self.checks, row['results']), ('failed', [], [], []))
        self.assertIn('docs/chain/status', row['detail'])

    def test_disposable_gate_rechecks_status_on_later_next_command_approval(self):
        # The first in-place gate leaves local state, so the next gate needs a copy.
        self.gate.write_text(_GATE + 'mkdir .devnet\n')
        moved = self.status.with_name('moved')

        def approve(kind, summary, detail):
            if kind == 'terminal' and '--next' in summary and self.checks:
                self.status.rename(moved)
                self.status.symlink_to(moved, target_is_directory=True)
            return self.decision(kind, summary, detail)

        row = self.execute(approve=approve)
        self.assertTrue(self.status.is_symlink())
        self.assertEqual((row['status'], self.calls, len(row['results'])), ('failed', ['01-baseline'], 1))
        self.assertEqual(self.checks, [['scripts/gate.sh', '--repair', '01-baseline']])
        self.assertIn('docs/chain/status', row['detail'])
        self.assertFalse((moved / 'repair-02-second.md').exists())

    def change_during_session_setup(self, change, *, steps=None):
        session = Mock()
        session.configure.side_effect = lambda *_: change()
        session.ask.return_value = 'STATUS: BLOCKED\nAlready billed.'
        studio = Mock(StudioSession=Mock(return_value=session))

        def inline(*, target, args, **kwargs):
            return Mock(start=lambda: target(*args))

        with (patch.dict(sys.modules, {'devtonic_suite.studio_agent': studio}),
              patch('devtonic_suite.connections.runtime_provider', return_value='custom'),
              patch('devtonic_suite.workspace.Thread', side_effect=inline)):
            worker_runner.execute(self.store, self.run_id, steps, self.decision, route=['custom', 'demo'])
        session.configure.assert_called_once()
        session.ask.assert_not_called()
        row, = self.store.rows()
        self.assertEqual((self.checks, row['results']), ([], []))
        return row

    def test_saved_queue_rechecks_status_after_session_setup_before_the_first_model_request(self):
        (self.root / '.devnet').mkdir()
        row = self.change_during_session_setup(self.status.rmdir)
        self.assertFalse(self.status.exists())
        self.assertEqual(row['status'], 'failed')
        self.assertIn('docs/chain/status', row['detail'])

    def test_saved_queue_rechecks_selector_after_session_setup(self):
        row = self.change_during_session_setup(lambda: self.selector.write_text('// changed\n'))
        self.assertEqual(row['status'], 'failed')
        self.assertIn('queue changed', row['detail'])

    def test_saved_queue_rechecks_stop_after_session_setup(self):
        row = self.change_during_session_setup(lambda: self.store.control(self.run_id, 'stop'))
        self.assertEqual(row['status'], 'stopped')

    def test_custom_worker_rechecks_stop_after_session_setup(self):
        row = self.change_during_session_setup(lambda: self.store.control(self.run_id, 'stop'), steps=['Check'])
        self.assertEqual(row['status'], 'stopped')

    def test_already_ready_handoff_needs_no_duplicate_model_turn(self):
        self.report('01-baseline')
        row = self.execute()
        self.assertEqual(self.calls, ['02-second'])
        self.assertEqual(row['status'], 'done')
        self.assertEqual(len(self.checks), 2)

    def test_successful_exit_without_receipt_is_not_credit(self):
        self.gate.write_text('echo "GATE: ALL GREEN"\n')
        row = self.execute()
        self.assertEqual((self.calls, row['results']), (['01-baseline'], []))
        self.assertEqual(row['status'], 'failed')
        self.assertIn('receipt', row['detail'])

    def test_failed_gate_never_starts_the_next_stage_or_shares_logs(self):
        self.gate.write_text('echo "private diagnostic"; exit 7\n')
        row = self.execute()
        self.assertEqual((row['status'], self.calls, row['results']), ('failed', ['01-baseline'], []))
        self.assertIn('7', row['detail'])
        self.assertNotIn('private diagnostic', str(row))

    def test_gate_denial_permits_only_external_recheck(self):
        self.allow = lambda: False
        row = self.execute()
        self.assertEqual(len(self.checks), 1)
        self.assertEqual((row['status'], self.calls, row['results']), ('stopped', ['01-baseline'], []))
        self.assertFalse(list(self.status.glob('*.gate')))

    def test_gate_replaced_while_awaiting_permission_cannot_run(self):
        def replace():
            self.gate.write_text('touch unsafe\n')
            return True
        self.allow = replace
        row = self.execute()
        self.assertEqual(row['status'], 'failed')
        self.assertIn('changed', row['detail'])
        self.assertFalse((self.root / 'unsafe').exists())
        self.assertFalse(list(self.status.glob('*.gate')))

    def test_stop_during_gate_approval_wins_over_late_yes(self):
        def cancel():
            WorkerStore(self.project).control(self.run_id, 'stop')
            return True
        self.allow = cancel
        row = self.execute()
        self.assertEqual(len(self.checks), 1)
        self.assertEqual(row['status'], 'stopped')
        self.assertFalse(list(self.status.glob('*.gate')))

    def test_stop_at_selector_reread_prevents_launch_inside_the_poll_interval(self):
        read = self.project.read
        stopped = Event()

        def race(name, **kwargs):
            document = read(name, **kwargs)
            if name == Path(project_command.QUEUE_SCRIPT):  # _run rechecks the approved Document.path.
                WorkerStore(self.project).control(self.run_id, 'stop')
                stopped.set()
            return document

        with (patch.object(worker_queue, 'monotonic', return_value=1), patch.object(self.project, 'read', race),
              patch.object(project_command, '_posix', return_value=(0, b'')) as spawn):
            row = self.execute()
        self.assertTrue(stopped.is_set())
        self.assertEqual((row['status'], row['results'], self.calls), ('stopped', [], []))
        spawn.assert_not_called()

    @unittest.skipUnless(sys.platform == 'linux', 'requires independent flock descriptors')
    def test_selector_replaced_during_real_journal_contention_never_reaches_dispatch(self):
        import fcntl
        config = preferences.Preferences()
        stopped = _WorkerStop(lambda: worker_runner._current(self.store, self.run_id, ['custom', 'demo'], config))
        with self.store.claim(self.run_id), (self.store._path / 'recent.lock').open('rb') as lock:
            def approve(*args):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def competing_edit(_):
                self.selector.write_text('// changed while waiting for the journal\n')
                fcntl.flock(lock, fcntl.LOCK_UN)

            with (patch.object(workspace_store, 'sleep', side_effect=competing_edit) as waited,
                  patch.object(project_command, '_posix', return_value=(0, b'')) as start):
                with self.assertRaisesRegex(ProjectError, 'changed'):
                    project_command.run(self.project, 'node scripts/chain/queue.mjs --list', approve,
                                        stopped, consent_read=lambda: None)
                waited.assert_called_once()
                start.assert_not_called()

    def test_gate_rechecks_scripts_binary_and_isolation_after_progress_and_worker_wait(self):
        bash = self.root.parent / 'bash'
        bash.touch(mode=0o700)
        devnet = self.root / 'scripts/devnet.sh'
        for when, path in (('progress', self.gate), ('wait', self.gate), ('wait', self.selector),
                           ('wait', bash), ('wait', devnet)):
            with (self.subTest(when=when, path=path.name), patch.object(project_command, '_PATH', str(bash.parent)),
                  patch.object(project_command, '_posix', return_value=(0, b'')) as start):
                self.gate.write_text(_GATE)
                self.selector.write_text(_SELECTOR)
                running, changed, stopped = Event(), Event(), Event()

                def change():
                    if running.is_set() and not changed.is_set():
                        path.write_text('# changed\n')
                        changed.set()
                    return False

                def progress(phase):
                    if phase.startswith('Running'):
                        running.set()
                        if when == 'progress':
                            change()

                stopped.is_set_now = change
                with self.assertRaisesRegex(ProjectError, 'changed'):
                    worker_gate.run_gate(self.project, self.decision, stopped, stage='01-baseline', progress=progress)
                self.assertTrue(changed.is_set())
                start.assert_not_called()

    def test_disposable_checkout_does_not_switch_git_during_worker_wait(self):
        (self.root / 'scripts/devnet.sh').touch()
        git = self.root.parent / 'git'
        git.touch(mode=0o700)
        (self.root.parent / 'bash').touch(mode=0o700)
        stopped = Event()
        with (patch.object(project_command, '_PATH', str(git.parent)),
              patch.object(project_command, '_posix', return_value=(0, b'')) as start):
            def replace():
                if start.called:
                    git.write_bytes(b'changed')
                return False

            stopped.is_set_now = replace
            with self.assertRaisesRegex(ProjectError, 'changed'):
                worker_gate.run_gate(self.project, self.decision, stopped)
            self.assertEqual(git.read_bytes(), b'changed')
            start.assert_called_once()
            self.assertEqual(start.call_args.args[0][:2], [str(git), 'init'])

    @unittest.skipUnless(shutil.which('git', path=project_command._PATH), 'requires Git')
    def test_changed_disposable_gate_cannot_start_after_last_progress_update(self):
        self.disposable('scripts')
        launch = project_command._posix
        gates = []

        def intercept(argv, *args, **kwargs):
            if worker_gate.GATE in argv:
                gates.append(argv)
                return 0, b''
            return launch(argv, *args, **kwargs)

        def progress(phase):
            if phase.startswith('Running'):
                script, = self.root.parent.glob('suite-gate-*/checkout/scripts/gate.sh')
                script.write_text('# changed copy\n')

        with patch.object(project_command, '_posix', side_effect=intercept):
            with self.assertRaisesRegex(ProjectError, 'changed'):
                worker_gate.run_gate(self.project, self.decision, Event(), progress=progress)
        self.assertFalse(gates)

    @unittest.skipUnless(shutil.which('git', path=project_command._PATH), 'requires Git')
    def test_disposable_readiness_decisions_do_not_hold_the_status_lock(self):
        import fcntl
        self.disposable('scripts')
        self.report('01-baseline')
        checks = []

        def verify():
            with self.project._folder(Path('docs/chain/status')) as status:
                try:
                    fcntl.flock(status.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    self.fail('readiness may need a new command or output decision')
                checks.append(True)

        result = worker_gate.run_gate(self.project, self.decision, Event(), stage='01-baseline',
                                      stamp='a' * 64, verify=verify)
        self.assertEqual(result, (0, ''))
        self.assertEqual(checks, [True, True])

    def test_stop_after_last_progress_poll_prevents_gate_launch(self):
        self.gate.write_text('touch started\n' + _GATE)
        progress = self.store.progress

        def race(run, phase, paths):
            status = progress(run, phase, paths)
            if phase.startswith('Running'):
                WorkerStore(self.project).control(run, 'stop')
            return status  # The progress snapshot predates Stop.

        with patch.object(worker_queue, 'monotonic', return_value=1), patch.object(self.store, 'progress', race):
            row = self.execute()
        self.assertEqual((row['status'], row['results'], len(self.checks)), ('stopped', [], 1))
        self.assertFalse((self.root / 'started').exists())
        self.assertFalse(list(self.status.glob('*.gate')))

    def test_stopping_progress_aborts_even_without_a_local_stop_event(self):
        self.gate.write_text('touch started\n')
        with self.assertRaisesRegex(ProjectError, 'stopped'):
            worker_gate.run_gate(self.project, self.decision, Event(),
                                 progress=lambda phase: 'stopping' if phase.startswith('Running') else 'running')
        self.assertFalse((self.root / 'started').exists())

    def worker_tool(self, action, *, gated=True):
        # Real Workspace and TurnPlan; run a fake session entirely between runner polls.
        def inline(*, target, args, **kwargs):
            return Mock(start=lambda: target(*args))

        session = Mock()
        results = []

        def answer(prompt):
            plan = session.configure.call_args.args[1]
            results.append(action(plan.project_tools))
            return 'STATUS: DONE\nFixture'

        session.ask.side_effect = answer
        studio = Mock(StudioSession=Mock(return_value=session))
        cursor = Mock(waiting=False, remaining=['01-wallet: Fixture'], approve=self.decision)
        cursor.next.return_value = 'Fixture'
        with (patch.dict(sys.modules, {'devtonic_suite.studio_agent': studio}),
              patch('devtonic_suite.connections.runtime_provider', return_value='custom'),
              patch('devtonic_suite.workspace.Thread', side_effect=inline),
              patch.object(worker_runner, 'project_queue', return_value=cursor)):
            worker_runner.execute(self.store, self.run_id, None if gated else ['Fixture'], self.decision,
                                  route=['custom', 'demo'])
        session.ask.assert_called_once()
        result, = results
        return self.store.rows()[0], result

    def test_active_worker_diagnostic_and_report_do_not_prompt_under_journal_or_save_lock(self):
        requests = []
        name = 'docs/chain/status/repair-01-wallet.md'

        def approve(kind, *_):
            requests.append((kind, self.store._mutex.locked(), self.project._writes.locked()))
            return True

        def work(tools):
            diagnostic = tools.call('terminal', {'command': 'bash scripts/gate.sh'})
            return diagnostic, tools.call('write_file', {'path': name, 'content': 'fixture report'})

        with patch.object(self, 'decision', approve):
            _, (diagnostic, report) = self.worker_tool(work)
        self.assertTrue(diagnostic['ok'], diagnostic)
        self.assertTrue(report['ok'], report)
        self.assertEqual((self.root / name).read_bytes(), b'fixture report')
        self.assertEqual(requests, [(kind, False, False) for kind in ('read', 'gate', 'output', 'edit')])

    def test_worker_stop_after_diagnostic_approval_prevents_launch_before_next_poll(self):
        self.gate.write_text('touch started\n')
        needs_copy = worker_gate._needs_copy

        def race(project):
            isolated = needs_copy(project)
            if self.checks:  # Final validation after the local diagnostic decision.
                WorkerStore(self.project).control(self.run_id, 'stop')
            return isolated

        with patch.object(worker_gate, '_needs_copy', race), patch('subprocess.Popen', wraps=subprocess.Popen) as start:
            row, result = self.worker_tool(lambda tools: tools.call('terminal', {'command': 'bash scripts/gate.sh'}))
        self.assertEqual(self.checks, [['scripts/gate.sh']])
        self.assertEqual((row['status'], row['results']), ('stopped', []))
        self.assertFalse((self.root / 'started').exists())
        start.assert_not_called()
        self.assertIn('stopped', result['error'])

    def test_worker_stop_during_sync_prevents_report_creation_and_replacement_before_next_poll(self):
        name = 'docs/chain/status/repair-01-wallet.md'
        report = self.root / name
        stage = _Folder.stage

        @contextmanager
        def race(folder, *args, **kwargs):
            with stage(folder, *args, **kwargs) as saved:
                if folder.path == self.status:
                    WorkerStore(self.project).control(self.run_id, 'stop')
                yield saved

        def write(tools):
            if report.exists():
                tools.call('read_file', {'path': name})
            return tools.call('write_file', {'path': name, 'content': 'STATUS: DONE'})

        for original in (None, b'prior draft'):
            with self.subTest(original=original), patch.object(_Folder, 'stage', race):
                if original:
                    self.run_id = self.store.reserve('custom', 'demo', ['Read queue'])
                    report.write_bytes(original)
                row, result = self.worker_tool(write)
                self.assertEqual((row['status'], row['results']), ('stopped', []))
                self.assertEqual(report.read_bytes() if report.exists() else None, original)
                self.assertFalse(list(self.status.glob('.suite-*')))
                self.assertIn('stopped', result['error'])

    def test_non_queue_worker_rejects_replaced_run_after_approval_before_command_launch(self):
        rows = self.store.rows
        replaced = Event()
        approved = Event()

        def allow(kind, *_):
            if kind == 'terminal':
                approved.set()
            return True

        def snapshot():
            result = rows()
            if replaced.is_set():
                result[0]['id'] = 'ab' * 16
            return result

        read = self.project.read

        def race(name, **kwargs):
            document = read(name, **kwargs)
            # Neither the run baseline nor the initial read for the prompt is
            # the race under test. Replace the run at the post-approval read.
            if approved.is_set() and name == Path('gui/test.js'):
                replaced.set()
            return document

        (self.root / 'gui').mkdir()
        (self.root / 'gui/test.js').write_text('// fixture')
        with (patch.object(self, 'decision', allow), patch.object(self.store, 'rows', snapshot),
              patch.object(self.project, 'read', race),
              patch.object(project_command, '_posix', return_value=(0, b'')) as spawn):
            _, result = self.worker_tool(lambda tools: tools.call('terminal', {'command': 'node gui/test.js'}),
                                         gated=False)
        self.assertTrue(approved.is_set())
        self.assertTrue(replaced.is_set())
        spawn.assert_not_called()
        self.assertIn('stopped', result['error'])

    @unittest.skipUnless(shutil.which('git', path=project_command._PATH), 'requires Git')
    def test_stop_after_staging_neither_creates_nor_replaces_a_receipt(self):
        self.disposable('scripts')
        self.report('01-baseline')
        receipt = self.status / 'repair-01-baseline.md.gate'
        stage = _Folder.stage

        @contextmanager
        def race(folder, *args, **kwargs):
            with stage(folder, *args, **kwargs) as saved:
                if folder.path == self.status:
                    WorkerStore(self.project).control(self.run_id, 'stop')
                yield saved

        for original in (None, 'c' * 64 + '\n'):
            with self.subTest(replace=bool(original)):
                if original:
                    self.run_id = self.store.reserve('custom', 'demo', ['Read queue'])
                    receipt.write_text(original)
                with patch.object(worker_queue, 'monotonic', return_value=1), patch.object(_Folder, 'stage', race):
                    row = self.execute()
                self.assertEqual((row['status'], row['results'], self.calls), ('stopped', [], []))
                self.assertEqual(receipt.read_text() if receipt.exists() else None, original)
                self.assertFalse(list(self.status.glob('.suite-*')))

    def test_stop_cancels_an_in_progress_gate_without_starting_another_worker(self):
        self.gate.write_text('touch started\nsleep 30\n' + _GATE)
        rows = []
        thread = Thread(target=lambda: rows.append(self.execute()), daemon=True)
        thread.start()
        deadline = monotonic() + 8
        while not (self.root / 'started').exists() and thread.is_alive() and monotonic() < deadline:
            sleep(.02)
        self.assertTrue((self.root / 'started').exists())
        other = WorkerStore(self.project)
        self.assertIn('verification', other.rows()[0]['phase'])
        other.control(self.run_id, 'stop')
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual((rows[0]['status'], rows[0]['results'], self.calls), ('stopped', [], ['01-baseline']))
        self.assertFalse(list(self.status.glob('*.gate')))

    def test_full_diagnostic_is_available_but_never_a_model_selected_repair(self):
        tools = ProjectTools(self.project, self.decision, Event(), gated=True, stage_id='01-baseline')
        for extra in (' --repair 01-baseline', ' --repair 02-second', '; touch bad', ' --quick', ' '):
            self.assertFalse(tools.call('terminal', {'command': 'bash scripts/gate.sh' + extra})['ok'])
        self.assertFalse(self.checks)
        result = tools.call('terminal', {'command': 'bash scripts/gate.sh'})
        self.assertTrue(result['ok'], result)
        self.assertIn('PASS  diagnostic', result['output'])
        self.assertEqual(self.checks, [['scripts/gate.sh']])
        self.assertFalse(list(self.status.glob('*.gate')))

    def test_real_diagnostic_over_the_sharing_limit_fails_before_output_approval(self):
        limit = project_command._OUTPUT
        approve = Mock(return_value=True)
        tools = ProjectTools(self.project, approve, Event(), gated=True, stage_id='01-baseline')
        self.gate.write_text(f"printf '%0{limit}d' 1\n")
        result = tools.call('terminal', {'command': 'bash scripts/gate.sh'})
        self.assertTrue(result['ok'], result.get('error'))
        self.assertEqual(len(result['output']), limit)
        self.assertEqual([call.args[0] for call in approve.call_args_list], ['read', 'gate', 'output'])
        approve.reset_mock()
        self.gate.write_text(f"printf '%0{limit + 1}d' 1\n")
        result = tools.call('terminal', {'command': 'bash scripts/gate.sh'})
        self.assertFalse(result['ok'])
        self.assertNotIn('output', result)
        self.assertNotIn('exit_code', result)
        self.assertEqual([call.args[0] for call in approve.call_args_list], ['gate'])
        self.assertIn('32 KiB', result['error'])
        with self.assertRaisesRegex(ProjectError, '32 KiB'):
            worker_gate.run_gate(self.project, self.decision, Event())

    def test_worker_report_view_allows_only_the_exact_assigned_exception(self):
        path = 'docs/chain/status/repair-02-wallet.md'
        report = self.project.for_handoff('02-wallet')
        self.assertEqual(report.relative(path), Path(path))
        created = report.create(path, 'STATUS: BLOCKED', parent=self.status.stat())
        self.assertEqual(report.read(path), created)
        report.save(created, 'STATUS: DONE')
        self.assertEqual((self.root / path).read_text(), 'STATUS: DONE')
        with self.assertRaises(ProjectError):
            self.project.read(path)
        with self.assertRaises(ProjectError):
            report.save(created, 'Stale')
        with self.assertRaises(ProjectError):
            report.save(report.read(path), 'password=fixture')
        for denied in (path + '.gate', path + '.bak', path.replace('02', '01'), 'wallet.md',
                       path.replace('status/', 'status/../status/'), 'docs/chain/status/wallet.json'):
            with self.subTest(path=denied), self.assertRaises(ProjectError):
                report.read(denied, missing_ok=True)
        for invalid in ('00-wallet', '33-wallet', '02-../wallet', '02-secret-wallet', '02-wallet.md.gate'):
            with self.subTest(stage=invalid), self.assertRaises(ProjectError):
                self.project.for_handoff(invalid)
        tools = ProjectTools(report, self.decision, Event(), gated=True, stage_id='02-wallet')
        self.assertFalse(tools.call('write_file', {'path': path + '.gate', 'content': 'b' * 64})['ok'])
        self.assertFalse((self.root / (path + '.gate')).exists())

    @unittest.skipUnless(shutil.which('git', path=project_command._PATH), 'requires Git')
    def test_wallet_receipts_are_imported_and_previous_receipts_reach_the_next_gate(self):
        self.selector.write_text(_SELECTOR.replace('01-baseline', '01-session').replace('02-second', '02-wallet'))
        (self.root / '.gitignore').write_text('repair-01-session.md.gate\n')
        (self.status / 'repair-03-wallet.md.gate').write_text('not a verified stage')
        self.gate.write_text('[[ ! -e docs/chain/status/repair-03-wallet.md.gate ]] || exit 9\n' + _GATE)
        self.disposable('scripts')
        first = self.status / 'repair-01-session.md.gate'
        second = self.status / 'repair-02-wallet.md.gate'
        second.write_text('c' * 64 + '\n')
        row = self.execute()
        self.assertEqual((row['status'], row['detail']), ('done', ''))
        self.assertEqual(self.calls, ['01-session', '02-wallet'])
        self.assertEqual([first.read_text(), second.read_text()], ['a' * 64 + '\n', 'b' * 64 + '\n'])
        for path in (first, second):
            with self.assertRaises(ProjectError):
                self.project.read(path.relative_to(self.root))

    @unittest.skipUnless(shutil.which('git', path=project_command._PATH), 'requires Git')
    def test_required_private_source_stops_before_running_a_partial_checkout(self):
        # Replacing a private word must not shorten a credential-shaped name
        # enough to slip past the separate credential check.
        with self.assertRaises(ProjectError):
            worker_gate._build_input(Path('tests') / ('gh' + 'p_sessions_abc.rs'))
        source = self.root / 'tests/token_private_key.rs'
        source.parent.mkdir()
        source.write_text('fixture')
        self.disposable('tests')
        phases = []
        with self.assertRaises(ProjectError):
            worker_gate.run_gate(self.project, self.decision, Event(), progress=phases.append)
        self.assertFalse(any(p.startswith('Running') for p in phases))
        self.assertFalse(list(self.status.glob('*.gate')))

    @unittest.skipUnless(shutil.which('git', path=project_command._PATH), 'requires Git')
    def test_existing_local_state_is_not_gate_scratch(self):
        # Guard the same paths used by destructive devnet regression scripts.
        live = self.root / '.devnet'
        live.mkdir()
        sentinel = live / 'untouched'
        sentinel.write_text('safe')
        self.gate.write_text('''set -eu
[[ ! -e .devnet && ! -e .devnet-programs && ! -e .env && ! -e .git/config.private ]]
[[ ! -e wallet.json && ! -e session.log && ! -e token_data.json && ! -e .hidden.rs ]]
[[ -L vendor && $(readlink vendor) = /* && -d vendor ]]
[[ -f tracked && -f untracked && -f programs/sample-token/Cargo.toml && -f programs/sample-token/BUILD.bazel ]]
[[ -f tests/token_transfer.rs && -f tests/wallet_session.rs && -f sessions/load_token.js ]]
git ls-files --error-unmatch tracked >/dev/null
mkdir .devnet
echo temporary >.devnet/untouched
''' + _GATE)
        (self.root / '.devnet-programs').mkdir()
        (self.root / 'programs/sample-token').mkdir(parents=True)
        (self.root / 'programs/sample-token/Cargo.toml').write_text('[package]\n')
        (self.root / 'programs/sample-token/BUILD.bazel').write_text('# fixture\n')
        (self.root / 'tracked').write_text('tracked')
        (self.root / 'untracked').write_text('untracked')
        for name in ('.env', 'wallet.json', 'session.log', 'token_data.json', '.hidden.rs',
                     'tests/token_transfer.rs', 'tests/wallet_session.rs', 'sessions/load_token.js'):
            (self.root / name).parent.mkdir(exist_ok=True)
            (self.root / name).write_text('fixture only')
        vendor = self.root.parent / 'external dependencies'
        vendor.mkdir()
        (vendor / 'example.txt').write_text('unshared')
        (self.root / 'vendor').symlink_to(vendor, target_is_directory=True)
        self.disposable('tracked', 'tests', 'programs', 'vendor')
        (self.root / '.git/config.private').write_text('fixture only')
        stale = self.status / 'repair-01-baseline.md.gate'
        stale.write_text('c' * 64 + '\n')
        row = self.execute()
        self.assertEqual((row['status'], row['detail']), ('done', ''))
        self.assertEqual(stale.read_text(), 'a' * 64 + '\n')
        self.assertEqual(sentinel.read_text(), 'safe')
        self.assertEqual(len(list(self.status.glob('*.gate'))), 2)
        tools = ProjectTools(self.project, self.decision, Event(), gated=True, stage_id='01-baseline')
        for name in ('vendor/example.txt', 'tests/token_transfer.rs', 'tests/wallet_session.rs'):
            self.assertFalse(tools.call('read_file', {'path': name})['ok'])
        self.assertNotIn('unshared', str(row))

    @unittest.skipUnless(shutil.which('git', path=project_command._PATH), 'requires Git')
    def test_disposable_gate_discards_receipt_for_changed_sources_or_failed_script(self):
        source = self.root / 'app.js'
        source.write_text('before')
        self.report('01-baseline')
        self.disposable('app.js')
        options = dict(stage='01-baseline', stamp='a' * 64)
        self.gate.write_text(_GATE + 'exit 5\n')
        self.assertEqual(worker_gate.run_gate(self.project, self.decision, Event(), **options)[0], 5)
        self.assertFalse(list(self.status.glob('*.gate')))
        self.gate.write_text(_GATE)
        def during_copy(phase):
            if phase.startswith('Running'):
                source.write_text('after')
        with self.assertRaisesRegex(ProjectError, 'changed'):
            worker_gate.run_gate(self.project, self.decision, Event(), progress=during_copy, **options)
        self.assertFalse(list(self.status.glob('*.gate')))
