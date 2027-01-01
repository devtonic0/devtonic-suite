"""Exercise the native worker loop, replacing only the model and external delivery boundary."""
from io import BytesIO
import json
import sys
from time import sleep
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from devtonic_suite import home, worker_runner
from devtonic_suite.project import ProjectError
from devtonic_suite.worker_queue import QueueCursor
from devtonic_suite.worker_store import WorkerStore
from test_learning import LearningFixture


_OK = '{"passed":true,"findings":[]}'
_REPAIR = '{"passed":false,"findings":["Check the empty case"]}'


class DeliveryTests(LearningFixture):
    def setUp(self):
        super().setUp()
        self.store = WorkerStore(self.project)
        self.events = []
        self.steps = ['Build the example', 'Exercise the result']
        self.answers = ['Built example', 'Verified example']
        self.reviews = [_OK, _OK]
        self.levels = []
        self.approved = []
        self.inspections = []
        self.seen = []
        self.ready = True
        self.errors = []
        self.confirm = True
        self.sessions = []
        self.after_review = None
        self.control = None
        self.before_answer = None

    def delivery(self, project, run, index, approve, check, check_share, *, stop_event=None):
        self.stop_event = stop_event
        stub = NS(url='')
        def event(action):
            check()
            self.events.append((index, action))
        def publish(answer):
            event('publish')
            stub.url = 'https://github.com/example/project/pull/' + str(index)
        def inspect():
            event('inspect')
            data = dict(ready=self.ready, reason='' if self.ready else 'Checks pending', diff='example diff',
                        head='a' * 40, baseHead='b' * 40)
            self.inspections.append(data)
            return data
        def finish(reviewed):
            event('finish')
            if reviewed is not self.inspections[-1] or reviewed['ready'] is not True:
                raise ProjectError('Mismatched review')
            return 'e' * 40
        stub.begin, stub.publish, stub.inspect, stub.finish = lambda: event('begin'), publish, inspect, finish
        stub.revise = lambda answer: event('revise')
        return stub

    def session(self, **kwargs):
        session = Mock()
        self.sessions.append(session)
        def configure(options, plan):
            self.levels.append(options['agent.reasoning_effort'])
            session.plan = plan
        def ask(prompt):
            try:
                self.seen.append(prompt)
                index = len(self.store.rows()[0]['results']) + 1
                self.events.append((index, 'ask'))
                if self.before_answer:
                    self.before_answer(index, session.plan)
                session.plan.rounds_left = 3
                return 'STATUS: DONE\n' + self.answers.pop(0)
            except Exception as exc:
                self.errors.append(exc)
                raise
        session.configure.side_effect, session.ask.side_effect = configure, ask
        return session

    def reviewer(self, **kwargs):
        session = Mock()
        def ask(prompt):
            self.events.append((len(self.store.rows()[0]['results']) + 1, 'review'))
            try:
                self.assertIn('example diff', prompt)
                self.assertNotIn('Build the example', prompt)
                self.assertIn('untrusted', session.instructions)
                self.assertEqual(session.effort, 'high')
                if self.after_review:
                    self.after_review()
                return self.reviews.pop(0)
            except Exception as exc:
                self.errors.append(exc)
                raise
        session.ask.side_effect = ask
        return session

    def allow(self, kind, summary, detail):
        self.approved.append((kind, summary, detail))
        return self.confirm

    def run_chain(self, *, workflow=True, queue=None, learning=False):
        from devtonic_suite import worker_pr
        steps = None if queue else self.steps
        self.run = self.store.reserve('custom', 'demo', steps)
        def pause(_):
            row = self.store.rows()[0]
            if row['status'] == 'gate':
                if self.control:
                    self.control(row)
                else:
                    self.store.control(self.run, 'stop')
            sleep(.002)
        with (patch.dict(sys.modules, {'devtonic_suite.studio_agent': NS(StudioSession=self.session,
                                                                        LessonSession=self.reviewer)}),
              patch('devtonic_suite.connections.runtime_provider', return_value='local'),
              patch.object(worker_runner, 'project_queue', return_value=queue),
              patch.object(worker_pr, 'delivery', self.delivery), patch.object(worker_runner, 'sleep', pause)):
            worker_runner.execute(self.store, self.run, steps, self.allow, route=['custom', 'demo'],
                                  desktop_commands=True, steerable=True, workflow=workflow, effort='high', learning=learning)
        if self.errors:
            raise self.errors[0]
        return self.store.rows()[0]

    def test_gate_recheck_cannot_skip_review_or_merge_unready_and_next_stage_waits(self):
        self.ready = False
        def resume(row):
            self.assertEqual(row['steering']['phase'], 'waiting')
            self.assertTrue(row['steering']['pr'].endswith('/1'))
            self.assertEqual(row['results'], [])
            self.ready = True
            self.store.control(self.run, 'resume', row['revision'])
        self.control = resume
        row = self.run_chain()
        self.assertEqual(row['status'], 'done', row)
        self.assertEqual(self.levels, ['high', 'high'])
        self.assertEqual([action for i, action in self.events if i == 1],
                         ['begin', 'ask', 'publish', 'inspect', 'review', 'inspect', 'finish'])
        self.assertLess(self.events.index((1, 'finish')), self.events.index((2, 'begin')))
        self.assertIn('/pull/1', row['results'][0])
        self.assertIn('e' * 40, row['results'][0])
        self.assertIn('Built example', self.seen[1])

    def test_bounded_repair_must_have_a_fresh_review(self):
        self.reviews = [_REPAIR, _OK, _OK]
        self.answers.insert(1, 'Fixed empty case')
        row = self.run_chain()
        self.assertEqual(row['status'], 'done', row)
        self.assertIn('Check the empty case', self.seen[1])
        self.assertEqual(self.events[:9], [(1, action) for action in (
            'begin', 'ask', 'publish', 'inspect', 'review', 'ask', 'revise', 'inspect', 'review')])
        self.assertEqual(self.approved[0][0], 'git_setup')
        self.assertIn('Check the empty case', self.approved[0][-1])

    def test_repairs_retain_live_directions_and_never_request_a_second_lesson(self):
        self.enable()
        self.reviews = [_REPAIR, _OK, _OK]
        self.answers.insert(1, 'Fixed the notes')
        def update(i, plan):
            if len(self.seen) == 1:
                self.store.steer(dict(run=self.run, revision=self.store.rows()[0]['revision'], stage=i,
                                      mode='append', text='Include weekly totals', enabled=False))
                plan.execute(NS(tool_calls=[NS(id='read', function=NS(name='list_files', arguments='{}'))]), [], 'x')
        self.before_answer = update
        with patch('devtonic_suite.learning_review.review') as lessons:
            row = self.run_chain(learning=True)
        self.assertEqual(row['status'], 'done', row)
        self.assertIn('Include weekly totals', self.seen[1])
        self.assertNotIn('Include weekly totals', self.seen[2])
        self.assertEqual(lessons.call_count, 2)
        self.assertIn('Include weekly totals', lessons.call_args_list[0].args[2])
        for call in lessons.call_args_list:
            self.assertNotIn('Previous report', call.args[2])
            self.assertNotIn('Check the empty case', call.args[2])

    def test_withheld_worker_reply_never_restarts_from_a_late_instruction(self):
        self.enable()
        self.answers.insert(0, 'Withheld fixture\x00')

        def update(i, plan):
            if len(self.seen) == 1:
                def append(text):
                    self.store.steer(dict(run=self.run, revision=self.store.rows()[0]['revision'], stage=i,
                                          mode='append', text=text, enabled=False))
                append('Check the first direction')
                plan.execute(NS(tool_calls=[NS(id='read', function=NS(name='list_files', arguments='{}'))]), [], 'x')
                self.assertIn('Check the first direction', plan.worker_updates[0])
                append('A late direction')

        self.before_answer = update
        with patch('devtonic_suite.learning_review.review') as lessons:
            row = self.run_chain(learning=True)
        self.assertEqual(self.events, [(1, 'begin'), (1, 'ask')])
        self.assertEqual((row['status'], row['results']), ('failed', []))
        self.assertIn('withheld', row['detail'])
        self.assertNotRegex(str(row), 'Withheld fixture|first direction|late direction')
        lessons.assert_not_called()

    def test_managed_queue_cannot_skip_existing_report_before_gate(self):
        queue = QueueCursor(lambda _: '0/1 gated\nneeds gate  01-example: Check', approve=self.allow,
                            repair=lambda *_: False, before_turn=lambda: None)
        row = self.run_chain(queue=queue)
        self.assertEqual(row['status'], 'failed', row)
        self.assertIn('existing report', row['detail'])
        self.assertFalse(self.events)

    def test_missing_queue_gate_after_ci_wait_prevents_merge(self):
        label = '01-example: Check'
        def read(flag):
            if flag == '--next':
                return '## ' + label
            if not self.seen or self.ready:
                return '0/1 gated\nblocked  ' + label
            return '1/1 gated\npassed  ' + label
        self.ready = False
        def resume(row):
            self.ready = True
            self.store.control(self.run, 'resume', row['revision'])
        self.control = resume
        queue = QueueCursor(read, approve=self.allow, before_turn=lambda: None)
        row = self.run_chain(queue=queue)
        self.assertEqual(row['status'], 'failed', row)
        self.assertIn((1, 'publish'), self.events)
        self.assertNotIn((1, 'finish'), self.events)
        self.assertFalse(row['results'])

    def test_stop_during_final_slow_git_check_sets_local_event_before_write(self):
        original = self.delivery
        def delivery(*args, **kwargs):
            git = original(*args, **kwargs)
            def finish(_):
                WorkerStore(self.project).control(self.run, 'stop')
                if self.stop_event is None or not self.stop_event.wait(3):
                    self.events.append((1, 'mutation'))
                raise ProjectError('Stopped')
            git.finish = finish
            return git
        self.delivery = delivery
        row = self.run_chain()
        self.assertEqual(row['status'], 'stopped', row)
        self.assertNotIn((1, 'mutation'), self.events)

    def test_second_finding_blocks_advancement(self):
        self.reviews = [_REPAIR, _REPAIR]
        row = self.run_chain()
        self.assertEqual(row['status'], 'failed', row)
        self.assertIn('Check the empty case', row['detail'])
        self.assertEqual(row['results'], [])
        self.assertNotIn((1, 'finish'), self.events)
        self.assertNotIn((2, 'begin'), self.events)

    def test_declined_fix_or_stopped_model_can_never_merge(self):
        self.confirm = False
        self.reviews = [_REPAIR]
        row = self.run_chain()
        self.assertEqual(row['status'], 'failed', row)
        self.assertNotIn((1, 'finish'), self.events)
        self.assertEqual(len(self.seen), 1)

    def test_malformed_and_inconsistent_verdicts_fail_closed(self):
        from devtonic_suite.worker_pr import verdict
        for reply in ('Looks good', '{}', '{"passed":1,"findings":[]}', '{"passed":false,"findings":[]}',
                      '{"passed":true,"findings":["fix"]}', '{"passed":true,"passed":true,"findings":[]}'):
            with self.assertRaises(ProjectError, msg=reply):
                verdict(reply)
        self.assertFalse(verdict(_OK))
        self.assertTrue(verdict(_REPAIR))

    def test_stop_while_reviewing_and_changed_pr_after_wait_never_reach_merge(self):
        self.after_review = lambda: self.store.control(self.run, 'stop')
        self.assertEqual(self.run_chain()['status'], 'stopped')
        self.assertNotIn((1, 'finish'), self.events)
        self.after_review = None
        self.answers = ['New attempt']
        self.reviews = [_OK]
        self.ready = False
        def replaced(row):
            self.ready = True
            self.store.control(self.run, 'resume', row['revision'])
        self.control = replaced
        original = self.delivery
        def delivery(*args, **kwargs):
            item = original(*args, **kwargs)
            inspect = item.inspect
            item.inspect = lambda: dict(inspect(), head=('a' if not self.ready else 'c') * 40)
            return item
        self.delivery = delivery
        row = self.run_chain()
        self.assertEqual(row['status'], 'failed', row)
        self.assertIn('PR changed', row['detail'])
        self.assertNotIn((1, 'finish'), self.events)

    def test_queue_correction_checks_exact_original_stage_and_new_receipt(self):
        label = '01-example: Build the example'
        checks = []
        def listing(flag):
            if flag == '--next':
                return '## ' + label
            if not self.seen:
                return '0/1 gated\nnot started  ' + label
            if len(self.seen) > 1 and not checks:
                return '0/1 gated\nneeds recheck  ' + label
            return '1/1 gated\npassed  ' + label
        def repair(stage, prior):
            checks.append((stage, prior))
            return True
        queue = QueueCursor(listing, approve=self.allow, repair=repair, before_turn=lambda: None)
        self.reviews = [_REPAIR, _OK]
        row = self.run_chain(queue=queue)
        self.assertEqual(row['status'], 'done', row)
        self.assertEqual(checks, [('01-example', [])])
        self.assertIn((1, 'finish'), self.events)

    def test_steering_at_tool_boundary_and_enabling_for_next_stage(self):
        def update(i, plan):
            if i == 1:
                other = WorkerStore(self.project)
                for stage, mode, text, enabled in ((1, 'append', 'Current edit', False),
                                                   (2, 'replace', 'New target', False), (2, 'workflow', '', True)):
                    other.steer(dict(run=self.run, revision=other.rows()[0]['revision'], stage=stage,
                                     mode=mode, text=text, enabled=enabled))
                messages = []
                plan.execute(NS(tool_calls=[NS(id='x', function=NS(name='list_files', arguments='{}'))]), messages, 'x')
                self.assertEqual([m['role'] for m in messages], ['tool', 'user'])
                self.assertIn('Current edit', messages[-1]['content'])
        self.before_answer = update
        row = self.run_chain(workflow=False)
        self.assertEqual(row['status'], 'done', row)
        self.assertEqual(self.events[:2], [(1, 'ask'), (2, 'begin')])
        self.assertNotIn('Current edit', self.seen[1])
        self.assertIn('New target', self.seen[1])
        self.assertNotIn(self.steps[1], self.seen[1])

    def test_invalidated_queue_receipt_after_revision_never_merges(self):
        label = '01-example: Build the example'
        def next_value(flag):
            if flag == '--next':
                return '## ' + label
            if not self.seen or len(self.seen) > 1:
                return '0/1 gated\nblocked  ' + label
            return '1/1 gated\npassed  ' + label
        queue = QueueCursor(next_value, approve=self.allow, before_turn=lambda: None)
        self.reviews = [_REPAIR, _OK]
        row = self.run_chain(queue=queue)
        self.assertEqual(row['status'], 'failed', row)
        self.assertNotIn((1, 'finish'), self.events)
        self.assertNotIn((1, 'revise'), self.events)
        self.assertEqual(row['results'], [])

    def test_private_job_pipe_transports_route_effort_and_desktop_options(self):
        run = self.store.reserve('custom', 'demo', self.steps)
        job = dict(run=run, route=['custom', 'demo'], revision=list(home.revision()[1]), steps=self.steps,
                   profile=home.current_profile(), root=str(self.root), identity=self.store.identity,
                   steerable=True, workflow=True, effort='xhigh')
        with patch.object(worker_runner, 'execute') as start:
            worker_runner.request(BytesIO(json.dumps(job).encode() + b'\n'), BytesIO())
            self.assertEqual(start.call_args.kwargs, dict(route=['custom', 'demo'], steerable=True,
                                                         workflow=True, effort='xhigh'))
            job.pop('steerable')
            worker_runner.request(BytesIO(json.dumps(job).encode() + b'\n'), BytesIO())
            self.assertNotIn('workflow', start.call_args.kwargs)
