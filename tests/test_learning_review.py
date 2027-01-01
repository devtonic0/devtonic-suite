"""Verified work should teach future turns without replaying or blocking them."""
import json
from contextlib import nullcontext
import sys
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from devtonic_suite import preferences, worker_chains, worker_runner, workspace, workspace_command
from devtonic_suite.studio import Studio
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.worker_store import WorkerStore
if __package__:
    from .test_learning import LearningFixture, SKILL, MEMORY, HELPER
else:
    from test_learning import LearningFixture, SKILL, MEMORY, HELPER


LESSON = {'kind': 'skill', 'name': SKILL['name'], 'description': SKILL['description'], 'content': SKILL['content']}


class LearningReviewTests(LearningFixture):
    def setUp(self):
        super().setUp()
        self.enable()
        self.ws = workspace.Workspace()
        self.addCleanup(self.close)
        self.ws.options = preferences.Preferences().runtime()
        self.ws.project_access = True
        self.ws.project = self.project
        self.ws.approve = lambda plan, *args: self.approve(*args)
        self.sessions = []
        self.counts = []
        self.reviews = []
        self.lesson = json.dumps(LESSON)
        self.actions = 3
        self.commands = []
        self.answer = 'Tests passed before packaging.'
        self.started, self.release = Event(), Event()
        self.release.set()
        self.record = self.enterContext(patch.object(workspace.accounting, 'record'))
        self.enterContext(patch.object(workspace.connections, 'runtime_provider', return_value='local'))
        self.enterContext(patch.dict(sys.modules, {'devtonic_suite.studio_agent': NS(
            StudioSession=self.foreground, LessonSession=self.reviewer)}))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError))
        (self.root / 'summary.md').write_text('private tool output marker')

    def close(self):
        self.release.set()
        if self.ws.busy:
            self.ws.stop()
            self.finish()
        self.ws.reset()

    def foreground(self, **route):
        session = Mock()
        self.sessions.append(session)
        def configure(options, plan):
            session.plan = plan
        def ask(prompt):
            self.plan = session.plan
            self.plan.rounds_left = 3
            self.counts.append(self.plan.references(prompt))
            if self.plan.learning:
                for _ in range(self.actions):
                    self.call('read_file', path='summary.md')
                for command in self.commands:
                    self.call('terminal', command=command)
            return self.answer
        session.configure.side_effect, session.ask.side_effect = configure, ask
        return session

    def reviewer(self, **route):
        self.assertEqual(route['project_root'], self.root)
        self.assertEqual(route['provider'], 'local')
        self.assertEqual(route['model'], 'demo')
        session = self.review_session = Mock()
        def ask(text):
            self.reviews.append(text)
            self.started.set()
            self.release.wait(5)
            if isinstance(self.lesson, Exception):
                raise self.lesson
            return self.lesson
        session.ask.side_effect = ask
        session.cancel.side_effect = self.release.set
        return session

    def finish(self):
        end = monotonic() + 8
        while monotonic() < end:
            result = self.ws.receive()
            if result is not None:
                return result
            sleep(.01)
        self.fail('Turn did not finish')

    def send(self, text='Check the release', **options):
        self.ws.send(self.root, 'demo', 'custom', text, **options)
        self.assertEqual(self.finish(), ('answer', self.answer))

    def test_one_separate_review_can_create_and_improve_a_skill_without_raw_results(self):
        self.send()
        self.assertEqual(len(self.reviews), 1)
        self.assertEqual(self.record.call_count, 2)
        self.assertNotIn('private tool output marker', self.reviews[0])
        self.assertIn(self.answer, self.reviews[0])
        self.assertIn('Check the release', self.reviews[0])
        self.review_session.close.assert_called_once()
        saved = self.library().read()['entries']
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]['origin'], 'review')
        self.ws.reset()
        self.lesson = json.dumps(dict(LESSON, content='Always verify release tests before packaging.'))
        self.send('Check the release again')
        self.assertEqual(len(self.sessions), 2)
        self.assertIn(SKILL['name'], self.counts[-1])
        self.assertIn(SKILL['content'], self.reviews[-1])
        rows = self.library().read()['entries']
        self.assertEqual(len(rows), 1)
        self.assertIn('Always verify', rows[0]['content'])

    def test_review_checks_the_entire_answer_before_shortening_or_billing(self):
        original = self.library().read()
        prefix = 'Verified release. ' * 180
        for tail in ('password=fixture-only', '\x00', '\ud800', 'ephemeral-private-marker',
                     'DEVTONIC_ENV_REQUEST: EXAMPLE', '[omitted]'):
            with self.subTest(tail=tail):
                self.answer = prefix + tail
                self.record.reset_mock()
                self.send()
                self.assertEqual(self.record.call_count, 1)  # Only the foreground turn.
                self.assertEqual(len(self.reviews), 0)
                self.assertEqual(self.library().read(), original)
        self.answer = prefix + 'All done.'
        self.send()
        self.assertEqual(json.loads(self.reviews[-1])['answer'], self.answer[:2800])

    def test_review_checks_private_request_text_even_beyond_the_excerpt(self):
        self.send('Check the release. ' * 100 + 'ephemeral-private-marker')
        self.assertEqual(self.record.call_count, 1)
        self.assertFalse(self.reviews)
        self.assertFalse(self.library().read()['entries'])

    def test_approved_edit_does_not_make_a_user_skill_editable_by_review(self):
        self.save(SKILL)
        self.turn()
        self.call('suite_skill_view', scope='project', kind='skill', name=SKILL['name'])
        updated = dict(SKILL, content='Check the package twice.')
        self.assertTrue(self.call('suite_skill_manage', action='replace', **updated)['ok'])
        original = self.library().read()
        self.send()
        self.assertEqual(json.loads(self.reviews[0])['editable'], [])
        self.assertEqual(self.library().read(), original)

    def test_learn_from_verified_foreground_fix_not_an_unrelated_command_or_denial(self):
        self.actions = 0
        self.commands = ['make check', 'make build']
        with patch.object(workspace_command, 'run', side_effect=[(2, 'fixture failure'), (0, 'ok')]):
            self.send()
        self.assertFalse(self.reviews)
        self.commands = ['make check', 'make check']
        with patch.object(workspace_command, 'run', side_effect=[(2, 'fixture failure'), (0, 'ok')]):
            self.send()
        self.assertEqual(len(self.reviews), 1)
        self.assertTrue(json.loads(self.reviews[0])['corrected'])
        self.assertNotIn('fixture failure', self.reviews[0])
        self.assertTrue(self.plan.tool_failed, 'Optional learning must not rewrite foreground tool history')

    def test_failed_incomplete_or_untrusted_review_does_not_replace_user_content_or_change_answer(self):
        self.save(SKILL)
        original = self.library().read()
        replies = ('{}', 'malformed', '[]', RuntimeError('do not expose'), json.dumps(dict(LESSON, content='Replace')),
                   json.dumps(dict(LESSON, scope='global')), json.dumps(HELPER), json.dumps(dict(LESSON, kind='tool')),
                   json.dumps(dict(LESSON, name='new', content='ephemeral-private-marker')))
        for reply in replies:
            self.lesson = reply
            self.send()
            self.assertEqual(original, self.library().read())
            self.assertNotIn('do not expose', str(self.plan.activity))
        self.assertEqual(len(self.reviews), len(replies))

    def test_stop_during_review_cancels_only_the_disposable_reviewer_and_does_not_save(self):
        self.release.clear()
        self.ws.send(self.root, 'demo', 'custom', 'Check release')
        self.assertTrue(self.started.wait(3))
        self.ws.stop()
        self.assertEqual(self.finish()[0], 'stopped')
        self.review_session.cancel.assert_called_once()
        self.assertFalse(self.library().read()['entries'])

    def test_short_read_only_disabled_chat_only_and_phone_turns_do_not_review_or_disclose(self):
        self.save(dict(MEMORY, kind='memory'))
        self.actions = 1
        self.send('Hello')
        self.assertIn(MEMORY['content'], self.counts[-1])
        self.actions = 3
        self.enable(review=False)
        self.send()
        self.assertIn(MEMORY['content'], self.counts[-1])
        self.enable()
        for options in ({'phone_admission': nullcontext(), 'phone_work': True}, {'phone_admission': nullcontext()}, {}):
            self.ws.project_access = bool(options)
            self.send(**options)
            self.assertIsNone(self.plan.learning)
            self.assertEqual(self.counts[-1], '')
        self.ws.project_access = True
        self.send('Check the release but do not save any lessons.')
        self.assertFalse(self.reviews)

    def test_stale_or_disabled_library_cannot_receive_late_review(self):
        self.release.clear()
        self.ws.send(self.root, 'demo', 'custom', 'Check release')
        self.assertTrue(self.started.wait(3))
        self.enable(enabled=False)
        self.release.set()
        self.assertEqual(self.finish(), ('answer', self.answer))
        self.assertFalse(self.library().read()['entries'])

    def test_desktop_approval_and_phone_admission_are_distinct_for_both_kinds_of_chain(self):
        chains = worker_chains.Chains(self.root, Mock(return_value=True), Mock())
        app = Studio(ChatController(factory=Mock(), approve=Mock()), chains=chains)
        self.addCleanup(app.close)
        app.chat.default_route = ('custom', 'demo')
        app.choose(self.project, remember=False)
        with patch.object(chains, 'spawn') as spawn, patch.object(worker_chains, 'read_selector'):
            for remote in (True, False):
                for steps in (['Check'], None):
                    opts = {'phone_admission': nullcontext()} if remote else {}
                    run = chains.start(app, steps, **opts)
                    self.assertIs(spawn.call_args.kwargs.get('learning', False), not remote)
                    if not remote:
                        self.assertIn('Skills & Tools', chains.confirm.call_args.args[0])
                    chains.store.fail(run, 'End fixture')

    def test_actual_worker_loop_shares_learning_across_fresh_stages_only_with_desktop_scope(self):
        self.answer = 'STATUS: DONE\nRelease tests passed.'
        store = WorkerStore(self.project)
        for desktop in (False, True):
            self.counts.clear()
            self.reviews.clear()
            steps = ['Check the release', 'Check the release again']
            run = store.reserve('custom', 'demo', steps)
            with patch.object(worker_runner, 'sleep', lambda _: sleep(.005)):
                worker_runner.execute(store, run, steps, self.approve, route=['custom', 'demo'],
                                      desktop_commands=desktop, learning=desktop)
            self.assertEqual(store.rows()[0]['status'], 'done')
            self.assertEqual(len(self.counts), 2)
            self.assertEqual(len(self.reviews), 2 if desktop else 0)
            self.assertEqual(SKILL['name'] in self.counts[1], desktop)

    def test_corrections_in_short_chat_can_learn_preferences_and_do_not_copy_a_report(self):
        self.actions = 0
        self.lesson = json.dumps(dict(kind='memory', name='format', description='Formatting', content='Use compact diffs.'))
        self.send('Please remember: use compact diffs.')
        self.assertEqual(self.library().read()['entries'][0]['content'], 'Use compact diffs.')
        self.assertEqual(len(self.reviews), 1)
