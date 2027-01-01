"""Foreground project Chat sees verified status, not other conversations or executable instructions."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home
from devtonic_suite.desktop import Desktop
from devtonic_suite.project import Project
from devtonic_suite.tool_permissions import ToolPermissions
from devtonic_suite.turn_plan import TurnPlan
from devtonic_suite.worker_store import WorkerStore, worker_status


class WorkerStatusTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        keep = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, keep, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.enterContext(patch.dict(sys.modules, {'agent.redact': NS(redact_sensitive_text=lambda text, **kw: text)}))
        home.initialize()
        home.save('custom', 'demo', 'http://127.0.0.1:12345/v1')
        self.root = self.user / 'sample'
        self.root.mkdir()
        self.project = Project(self.root)
        self.store = WorkerStore(self.project)
        self.approve, self.launch = Mock(return_value=True), Mock(return_value='a' * 32)
        self.call_id = 0
        self.turn()

    def turn(self):
        self.launch.reset_mock()
        self.plan = TurnPlan()
        self.plan.bind(self.project, self.approve, Event(), progress=True, launch_chain=self.launch)

    def calls(self, *requests):
        tools = []
        for name, args in requests:
            self.call_id += 1
            raw = args if isinstance(args, str) else json.dumps(args)
            tools.append(NS(id=str(self.call_id), function=NS(name=name, arguments=raw)))
        messages = []
        self.plan.execute(NS(tool_calls=tools), messages, 'fixture')
        self.assertEqual([m['tool_call_id'] for m in messages], [tool.id for tool in tools])
        return [json.loads(m['content']) for m in messages]

    def status(self, **args):
        result, = self.calls(('read_worker_status', args))
        self.launch.assert_not_called()
        self.assertFalse(self.plan.may_have_written)
        return result

    def test_scoped_history_with_real_lease_and_no_report_content(self):
        other = self.user / 'other'
        other.mkdir()
        WorkerStore(Project(other)).reserve('custom', 'demo', ['Separate chain'])
        self.assertEqual(self.status(), {'ok': True, 'active_run': None, 'runs': [], 'queue_script': 'missing'})
        self.assertEqual(self.approve.call_args.args[0], 'worker_status')
        self.assertIn('worker', self.approve.call_args.args[2])
        older = self.store.reserve('custom', 'demo', ['Secret stage label'])
        self.store.fail(older, 'Old failure detail')
        run = self.store.reserve('custom', 'demo', ['Left', 'Right'])
        self.assertEqual(self.status()['active_run'], run)
        with self.store.claim(run):
            self.store.complete_step(run, 'Result hidden')
            self.store.progress(run, 'Reading…', ['paths.py'])
            self.assertEqual(self.status(), {'ok': True, 'active_run': run, 'queue_script': 'missing', 'runs': [
                {'id': run, 'status': 'running', 'completed': 1, 'total': 2},
                {'id': older, 'status': 'failed', 'completed': 0, 'total': 1}]})
            self.store.complete_step(run, 'Finished')
        report = self.status()
        self.assertIsNone(report['active_run'])
        self.assertEqual(report['runs'][0], {'id': run, 'status': 'done', 'completed': 2, 'total': 2})
        self.assertEqual(report, {'ok': True, **worker_status(self.project)})
        self.approve.assert_called_once()

    def test_status_is_not_a_way_to_bypass_consent_or_choose_another_project(self):
        self.assertIn('error', self.status(root='elsewhere'))
        self.approve.assert_not_called()
        self.approve.return_value = False
        with patch.object(WorkerStore, 'rows') as journal:
            for _ in range(2):
                self.assertIn('error', self.status())
            self.approve.assert_called_once()
            journal.assert_not_called()
        for options in ({'gated': True}, {'custom_worker': True}, {'stage_id': '01-start'}):
            plan = TurnPlan()
            plan.bind(self.project, self.approve, Event(), progress=True, launch_chain=self.launch, **options)
            self.assertNotIn('read_worker_status', [s['name'] for s in plan.schemas])
            self.assertNotIn('start_worker_chain', [s['name'] for s in plan.schemas])
            self.assertIn('error', plan.project_tools.call('read_worker_status', {}))

    def test_saved_file_grant_does_not_consent_to_profile_runs_in_strict_mode(self):
        host = Desktop.__new__(Desktop)
        host._native = lambda action: action()
        host.closed = host.modal = host.writing = host.restarting = False
        host.signing_in = host.switching = None
        host.decision = Mock(return_value=False)
        config = Mock()
        config.state.return_value = {'suite.review_tools': True}
        host.worker = NS(studio=NS(project=self.project, config=config))
        host.permissions = ToolPermissions()
        host.permissions.remember(self.project, 'custom', 'demo', 'read')
        self.approve.side_effect = lambda *args: host.approve_project(self.project, 'Chat', 'custom', 'demo', *args)
        self.assertTrue(self.calls(('list_files', {}))[0]['ok'])
        host.decision.assert_not_called()
        with patch.object(WorkerStore, 'rows') as journal:
            self.assertIn('denied', self.status().get('error', ''))
            host.decision.return_value = 'always'
            self.assertIn('denied', self.status().get('error', ''))
            journal.assert_not_called()
        host.decision.assert_called_once()
        title, detail, _ = host.decision.call_args.args
        self.assertIn('worker status', title.lower())
        for scope in ('run IDs', 'stage counts', 'queue script', 'profile'):
            self.assertIn(scope, detail)
        self.assertEqual(host.permissions.count(self.project), 1)
        self.assertTrue(self.calls(('list_files', {}))[0]['ok'])
        denied, = self.calls(('start_worker_chain', {'steps': ['Do not start']}))
        self.assertIn('error', denied)
        self.launch.assert_not_called()

        self.turn()
        self.assertTrue(self.status()['ok'])
        self.assertEqual(host.decision.call_count, 2)
        self.assertEqual(host.permissions.count(self.project), 2)
        host.permissions = ToolPermissions()
        host.decision.return_value = False
        self.turn()
        self.assertTrue(self.status()['ok'])
        self.assertEqual(host.decision.call_count, 2)
        other = self.user / 'other'
        other.mkdir()
        self.project = host.worker.studio.project = Project(other)
        self.turn()
        self.assertIn('denied', self.status()['error'])
        self.assertEqual(host.decision.call_count, 3)

    def test_status_access_does_not_authorize_file_reads_or_share_their_denial(self):
        self.approve.side_effect = lambda kind, *_: kind == 'worker_status'
        self.assertTrue(self.status().get('ok'))
        self.assertIn('denied', self.calls(('list_files', {}))[0]['error'])
        self.assertTrue(self.status()['ok'])
        self.assertEqual([call.args[0] for call in self.approve.call_args_list], ['worker_status', 'read'])
        self.assertNotIn('worker', self.approve.call_args.args[2])

    def test_failed_or_withheld_refresh_does_not_fall_back_to_old_or_unchecked_status(self):
        launch = ('start_worker_chain', {'steps': ['Check remaining work']})
        for failure in ('store', 'withheld', 'arguments', 'json', 'duplicate', 'project_tools'):
            with self.subTest(failure=failure):
                self.turn()
                self.assertTrue(self.status()['ok'])
                if failure == 'store':
                    with patch.object(WorkerStore, 'rows', side_effect=OSError('private-marker')):
                        result = self.status()
                elif failure == 'withheld':
                    with patch.object(sys.modules['agent.redact'], 'redact_sensitive_text',
                                      side_effect=lambda text, **kw: text.replace('missing', '***')):
                        result = self.status()
                elif failure == 'json':
                    result, = self.calls(('read_worker_status', '{'))
                elif failure == 'project_tools':
                    with patch.object(WorkerStore, 'rows', side_effect=OSError('private-marker')):
                        result = self.plan.project_tools.call('read_worker_status', {})
                else:
                    if failure == 'duplicate':
                        self.call_id -= 1
                    result = self.status(**({'root': 'other'} if failure == 'arguments' else {}))
                self.assertIn('error', result)
                self.assertNotIn('private-marker', str(result))
                refused, = self.calls(launch)
                self.assertIn('error', refused)
                self.launch.assert_not_called()
                self.assertFalse(self.plan.chain_requested)
                self.assertTrue(self.status()['ok'])
                self.assertEqual(self.calls(launch)[0]['status'], 'dispatched')
                self.launch.assert_called_once_with(launch[1]['steps'])

    def test_refresh_and_launch_in_one_reply_require_a_later_decision_in_either_order(self):
        self.assertTrue(self.status()['ok'])
        run = self.store.reserve('custom', 'demo', ['Change the project'])
        self.store.control(run, 'stop')
        status = ('read_worker_status', {})
        launch = ('start_worker_chain', {'queue': True})
        for batch in ((status, launch), (launch, status)):
            results = self.calls(*batch)
            self.assertEqual(results[batch.index(status)]['runs'][0]['id'], run)
            self.assertIn('read_worker_status', results[batch.index(launch)].get('error', ''))
            self.launch.assert_not_called()
            self.assertFalse(self.plan.chain_requested)
        self.assertEqual(self.calls(launch)[0]['status'], 'dispatched')
        self.launch.assert_called_once_with(None)

    def test_queue_probe_uses_metadata_not_file_content_or_execution(self):
        script = self.root / 'scripts' / 'chain' / 'queue.mjs'
        script.parent.mkdir(parents=True)
        with patch.object(Project, 'read', side_effect=AssertionError) as read:
            self.assertEqual(self.status()['queue_script'], 'missing')
            script.write_text('throw Error("Not a queue")', encoding='utf-8')
            self.assertEqual(self.status()['queue_script'], 'present')
            script.unlink()
            script.mkdir()
            self.assertEqual(self.status()['queue_script'], 'unavailable')
            if os.name == 'posix':
                script.rmdir()
                script.symlink_to(self.user / 'unknown')
                self.assertEqual(self.status()['queue_script'], 'unavailable')
            read.assert_not_called()

    def test_orphan_is_reconciled_before_status_not_reported_as_running(self):
        run = self.store.reserve('custom', 'demo', ['Inspect'])
        with self.store.claim(run):
            pass
        report = self.status()
        self.assertIsNone(report['active_run'])
        self.assertEqual(report['runs'][0]['status'], 'interrupted')
