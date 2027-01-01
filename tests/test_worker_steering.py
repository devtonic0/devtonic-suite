"""Real private journals and Studio dispatch, with no live worker or remote project."""
import json
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import test_worker_chains as fixtures
from devtonic_suite import studio, worker_store
from devtonic_suite.project import ProjectError


class SteeringTests(unittest.TestCase):
    setUp = fixtures.WorkerTests.setUp
    desk = fixtures.WorkerTests.desk
    journal = fixtures.WorkerTests.journal
    model_chain_turn = fixtures.WorkerTests.model_chain_turn

    def launch(self, *, queue=False, workflow=False, legacy=False):
        self.store = self.journal()
        self.run = self.store.reserve('custom', 'demo', None if queue else self.steps)
        self.enterContext(self.store.claim(self.run))
        if queue:
            self.store.queue_labels(self.run, self.steps)
        if not legacy:
            self.store.enable_steering(self.run, queue=queue, workflow=workflow)
        self.other = self.journal()

    def args(self, stage=1, mode='append', text='Use short names', **kwargs):
        return dict(run=self.run, revision=self.other.rows()[0]['revision'], stage=stage,
                    mode=mode, text=text, enabled=False) | kwargs

    def test_bridge_accepts_only_complete_plain_updates(self):
        def decode(args):
            return studio.decode(json.dumps(dict(id=1, token='t', epoch=1, name='workers.steer', args=args)), 't')
        self.launch()
        args = self.args()
        self.assertIsNotNone(decode(args))
        for update in ({'stage': True}, {'stage': 0}, {'revision': -1}, {'text': '   '}, {'text': 'a\x00'},
                       {'text': 'x' * 4001}, {'mode': 'skip'}, {'run': self.run[:8]}, {'enabled': True},
                       {'mode': 'workflow'}, {'folder': 'other'}):
            self.assertIsNone(decode(args | update), update)
        self.assertTrue(worker_store.valid_request('workers.start', dict(
            id=1, version=1, provider='custom', model='demo', steps=self.steps, workflow=True)))

    def test_replacement_remaining_and_append_are_private_delivered_once_in_order(self):
        self.launch()
        self.assertEqual(self.store.begin_stage(self.run, 1, self.steps[0]), (self.steps[0], False))
        first = self.args(text='Private change')
        receipt = self.other.steer(first)
        self.assertEqual(receipt['revision'], first['revision'] + 1)
        self.assertTrue(receipt['ok'])
        with self.assertRaises(ProjectError):
            self.other.steer(first)
        self.other.steer(self.args(2, 'append', 'superseded'))
        self.other.steer(self.args(2, 'replace', 'Revised goal'))
        self.other.steer(self.args(2, 'remaining', 'Use tabs'))
        self.other.steer(self.args(2, 'append', 'Include docs'))
        self.assertEqual(self.other.rows()[0]['steering']['pending'], 4)
        self.assertIn('Private change', self.store.checkpoint(self.run, 1))
        self.assertFalse(self.store.checkpoint(self.run, 1, seal=True))
        with self.assertRaises(ProjectError):
            self.other.steer(self.args())
        self.store.complete_step(self.run, 'Done')
        prompt, managed = self.store.begin_stage(self.run, 2, self.steps[1])
        self.assertFalse(managed)
        for expected in ('Revised goal', 'Use tabs', 'Include docs'):
            self.assertIn(expected, prompt)
        for absent in ('Private change', 'superseded', self.steps[1]):
            self.assertNotIn(absent, prompt)
        self.assertFalse(self.store.checkpoint(self.run, 2, seal=True))
        self.store.complete_step(self.run, 'Done')
        self.assertIn('Use tabs', self.store.begin_stage(self.run, 3, self.steps[2])[0])
        self.assertEqual(self.other.rows()[0]['steering']['delivered'], 4)
        self.assertFalse(self.store.checkpoint(self.run, 3, seal=True))
        self.store.complete_step(self.run, 'Done')
        self.assertNotIn('steering', self.other.rows()[0])
        for data in (receipt, self.other.rows(), worker_store.worker_status(self.project),
                     [p.read_text() for p in (self.folder / 'workers').glob('*.json')]):
            for private in ('Private change', 'Revised goal', 'Use tabs', 'Include docs', 'directions'):
                self.assertNotIn(private, str(data))

    def test_target_and_pause_and_workflow_boundaries(self):
        self.launch()
        self.store.begin_stage(self.run, 1, 'one')
        for arg in (self.args(1, 'replace'), self.args(4), self.args(1, 'workflow', '', enabled=True)):
            with self.assertRaises(ProjectError):
                self.other.steer(arg)
        self.other.steer(self.args(2, 'workflow', '', enabled=True))
        self.other.control(self.run, 'pause', self.args()['revision'])
        self.assertFalse(self.store.checkpoint(self.run, 1, seal=True))
        self.assertEqual(self.store.complete_step(self.run, 'A'), 'paused')
        self.other.steer(self.args(2, 'replace', 'Paused edit'))
        with self.assertRaises(ProjectError):
            self.other.steer(self.args(1))
        self.other.control(self.run, 'resume', self.args()['revision'])
        self.assertEqual(self.store.begin_stage(self.run, 2, 'two'), ('Paused edit', True))
        with self.assertRaises(ProjectError):
            self.other.steer(self.args(3, 'workflow', ''))
        self.other.control(self.run, 'stop')
        with self.assertRaises(ProjectError):
            self.other.steer(self.args(3))
        with self.assertRaises(ProjectError):
            self.store.checkpoint(self.run, 2)

    def test_queue_cannot_replace_authoritative_assignment_or_skip_an_edit(self):
        self.launch(queue=True)
        with self.assertRaises(ProjectError):
            self.other.steer(self.args(2, 'replace'))
        self.other.steer(self.args())
        with self.assertRaises(ProjectError):
            self.store.begin_stage(self.run, 1, None)
        prompt, _ = self.store.begin_stage(self.run, 1, 'Native assignment')
        self.assertTrue(prompt.startswith('Native assignment'))
        self.assertIn('Use short names', prompt)
        self.assertFalse(self.store.checkpoint(self.run, 1, seal=True))
        self.store.wait_for_gate(self.run)
        with self.assertRaises(ProjectError):
            self.other.steer(self.args())

    def test_legacy_runs_reject_all_steering(self):
        self.launch(legacy=True)
        self.assertNotIn('steering', self.other.rows()[0])
        with self.assertRaises(ProjectError):
            self.other.steer(self.args())

    def test_next_stage_uses_dispatch_not_status_during_selector_wait(self):
        self.launch(queue=True, workflow=True)
        row = worker_store.worker_status(self.project)['runs'][0]
        self.assertEqual(row['steering']['nextStage'], 1)
        with self.assertRaises(ProjectError):
            self.other.steer(self.args(2, 'workflow', ''))
        self.assertEqual(self.store.begin_stage(self.run, 1, 'Check'), ('Check', True))
        self.assertEqual(self.other.rows()[0]['steering']['nextStage'], 2)

    def test_chat_stop_after_approval_while_waiting_for_journal_drops_change(self):
        app, call = self.model_chain_turn()
        self.launch()
        self.store.begin_stage(self.run, 1, 'Check')
        plan = app.chat.workspace.plan
        call('watch', 'read_worker_status')
        steer = worker_store.WorkerStore.steer
        def stop(store, *args, **kwargs):
            plan.project_tools._stopped.set()
            return steer(store, *args, **kwargs)
        with patch.object(worker_store.WorkerStore, 'steer', stop):
            result = call('edit', 'steer_worker_chain', run=self.run, mode='append', stage=1, text='Cancelled')
        self.assertIn('error', result)
        self.assertEqual(app.chat.approve.call_args.args[4], 'steer')
        self.assertFalse(self.store.checkpoint(self.run, 1, seal=True))

    def test_stop_during_journal_staging_prevents_publication(self):
        app, call = self.model_chain_turn()
        self.launch()
        self.store.begin_stage(self.run, 1, 'Check')
        call('watch', 'read_worker_status')
        before = self.other.rows()
        read = worker_store.files._read
        stopped = app.chat.workspace.plan.project_tools._stopped

        def stop_before_replace(folder, name, limit):
            data = read(folder, name, limit)
            if name.startswith('.suite-') and b'Late instruction' in data[0]:
                stopped.set()
            return data

        with patch.object(worker_store.files, '_read', stop_before_replace):
            result = call('edit', 'steer_worker_chain', run=self.run, mode='append', stage=1, text='Late instruction')
        self.assertTrue(stopped.is_set())
        self.assertIn('error', result)
        self.assertEqual(self.other.rows(), before)
        self.assertFalse(self.store.checkpoint(self.run, 1, seal=True))

    def test_live_opt_out_retires_learning_before_followup_tools(self):
        from devtonic_suite import learning
        app, _ = self.model_chain_turn()
        plan = app.chat.workspace.plan
        plan.learning = Mock()
        plan.schemas.extend(learning.SCHEMAS)
        plan.worker_steer = Mock(return_value='Do not save lessons about these files.')
        messages = []
        plan.execute(NS(tool_calls=[NS(id='x', function=NS(name='list_files', arguments='{}'))]), messages, 'test')
        self.assertIn('Do not save', messages[-1]['content'])
        self.assertIsNone(plan.learning)
        self.assertFalse(set(learning.LABELS) & {s['name'] for s in plan.schemas})

    def test_native_request_confirms_the_exact_revision_and_rechecks(self):
        app = self.desk()
        redact = NS(redact_sensitive_text=lambda text, **kw: text)
        self.enterContext(patch.dict(sys.modules, {'agent.redact': redact}))
        self.launch()
        self.store.begin_stage(self.run, 1, 'one')
        app.chains.poll(app, force=True)
        def change(*args):
            self.other.steer(self.args(2))
            return True
        app.chains.approve.side_effect = change
        with self.assertRaises(ProjectError):
            app.handle(app.epoch, 'workers.steer', self.args())
        app.chains.approve.side_effect = None
        app.chains.approve.return_value = True
        receipt = app.handle(app.epoch, 'workers.steer', self.args())
        self.assertTrue(receipt['ok'])
        self.assertEqual(app.chains.approve.call_args.args[4], 'steer')
        self.assertIn('Use short names', app.chains.approve.call_args.args[-1])
        self.assertIn('Use short names', self.store.checkpoint(self.run, 1, seal=True))
        self.assertFalse(self.store.checkpoint(self.run, 1, seal=True))

    def test_chat_requires_verified_prior_status_and_separate_native_consent(self):
        app, call = self.model_chain_turn()
        self.launch()
        self.store.begin_stage(self.run, 1, 'one')
        args = dict(run=self.run, stage=1, mode='append', text='Use this private direction')
        self.assertIn('error', call('too-early', 'steer_worker_chain', **args))
        status = call('watch', 'read_worker_status')['runs'][0]
        self.assertTrue(status['steering']['accepting'])
        self.assertNotIn('pr', status['steering'])
        receipt = call('steer', 'steer_worker_chain', **args)
        self.assertTrue(receipt['ok'], receipt)
        self.assertEqual(app.chat.approve.call_args.args[4], 'steer')
        self.assertNotIn(args['text'], str(self.other.rows()))
        self.assertNotIn(args['text'], str(receipt))
        self.assertIn(args['text'], self.store.checkpoint(self.run, 1))
        self.assertIn('error', call('stale', 'steer_worker_chain', **args))

    def test_same_batch_status_and_denied_updates_cannot_be_replayed(self):
        app, call = self.model_chain_turn()
        self.launch()
        self.store.begin_stage(self.run, 1, 'one')
        args = dict(run=self.run, stage=1, mode='append', text='New target')
        plan = app.chat.workspace.plan
        calls = [NS(id=name, function=NS(name=name, arguments=json.dumps(params))) for name, params in (
            ('read_worker_status', {}), ('steer_worker_chain', args))]
        messages = []
        plan.execute(NS(tool_calls=calls), messages, 'test')
        self.assertIn('error', json.loads(messages[-1]['content']))
        app.chat.approve.side_effect = lambda *a: a[4] != 'steer'
        self.assertIn('denied', call('decline', 'steer_worker_chain', **args)['error'])
        call('refresh', 'read_worker_status')
        self.assertIn('error', call('retry', 'steer_worker_chain', **args))
        self.assertEqual([c.args[4] for c in app.chat.approve.call_args_list], ['worker_status', 'steer'])
        self.assertFalse(self.store.checkpoint(self.run, 1, seal=True))

    def test_launch_freezes_effort_and_explains_workflow_without_authorizing_git(self):
        app, call = self.model_chain_turn()
        app.chat.workspace.options['agent.reasoning_effort'] = 'high'
        call('observe', 'read_worker_status')
        result = call('start', 'start_worker_chain', steps=self.steps, workflow=True)
        self.assertEqual(result['status'], 'dispatched', result)
        prompt = app.chains.confirm.call_args.args[0]
        self.assertIn('PR workflow', prompt)
        self.assertIn('Reasoning effort: high', prompt)
        options = app.chains.spawn.call_args.kwargs
        self.assertEqual(options['effort'], 'high')
        self.assertIs(options['steerable'], True)
        self.assertIs(options['workflow'], True)
        app.chains.approve.assert_not_called()

    def test_changed_chain_never_offers_stale_recovery_after_failure(self):
        app = self.desk()
        run = app.chains.start(app, self.steps)
        self.run, self.other = run, self.journal()
        with self.other.claim(run):
            self.other.enable_steering(run, queue=False, workflow=False)
            self.other.steer(self.args(2, 'replace', 'Revised target'))
            self.other.fail(run, 'Verify project state.')
        app.chains.poll(app, force=True)
        self.assertNotIn('recovery', app.chains.state)
        self.assertNotIn('Revised target', repr(app.chains.state))
        self.assertIn('Verify project state.', app.chains.state['runs'][0]['detail'])

    def test_at_answer_use_only_leftover_credit_and_never_return_a_stale_done(self):
        from devtonic_suite.workspace import Workspace
        session = Mock()
        self.enterContext(patch.dict(sys.modules, {'devtonic_suite.studio_agent': NS(StudioSession=session)}))
        self.enterContext(patch('devtonic_suite.workspace.connections.runtime_provider', return_value='local'))
        for credit in (0, 2):
            ws = Workspace()
            ws.options = {'instructions': '', 'agent.max_turns': 7}
            ws.project, ws.project_access, ws.approve = self.project, True, Mock(return_value=True)
            ws.worker_check = ws.worker_preflight = Mock()
            ws.worker_steer = Mock(side_effect=['Add coverage', ''])
            def turn(session, prompt):
                ws.plan.rounds_left = credit
                return 'STATUS: DONE\n' + prompt
            with patch.object(ws, '_run_turn', side_effect=turn) as ask:
                ws._ask((self.root, 'demo', 'custom'), 'First', None)
            result = ws.receive()
            if credit:
                self.assertEqual(ask.call_count, 2)
                self.assertIn('Add coverage', result[1])
                self.assertEqual(session.return_value.configure.call_args.args[0]['agent.max_turns'], credit)
            else:
                self.assertEqual(result[0], 'worker_blocked')
                self.assertEqual(ask.call_count, 1)
