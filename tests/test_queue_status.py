"""Queue admission and polling only: no selector, worker process or Agent runs."""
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
from devtonic_suite.phone_actions import PhoneActions
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.studio import Studio
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.turn_plan import TurnPlan
from devtonic_suite.worker_chains import Chains
from devtonic_suite.worker_store import WorkerStore


class QueueStatusTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        keep = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, keep, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.enterContext(patch.dict(sys.modules, {'agent.redact': NS(redact_sensitive_text=lambda text, **kw: text)}))
        self.folder = home.initialize()
        home.save('custom', 'demo', 'http://127.0.0.1:12345/v1')
        root = user / 'Fixture'
        script = root / 'scripts/chain/queue.mjs'
        script.parent.mkdir(parents=True)
        script.write_text('// inert', encoding='utf-8')
        project = Project(root)
        self.store = WorkerStore(project)
        chat = ChatController(factory=Mock(side_effect=AssertionError), approve=Mock(return_value=True))
        chat.default_route = ('custom', 'demo')
        self.chains = Chains(user, Mock(return_value=True), Mock(side_effect=AssertionError))
        self.enterContext(patch.object(self.chains, 'spawn'))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError))
        self.app = Studio(chat, chains=self.chains)
        self.addCleanup(self.app.close)
        self.app.choose(project)
        self.call_id = 0
        self.plan = TurnPlan()
        self.plan.bind(project, Mock(return_value=True), Event(), progress=True, launch_chain=Mock(side_effect=AssertionError))

    def status(self):
        self.call_id += 1
        tool = NS(id=str(self.call_id), function=NS(name='read_worker_status', arguments='{}'))
        messages = []
        self.plan.execute(NS(tool_calls=[tool]), messages, 'fixture')
        reply = json.loads(messages[0]['content'])
        self.assertTrue(reply['ok'], reply)
        return reply['runs'][0]

    def test_total_unknown_through_reservation_and_claim_then_exact_on_selection(self):
        for labels in (['01-one: One'], ['01-one: One', '02-two: Two']):
            with self.subTest(labels=labels):
                run = self.chains.start(self.app, None)
                starting = self.status()
                with self.store.claim(run):
                    running = self.status()
                    self.store.queue_labels(run, labels)
                    self.assertEqual(self.status()['total'], len(labels))
                    self.store.fail(run, 'After selection')
                self.assertEqual(self.status()['total'], len(labels))
                self.chains.poll(self.app, force=True)
                self.assertIn(f'0 of {len(labels)} stages', self.app.chat.state()['messages'][-1]['text'])
                self.assertEqual(starting, dict(id=run, status='starting', completed=0, total=None))
                self.assertEqual(running, dict(id=run, status='running', completed=0, total=None))

    def test_unselected_queue_survives_failure_stop_and_lost_lease_without_a_new_journal_schema(self):
        for status in ('failed', 'stopped', 'interrupted'):
            with self.subTest(status=status):
                run = self.chains.start(self.app, None)
                if status == 'failed':
                    self.store.fail(run, 'Could not read the queue.')
                elif status == 'stopped':
                    self.store.control(run, 'stop')
                else:
                    with self.store.claim(run):
                        pass
                self.assertEqual(self.status(), dict(id=run, status=status, completed=0, total=None))
                path, = (self.folder / 'workers').glob('*.json')
                raw = path.read_bytes()
                row = json.loads(raw)['runs'][0]
                self.assertEqual(row.keys(), {'id', 'revision', 'status', 'started', 'ended', 'provider', 'model',
                                              'labels', 'results', 'phase', 'files', 'detail'})
                self.assertEqual(row['labels'], ['Read the project queue'])  # v2 requires a nonempty list.
                self.chains.poll(self.app, force=True)
                self.assertEqual(path.read_bytes(), raw)
                self.assertIn('No assignments selected', self.app.chat.state()['messages'][-1]['text'])

    def test_identical_custom_label_keeps_its_one_stage_even_in_unmarked_history(self):
        run = self.chains.start(self.app, ['Read the project queue'])
        self.store.fail(run, 'No assignments selected')
        path, = (self.folder / 'workers').glob('*.json')
        raw = path.read_bytes()
        self.assertEqual(self.status(), dict(id=run, status='failed', completed=0, total=1))
        self.chains.poll(self.app, force=True)
        self.assertEqual(path.read_bytes(), raw)
        self.assertIn('0 of 1 stages', self.app.chat.state()['messages'][-1]['text'])
        self.assertNotIn('queueUnselected', self.chains.state['runs'][0])
        phone = PhoneActions(self.app, controls=True)
        worker, = phone.call('state', {}, worker_titles=True)['workers']
        self.assertEqual(worker['title'], 'Read the project queue')
        self.assertNotIn('queueUnselected', worker)

    def test_the_reservation_is_not_an_assignment_that_can_be_credited(self):
        run = self.chains.start(self.app, None)
        with self.store.claim(run):
            with self.assertRaises(ProjectError):
                self.store.complete_step(run, 'Not an assignment')
            with self.assertRaises(ProjectError):
                self.store.wait_for_gate(run)
            self.assertEqual(self.store.progress(run, 'Waiting for approval…', []), 'running')
            self.assertIsNone(self.status()['total'])
            self.store.fail(run, 'Before selection')

    def test_phone_keeps_positive_v1_count_and_controls_without_a_placeholder_title(self):
        phone = PhoneActions(self.app, controls=True)
        run = self.chains.start(self.app, None)
        self.assertNotIn('workers', PhoneActions(self.app).call('state', {}))
        with self.store.claim(run):
            self.chains.poll(self.app, force=True)
            for share in (False, True):
                worker, = phone.call('state', {}, worker_titles=share)['workers']
                self.assertEqual(worker, dict(id=run, revision=self.store.rows()[0]['revision'], status='running',
                                              done=0, count=1, queueUnselected=True, phase='', canStop=True,
                                              canPause=False, canResume=False))
            self.store.queue_labels(run, ['01-one: Private one', '02-two: Private two'])
            self.chains.poll(self.app, force=True)
            selected, = phone.call('state', {})['workers']
            self.assertNotIn('queueUnselected', selected)
            self.assertNotIn('Private', str(selected))
            self.assertEqual((selected['count'], selected['canPause']), (2, True))
            self.store.fail(run, 'After selection')