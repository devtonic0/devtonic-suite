"""Same-stage handoff recovery with disposable projects and scripted Agent replies."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import sleep
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, project_command, project_tools, worker_runner, workspace_command
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.turn_plan import TurnPlan
from devtonic_suite.worker_store import WorkerStore


_REASON = 'Missing the comparison needed to confirm the release notes.'
_BLOCKED = 'STATUS: BLOCKED\n' + _REASON
_DONE = 'STATUS: DONE\nThe saved comparison confirms the release notes.'


def _todo(*, store, todos=None, merge=False):
    if todos is not None:
        if not merge:
            store.clear()
        for row in todos:
            store.setdefault(row['id'], {}).update(row)
    return json.dumps({'todos': list(store.values())})


class WorkerResolutionTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        keep = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, keep, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        home.initialize()
        self.root = user / 'Custom assignment'
        self.root.mkdir()
        (self.root / 'HANDOFF.md').write_text('Saved comparison: the two release notes agree.')
        self.project = Project(self.root)
        self.enterContext(patch.dict(sys.modules, {
            'agent.redact': NS(redact_sensitive_text=lambda s, **kw: s.replace('withheld-fixture', '***')),
            'tools.todo_tool': NS(TodoStore=dict, todo_tool=_todo),
        }))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError))
        self.approve = Mock(return_value=True)
        self.command = self.enterContext(patch.object(project_command, 'run'))
        self.shell = self.enterContext(patch.object(workspace_command, 'run'))
        self.messages = []

    def plan(self, **scope):
        plan = TurnPlan()
        plan.bind(self.project, self.approve, Event(), **(scope or {'custom_worker': True}))
        plan.rounds_left = 7
        return plan

    def call(self, plan, name, **args):
        tool = NS(id=str(len(self.messages)), function=NS(name=name, arguments=json.dumps(args)))
        plan.execute(NS(tool_calls=[tool]), self.messages, 'fixture')
        return json.loads(self.messages[-1]['content'])

    def missing(self, plan):
        self.assertTrue(self.call(plan, 'read_file', path='absent-comparison.md')['optional_input'])
        return _BLOCKED

    def chain(self, first, review, *, stop_on_review=False):
        store = WorkerStore(self.project)
        steps = ['Confirm the release notes.', 'Review the approved comparison.']
        run = store.reserve('custom', 'demo', steps)
        prompts, sessions, errors = [], [], []
        replies = iter((first, review, lambda _: 'STATUS: DONE\nReviewed.'))

        def create(**_):
            session = Mock()
            sessions.append(session)

            def configure(options, plan):
                session.plan = plan
                if stop_on_review and plan.checks.reviewing:
                    WorkerStore(self.project).control(run, 'stop')

            def ask(prompt):
                prompts.append(prompt)
                session.plan.rounds_left = 3
                try:
                    return next(replies)(session.plan)
                except Exception as error:
                    errors.append(error)
                    raise

            session.configure.side_effect, session.ask.side_effect = configure, ask
            return session

        with (patch.dict(sys.modules, {'devtonic_suite.studio_agent': NS(StudioSession=create)}),
              patch('devtonic_suite.connections.runtime_provider', return_value='local'),
              patch.object(worker_runner, 'sleep', lambda _: sleep(.005))):
            worker_runner.execute(store, run, steps, self.approve, route=['custom', 'demo'], desktop_commands=True)
        if errors:
            raise errors[0]
        return WorkerStore(self.project).rows()[0], prompts, sessions

    def test_saved_work_resolves_a_false_prerequisite_in_place_and_only_then_advances(self):
        checklist = [dict(id='a', content='Inspect notes', status='completed'),
                     dict(id='b', content='Verify comparison', status='in_progress'),
                     dict(id='c', content='Optional follow-up', status='pending')]

        def first(plan):
            self.call(plan, 'todo_list', todos=checklist, merge=False)
            return self.missing(plan)

        def review(plan):
            self.assertEqual({s['name'] for s in plan.schemas}, {'list_files', 'read_file', 'search_files'})
            self.assertTrue(plan.planning)
            self.assertEqual(plan._discovery, 1)
            self.assertEqual(plan.rows, checklist)
            self.assertIn('Saved comparison', self.call(plan, 'read_file', path='HANDOFF.md')['content'])
            self.call(plan, 'todo_list', todos=[{'id': 'b', 'status': 'completed'}], merge=True)
            return _DONE

        row, prompts, sessions = self.chain(first, review)
        self.assertEqual((row['status'], row['results']), ('done', [_DONE.splitlines()[1], 'Reviewed.']))
        self.assertEqual([s.ask.call_count for s in sessions], [2, 1])
        initial, followup = sessions[0].configure.call_args_list
        self.assertIs(initial.args[1], followup.args[1])
        self.assertEqual(followup.args[0]['agent.max_turns'], 3)
        for term in ('HANDOFF.md', 'todo_list', 'merge=true', 'verified', 'one concrete reason', 'STATUS: BLOCKED'):
            self.assertIn(term, prompts[1])
        self.assertNotIn('absent-comparison.md', prompts[1])
        self.assertIn(row['results'][0], prompts[2])
        self.assertNotRegex(prompts[2], 'Missing the comparison|Saved comparison:|Inspect notes')
        self.assertEqual(row['tasks'][0]['rows'], [checklist[0], dict(checklist[1], status='completed'), checklist[2]])
        self.shell.assert_not_called()
        self.command.assert_not_called()

    def test_correction_cannot_replace_an_existing_checklist_or_erase_earlier_progress(self):
        plan = self.plan()
        before = [dict(id='done', content='Check the notes', status='completed'),
                  dict(id='verify', content='Check the comparison', status='in_progress')]
        self.call(plan, 'todo_list', todos=before)
        self.missing(plan)
        self.assertIsNotNone(plan.correction(_BLOCKED))
        self.call(plan, 'read_file', path='HANDOFF.md')
        for todos in ([], [dict(before[1], status='completed')]):
            reply = self.call(plan, 'todo_list', todos=todos, merge=False)
            self.assertIn('merge=true', reply['error'])
            self.assertEqual(self.call(plan, 'todo_list')['todos'], before)
            self.assertEqual(plan.rows, before)
        self.call(plan, 'todo_list', todos=[{'id': 'verify', 'status': 'completed'}], merge=True)
        self.assertEqual(worker_runner.stage_result(_DONE, plan), _DONE.splitlines()[1])
        self.assertEqual(plan.rows, [before[0], dict(before[1], status='completed')])

    def test_malformed_handoff_still_gets_the_exact_pending_recheck(self):
        plan = self.plan()
        self.command.return_value = 1, 'failed'
        self.call(plan, 'terminal', command='make check')
        _, prompt = plan.correction('The verification failed. I need to fix it.')
        self.assertIn('"command": "make check"', prompt)
        with self.assertRaisesRegex(ProjectError, 'exit 1'):
            worker_runner.stage_result(_DONE, plan)
        self.command.return_value = 0, 'verified'
        self.call(plan, 'terminal', command='make check')
        self.assertEqual(worker_runner.stage_result(_DONE, plan), _DONE.splitlines()[1])

    def test_reconcile_in_progress_items_before_a_successful_handoff_without_repeating_project_work(self):
        def first(plan):
            self.call(plan, 'todo_list', todos=[dict(id='a', content='Inspect the notes', status='in_progress')])
            self.call(plan, 'read_file', path='HANDOFF.md')
            return _DONE

        def reconcile(plan):
            self.assertEqual(plan.schemas, [])
            self.assertTrue(plan.planning)
            self.call(plan, 'todo_list', todos=[dict(id='a', status='completed')], merge=True)
            return _DONE

        row, prompts, sessions = self.chain(first, reconcile)
        self.assertEqual(row['status'], 'done')
        self.assertEqual([s.ask.call_count for s in sessions], [2, 1])
        self.assertIn('merge=true', prompts[1])
        self.assertEqual(row['tasks'][0]['done'], 1)
        self.assertEqual(row['results'], [_DONE.splitlines()[1], 'Reviewed.'])

    def test_an_ignored_checklist_review_cannot_advance_even_with_new_evidence(self):
        active = dict(id='a', content='Verify comparison', status='in_progress')

        def first(plan):
            self.call(plan, 'todo_list', todos=[active])
            return answer

        def review(plan):
            if answer == _BLOCKED:
                self.call(plan, 'read_file', path='HANDOFF.md')
            self.assertEqual(self.call(plan, 'todo_list')['todos'], [active])
            return _DONE

        for answer in (_DONE, _BLOCKED):
            with self.subTest(answer=answer):
                row, prompts, sessions = self.chain(first, review)
                self.assertEqual((row['status'], row['results'], len(prompts), len(sessions)), ('failed', [], 2, 1))
                self.assertIn('in progress', row['detail'])
                self.assertEqual(row['tasks'][0]['rows'], [active])

    def test_format_review_can_reconcile_an_active_item_without_opening_project_tools(self):
        plan = self.plan()
        self.call(plan, 'todo_list', todos=[dict(id='a', content='Verify comparison', status='in_progress')])
        self.call(plan, 'read_file', path='HANDOFF.md')
        rounds, _ = plan.correction('Reviewed the comparison.')
        self.assertGreater(rounds, 1)
        self.assertFalse(plan.schemas)
        self.assertTrue(plan.planning)
        with self.assertRaisesRegex(ProjectError, 'in progress'):
            worker_runner.stage_result(_DONE, plan)
        self.call(plan, 'todo_list', todos=[dict(id='a', status='completed')], merge=True)
        self.assertEqual(worker_runner.stage_result(_DONE, plan), _DONE.splitlines()[1])

    def test_done_alone_no_content_or_repeating_old_evidence_cannot_clear_a_blocker(self):
        (self.root / 'empty.md').write_text('  \n')
        (self.root / 'hidden.md').write_text('withheld-fixture')
        for name, args in ((None, {}), ('list_files', {}), ('read_file', {'path': 'empty.md'}),
                           ('read_file', {'path': 'hidden.md'}), ('read_file', {'path': 'absent.md'}),
                           ('read_file', {'path': 'HANDOFF.md'}), ('search_files', {'query': 'no-such-matching-line'}),
                           ('search_files', {'query': 'HANDOFF', 'names': True}),
                           ('todo_list', {'todos': [dict(id='a', content='Claim', status='completed')]})):
            with self.subTest(tool=name, args=args):
                plan = self.plan()
                self.call(plan, 'read_file', path='HANDOFF.md')
                self.assertIsNotNone(plan.correction(_BLOCKED))
                if name:
                    self.call(plan, name, **args)
                with self.assertRaisesRegex(ProjectError, 'Missing the comparison') as failure:
                    worker_runner.stage_result(_DONE, plan)
                self.assertNotIn('confirms the release notes', str(failure.exception))
                self.assertIsNone(plan.correction(_BLOCKED))

    def test_unrelated_new_content_cannot_substitute_for_the_missing_comparison(self):
        (self.root / 'other.md').write_text('New unrelated material about release notes.')
        (self.root / 'HANDOFF.md').write_text('A comparison of color schemes.\nRelease notes are planned.')
        for name, args in (('read_file', dict(path='other.md')), ('read_file', dict(path='HANDOFF.md')),
                           ('search_files', dict(query='color schemes')), ('search_files', dict(query='notes'))):
            with self.subTest(name=name, args=args):
                plan = self.plan()
                _, prompt = plan.correction(self.missing(plan))
                result = self.call(plan, name, **args)
                self.assertTrue(result.get('content') or result.get('hits'))
                with self.assertRaisesRegex(ProjectError, 'Missing the comparison') as failure:
                    worker_runner.stage_result(_DONE, plan)
                self.assertNotRegex(prompt + str(failure.exception), 'other.md|unrelated material|color schemes')

    def test_only_unseen_matching_lines_count_across_pages_hits_and_shifted_previews(self):
        path = 'HANDOFF.md'
        line = 'Saved comparison of release notes: ' + 'agreed ' * 20 + 'end of record'
        (self.root / path).write_text('Header\n' + line + '\nUnrelated appendix.\n')
        page = 'read_file', dict(path=path)
        slice_ = 'read_file', dict(path=path, offset=2, limit=1)
        match = 'search_files', dict(query='Saved comparison')
        snippet = 'search_files', dict(query='end of record')
        for before, after in ((page, slice_), (slice_, page), (page, match), (match, page),
                              (snippet, match), (snippet, slice_), (slice_, match)):
            with self.subTest(before=before, after=after):
                plan = self.plan()
                old = self.call(plan, before[0], **before[1])
                self.assertTrue(old.get('content') or old.get('hits'))
                self.assertIsNotNone(plan.correction(_BLOCKED))
                new = self.call(plan, after[0], **after[1])
                self.assertTrue(new.get('content') or new.get('hits'))
                with self.assertRaisesRegex(ProjectError, 'Missing the comparison'):
                    worker_runner.stage_result(_DONE, plan)
        plan = self.plan()
        self.call(plan, 'read_file', path=path, limit=1)
        self.assertIsNotNone(plan.correction(_BLOCKED))
        self.call(plan, 'read_file', path=path)
        self.assertEqual(worker_runner.stage_result(_DONE, plan), _DONE.splitlines()[1])

    def test_line_coverage_uses_the_portable_path_not_its_spelling(self):
        plan = self.plan()
        self.call(plan, 'read_file', path='HANDOFF.md')
        self.assertIsNotNone(plan.correction(_BLOCKED))
        (self.root / 'HANDOFF.md').rename(self.root / 'handoff.md')
        self.assertTrue(self.call(plan, 'read_file', path='handoff.md')['ok'])
        with self.assertRaisesRegex(ProjectError, 'Missing the comparison'):
            worker_runner.stage_result(_DONE, plan)

    def test_named_prerequisite_binds_the_new_line_and_the_public_resolution(self):
        blocked = 'STATUS: BLOCKED\nMissing: migration matrix\nCheck the approved work.'
        done = 'STATUS: DONE\nVerified the migration matrix from saved work.'
        (self.root / 'summary.md').write_text('Migration steps.\nA matrix.\nMigration matrixes.\nMigration matrix: verified.')
        plan = self.plan()
        self.missing(plan)
        _, prompt = plan.correction(blocked)
        self.assertNotIn('migration matrix', prompt)
        self.call(plan, 'read_file', path='summary.md', limit=3)
        with self.assertRaisesRegex(ProjectError, 'Missing: migration matrix'):
            worker_runner.stage_result(done, plan)
        self.call(plan, 'search_files', query='Migration matrix:')
        with self.assertRaisesRegex(ProjectError, 'Missing: migration matrix'):
            worker_runner.stage_result(_DONE, plan)
        self.assertEqual(worker_runner.stage_result(done, plan), done.splitlines()[1])

    def test_search_evidence_uses_real_word_boundaries_even_after_preview_trimming(self):
        blocked = 'STATUS: BLOCKED\nMissing: migration matrix'
        done = 'STATUS: DONE\nVerified the migration matrix.'
        phrase = 'migration matrix'
        # Search shows up to 24 characters before the query and 96 in total.
        left = phrase.ljust(24) + 'record'
        right = 'record'.ljust(96 - len(phrase)) + phrase
        indented = '    record'.ljust(96 - len(phrase)) + phrase
        trimmed = 'record'.ljust(95 - len(phrase)) + phrase + ' '
        for before, excerpt, after, whole in (
                ('pré', left, '', False), ('-', left, '', False),
                ('', right, 'es', False), ('', indented, '語', False), ('', right, '_v2', False),
                ('prefix:', left, '', True), ('', right, '.', True),
                ('pré', (' ' + phrase).ljust(24) + 'record', '', True), ('', trimmed, 'next', True),
                ('', 'record: migration matrix', '', True)):
            with self.subTest(before=before, excerpt=excerpt, after=after):
                (self.root / 'HANDOFF.md').write_text(before + excerpt + after, encoding='utf-8')
                plan = self.plan()
                self.missing(plan)
                self.assertIsNotNone(plan.correction(blocked))
                project = plan.project_tools.project
                with patch.object(project, 'read', wraps=project.read) as read:
                    hit, = self.call(plan, 'search_files', query='record')['hits']
                    self.assertEqual(hit, dict(path='HANDOFF.md', line=1, preview=excerpt.strip()))
                    if whole:
                        self.assertEqual(worker_runner.stage_result(done, plan), done.splitlines()[1])
                    else:
                        with self.assertRaisesRegex(ProjectError, 'Missing: migration matrix'):
                            worker_runner.stage_result(done, plan)
                    self.assertEqual(read.call_count, 1)

    def test_a_serialized_preview_without_source_boundaries_cannot_verify_a_word(self):
        plan = self.plan()
        self.assertIsNotNone(plan.correction(self.missing(plan)))
        call = plan.project_tools.call
        with patch.object(plan.project_tools, 'call', side_effect=lambda *args: json.loads(json.dumps(call(*args)))):
            self.assertTrue(self.call(plan, 'search_files', query='Saved comparison')['hits'])
        self.call(plan, 'read_file', path='HANDOFF.md')  # Still the same observed line.
        with self.assertRaisesRegex(ProjectError, 'No new project evidence'):
            worker_runner.stage_result(_DONE, plan)

    def test_a_single_word_requires_the_actual_handoff_not_an_incidental_match(self):
        (self.root / 'example.md').write_text('A comparison of paint colors.')
        (self.root / 'HANDOFF.md').write_text('The comparison is confirmed.\n')
        plan = self.plan()
        self.missing(plan)
        self.assertIsNotNone(plan.correction('STATUS: BLOCKED\nMissing comparison. Cannot confirm the third step.'))
        self.call(plan, 'search_files', query='paint colors')
        with self.assertRaisesRegex(ProjectError, 'Missing comparison'):
            worker_runner.stage_result(_DONE, plan)
        self.call(plan, 'read_file', path='HANDOFF.md')
        self.assertEqual(worker_runner.stage_result(_DONE, plan), _DONE.splitlines()[1])

    def test_an_ambiguous_or_unnamed_prerequisite_cannot_be_selected_after_the_read(self):
        for reason in ('Need additional artifacts.', 'Missing: release notes\nMissing: approved baseline'):
            with self.subTest(reason=reason):
                plan = self.plan()
                self.missing(plan)
                plan.correction('STATUS: BLOCKED\n' + reason)
                self.call(plan, 'read_file', path='HANDOFF.md')
                with self.assertRaises(ProjectError) as failure:
                    worker_runner.stage_result(_DONE, plan)
                self.assertIn(reason, str(failure.exception))

    def test_explicit_missing_subject_cannot_be_a_single_word_or_a_fragment_of_another_line(self):
        for reason in ('Missing: comparison', 'Missing: comparison\nMissing: release notes'):
            with self.subTest(reason=reason):
                plan = self.plan()
                self.missing(plan)
                plan.correction('STATUS: BLOCKED\n' + reason)
                self.call(plan, 'read_file', path='HANDOFF.md')
                with self.assertRaisesRegex(ProjectError, 'Missing: comparison'):
                    worker_runner.stage_result(_DONE, plan)

    def test_verified_command_does_not_resolve_a_separate_missing_input(self):
        for corrected in (True, False):
            with self.subTest(corrected=corrected):
                plan = self.plan()
                self.command.side_effect = [(1, 'failed'), (0, 'checked')]
                self.call(plan, 'terminal', command='make check')
                if corrected:
                    self.call(plan, 'terminal', command='make check')
                _, prompt = plan.correction(_BLOCKED)
                if not corrected:
                    self.assertIn('"command": "make check"', prompt)
                    self.call(plan, 'terminal', command='make check')
                else:
                    self.assertNotIn('terminal', {s['name'] for s in plan.schemas})
                with self.assertRaisesRegex(ProjectError, 'Missing the comparison'):
                    worker_runner.stage_result(_DONE, plan)
                self.call(plan, 'read_file', path='HANDOFF.md')
                self.assertEqual(worker_runner.stage_result(_DONE, plan), _DONE.splitlines()[1])

    def test_actual_text_hit_is_evidence_but_no_unrelated_tool_is_admitted(self):
        for desktop in (True, False):
            for name, args in ((None, {}), ('terminal', {'command': 'make check'}),
                               ('write_file', {'path': 'new.md', 'content': 'no'}),
                               ('start_worker_chain', {'steps': ['no']})):
                with self.subTest(desktop=desktop, name=name):
                    plan = self.plan(custom_worker=True, desktop_commands=desktop)
                    self.missing(plan)
                    plan.planning = False
                    self.assertIsNotNone(plan.correction(_BLOCKED))
                    self.assertFalse(plan.planning)
                    self.assertTrue(self.call(plan, 'search_files', query='Saved comparison')['hits'])
                    if name:
                        self.assertIn('error', self.call(plan, name, **args))
                        with self.assertRaises(ProjectError):
                            worker_runner.stage_result(_DONE, plan)
                    else:
                        self.assertEqual(worker_runner.stage_result(_DONE, plan), _DONE.splitlines()[1])
        self.shell.assert_not_called()
        self.command.assert_not_called()
        self.assertFalse((self.root / 'new.md').exists())

    def test_unsuccessful_diagnosis_preserves_the_first_public_reason_and_stops(self):
        for final in (_DONE, '', 'Unusable response', 'STATUS: BLOCKED\nNo approved alternative was found.',
                      'STATUS: BLOCKED\npassword=private-fixture'):
            with self.subTest(final=final):
                row, prompts, sessions = self.chain(self.missing, lambda _: final)
                self.assertEqual((len(prompts), len(sessions)), (2, 1))
                self.assertEqual((row['status'], row['results']), ('failed', []))
                self.assertIn(_REASON, row['detail'])
                self.assertNotRegex(str(row), 'private-fixture|Unusable response|confirms the release notes')
                if 'alternative' in final:
                    self.assertIn('No approved alternative', row['detail'])

    def test_malformed_public_handoff_after_real_work_can_be_clarified_without_tools(self):
        for answer in ('Reviewed the comparison.', 'STATUS: DONE', '**STATUS: DONE**\nReviewed.',
                       'Finished. Checks: 3 passed, 0 failed.'):
            with self.subTest(answer=answer):
                plan = self.plan()
                self.call(plan, 'read_file', path='HANDOFF.md')
                correction = plan.correction(answer)
                self.assertIsNotNone(correction)
                rounds, prompt = correction
                self.assertEqual(rounds, 1)
                self.assertFalse(plan.schemas or plan.planning)
                self.assertIn('STATUS: DONE', prompt)
                self.assertIn('STATUS: BLOCKED', prompt)
                self.assertNotIn('Saved comparison:', prompt)
                self.assertEqual(worker_runner.stage_result(_DONE, plan), _DONE.splitlines()[1])
                self.assertIsNone(plan.correction(answer))

    def test_malformed_blocker_or_inconclusive_lookup_is_not_a_format_only_route_to_done(self):
        for answer, path in (('**STATUS: BLOCKED**\nMissing comparison.', 'HANDOFF.md'),
                             ('STATUS: FAILED\nComparison unavailable.', 'HANDOFF.md'),
                             ('Checked the project. Missing required comparison.', 'HANDOFF.md'),
                             ('Reviewed the summary; missing: release notes.', 'HANDOFF.md'),
                             ('Missing the required input.', 'absent.md')):
            with self.subTest(answer=answer):
                plan = self.plan()
                self.call(plan, 'read_file', path=path)
                self.assertIsNotNone(plan.correction(answer))
                self.assertIn('read_file', {schema['name'] for schema in plan.schemas})
                with self.assertRaisesRegex(ProjectError, 'No new project evidence'):
                    worker_runner.stage_result(_DONE, plan)

    def test_a_masked_preview_cannot_supply_the_missing_proof(self):
        field = 'EXAMPLE_' + 'API_KEY'
        (self.root / 'example.rs').write_text('// Saved comparison of release notes.\nconst ' + field + ': &str = "not-a-key";\n')
        plan = self.plan()
        self.missing(plan)
        self.assertIsNotNone(plan.correction(_BLOCKED))
        result = self.call(plan, 'read_file', path='example.rs')
        self.assertTrue(result.get('redacted'))
        with self.assertRaisesRegex(ProjectError, 'Missing the comparison'):
            worker_runner.stage_result(_DONE, plan)

    def test_do_not_pay_for_diagnosis_without_discovery_budget(self):
        with patch.object(project_tools, 'MAX_DISCOVERY', 1):
            plan = self.plan()
            self.missing(plan)
            self.assertIsNone(plan.correction(_BLOCKED))

    def test_exact_check_followup_also_asks_for_verified_checklist_updates(self):
        plan = self.plan()
        self.command.return_value = 1, 'failed'
        self.call(plan, 'terminal', command='make check')
        _, prompt = plan.correction(_BLOCKED)
        for term in ('todo_list', 'merge=true', 'verified', 'one concrete reason'):
            self.assertIn(term, prompt)
        with self.assertRaisesRegex(ProjectError, 'exit 1'):
            worker_runner.stage_result(_DONE, plan)

    def test_missing_initial_reply_reports_the_missing_handoff(self):
        row, prompts, _ = self.chain(lambda _: '', lambda _: self.fail('Unexpected follow-up'))
        self.assertEqual((row['status'], row['results'], len(prompts)), ('failed', [], 1))
        self.assertIn('handoff', row['detail'])

    def test_no_reassessment_without_tools_budget_or_a_safe_custom_binding(self):
        for answer in (_BLOCKED, 'Bad handoff'):
            self.assertIsNone(self.plan().correction(answer))
            for scope in (dict(gated=True, stage_id='01-baseline'), dict(desktop_commands=True)):
                plan = self.plan(**scope)
                self.call(plan, 'read_file', path='HANDOFF.md')
                self.assertIsNone(plan.correction(answer))
            for left in (0, 1, None):
                plan = self.plan()
                self.missing(plan)
                plan.rounds_left = left
                self.assertIsNone(plan.correction(answer))
        for answer in (_DONE, 'STATUS: BLOCKED\npassword=fixture', 'Bad\x00reply', 'Bad\u202ereply', 'x' * 5000):
            plan = self.plan()
            self.call(plan, 'read_file', path='HANDOFF.md')
            self.assertIsNone(plan.correction(answer))

    def test_refusals_timeouts_unknown_exit_and_withheld_output_never_open_diagnosis(self):
        for result in (ProjectError('Command timed out. Output withheld.'), (None, 'uncertain'), (0, None)):
            plan = self.plan()
            self.command.side_effect = [result]
            self.call(plan, 'terminal', command='make check')
            self.assertIsNone(plan.correction(_BLOCKED))
            self.assertIsNone(plan.correction('Missing status.'))
        self.approve.return_value = False
        plan = self.plan()
        self.assertIn('denied', self.call(plan, 'read_file', path='HANDOFF.md')['error'])
        self.assertIsNone(plan.correction(_BLOCKED))
        with self.assertRaisesRegex(ProjectError, 'denied'):
            worker_runner.stage_result(_DONE, plan)

    def test_stop_at_review_preflight_prevents_the_second_billable_ask(self):
        row, prompts, _ = self.chain(self.missing, lambda _: self.fail('Asked after Stop'), stop_on_review=True)
        self.assertEqual((row['status'], row['results'], len(prompts)), ('stopped', [], 1))
