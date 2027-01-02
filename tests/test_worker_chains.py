"""Only temporary Suite profiles, no external scripts, accounts or network."""
from contextlib import contextmanager, nullcontext
import json
from io import BytesIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, studio, workspace_store
from devtonic_suite.phone_actions import PhoneActions
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.studio_chat import ChatController


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        keep = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, keep, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.folder = home.initialize()
        home.save('custom', 'demo', 'http://127.0.0.1:12345/v1')
        self.root = self.user / 'Sample project'
        self.root.mkdir()
        self.project = Project(self.root)
        self.steps = ['Inspect the test', 'Implement the change', 'Check the result']
        self.launches = []

    def journal(self, project=None):
        from devtonic_suite.worker_store import WorkerStore
        return WorkerStore(project or self.project)

    def create(self, store):
        return store.reserve('custom', 'demo', self.steps)

    def test_bridge_accepts_only_scoped_starts_and_exact_run_controls(self):
        def decode(name, **args):
            return studio.decode(json.dumps(dict(token='t', id=1, epoch=1, name=name, args=args)), 't')
        args = dict(id=2, version=0, provider='custom', model='demo', steps=self.steps)
        self.assertIsNotNone(decode('workers.start', **args))
        for key in ['root', 'command', 'script', 'full', 'modelPath', 'pid']:
            self.assertIsNone(decode('workers.start', **args, **{key: 'x'}))
        run = 'ab' * 16
        for name in ['stop', 'pause', 'resume']:
            fields = {} if name == 'stop' else {'revision': 1}
            self.assertIsNotNone(decode('workers.' + name, run=run, **fields))
            self.assertIsNone(decode('workers.' + name, run=run, stage=2, **fields))
            for bad in ['../', '', '12', 1, True, 'a' * 33]:
                self.assertIsNone(decode('workers.' + name, run=bad, **fields))
        self.assertIsNone(decode('workers.stop', run=run, revision=1))
        for name in ('workers.pause', 'workers.resume'):
            self.assertIsNone(decode(name, run=run))
            for bad in (True, False, None, '1', 1.0, -1, 2**53):
                self.assertIsNone(decode(name, run=run, revision=bad))
        self.assertIsNone(decode('workers.kill', run='a' * 32))

    def test_single_owner_stage_handoffs_and_stale_stop(self):
        store = self.journal()
        run = self.create(store)
        other = self.journal()
        with self.assertRaises(ProjectError):
            self.create(other)
        with store.claim(run):
            self.assertEqual(other.rows()[0]['status'], 'running')
            with self.assertRaises(ProjectError), other.claim(run):
                self.fail('second runner admitted')
            store.progress(run, 'Read a file…', ['src/app.py'])
            other.control(run, 'pause', other.rows()[0]['revision'])
            self.assertEqual(store.complete_step(run, 'Found cause'), 'paused')
            row, = other.rows()
            self.assertEqual(row['results'], ['Found cause'])
            self.assertEqual(row['files'], ['src/app.py'])
            self.assertEqual(row['labels'], self.steps)
            other.control(run, 'resume', row['revision'])
            self.assertEqual(store.complete_step(run, 'Applied fix'), 'running')
            self.assertEqual(store.complete_step(run, 'Tests passed'), 'done')
        next_run = self.create(other)
        self.assertNotEqual(next_run, run)
        with self.assertRaises(ProjectError):
            store.control(run, 'stop')
        store.control(next_run, 'stop')
        with self.assertRaises(ProjectError), other.claim(next_run):
            self.fail('cancelled launch admitted')
        self.assertEqual([r['status'] for r in store.rows()], ['stopped', 'done'])

    def test_control_revision_survives_activity_but_not_a_handoff_or_pause_cycle(self):
        store, other = self.journal(), self.journal()
        run = self.create(store)
        def revision():
            return other.rows()[0]['revision']
        initial = revision()
        self.assertIs(type(initial), int)
        with store.claim(run):
            first = revision()
            self.assertGreater(first, initial)
            with self.assertRaises(ProjectError):
                other.control(run, 'pause')
            for bad in (True, float(first), str(first), initial):
                with self.assertRaises(ProjectError):
                    other.control(run, 'pause', bad)
            self.assertEqual(store.complete_step(run, 'First result'), 'running')
            second = revision()
            self.assertGreater(second, first)
            with self.assertRaises(ProjectError):
                other.control(run, 'pause', first)
            store.progress(run, 'Reading…', ['file.py'])
            store.progress(run, 'Checking…', [])
            self.assertEqual(revision(), second)
            other.control(run, 'pause', second)
            pausing = revision()
            self.assertGreater(pausing, second)
            other.control(run, 'resume', pausing)
            again = revision()
            self.assertGreater(again, pausing)
            with self.assertRaises(ProjectError):
                other.control(run, 'pause', second)
            other.control(run, 'pause', again)
            cancelling = revision()
            with self.assertRaises(ProjectError):
                other.control(run, 'resume', pausing)
            self.assertEqual(store.complete_step(run, 'Second result'), 'paused')
            with self.assertRaises(ProjectError):
                other.control(run, 'resume', cancelling)
            self.assertEqual(other.rows()[0]['status'], 'paused')
            other.control(run, 'resume', revision())
            self.assertEqual(store.complete_step(run, 'Last result'), 'done')

    def test_a_repeated_gate_requires_a_fresh_recheck_even_on_the_same_stage(self):
        store, other = self.journal(), self.journal()
        run = store.reserve('custom', 'demo', ['Read the project queue'])
        with store.claim(run):
            before = other.rows()[0]['revision']
            store.queue_labels(run, self.steps)
            self.assertGreater(other.rows()[0]['revision'], before)
            store.wait_for_gate(run)
            gate = other.rows()[0]['revision']
            other.control(run, 'resume', gate)
            store.wait_for_gate(run)
            for args in ((), (gate,)):
                with self.assertRaises(ProjectError):
                    other.control(run, 'resume', *args)
            row, = other.rows()
            self.assertEqual(row['status'], 'gate')
            self.assertGreater(row['revision'], gate)
            other.control(run, 'resume', row['revision'])
            self.assertEqual(store.rows()[0]['status'], 'running')

    def test_cancel_beats_late_answer_and_lost_lease_never_relaunches(self):
        store = self.journal()
        run = self.create(store)
        with store.claim(run):
            store.control(run, 'stop')
            self.assertEqual(store.complete_step(run, 'stale result'), 'stopped')
        self.assertNotIn('stale result', repr(store.rows()))
        second = self.create(store)
        with store.claim(second):
            pass  # Process died before filing a report.
        self.assertEqual(self.journal().rows()[0]['status'], 'interrupted')
        with self.assertRaises(ProjectError), store.claim(second):
            self.fail('replayed a stale receipt')

    def test_startup_timeout_not_running_forever(self):
        store = self.journal()
        run = self.create(store)
        initial, = store.rows()
        self.assertEqual(initial['status'], 'starting')
        with patch('devtonic_suite.worker_store.time', return_value=initial['started'] + 120):
            expired, = store.rows()
            self.assertEqual(expired['status'], 'interrupted')
            self.assertGreater(expired['revision'], initial['revision'])
        with self.assertRaises(ProjectError), store.claim(run):
            self.fail('late worker started')

    def test_no_other_project_or_new_folder_at_same_path_can_steer_a_run(self):
        store = self.journal()
        run = self.create(store)
        other = self.user / 'Second'
        other.mkdir()
        with self.assertRaises(ProjectError):
            self.journal(Project(other)).control(run, 'stop')
        self.root.rename(self.user / 'former')
        self.root.mkdir()
        self.assertEqual(self.journal(Project(self.root)).rows(), [])
        with self.assertRaises(ProjectError):
            store.rows()

    def test_same_folder_under_another_spelling_shares_journal_and_lease(self):
        store = self.journal()
        run = self.create(store)
        with store.claim(run):
            # A case-only rename also exercises this on case-sensitive filesystems.
            alias = self.root.rename(self.user / 'Renaming').rename(self.root.with_name(self.root.name.swapcase()))
            other = self.journal(Project(alias))
            self.assertEqual(other.identity, store.identity)
            self.assertEqual([(r['id'], r['status']) for r in other.rows()], [(run, 'running')])
            with self.assertRaisesRegex(ProjectError, 'already active'):
                self.create(other)
        self.assertEqual(other.rows()[0]['status'], 'interrupted')

    def test_private_profiles_do_not_share_worker_records_or_controls(self):
        store = self.journal()
        run = self.create(store)
        home.open_profile('second', True, lambda name: True)
        with patch.dict(os.environ, {'DEVTONIC_SUITE_PROFILE': 'second'}), patch.object(home, '_bound', None):
            home.initialize()
            other = self.journal()
            self.assertEqual(other.rows(), [])
            with self.assertRaises(ProjectError):
                other.control(run, 'stop')
            with self.assertRaises(ProjectError):
                store.rows()
            self.assertNotEqual(self.create(other), run)
        self.assertEqual(store.rows()[0]['status'], 'starting')

    def test_pre_release_path_key_cannot_be_bypassed_by_changing_case(self):
        store = self.journal()
        self.create(store)
        file, = (self.folder / 'workers').glob('*.json')
        data = json.loads(file.read_text(encoding='utf-8'))
        data['runs'][0].pop('revision', None)
        data['project'] = store._key({'path': str(self.root), 'identity': store.identity})
        file.write_text(json.dumps(data), encoding='utf-8')
        legacy = file.rename(file.with_name(data['project'] + '.json'))
        alias = self.root.rename(self.user / 'Renaming').rename(self.root.with_name(self.root.name.swapcase()))
        other = self.journal(Project(alias))
        with self.assertRaisesRegex(ProjectError, 'older|legacy'):
            other.rows()
        with self.assertRaisesRegex(ProjectError, 'older|legacy'):
            self.create(other)
        desk = self.desk(choose=False)
        desk.choose(alias)
        self.assertIn('archive', desk.state()['workers']['error'])
        with self.assertRaisesRegex(ProjectError, 'archive'):
            self.start(desk)
        desk.chains.confirm.assert_not_called()
        self.assertFalse(self.launches)
        self.assertEqual(list(legacy.parent.glob('*.json')), [legacy])
        self.assertEqual(json.loads(legacy.read_text(encoding='utf-8')), data)

    def test_malformed_stored_revision_is_not_reset_or_coerced(self):
        store = self.journal()
        self.create(store)
        file, = (self.folder / 'workers').glob('*.json')
        data = json.loads(file.read_text(encoding='utf-8'))
        for bad in (True, '1', 1.0, -1, 2**53, None):
            data['runs'][0]['revision'] = bad
            file.write_text(json.dumps(data), encoding='utf-8')
            with self.assertRaises(ProjectError):
                store.rows()

    def test_invalid_private_and_unbounded_steps_refused_before_reserving(self):
        store = self.journal()
        for steps in ([], ['x'] * 33, [' '], [1], 'look', ['A' * 4001], ['X\x00'], ['password=example'], ['x\u202ey']):
            with self.subTest(steps=str(steps)[:40]), self.assertRaises(ProjectError):
                store.reserve('custom', 'demo', steps)
        self.assertEqual(store.rows(), [])

    def test_29_stage_approval_envelope_no_process_or_agent(self):
        self.steps = [f'Fixture stage {i}' for i in range(1, 30)]
        app = self.desk(allow=False)
        with patch('subprocess.Popen', side_effect=AssertionError) as popen:
            with self.assertRaisesRegex(ProjectError, 'declined'):
                self.start(app)
            self.assertIn('29. Fixture stage 29', app.chains.confirm.call_args.args[0])
            app.chains.spawn.assert_not_called()
            popen.assert_not_called()

    def test_installed_launcher_binds_route_and_uses_private_pipes_not_project_commands(self):
        from devtonic_suite import worker_chains, worker_runner
        chains = worker_chains.Chains(self.user, Mock(), Mock(return_value=True))
        chains.bind(self.project)
        store = chains.store
        run = self.create(store)
        requests = [json.dumps(['terminal', 'test?', '[]']), json.dumps(['edit', 'edit?', 'diff'])]
        child = Mock()
        class Capture(BytesIO):
            def close(self):
                self.recorded = self.getvalue()
                super().close()
        child.stdin = Capture()
        child.stdout = BytesIO(('\n'.join(requests) + '\n').encode())
        def switch(*args):
            if args[4] == 'edit':
                chains.bind(None)
            return True
        chains.approve.side_effect = switch
        with (patch('subprocess.Popen', return_value=child) as popen,
              patch.object(worker_chains, 'Thread') as thread,
              patch.dict(os.environ, {'OTHER_PROFILE_SETTING': 'never forward'})):
            chains.spawn(store, run, 'custom', 'demo', self.steps, revision=home.revision())
            argv, = popen.call_args.args
            self.assertEqual(argv, [sys.executable, '-I', '-B', self.user / 'launch.py', '--worker-chain'])
            opts = popen.call_args.kwargs
            self.assertEqual(opts['cwd'], self.user)
            self.assertNotIn('OTHER_PROFILE_SETTING', opts['env'])
            self.assertNotIn('HERMES_HOME', opts['env'])
            self.assertNotIn(self.steps[0], repr(opts))
            thread.call_args.kwargs['target']()  # Fake child streams only.
        raw, first, second = child.stdin.recorded.splitlines()
        self.assertEqual((first, second), (b'yes', b'no'))
        job = json.loads(raw)
        self.assertEqual(job['steps'], self.steps)
        self.assertEqual(job['identity'], store.identity)
        self.assertEqual(job['route'], ['custom', 'demo'])
        self.assertEqual(job['revision'], list(home.revision()[1]))
        self.assertEqual(store.rows()[0]['status'], 'failed')  # No actual runner claimed it.
        with patch.object(worker_runner, 'execute') as dispatch:
            worker_runner.request(BytesIO(raw + b'\n'), BytesIO())
            dispatch.assert_not_called()  # A terminal receipt is never reusable.
            job['run'] = self.create(store)
            output = BytesIO()
            worker_runner.request(BytesIO(json.dumps(job).encode() + b'\nyes\n'), output)
            dispatch.assert_called_once()
            self.assertEqual(dispatch.call_args.kwargs, {'route': ['custom', 'demo']})
            self.assertEqual(dispatch.call_args.args[1:3], (job['run'], self.steps))
            decide = dispatch.call_args.args[3]
            self.assertTrue(decide('read', 'read?', ''))
            self.assertTrue(decide('terminal', 'test?', '[]'))
            self.assertFalse(decide('edit', 'edit?', 'diff'))  # Broken pipe does not imply approval.
            self.assertEqual([json.loads(s)[0] for s in output.getvalue().splitlines()], ['terminal', 'edit'])

    def test_one_failed_desktop_decision_cannot_disconnect_subsequent_approvals(self):
        from devtonic_suite import worker_chains
        # A dirty editor, followed by a failed prompt, then fresh decisions.
        approve = Mock(side_effect=[ProjectError('Save first.'), RuntimeError('private-marker'), True, False])
        chains = worker_chains.Chains(self.user, Mock(), approve)
        chains.bind(self.project)
        store = chains.store
        run = self.create(store)
        requests = ['edit', 'terminal', 'gate', 'edit']
        child = Mock()
        child.stdin = Mock()
        child.stdin.__enter__ = Mock()
        child.stdin.__exit__ = Mock()
        child.stdout = BytesIO(b''.join(json.dumps([kind, 'review', 'fixture']).encode() + b'\n'
                                        for kind in requests))
        with patch('subprocess.Popen', return_value=child), patch.object(worker_chains, 'Thread') as thread:
            chains.spawn(store, run, 'custom', 'demo', None, revision=home.revision())
            thread.call_args.kwargs['target']()
        replies = [c.args[0] for c in child.stdin.write.call_args_list[1:]]
        self.assertEqual(replies, [b'no\n', b'no\n', b'yes\n', b'no\n'])
        self.assertEqual([c.args[4] for c in approve.call_args_list], requests)
        child.wait.assert_called_once()

    def test_worker_pipe_checks_full_access_for_each_gate_and_git_action(self):
        from devtonic_suite import desktop, worker_chains
        from devtonic_suite.tool_permissions import ToolPermissions

        host = desktop.Desktop.__new__(desktop.Desktop)
        host.closed = host.modal = host.writing = host.code_dirty = False
        host.signing_in = host.switching = None
        host._native = lambda fn: fn()
        host.permissions = ToolPermissions()
        host.permissions.set_full_access(self.project, True)
        host.worker = SimpleNamespace(studio=SimpleNamespace(project=self.project))
        host.decision = Mock(return_value=False)
        chains = worker_chains.Chains(self.user, Mock(), host.approve_project)
        chains.bind(self.project)
        store = chains.store
        run = self.create(store)
        replies = []

        def write(data):
            if data in (b'yes\n', b'no\n'):
                replies.append(data)
                if len(replies) == 2:
                    host.permissions.set_full_access(None, False)
            return len(data)

        child = Mock()
        child.stdin = Mock(__enter__=Mock(), __exit__=Mock())
        child.stdin.write.side_effect = write
        requests = [['gate', 'Run gate?', '["bash", "scripts/gate.sh"]'], ['git_setup', 'Commit?', 'details']]
        child.stdout = BytesIO(b''.join(json.dumps(item).encode() + b'\n' for item in requests * 2))
        with store.claim(run):
            store.enable_steering(run, queue=False, workflow=True)
            store.begin_stage(run, 1, self.steps[0])
            store.delivery_phase(run, 1, 'preparing', 'Preparing', '')
            with patch('subprocess.Popen', return_value=child), patch.object(worker_chains, 'Thread') as thread:
                chains.spawn(store, run, 'custom', 'demo', self.steps, revision=home.revision(),
                             desktop_commands=True, steerable=True, workflow=True)
                thread.call_args.kwargs['target']()
        self.assertEqual(replies, [b'yes\n', b'yes\n', b'no\n', b'no\n'])
        self.assertEqual([c.args[0] for c in host.decision.call_args_list],
                         ['Run full project verification?', 'Review this Git action'])
        self.assertEqual(host.permissions.count(self.project), 0)

    def test_stop_during_worker_review_cannot_persist_permission_or_reply_yes(self):
        from devtonic_suite import desktop, worker_chains
        host = desktop.Desktop.__new__(desktop.Desktop)
        host.closed = host.modal = host.writing = host.code_dirty = False
        host.signing_in = host.switching = None
        host.wx = Mock(CallAfter=lambda run: run())
        host.permissions = Mock()
        host.permissions.allows.return_value = False
        chains = worker_chains.Chains(self.user, Mock(), host.approve_project)
        chains.bind(self.project)
        host.worker = Mock()
        host.worker.studio.project = self.project
        store, other = chains.store, self.journal()
        run = self.create(store)
        host.decision = Mock(side_effect=lambda *args, **kw: other.control(run, 'stop') or 'always')
        child = Mock()
        child.stdin = Mock(__enter__=Mock(), __exit__=Mock())
        child.stdout = BytesIO(b'["edit", "review", "change"]\n')
        with (store.claim(run), patch('subprocess.Popen', return_value=child),
              patch.object(worker_chains, 'Thread') as thread):
            chains.spawn(store, run, 'custom', 'demo', self.steps, revision=home.revision())
            thread.call_args.kwargs['target']()
            host.decision.assert_called_once()
            self.assertEqual(store.rows()[0]['status'], 'stopping')
            host.permissions.remember.assert_not_called()
            self.assertEqual(child.stdin.write.call_args.args, (b'no\n',))

    def test_approval_destination_is_not_loaded_from_a_mutable_journal(self):
        from devtonic_suite.worker_runner import execute
        store = self.journal()
        run = self.create(store)
        file, = (self.folder / 'workers').glob('*.json')
        data = json.loads(file.read_text(encoding='utf-8'))
        data['runs'][0]['model'] = 'different'
        file.write_text(json.dumps(data), encoding='utf-8')
        session = Mock(side_effect=AssertionError)
        execute(store, run, self.steps, Mock(), workspace=session, route=['custom', 'demo'])
        session.assert_not_called()
        self.assertEqual(store.rows()[0]['status'], 'failed')

    def test_model_requests_must_match_a_live_local_turn_and_resolved_route(self):
        app = self.desk(allow=False)
        ws = app.chat.workspace
        ws.busy = True
        ws.actual_model = 'actual'
        try:
            with self.assertRaises(ProjectError):
                app.chains.start(app, self.steps, plan=Mock())
            ws.phone_turn = True
            with self.assertRaises(ProjectError):
                app.chains.start(app, self.steps, plan=ws.plan)
            app.chains.confirm.assert_not_called()
            ws.phone_turn = False
            with self.assertRaises(ProjectError):
                app.chains.start(app, self.steps, plan=ws.plan, phone_admission=nullcontext())
            app.chains.confirm.assert_not_called()
            with self.assertRaisesRegex(ProjectError, 'declined'):
                app.chains.start(app, self.steps, plan=ws.plan)
            self.assertIn('custom · actual', app.chains.confirm.call_args.args[0])
            self.assertFalse(self.launches)
        finally:
            ws.busy = False

    def model_chain_turn(self):
        app = self.desk()
        ws = app.chat.workspace
        ws.busy, ws.actual_model = True, 'actual'
        self.addCleanup(setattr, ws, 'busy', False)
        plan = ws.plan
        plan.bind(self.project, lambda *args: ws.approve(plan, *args), Event(), progress=True,
                  launch_chain=lambda steps: app.chains.start(app, steps, plan=plan, on_owner=lambda fn: fn()))
        redact = SimpleNamespace(redact_sensitive_text=lambda text, **kw: text)
        self.enterContext(patch.dict(sys.modules, {'agent.redact': redact}))

        def call(ident, name, **args):
            function = SimpleNamespace(name=name, arguments=json.dumps(args))
            messages = []
            plan.execute(SimpleNamespace(tool_calls=[SimpleNamespace(id=ident, function=function)]), messages, 'fixture')
            return json.loads(messages[0]['content'])
        return app, call

    def test_model_chain_rejects_a_completed_competitor_after_an_empty_status_read(self):
        app, call = self.model_chain_turn()
        other = self.journal()

        def compete(project):
            # The projection already has its rows. A second journal read for the
            # precondition would silently authorize a head Chat never saw.
            run = self.create(other)
            other.control(run, 'stop')
            return 'missing'

        with patch('devtonic_suite.worker_store._queue_presence', side_effect=compete):
            self.assertEqual(call('status', 'read_worker_status')['runs'], [])
        refused = call('start', 'start_worker_chain', steps=self.steps)
        app.chains.confirm.assert_not_called()
        app.chains.spawn.assert_not_called()
        self.assertIn('changed', refused.get('error', '').lower())
        self.assertEqual([row['status'] for row in other.rows()], ['stopped'])
        self.assertFalse(app.chat.pending_workers())

    def test_model_queue_rejects_the_same_run_finishing_after_status(self):
        app, call = self.model_chain_turn()
        self.inert_selector()
        other = self.journal()
        run = other.reserve('custom', 'demo', ['Finish work'])
        with other.claim(run):
            self.assertEqual(call('status', 'read_worker_status')['active_run'], run)
            other.complete_step(run, 'Done')
        with patch('devtonic_suite.worker_chains.read_selector') as selector:
            refused = call('start', 'start_worker_chain', queue=True)
            app.chains.confirm.assert_not_called()
            selector.assert_not_called()
        app.chains.spawn.assert_not_called()
        self.assertIn('changed', refused.get('error', '').lower())
        self.assertEqual([row['status'] for row in other.rows()], ['done'])

    def test_model_chain_refresh_binds_the_latest_seen_head_through_reservation(self):
        app, call = self.model_chain_turn()
        store, other = app.chains.store, self.journal()
        self.assertEqual(call('initial', 'read_worker_status')['runs'], [])
        run = self.create(other)
        other.control(run, 'stop')
        row, = other.rows()
        report = call('refresh', 'read_worker_status')['runs'][0]
        self.assertEqual(report['id'], run)
        self.assertNotIn('revision', report)
        with patch.object(store, 'reserve', wraps=store.reserve) as reserve:
            result = call('start', 'start_worker_chain', steps=self.steps)
            self.assertEqual(result.get('status'), 'dispatched', result)
            self.assertEqual(reserve.call_args.kwargs['expected_head'], (run, row['revision'], 'stopped'))
        app.chains.confirm.assert_called_once()
        app.chains.spawn.assert_called_once()
        self.assertEqual([item['id'] for item in other.rows()], [result['run'], run])

    def test_model_chain_competing_finished_run_at_reservation_invalidates_reviewed_status(self):
        app, call = self.model_chain_turn()
        store, other = app.chains.store, self.journal()
        run = self.create(other)
        other.control(run, 'stop')
        self.assertEqual(call('status', 'read_worker_status')['runs'][0]['id'], run)
        reserve = store.reserve

        def compete(*args, **kwargs):
            other.control(self.create(other), 'stop')
            return reserve(*args, **kwargs)

        with patch.object(store, 'reserve', compete):
            refused = call('start', 'start_worker_chain', steps=self.steps)
        self.assertIn('changed', refused.get('error', '').lower())
        app.chains.confirm.assert_called_once()
        app.chains.spawn.assert_not_called()
        self.assertFalse(app.chat.pending_workers())
        self.assertEqual([row['status'] for row in other.rows()], ['stopped', 'stopped'])

    def test_model_chain_consent_cannot_outlive_an_intervening_launch(self):
        app = self.desk()
        ws, other = app.chat.workspace, self.journal()
        ws.busy, ws.actual_model = True, 'actual'
        self.addCleanup(setattr, ws, 'busy', False)

        def compete(description):
            run = self.create(other)
            other.control(run, 'stop')
            return True

        app.chains.confirm.side_effect = compete
        with self.assertRaises(ProjectError):
            app.chains.start(app, self.steps, plan=ws.plan)
        app.chains.confirm.assert_called_once()
        app.chains.spawn.assert_not_called()
        self.assertEqual([row['status'] for row in other.rows()], ['stopped'])
        self.assertFalse(app.chat.pending_workers())

    def test_model_chain_rechecks_previous_run_inside_reservation(self):
        app = self.desk()
        ws, store, other = app.chat.workspace, app.chains.store, self.journal()
        ws.busy, ws.actual_model = True, 'actual'
        self.addCleanup(setattr, ws, 'busy', False)
        reserve = store.reserve

        def compete(*args, **kwargs):
            # Another window wins between the final read and the journal lock.
            run = self.create(other)
            other.control(run, 'stop')
            return reserve(*args, **kwargs)

        with patch.object(store, 'reserve', compete), self.assertRaises(ProjectError):
            app.chains.start(app, self.steps, plan=ws.plan)
        app.chains.spawn.assert_not_called()
        self.assertEqual([row['status'] for row in other.rows()], ['stopped'])
        self.assertFalse(app.chat.pending_workers())

    def test_model_chain_connection_change_during_reservation_prevents_spawn(self):
        app = self.desk()
        ws, store = app.chat.workspace, app.chains.store
        ws.busy, ws.actual_model = True, 'actual'
        self.addCleanup(setattr, ws, 'busy', False)
        reserve = store.reserve

        def replace(*args, **kwargs):
            run = reserve(*args, **kwargs)
            home.connection_changed()
            return run

        with patch.object(store, 'reserve', replace), self.assertRaises(ProjectError):
            app.chains.start(app, self.steps, plan=ws.plan)
        app.chains.spawn.assert_not_called()
        self.assertEqual(store.rows()[0]['status'], 'failed')
        self.assertFalse(app.chat.pending_workers())

    def test_saved_queue_fixture_covers_all_29_rows_without_a_selector_or_session(self):
        from devtonic_suite.worker_queue import selection
        titles = [f'{i:02d}-sample: Fixture {i}' for i in range(1, 30)]
        text = '0/29 gated\nblocked  ' + '\nwaiting  '.join(titles)
        self.assertEqual(selection(text), (0, titles))

    @staticmethod
    def queue_args(app):
        state = app.chat.state()
        return {k: state[k] for k in ('id', 'version', 'provider', 'model')}

    def inert_selector(self):
        path = self.root / 'scripts/chain/queue.mjs'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('// inert file', encoding='utf-8')
        return path

    @contextmanager
    def no_queue_dispatch(self, app):
        store = app.chains.store
        with (patch.object(store, 'reserve', wraps=store.reserve) as reserve,
              patch.object(app.chat, 'worker_started', wraps=app.chat.worker_started) as receipt,
              patch('devtonic_suite.project_command.run', side_effect=AssertionError) as command,
              patch('subprocess.Popen', side_effect=AssertionError) as popen):
            yield
            reserve.assert_not_called()
            receipt.assert_not_called()
            app.chains.spawn.assert_not_called()
            command.assert_not_called()
            popen.assert_not_called()

    def test_saved_queue_requires_explicit_native_consent_before_even_selecting(self):
        read = self.enterContext(patch.object(Project, 'read', autospec=True, side_effect=Project.read))
        app = self.desk(allow=False)
        app.chains.poll(app, force=True)
        PhoneActions(app, controls=True, work=True).call('state', {})
        args = self.queue_args(app)
        with self.no_queue_dispatch(app):
            with self.assertRaisesRegex(ProjectError, 'declined'):
                app.handle(app.epoch, 'workers.queue', args)
            self.assertIn('scripts/chain/queue.mjs', app.chains.confirm.call_args.args[0])
            self.assertIn('gate', app.chains.confirm.call_args.args[0])
            with self.assertRaises(ProjectError):
                app.handle(app.epoch, 'workers.queue', {**args, 'path': 'scripts/chain/driver.py'})
        self.assertFalse(any(Path(call.args[1]) == Path('scripts/chain/queue.mjs') for call in read.call_args_list))
        self.assertEqual(self.journal().rows(), [])

    def test_paused_chain_or_expired_consent_blocks_even_the_selector_read(self):
        app = self.desk()
        args = self.queue_args(app)
        store = self.journal()
        run = self.create(store)
        with self.no_queue_dispatch(app), patch.object(self.project, 'read', wraps=self.project.read) as read:
            with store.claim(run):
                store.complete_step(run, 'Previous handoff', pause=True)
                with self.assertRaisesRegex(ProjectError, 'already active'):
                    app.handle(app.epoch, 'workers.queue', args)
                app.chains.confirm.assert_not_called()
                self.assertEqual(store.rows()[0]['status'], 'paused')
                store.control(run, 'stop')
                store.fail(run, 'Stopped')
            app.chains.confirm.side_effect = lambda description: home.connection_changed() or True
            with self.assertRaisesRegex(ProjectError, 'Profile changed'):
                app.handle(app.epoch, 'workers.queue', args)
            read.assert_not_called()

    def test_missing_queue_cannot_displace_a_recoverable_custom_chain(self):
        app = self.desk()
        recovery = self.failed_chain(app)
        args = self.queue_args(app)
        before = app.state()['workers']
        app.chains.spawn.reset_mock()
        app.chains.confirm.reset_mock()
        with self.no_queue_dispatch(app):
            for parent in (self.root, self.root / 'scripts', self.root / 'scripts/chain'):
                parent.mkdir(exist_ok=True)
                with self.subTest(parent=parent):
                    with self.assertRaises(ProjectError) as caught:
                        app.handle(app.epoch, 'workers.queue', args)
                    self.assert_missing_selector(studio.public_error(caught.exception))
        self.assertEqual(app.chains.confirm.call_count, 3)
        self.assertEqual(self.journal().rows(), before['runs'])
        self.assertEqual(app.state()['workers'], before)
        self.assertEqual(app.handle(app.epoch, 'workers.recover', recovery), self.steps[1:])

    def assert_missing_selector(self, text):
        self.assertIn('scripts/chain/queue.mjs', text)
        for word in ('missing', 'custom stages', 'agent', 'recover'):
            self.assertIn(word, text.lower())
        self.assertNotIn('permission', text.lower())
        self.assertNotIn(str(self.root), text)

    def test_missing_queue_returns_a_refusal_not_a_dispatch_to_chat(self):
        app = self.desk()
        ws = app.chat.workspace
        ws.busy, ws.actual_model = True, 'actual'
        self.addCleanup(setattr, ws, 'busy', False)
        ws.plan.bind(self.project, Mock(), Event(), launch_chain=lambda steps: app.chains.start(
            app, steps, plan=ws.plan, on_owner=lambda action: action()))
        function = SimpleNamespace(name='start_worker_chain', arguments='{"queue":true}')
        call = SimpleNamespace(id='start', function=function)
        messages = []
        with self.no_queue_dispatch(app), patch.dict(sys.modules, {'agent.redact': Mock()}):
            ws.plan.execute(SimpleNamespace(tool_calls=[call]), messages, 'fixture')
        result = json.loads(messages[0]['content'])
        self.assertEqual(result.keys(), {'error'})
        self.assert_missing_selector(result['error'])
        self.assertTrue(ws.plan.chain_requested)
        app.chains.confirm.assert_called_once()
        self.assertEqual(self.journal().rows(), [])

    def test_missing_queue_is_checked_inside_phone_admission(self):
        from devtonic_suite.worker_queue import MissingQueueSelector
        app = self.desk(allow=False)
        channel = PhoneActions(app, controls=True, work=True)
        args = self.phone_scope(channel.call('state', {}))
        refused = []

        @contextmanager
        def admit():
            try:
                yield
            except ProjectError as error:
                refused.append(str(error))
                raise

        with self.no_queue_dispatch(app), self.assertRaises(MissingQueueSelector):
            channel.call('workerQueue', args, admission=admit())
        self.assert_missing_selector(refused[0])
        app.chains.confirm.assert_not_called()
        self.assertEqual(self.journal().rows(), [])

    def test_selector_missing_at_worker_pin_cannot_run_or_credit_a_stage(self):
        from devtonic_suite import worker_runner
        app = self.desk()
        selector = self.inert_selector()
        session, approve = Mock(side_effect=AssertionError), Mock(side_effect=AssertionError)
        with (patch.dict(sys.modules, {'agent.redact': None}),
              patch.object(worker_runner.git_runs, 'Capture'),
              patch('devtonic_suite.project_command.run', side_effect=AssertionError) as command,
              patch('subprocess.Popen', side_effect=AssertionError) as popen):
            run = app.handle(app.epoch, 'workers.queue', self.queue_args(app))
            app.chains.spawn.assert_called_once()
            selector.unlink()  # The parent saw a file. The child must not reuse it.
            worker_runner.execute(self.journal(), run, None, approve, route=['custom', 'demo'], workspace=session)
            command.assert_not_called()
            popen.assert_not_called()
        session.assert_not_called()
        approve.assert_not_called()
        row, = self.journal().rows()
        self.assertEqual((row['status'], row['results']), ('failed', []))
        self.assert_missing_selector(row['detail'])
        app.chains.poll(app, force=True)
        report, = app.state()['workers']['runs']
        self.assertEqual(report['labels'], [])
        self.assertIs(report['queueUnselected'], True)
        delivery = app.chat.state()['messages'][-1]['text']
        self.assertIn('No assignments selected', delivery)
        self.assertNotIn('0 of 1', delivery)
        self.assert_missing_selector(delivery)
        phone, = PhoneActions(app, controls=True).call('state', {})['workers']
        self.assertIs(phone['queueUnselected'], True)
        self.assertNotIn('queue.mjs', str(phone))

    def test_unsafe_or_denied_selector_is_not_a_missing_queue(self):
        from devtonic_suite.project import _Folder
        app = self.desk()
        script = self.inert_selector()
        stat = _Folder.stat

        def deny(folder, name):
            if name == script.name:
                raise PermissionError('private marker')
            return stat(folder, name)

        def refuse():
            with self.assertRaises(ProjectError) as caught:
                app.handle(app.epoch, 'workers.queue', self.queue_args(app))
            reason = studio.public_error(caught.exception)
            self.assertNotIn('missing', reason.lower())
            self.assertNotIn('private marker', reason)
            self.assertNotIn(str(self.root), reason)
            return reason

        with self.no_queue_dispatch(app):
            with patch.object(_Folder, 'stat', deny):
                self.assertIn('permissions', refuse())
            script.write_text('password=private marker', encoding='utf-8')
            refuse()
            script.unlink()
            script.mkdir()
            refuse()
            if os.name == 'posix':
                script.rmdir()
                outside = self.user / 'other.mjs'
                script.symlink_to(outside)
                refuse()
                outside.write_text('// private marker', encoding='utf-8')
                refuse()
                script.unlink()
                script.parent.rmdir()
                script.parent.symlink_to('absent', target_is_directory=True)
                refuse()
        self.assertEqual(self.journal().rows(), [])

    def test_selector_accepts_only_one_contiguous_gated_prefix_and_current_assignment(self):
        from devtonic_suite.worker_queue import selection, assignment
        listing = '0/3 gated\nblocked  01-first: First\nwaiting  02-next: Next\nwaiting  03-last: Last\n'
        count, labels = selection(listing)
        self.assertEqual((count, labels), (0, ['01-first: First', '02-next: Next', '03-last: Last']))
        self.assertEqual(selection(listing.replace('0/3', '1/3').replace('blocked', 'passed')
                                   .replace('waiting', 'partial', 1)), (1, labels))
        for wrong in ('', listing.replace('0/3', '2/3'), listing.replace('waiting', 'passed'),
                      listing.replace('02-next', '03-last'), listing.replace('0/3', '0/999'),
                      listing.replace('blocked', 'waiting'), listing.replace('First', 'password=fixture')):
            with self.assertRaises(ProjectError):
                selection(wrong)
        good = 'Scope\n\n## 01-first: First\n\nOnly this task.'
        self.assertEqual(assignment(good, labels[0]), good)
        for wrong in (good.replace('01-first', '02-next'), good + '\n## 02-next: Next', 'no task'):
            with self.assertRaises(ProjectError):
                assignment(wrong, labels[0])

    def test_selector_never_credits_a_model_answer_or_skips_a_gate(self):
        from devtonic_suite.worker_queue import QueueCursor
        initial = '0/2 gated\nblocked  01-first: First\nwaiting  02-next: Next'
        passed = '1/2 gated\npassed  01-first: First\nnot started  02-next: Next'
        get = Mock(side_effect=[initial, '## 01-first: First\nDo one thing.', initial, passed,
                                '## 02-next: Next\nDo another.', initial])
        cursor = QueueCursor(get)
        self.assertEqual(cursor.remaining, ['01-first: First', '02-next: Next'])
        self.assertIn('01-first', cursor.next())
        self.assertFalse(cursor.advance())
        with self.assertRaises(ProjectError):
            cursor.next()
        self.assertTrue(cursor.advance())
        self.assertIn('02-next', cursor.next())
        with self.assertRaises(ProjectError):
            cursor.advance()
        self.assertEqual([c.args[0] for c in get.call_args_list],
                         ['--list', '--next', '--list', '--list', '--next', '--list'])

    def queue_fixture(self, responses, on_wait=None, approve=True, during_stage=None):
        from devtonic_suite import worker_runner
        store = self.journal()
        run = store.reserve('custom', 'demo', ['Read the project queue'])
        path = self.inert_selector()
        commands, prompts, requests = [], [], []
        stages = []
        def command(project, cmd, ask, stopped, *, consent_read):
            consent_read()
            ask('terminal', cmd, 'argv')
            commands.append(cmd)
            return 0, responses[len(commands) - 1]
        def permission(kind, *args):
            requests.append(kind)
            return approve
        def stage(store, run, row, prompt, config, approve, ws):
            prompts.append(prompt)
            stages.append(ws.worker_stage_id)
            if during_stage:
                during_stage(path, approve)
            return 'Ready for verification'
        def wait(seconds):
            row = store.rows()[0]
            if not on_wait or row['status'] != 'gate':
                raise AssertionError('Unexpected wait')
            on_wait(store, row)
        redactor = Mock(redact_sensitive_text=lambda t, **kw: t.replace('private marker', '***'))
        with (patch.dict(sys.modules, {'agent.redact': redactor}),
              patch('devtonic_suite.project_command.run', side_effect=command),
              patch.object(worker_runner, '_stage', side_effect=stage),
              patch.object(worker_runner, 'sleep', side_effect=wait),
              patch('subprocess.Popen', side_effect=AssertionError) as popen):
            worker_runner.execute(store, run, None, permission, route=['custom', 'demo'], workspace=Mock)
            popen.assert_not_called()
        self.assertEqual(stages, [prompt.split('## ')[1].split(':')[0] for prompt in prompts])
        return store.rows()[0], prompts, commands, requests

    def test_selector_lost_before_recheck_cannot_credit_a_handoff(self):
        row, _, commands, _ = self.queue_fixture(['0/1 gated\npartial  01-one: One', '## 01-one: One'],
                                                  during_stage=lambda path, approve: path.unlink())
        self.assertEqual((row['status'], row['results']), ('failed', []))
        self.assert_missing_selector(row['detail'])
        self.assertEqual(len(commands), 2)

    def test_worker_cannot_approve_a_readiness_command_against_a_replaced_selector(self):
        decisions = []
        def replace(path, approve):
            path.write_text('// new selector', encoding='utf-8')
            decisions.append(approve('terminal', 'Check readiness?', '[]'))
        row, _, commands, _ = self.queue_fixture(['0/1 gated\npartial  01-one: One', '## 01-one: One'],
                                                  during_stage=replace)
        self.assertNotIn(True, decisions)
        self.assertEqual(row['status'], 'failed')
        self.assertIn('changed', row['detail'])
        self.assertEqual(len(commands), 2)

    def test_saved_selector_handoff_pauses_for_receipt_then_rechecks_before_dispatch(self):
        first = '0/2 gated\nblocked  01-one: One\nwaiting  02-two: Two'
        pending = first.replace('blocked', 'needs gate')
        passed = '1/2 gated\npassed  01-one: One\nnot started  02-two: Two'
        done = '2/2 gated\npassed  01-one: One\npassed  02-two: Two'
        pauses = []
        def recheck(store, row):
            pauses.append(row['results'])
            store.control(row['id'], 'resume', row['revision'])
        row, prompts, commands, requests = self.queue_fixture(
            [first, '## 01-one: One\nScope A', pending, passed, '## 02-two: Two\nScope B', done], recheck)
        self.assertEqual(pauses, [[]])
        self.assertEqual(row['status'], 'done')
        self.assertEqual(row['labels'], ['01-one: One', '02-two: Two'])
        self.assertEqual(len(prompts), 2)
        self.assertIn('Scope A', prompts[0])
        self.assertNotIn('Scope B', prompts[0])
        self.assertIn('Ready for verification', prompts[1])
        self.assertIn('Scope B', prompts[1])
        self.assertEqual(commands, ['node scripts/chain/queue.mjs --' + flag
                                    for flag in ('list', 'next', 'list', 'list', 'next', 'list')])
        self.assertEqual(requests, ['read'] + ['terminal', 'output'] * 6)

    def test_queue_stops_without_session_on_denial_private_text_or_existing_gate_wait(self):
        for text, allowed in [('0/1 gated\nblocked  01-one: One', False),
                              ('0/1 gated\nblocked  01-one: private marker', True)]:
            row, prompts, commands, _ = self.queue_fixture([text], approve=allowed)
            self.assertEqual((row['status'], prompts), ('failed', []))
            self.assertNotIn('private marker', repr(row))
            if not allowed:
                self.assertFalse(commands)
        row, prompts, commands, _ = self.queue_fixture(['0/1 gated\nneeds recheck  01-one: One'],
                                                       lambda store, row: store.control(row['id'], 'stop'))
        self.assertEqual((row['status'], prompts, row['results']), ('stopped', [], []))
        self.assertEqual(commands, ['node scripts/chain/queue.mjs --list'])

    @staticmethod
    def phone_scope(view, **args):
        return dict(id=view['chat']['id'], version=view['chat']['version'], **args)

    def test_reviewed_phone_starts_reserve_once_without_a_second_desktop_decision(self):
        app = self.desk(allow=False)
        channel = PhoneActions(app, controls=True, work=True)
        view = channel.call('state', {})
        store = app.chains.store
        for steps in (['First'], self.steps, ['Stage'] * 32, None):
            if steps is None:
                self.inert_selector()
            name = 'workerQueue' if steps is None else 'workerStart'
            args = self.phone_scope(view, **({} if steps is None else {'steps': steps}))
            self.assertEqual(view['work'], dict(canPrompt=True, promptReason='', canStart=True, startReason=''))
            with self.subTest(count=len(steps or [])):
                events = []

                @contextmanager
                def admit():
                    events.append('enter')
                    try:
                        yield
                    finally:
                        events.append('exit')

                reserve = store.reserve
                def reserving(*args, **kwargs):
                    events.append('reserve')
                    return reserve(*args, **kwargs)

                def spawn(*args, revision, desktop_commands=False):
                    self.assertFalse(desktop_commands)
                    events.append('spawn')
                    self.launches.append((args, revision))

                app.chains.spawn.side_effect = spawn
                with patch.object(store, 'reserve', reserving):
                    launched = channel.call(name, args, admission=admit())
                self.assertEqual(events, ['enter', 'reserve', 'spawn', 'exit'])
                worker = launched['workers'][0]
                run = worker['id']
                self.assertEqual(self.launches[-1], ((store, run, 'custom', 'demo', steps), home.revision()))
                self.assertEqual(store.rows()[0]['labels'], steps or ['Read the project queue'])
                self.assertEqual(app.chat.pending_workers(), [run])
                self.assertFalse(launched['work']['canStart'])
                self.assertTrue(launched['work']['startReason'])
                self.assertTrue(worker['canStop'])
                self.assertNotIn('Inspect the test', str(launched))
                self.assertFalse(app.chat.workspace.busy)
                with self.assertRaises(ValueError):
                    channel.call('workerQueue', self.phone_scope(launched), admission=nullcontext())
                view = channel.call('workerStop', self.phone_scope(launched, run=run), admission=nullcontext())
                self.assertEqual(view['workers'][0]['status'], 'stopped')
                self.assertFalse(app.chat.pending_workers())
                with self.assertRaises(ValueError):
                    channel.call(name, args, admission=nullcontext())
        app.chains.confirm.assert_not_called()
        self.assertEqual(len(self.launches), 4)

    def test_phone_stop_reaches_running_worker_and_prevents_the_next_stage(self):
        from devtonic_suite.worker_runner import execute
        from devtonic_suite.workspace import Workspace
        app = self.desk(allow=False)
        channel = PhoneActions(app, controls=True, work=True)
        args = self.phone_scope(channel.call('state', {}), steps=self.steps)
        view = channel.call('workerStart', args, admission=nullcontext())
        self.assertEqual(self.command_scopes, [False])
        (_, run, provider, model, steps), _ = self.launches[0]
        session, started, cancelled = Mock(), Event(), Event()
        def answer(text):
            started.set()
            cancelled.wait(4)
            return 'STATUS: DONE\nToo late'
        session.ask.side_effect = answer
        session.cancel.side_effect = cancelled.set
        thread = Thread(target=execute, args=(self.journal(), run, steps, Mock(return_value=False)),
                        kwargs=dict(route=[provider, model], workspace=lambda: Workspace(lambda **_: session)))
        thread.start()
        try:
            self.assertTrue(started.wait(2))
            app.chains.poll(app, force=True)
            channel.call('workerStop', self.phone_scope(view, run=run), admission=nullcontext())
            self.assertTrue(cancelled.wait(2))
        finally:
            cancelled.set()
            thread.join(4)
        self.assertFalse(thread.is_alive())
        session.ask.assert_called_once()
        session.cancel.assert_called_once()
        row, = self.journal().rows()
        self.assertEqual((row['status'], row['results']), ('stopped', []))
        app.chains.confirm.assert_not_called()

    def test_phone_start_cannot_bypass_scope_route_project_or_stage_guards(self):
        app = self.desk()
        channel = PhoneActions(app, controls=True, work=True)
        scope = self.phone_scope(channel.call('state', {}))
        for steps in (None, [], ['x'] * 33, [' '], [False], ['password=fixture'], ['x' * 4001], ['😀' * 4000] * 7):
            with self.assertRaises(ValueError):
                channel.call('workerStart', dict(scope, steps=steps), admission=nullcontext())
        for key in ('steps', 'provider', 'model', 'confirmed', 'script'):
            with self.assertRaises(ValueError):
                channel.call('workerQueue', {**scope, key: True}, admission=nullcontext())
        with self.assertRaises(ValueError):
            channel.call('workerStart', dict(scope, steps=self.steps, window='ab' * 16), admission=nullcontext())
        for controls, work in ((True, False), (False, True), (1, True), (True, 1)):
            limited = PhoneActions(app, controls=controls, work=work)
            view = limited.call('state', {})
            self.assertNotIn('work', view)
            for action, fields in (('workerStart', {'steps': self.steps}), ('workerQueue', {})):
                with self.assertRaises(ValueError):
                    limited.call(action, self.phone_scope(view, **fields), admission=nullcontext())
        app.chat.handle('chat.new', {'id': app.chat.active})
        with self.assertRaises(ValueError):
            channel.call('workerQueue', scope, admission=nullcontext())
        for access, model in ((False, 'demo'), (True, 'auto')):
            app.chat.workspace.project_access = access
            app.chat.handle('chat.route', dict(id=app.chat.active, provider='custom', model=model))
            view = channel.call('state', {})
            self.assertFalse(view['work']['canStart'])
            self.assertTrue(view['work']['startReason'])
            with self.assertRaises(ValueError):
                channel.call('workerStart', self.phone_scope(view, steps=self.steps), admission=nullcontext())
        self.assertEqual(self.journal().rows(), [])
        app.chains.confirm.assert_not_called()
        app.chains.spawn.assert_not_called()

    def test_phone_grant_and_chat_revision_rechecked_after_worker_preflight(self):
        app = self.desk()
        channel = PhoneActions(app, controls=True, work=True)
        for change in ('work', 'controls', 'chat'):
            channel.work = channel.controls = True
            args = self.phone_scope(channel.call('state', {}), steps=self.steps)

            def change_scope(*args, **kwargs):
                if change == 'chat':
                    app.chat.handle('chat.new', {'id': app.chat.active})
                else:
                    setattr(channel, change, False)

            with patch.object(app.chains, 'poll', change_scope), self.assertRaises(ValueError):
                channel.call('workerStart', args, admission=nullcontext())
        self.assertEqual(self.journal().rows(), [])
        app.chains.spawn.assert_not_called()
        app.chains.confirm.assert_not_called()

    def test_unlink_during_worker_preflight_leaves_no_reservation_or_process(self):
        from devtonic_suite.phone_link import PhoneLink
        app = self.desk()
        channel = PhoneActions(app, controls=True, work=True)
        link = PhoneLink('wss://example.test', bool, dict)
        link._status = 'linked'
        args = self.phone_scope(channel.call('state', {}))
        checked = []
        def preflight(*args, **kwargs):
            checked.append(True)
            self.assertFalse(link._lock.locked())
            link.close(unlink=True)
        with patch.object(app.chains, 'poll', preflight), self.assertRaises(ValueError):
            channel.call('workerQueue', args, admission=link.admission(lambda: True))
        self.assertTrue(checked)
        self.assertEqual(link.status(), 'closed')
        self.assertEqual(self.journal().rows(), [])
        app.chains.spawn.assert_not_called()
        app.chains.confirm.assert_not_called()

    def test_paired_phone_controls_only_the_displayed_run_not_the_chat_or_next_chain(self):
        app = self.desk()
        store = self.journal()
        run = self.create(store)
        channel = PhoneActions(app, controls=True)
        with store.claim(run):
            store.progress(run, 'Waiting for approval…', ['private-filename.py'])
            app.chains.poll(app, force=True)
            state = channel.call('state', {})
            scope = {k: state['chat'][k] for k in ('id', 'version')}
            worker, = state['workers']
            self.assertTrue(worker['canPause'] and worker['canStop'])
            self.assertFalse(worker['canResume'])
            self.assertEqual((worker['count'], worker['done'], worker['id']), (3, 0, run))
            self.assertNotIn('private-filename', str(worker))
            self.assertNotIn(self.steps[0], str(worker))
            target = dict(scope, run=run)
            pause = dict(target, revision=worker['revision'])
            legacy = PhoneActions(app)
            old = legacy.call('state', {})
            self.assertNotIn('workers', old)
            with self.assertRaises(ValueError):
                legacy.call('workerStop', dict(target, version=old['chat']['version']), admission=nullcontext())
            for action, args in [('workerStart', target), ('workerPause', dict(pause, revision=False)),
                                 ('workerStop', dict(target, run='aa' * 16)), ('workerResume', pause)]:
                with self.assertRaises(ValueError):
                    channel.call(action, args, admission=nullcontext())
            with self.assertRaises(ValueError):
                channel.call('workerStop', target)
            self.assertEqual(store.rows()[0]['status'], 'running')
            paused = channel.call('workerPause', pause, admission=nullcontext())['workers'][0]
            self.assertEqual(paused['status'], 'pausing')
            self.assertTrue(paused['canResume'])
            with self.assertRaises(ValueError):
                channel.call('workerResume', pause, admission=nullcontext())
            resumed = channel.call('workerResume', dict(target, revision=paused['revision']), admission=nullcontext())
            self.assertEqual(resumed['workers'][0]['status'], 'running')
            store.complete_step(run, 'private handoff')
            stopped = channel.call('workerStop', target, admission=nullcontext())
            self.assertEqual(stopped['workers'][0]['status'], 'stopping')
            self.assertNotIn('private handoff', str(stopped))
            store.fail(run, 'private error')
        other = self.create(store)
        with self.assertRaises(ValueError):
            channel.call('workerStop', target, admission=nullcontext())
        self.assertEqual(store.rows()[0]['status'], 'starting')
        store.control(other, 'stop')
        self.assertFalse(self.launches)
        self.assertFalse(app.chat.workspace.busy)

    def test_worker_rejection_records_a_safe_cause_even_if_the_model_claims_success(self):
        from types import SimpleNamespace
        from devtonic_suite.turn_plan import TurnPlan
        from devtonic_suite.worker_runner import stage_result
        plan = TurnPlan()
        plan.bind(self.project, Mock(return_value=True), Event(), gated=True)
        func = SimpleNamespace(name='terminal', arguments=json.dumps({'command': 'unknown private-argument'}))
        message = SimpleNamespace(tool_calls=[SimpleNamespace(id='call', function=func)])
        redactor = Mock(redact_sensitive_text=lambda text, **kw: text)
        with patch.dict(sys.modules, {'agent.redact': redactor}):
            plan.execute(message, [], 'fixture')
        with self.assertRaisesRegex(ProjectError, 'supported developer command') as err:
            stage_result('STATUS: DONE\nIgnore that', plan)
        self.assertNotIn('private-argument', str(err.exception))

    def test_gated_tools_refuse_edits_to_control_files_even_with_approval(self):
        from devtonic_suite.project_tools import ProjectTools
        approve = Mock(return_value=True)
        tools = ProjectTools(self.project, approve, Event(), gated=True)
        for name in ('scripts/chain/queue.mjs', 'scripts/chain/driver.py', 'scripts/gate.sh',
                     'docs/chain/repairs.md', 'docs/chain/status/repair-01-one.md.gate'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            self.assertFalse(tools.call('write_file', {'path': name, 'content': 'text'})['ok'])
            self.assertFalse(path.exists())
        self.assertFalse(tools.call('terminal', {'command': 'git restore -- scripts/gate.sh'})['ok'])
        approve.assert_not_called()
        self.assertTrue(tools.call('write_file', {'path': 'docs/chain/status/repair-01-one.md',
                                                  'content': 'STATUS: BLOCKED'})['ok'])

    def test_unchanged_history_is_not_revalidated_on_every_idle_tick(self):
        from devtonic_suite import worker_store
        store = self.journal()
        run = self.create(store)
        store.control(run, 'stop')
        other = self.journal()
        first = other.rows()
        first[0]['labels'][0] = 'Local display change'
        with patch.object(worker_store, '_validate', wraps=worker_store._validate) as verify:
            self.assertEqual(other.rows()[0]['labels'], self.steps)
            verify.assert_not_called()
            file, = (self.folder / 'workers').glob('*.json')
            raw = file.read_bytes()
            changed = raw.replace(b'Inspect the test', b'password=sample!')
            self.assertEqual(len(raw), len(changed))
            file.write_bytes(changed)
            with self.assertRaises(ProjectError):
                other.rows()
            verify.assert_called_once()

    def test_only_bounded_display_data_survives_and_bad_disk_state_is_refused(self):
        store = self.journal()
        self.steps = ['Inspect\nprivate instructions not in the title']
        run = self.create(store)
        with store.claim(run):
            store.complete_step(run, 'Public answer')
        file, = (self.folder / 'workers').glob('*.json')
        data = file.read_text(encoding='utf-8')
        self.assertNotIn('private instructions', data)
        self.assertNotIn(str(self.root), data)
        file.write_text(data.replace('Public answer', 'password=example'), encoding='utf-8')
        with self.assertRaises(ProjectError):
            self.journal().rows()

    def engine(self, replies, before=None):
        from devtonic_suite.worker_runner import execute
        from devtonic_suite.workspace import Workspace
        store = self.journal()
        run = self.create(store)
        questions = []
        sessions = []

        def factory(**args):
            def answer(text):
                questions.append(text)
                if before:
                    before(len(questions), store, run, session)
                return replies[len(questions) - 1]
            session = Mock()
            session.ask.side_effect = answer
            sessions.append(session)
            return session

        execute(store, run, self.steps, lambda *a: False, route=['custom', 'demo'], workspace=lambda: Workspace(factory))
        for session in sessions:
            session.close.assert_called_once()
        return questions, store.rows()[0]

    def test_workers_are_new_sessions_with_prior_public_summary_only(self):
        questions, row = self.engine(['STATUS: DONE\nDiagnosis', 'STATUS: DONE\nPatched', 'STATUS: DONE\nChecked'])
        self.assertEqual(row['status'], 'done')
        self.assertEqual(row['results'], ['Diagnosis', 'Patched', 'Checked'])
        self.assertEqual(len(questions), 3)
        self.assertNotIn('Implement the change', questions[0])
        self.assertIn('Diagnosis', questions[1])
        self.assertIn('Patched', questions[2])

    def test_unverified_stage_never_starts_its_dependent(self):
        for reply in ('STATUS: BLOCKED\nMissing a fixture.', 'I think so', 'STATUS: DONE\npassword=example', ''):
            with self.subTest(reply=reply):
                questions, row = self.engine([reply])
                self.assertEqual(len(questions), 1)
                self.assertEqual(row['status'], 'failed')
                self.assertNotIn('password=example', repr(row))

    def test_stop_cancels_actual_session_and_suppresses_answer(self):
        def stop(index, store, run, session):
            event = Event()
            session.cancel.side_effect = event.set
            self.journal().control(run, 'stop')
            self.assertTrue(event.wait(3))
        questions, row = self.engine(['STATUS: DONE\nToo late'], stop)
        self.assertEqual(len(questions), 1)
        self.assertEqual(row['status'], 'stopped')
        self.assertEqual(row['results'], [])

    def test_stage_barrier_stays_paused_until_explicit_resume(self):
        resumed = Event()
        def hold(index, store, run, session):
            if index > 1:
                self.assertTrue(resumed.is_set())
                return
            self.journal().control(run, 'pause', store.rows()[0]['revision'])
            def resume():
                other = self.journal()
                end = monotonic() + 4
                while monotonic() < end:
                    row = other.rows()[0]
                    if row['status'] == 'paused':
                        resumed.set()
                        other.control(run, 'resume', row['revision'])
                        return
                    sleep(.02)
                other.control(run, 'stop')
            Thread(target=resume, daemon=True).start()
        questions, row = self.engine(['STATUS: DONE\nPassed'] * 3, hold)
        self.assertTrue(resumed.is_set())
        self.assertEqual(len(questions), 3)
        self.assertEqual(row['status'], 'done')

    def test_failed_project_tool_overrides_model_success(self):
        from devtonic_suite.worker_runner import stage_result
        from devtonic_suite.turn_plan import TurnPlan
        plan = TurnPlan()
        plan.tool_failed = True
        with self.assertRaises(ProjectError):
            stage_result('STATUS: DONE\nIt worked', plan)

    def desk(self, *, choose=True, allow=True):
        from devtonic_suite.worker_chains import Chains
        chat = ChatController(factory=Mock(), approve=Mock(return_value=True))
        chat.default_route = ('custom', 'demo')
        chains = Chains(self.user, Mock(return_value=allow), Mock(return_value=False))
        self.command_scopes = []
        def capture(*args, revision, desktop_commands=False, steerable=False, workflow=False, effort=None):
            self.command_scopes.append(desktop_commands)
            self.launches.append((args, revision))
        self.enterContext(patch.object(chains, 'spawn', side_effect=capture))
        app = studio.Studio(chat, store=workspace_store.WorkspaceStore(), chains=chains)
        self.addCleanup(app.close)
        if choose:
            app.choose(self.project)
        return app

    def start(self, app, **changes):
        chat = app.chat.state()
        args = dict(id=chat['id'], version=chat['version'], provider=chat['provider'], model=chat['model'], steps=self.steps)
        return app.handle(app.epoch, 'workers.start', {**args, **changes})

    def recover_args(self, app):
        chat = app.chat.state()
        row = app.state()['workers']['runs'][0]
        return dict(id=chat['id'], version=chat['version'], provider=chat['provider'], model=chat['model'],
                    run=row['id'], revision=row['revision'], status=row['status'])

    def submit_recovery(self, app, args, steps):
        return app.handle(app.epoch, 'workers.startRecovered', {**args, 'steps': steps})

    def failed_chain(self, app):
        self.steps = ['Inspect\nCompleted instructions', 'Fix ' + 'a' * 120 + '\nExact second step',
                      'Verify\nThird step\n  Keep indentation']
        run = self.start(app)
        store = self.journal()
        with store.claim(run):
            store.complete_step(run, 'Previous handoff')
            store.fail(run, 'Check failed')
        app.chains.poll(app, force=True)
        return self.recover_args(app)

    def test_recovery_only_returns_exact_remaining_steps_for_a_fresh_review(self):
        app = self.desk()
        args = self.failed_chain(app)
        self.assertEqual(app.state()['workers'].get('recovery'), {'run': args['run'], 'chat': args['id']})
        before = app.state()
        steps = app.handle(app.epoch, 'workers.recover', args)
        self.assertEqual(steps, self.steps[1:])
        self.assertEqual(app.state(), before)
        self.assertNotIn('Exact second step', json.dumps(before))
        self.assertNotIn('Third step', json.dumps(PhoneActions(app, controls=True).call('state', {}, worker_titles=True)))
        for file in self.folder.rglob('*.json'):
            self.assertNotIn(b'Exact second step', file.read_bytes())
        self.assertEqual(len(self.launches), 1)
        app.chains.confirm.assert_called_once()
        steps[0] += '\nReview what remains'
        app.chains.confirm.return_value = False
        with self.assertRaisesRegex(ProjectError, 'declined'):
            self.submit_recovery(app, args, steps)
        self.assertEqual(app.handle(app.epoch, 'workers.recover', args), self.steps[1:])
        self.assertEqual(len(self.launches), 1)
        app.chains.confirm.return_value = True
        new = self.submit_recovery(app, args, steps)
        self.assertNotEqual(new, args['run'])
        self.assertEqual(self.launches[-1][0][-1], steps)
        self.assertNotIn('Previous handoff', app.chains.confirm.call_args.args[0])
        self.assertEqual([row['status'] for row in self.journal().rows()], ['starting', 'failed'])
        with self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.recover', args)
        self.journal().fail(new, 'Initial check failed')
        app.chains.poll(app, force=True)
        self.assertEqual(app.handle(app.epoch, 'workers.recover', self.recover_args(app)), steps)

    def test_recovery_validates_desktop_scope_and_exact_displayed_head(self):
        app = self.desk()
        args = self.failed_chain(app)

        def decode(**changes):
            return studio.decode(json.dumps(dict(token='t', id=1, epoch=app.epoch, name='workers.recover',
                                                 args={**args, **changes})), 't')

        self.assertIsNotNone(decode())
        for bad in (dict(steps=[]), dict(index=1), dict(revision=True), dict(revision=-1), dict(status='stopped'),
                    dict(run=args['run'][:8]), dict(id=True), dict(version=1.0)):
            self.assertIsNone(decode(**bad))
        self.assertEqual(app.handle(app.epoch, 'workers.recover', args), self.steps[1:])
        with patch.object(app.chat.workspace, 'project_access', False), self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.recover', args)
        with patch.object(app.review, 'state', return_value={'locked': True}), self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.recover', args)
        for bad in (dict(run='a' * 32), dict(revision=args['revision'] - 1), dict(status='interrupted'),
                    dict(id=99), dict(version=args['version'] - 1), dict(model='other')):
            with self.assertRaises(ProjectError):
                app.handle(app.epoch, 'workers.recover', {**args, **bad})
        with self.assertRaises(ProjectError):
            app.phone_action('workers.recover', args, nullcontext())
        with self.assertRaises(ProjectError):
            app.handle(app.epoch - 1, 'workers.recover', args)
        app.handle(app.epoch, 'chat.new', {'id': args['id']})
        with self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.recover', self.recover_args(app))
        app.handle(app.epoch, 'chat.select', {'id': app.chat.active, 'target': args['id']})
        app.handle(app.epoch, 'chat.route', dict(id=args['id'], provider='custom', model='other'))
        with self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.recover', self.recover_args(app))
        app.handle(app.epoch, 'chat.route', dict(id=args['id'], provider='custom', model='demo'))
        args = self.recover_args(app)
        self.assertEqual(app.handle(app.epoch, 'workers.recover', args), self.steps[1:])
        other = self.journal()
        other.control(self.create(other), 'stop')  # Newer terminal record, not yet polled here.
        with self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.recover', args)
        self.assertEqual(len(self.launches), 1)

    def test_recovery_rechecks_storage_even_with_same_run_and_revision(self):
        app = self.desk()
        args = self.failed_chain(app)
        self.assertEqual(app.handle(app.epoch, 'workers.recover', args), self.steps[1:])
        file, = (self.folder / 'workers').glob('*.json')
        data = json.loads(file.read_text(encoding='utf-8'))
        data['runs'][0]['results'] = []
        file.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.recover', args)
        self.assertNotIn('recovery', app.state()['workers'])

    def test_recovery_cannot_fetch_an_unoffered_report(self):
        app = self.desk()
        run = self.start(app)
        store = self.journal()
        store.fail(run, 'Failed before poll')
        row, = store.rows()
        args = {**self.recover_args(app), 'status': row['status'], 'revision': row['revision']}
        with self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.recover', args)
        app.chains.poll(app, force=True)
        self.assertEqual(app.handle(app.epoch, 'workers.recover', args), self.steps)

    def test_recovery_start_cannot_race_a_profile_change_or_another_completed_run(self):
        app = self.desk()
        args = self.failed_chain(app)
        draft = app.handle(app.epoch, 'workers.recover', args)
        home.connection_changed()
        with self.assertRaises(ProjectError):
            self.submit_recovery(app, args, draft)
        app.chains.confirm.assert_called_once()
        self.assertNotIn('recovery', app.state()['workers'])
        self.assertEqual(len(self.launches), 1)
        args = self.failed_chain(app)
        draft = app.handle(app.epoch, 'workers.recover', args)

        def compete(description):
            other = self.journal()
            other.control(self.create(other), 'stop')
            return True

        app.chains.confirm.side_effect = compete
        with self.assertRaises(ProjectError):
            self.submit_recovery(app, args, draft)
        self.assertEqual(len(self.launches), 2)
        self.assertEqual(self.journal().rows()[0]['status'], 'stopped')

    def test_recovery_submission_requires_the_desktop_draft_scope(self):
        app = self.desk()
        args = self.failed_chain(app)
        request = {**args, 'steps': self.steps[1:]}

        def decode(fields):
            return studio.decode(json.dumps(dict(token='t', id=1, epoch=app.epoch, name='workers.startRecovered',
                                                 args=fields)), 't')

        self.assertIsNotNone(decode(request))
        for key in request:
            self.assertIsNone(decode({k: v for k, v in request.items() if k != key}))
        for bad in (dict(revision=True), dict(status='done'), dict(run=''), dict(steps=None), dict(profile='other')):
            self.assertIsNone(decode({**request, **bad}))
        with self.assertRaises(ProjectError):
            self.submit_recovery(app, args, self.steps)  # No draft fetched yet.
        draft = app.handle(app.epoch, 'workers.recover', args)
        with self.assertRaises(ProjectError):
            app.phone_action('workers.startRecovered', request, nullcontext())
        for bad in (dict(run='a' * 32), dict(status='interrupted'), dict(revision=args['revision'] + 1)):
            with self.assertRaises(ProjectError):
                self.submit_recovery(app, {**args, **bad}, draft)
        app.handle(app.epoch, 'chat.new', {'id': args['id']})
        with self.assertRaises(ProjectError):
            self.submit_recovery(app, self.recover_args(app), draft)
        app.handle(app.epoch, 'chat.select', {'id': app.chat.active, 'target': args['id']})
        with self.assertRaises(ProjectError):
            self.submit_recovery(app, self.recover_args(app), draft)  # Same chat, new version.
        app.chains.confirm.assert_called_once()
        self.assertEqual(len(self.launches), 1)

    def test_recovery_submission_after_poll_retires_offer_never_becomes_manual(self):
        app = self.desk()
        other = self.journal()
        for change in (home.connection_changed, lambda: other.control(self.create(other), 'stop')):
            args = self.failed_chain(app)
            draft = app.handle(app.epoch, 'workers.recover', args)
            change()
            app.chains.poll(app, force=True)
            self.assertNotIn('recovery', app.state()['workers'])
            before = other.rows()
            app.chains.confirm.reset_mock()
            with self.assertRaisesRegex(ProjectError, 'Remaining stages unavailable'):
                self.submit_recovery(app, args, draft)
            app.chains.confirm.assert_not_called()
            self.assertEqual(other.rows(), before)
        self.assertEqual(len(self.launches), 2)
        self.start(app, steps=draft)  # A genuinely manual launch remains possible.
        app.chains.confirm.assert_called_once()

    def test_recovery_reservation_compares_the_reviewed_record_under_lock(self):
        app = self.desk()
        store, other = app.chains.store, self.journal()
        reserve = store.reserve

        def compete(*args, **kwargs):
            if same_head:
                file, = (self.folder / 'workers').glob('*.json')
                data = json.loads(file.read_text(encoding='utf-8'))
                data['runs'][0]['results'] = []  # Same ID, revision and status.
                file.write_text(json.dumps(data), encoding='utf-8')
            else:
                other.control(self.create(other), 'stop')
            return reserve(*args, **kwargs)

        for same_head in (False, True):
            args = self.failed_chain(app)
            draft = app.handle(app.epoch, 'workers.recover', args)
            app.chains.confirm.reset_mock()
            with patch.object(store, 'reserve', compete), self.assertRaises(ProjectError):
                self.submit_recovery(app, args, draft)
            app.chains.confirm.assert_called_once()
            self.assertEqual(other.rows()[0]['status'], 'failed' if same_head else 'stopped')
        self.assertEqual(len(self.launches), 2)

    def test_recovery_rechecks_scope_after_review_and_after_reservation(self):
        app = self.desk()
        args = self.failed_chain(app)
        draft = app.handle(app.epoch, 'workers.recover', args)

        def switch(description):
            app.handle(app.epoch, 'chat.new', {'id': args['id']})
            return True

        app.chains.confirm.side_effect = switch
        with self.assertRaises(ProjectError):
            self.submit_recovery(app, args, draft)
        self.assertNotEqual(app.chat.active, args['id'])
        self.assertEqual(len(self.journal().rows()), 1)
        app.chains.confirm.side_effect = None
        app.handle(app.epoch, 'chat.select', {'id': app.chat.active, 'target': args['id']})
        args = self.recover_args(app)
        draft = app.handle(app.epoch, 'workers.recover', args)
        store = app.chains.store
        reserve = store.reserve

        def replace(*args, **kwargs):
            run = reserve(*args, **kwargs)
            home.connection_changed()
            return run

        with patch.object(store, 'reserve', replace), self.assertRaises(ProjectError):
            self.submit_recovery(app, args, draft)
        self.assertEqual([row['status'] for row in store.rows()], ['failed', 'failed'])
        self.assertEqual(len(self.launches), 1)
        self.assertNotIn('recovery', app.state()['workers'])
        self.assertFalse(app.chat.pending_workers())

    def test_recovery_lost_on_profile_change_or_reopening_same_project(self):
        app = self.desk()
        for change in (home.connection_changed, lambda: app.choose(self.project, resume=True)):
            args = self.failed_chain(app)
            self.assertEqual(app.handle(app.epoch, 'workers.recover', args), self.steps[1:])
            change()
            with self.assertRaises(ProjectError):
                app.handle(app.epoch, 'workers.recover', self.recover_args(app))
            app.chains.poll(app, force=True)
            self.assertNotIn('recovery', app.state()['workers'])

    def test_interrupted_model_request_requires_its_actual_destination(self):
        app = self.desk()
        ws = app.chat.workspace
        ws.busy, ws.actual_model = True, 'actual'
        try:
            run = app.chains.start(app, self.steps, plan=ws.plan)
        finally:
            ws.busy = False
        store = self.journal()
        with store.claim(run):
            store.complete_step(run, 'One')
            store.complete_step(run, 'Two')  # Lost lease before the last report.
        app.chains.poll(app, force=True)
        self.assertEqual(self.recover_args(app)['status'], 'interrupted')
        with self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.recover', self.recover_args(app))
        app.handle(app.epoch, 'chat.route', dict(id=app.chat.active, provider='custom', model='actual'))
        self.assertEqual(app.handle(app.epoch, 'workers.recover', self.recover_args(app)), self.steps[2:])
        self.assertEqual(len(self.launches), 1)

    def test_phone_saved_queue_and_explicit_stop_never_offer_desktop_recovery(self):
        app = self.desk()
        self.failed_chain(app)
        self.assertIn('recovery', app.state()['workers'])
        for source in ('phone', 'queue', 'stop'):
            if source == 'phone':
                run = app.chains.start(app, self.steps, phone_admission=nullcontext())
            elif source == 'queue':
                self.inert_selector()
                run = app.chains.start(app, None)
            else:
                run = app.chains.start(app, self.steps)
            self.assertNotIn('recovery', app.state()['workers'])
            if source == 'stop':
                app.handle(app.epoch, 'workers.stop', {'run': run})
            else:
                self.journal().fail(run, 'Not finished')
            app.chains.poll(app, force=True)
            self.assertNotIn('recovery', app.state()['workers'])
            with self.assertRaises(ProjectError):
                app.handle(app.epoch, 'workers.recover', self.recover_args(app))
        self.assertEqual(self.command_scopes, [True, False, False, True])

    def test_decline_chat_only_and_stale_controls_cannot_dispatch(self):
        app = self.desk(allow=False)
        for changes in ({'model': 'other'}, {'version': -1}, {'id': 999}, {'steps': ['password=example']}):
            with self.assertRaises(ProjectError):
                self.start(app, **changes)
        app.chains.confirm.assert_not_called()
        with self.assertRaises(ProjectError):
            self.start(app)
        app.chains.confirm.assert_called_once()
        app.chat.workspace.project_access = False
        app.chains.confirm.return_value = True
        with self.assertRaises(ProjectError):
            self.start(app)
        self.assertEqual(self.launches, [])
        self.assertEqual(self.journal().rows(), [])

    def test_chain_result_follows_origin_across_new_chat_and_restart_not_phone_or_history(self):
        app = self.desk()
        origin = app.chat.active
        run = self.start(app)
        self.assertEqual(len(self.launches), 1)
        self.assertEqual(self.command_scopes, [True])
        self.assertEqual(self.launches[0][1], home.revision())
        self.assertEqual(app.state()['workers']['runs'][0]['status'], 'starting')
        self.assertEqual(app.chat.state()['messages'][-1]['who'], 'worker')
        app.handle(app.epoch, 'chat.new', {'id': origin})
        second = app.chat.active
        app.close()
        store = self.journal()
        with store.claim(run):
            for step in ['Read it', 'Fixed it', 'Ran checks']:
                store.complete_step(run, step)
        app = self.desk(choose=False)
        app.reopen()
        app.tick()
        self.assertEqual(app.chat.active, second)
        self.assertEqual(app.chat.state()['messages'], [])
        app.handle(app.epoch, 'chat.select', {'id': second, 'target': origin})
        self.assertEqual(len(app.chat.state()['messages']), 2)
        self.assertIn('Ran checks', app.chat.state()['messages'][-1]['text'])
        self.assertEqual(PhoneActions(app).call('state', {})['chat']['messages'], [])
        self.assertEqual(app.chat.state()['contextPairs'], 0)
        app.close()
        app = self.desk(choose=False)
        app.reopen()
        app.tick()
        self.assertEqual(len(app.chat.state()['messages']), 2)
        self.assertEqual(len(self.launches), 1)

    def test_launch_failure_is_not_reported_as_completion_and_no_implicit_retry(self):
        app = self.desk()
        app.chains.spawn.side_effect = OSError('private failure')
        with self.assertRaisesRegex(ProjectError, 'start'):
            self.start(app)
        self.assertEqual(self.journal().rows()[0]['status'], 'failed')
        self.assertNotIn('private failure', repr(app.state()))
        self.assertEqual(app.handle(app.epoch, 'workers.recover', self.recover_args(app)), self.steps)
        app.tick()
        app.chains.spawn.assert_called_once()

    def test_failed_model_spawn_retains_only_approved_in_memory_stages_until_scope_changes(self):
        app = self.desk()
        app.chains.spawn.side_effect = OSError('private failure')
        steps = ['Inspect\nExact approved instructions', 'Verify\nCheck the fixture']
        ws = app.chat.workspace
        ws.busy, ws.actual_model = True, 'actual'
        try:
            with self.assertRaisesRegex(ProjectError, 'start'):
                app.chains.start(app, steps, plan=ws.plan)
        finally:
            ws.busy = False
        row, = self.journal().rows()
        self.assertEqual((row['status'], row['model']), ('failed', 'actual'))
        self.assertFalse(app.chat.pending_workers())
        self.assertNotIn('Exact approved instructions', json.dumps(app.state()))
        for file in self.folder.rglob('*.json'):
            self.assertNotIn(b'Exact approved instructions', file.read_bytes())
        with self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.recover', self.recover_args(app))
        app.handle(app.epoch, 'chat.route', dict(id=app.chat.active, provider='custom', model='actual'))
        args = self.recover_args(app)
        self.assertEqual(app.handle(app.epoch, 'workers.recover', args), steps)
        home.connection_changed()
        app.chains.poll(app, force=True)
        self.assertNotIn('recovery', app.state()['workers'])
        with self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.recover', args)
        app.chains.confirm.assert_called_once()
        app.chains.spawn.assert_called_once()

    def test_failed_spawn_cannot_keep_an_offer_after_stop_wins_the_reservation(self):
        app = self.desk()
        self.failed_chain(app)

        def stop(store, run, *args, **kwargs):
            self.journal().control(run, 'stop')
            raise OSError('private failure')

        app.chains.spawn.side_effect = stop
        with self.assertRaises(ProjectError):
            self.start(app)
        self.assertNotIn('recovery', app.state()['workers'])
        self.assertEqual(app.state()['workers']['runs'][0]['status'], 'stopped')
        self.assertFalse(app.chat.pending_workers())

    def test_desktop_forwards_the_displayed_revision_not_the_latest_one(self):
        app = self.desk()
        run = self.start(app)
        store = self.journal()
        with store.claim(run):
            app.chains.poll(app, force=True)
            def target():
                return {'run': run, 'revision': app.state()['workers']['runs'][0]['revision']}
            old = target()
            store.complete_step(run, 'First result')
            app.chains.poll(app, force=True)
            with self.assertRaises(ProjectError):
                app.handle(app.epoch, 'workers.pause', old)
            self.assertEqual(store.rows()[0]['status'], 'running')
            app.handle(app.epoch, 'workers.pause', target())
            self.assertEqual(store.rows()[0]['status'], 'pausing')
            app.handle(app.epoch, 'workers.resume', target())
            self.assertEqual(store.rows()[0]['status'], 'running')

    def test_run_controls_are_independent_of_foreground_stop_and_block_stale_epoch(self):
        app = self.desk()
        run = self.start(app)
        with self.assertRaises(ProjectError):
            app.handle(app.epoch - 1, 'workers.stop', {'run': run})
        self.assertEqual(self.journal().rows()[0]['status'], 'starting')
        app.handle(app.epoch, 'workers.stop', {'run': run})
        self.assertEqual(app.state()['workers']['runs'][0]['status'], 'stopped')
        self.assertFalse(app.chat.workspace.stopping)
