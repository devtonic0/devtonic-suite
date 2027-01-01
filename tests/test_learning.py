"""Turn-level learning: only the host grants access and dispatches commands."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, studio, workspace_command
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.turn_plan import TurnPlan


SKILL = dict(scope='project', kind='skill', name='release-check', description='Verify a release',
             content='Run tests before packaging.')
MEMORY = dict(scope='project', name='conventions', description='Formatting preference', content='Prefer compact diffs.')
HELPER = dict(scope='project', name='check-release', kind='tool', description='Run the local helper',
              content='python verify.py')
TOOLS = {'suite_skills_list', 'suite_skill_view', 'suite_skill_manage', 'suite_memory', 'suite_run_tool'}


def key(item):
    return {k: item[k] for k in ('scope', 'kind', 'name')}


class LearningFixture(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        keep = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, keep, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.enterContext(patch.dict(sys.modules, {'agent.redact': NS(
            redact_sensitive_text=lambda s, **kw: s.replace('ephemeral-private-marker', '***'))}))
        home.initialize()
        home.save('custom', 'demo', 'http://127.0.0.1:12345/v1')
        self.root = self.user / 'Project'
        self.root.mkdir()
        self.project = Project(self.root)
        self.approve = Mock(return_value=True)
        self.stop = Event()
        self.plan = TurnPlan()
        self.messages = []

    def library(self):
        from devtonic_suite.learning_store import Library
        return Library(self.project)

    def enable(self, *, enabled=True, global_enabled=False, review=True):
        store = self.library()
        return store.apply('library.configure', dict(revision=store.read()['revision'], enabled=enabled,
                           autoReview=review, globalEnabled=global_enabled))

    def save(self, item, enabled=True):
        store = self.library()
        return store.apply('library.save', dict(item, enabled=enabled, revision=store.read()['revision']))

    def turn(self, **options):
        self.plan = TurnPlan()
        self.plan.bind(self.project, self.approve, self.stop, learning=True,
                       **(options or dict(desktop_commands=True, progress=True)))
        return {s['name'] for s in self.plan.schemas}

    def batch(self, *requests):
        calls = [NS(id=str(len(self.messages) + i), function=NS(name=name, arguments=json.dumps(args)))
                 for i, (name, args) in enumerate(requests)]
        self.plan.execute(NS(tool_calls=calls), self.messages, 'fixture')
        return [json.loads(m['content']) for m in self.messages[-len(calls):]]

    def call(self, tool, **args):
        return self.batch((tool, args))[0]


class LearningTests(LearningFixture):
    def test_default_off_and_explicit_binding_do_not_grant_learning_by_themselves(self):
        self.assertFalse(TOOLS & self.turn())
        self.enable()
        for options in ({}, dict(progress=True), dict(custom_worker=True), dict(gated=True, stage_id='01-check')):
            plan = TurnPlan()
            plan.bind(self.project, self.approve, self.stop, **options)
            self.assertFalse(TOOLS & {s['name'] for s in plan.schemas})
        self.assertTrue(TOOLS <= self.turn())
        self.assertTrue(TOOLS <= self.turn(custom_worker=True, desktop_commands=True))
        self.assertTrue(TOOLS <= self.turn(gated=True, stage_id='01-example'))

    def test_bridge_scopes_mutations_to_project_revision_without_exposing_state_to_phone(self):
        app = studio.Studio()
        self.addCleanup(app.close)
        app.choose(self.project, remember=False)
        e = app.epoch
        def request(name, args):
            return studio.decode(json.dumps(dict(token='fixture', id=1, epoch=e, name=name, args=args)), 'fixture')
        self.assertIsNotNone(request('library.read', {}))
        self.assertIsNone(request('library.read', {'path': 'other'}))
        old = app.handle(e, 'library.read', {})
        args = dict(SKILL, revision=old['revision'], enabled=True)
        self.assertIsNotNone(request('library.save', args))
        saved = app.handle(e, 'library.save', args)
        self.assertEqual(saved['entries'][0]['content'], SKILL['content'])
        self.assertNotIn(SKILL['content'], json.dumps(app.state()))
        with self.assertRaises(ProjectError):
            app.phone_action('library.read', {}, Mock())
        with self.assertRaises(ProjectError):
            app.handle(e, 'library.save', args)
        app.choose(None)
        with self.assertRaises(ProjectError):
            app.handle(e, 'library.read', {})

    def test_learning_and_sharing_require_confirmation_but_revoking_is_always_available(self):
        confirm = Mock(return_value=False)
        app = studio.Studio(confirm_history=confirm)
        self.addCleanup(app.close)
        app.choose(self.project, remember=False)
        snapshot = app.handle(app.epoch, 'library.read', {})
        args = dict(revision=snapshot['revision'], enabled=True, autoReview=True, globalEnabled=True)
        with self.assertRaises(ProjectError):
            app.handle(app.epoch, 'library.configure', args)
        self.assertEqual(self.library().read(), snapshot)
        self.assertIn('global', confirm.call_args.args[0])
        self.assertIn('billed', confirm.call_args.args[0])
        confirm.return_value = True
        saved = app.handle(app.epoch, 'library.configure', args)
        self.assertTrue(saved['enabled'])
        confirm.reset_mock()
        revoked = app.handle(app.epoch, 'library.configure', dict(args, revision=saved['revision'], enabled=False))
        self.assertFalse(revoked['enabled'])
        confirm.assert_not_called()

    def test_matching_procedure_reaches_a_fresh_worker_without_executing_or_loading_every_manual(self):
        self.enable()
        self.save(SKILL)
        self.save(dict(SKILL, name='css', description='Typography', content='Unrelated procedure.'))
        self.save(HELPER)
        self.turn(custom_worker=True)
        refs = self.plan.references('Verify the release')
        self.assertIn(SKILL['content'], refs)
        self.assertNotIn('Unrelated procedure.', refs)
        self.assertNotIn(HELPER['content'], refs)
        self.assertFalse(self.plan.tool_attempted)
        self.assertFalse(self.plan.may_have_written)

    def test_explicit_no_learning_request_drops_learning_tools_for_the_turn(self):
        self.enable()
        self.save(SKILL)
        self.turn()
        self.assertFalse(self.plan.references('Do not remember this or save any lessons.'))
        self.assertFalse({s['name'] for s in self.plan.schemas} & TOOLS)
        self.assertIn('error', self.call('suite_memory', action='create', **MEMORY))
        self.assertTrue(self.plan.tool_failed)
        self.assertEqual(len(self.library().read()['entries']), 1)

    def test_agent_creates_and_patches_after_view_in_another_worker_without_overwriting_other_work(self):
        self.enable()
        self.turn()
        self.assertTrue(self.call('suite_skill_manage', action='create', **SKILL)['ok'])
        self.assertTrue(self.call('suite_memory', action='create', **MEMORY)['ok'])
        self.turn(custom_worker=True, desktop_commands=True)
        prompt = self.plan.learning.context('Check release packaging')
        self.assertIn(MEMORY['content'], prompt)
        self.assertIn(SKILL['name'], prompt)
        edit = dict(key(SKILL), action='patch', old_string='tests', new_string='all tests')
        view, stale = self.batch(('suite_skill_view', key(SKILL)), ('suite_skill_manage', edit))
        self.assertEqual(view['content'], SKILL['content'])
        self.assertIn('error', stale)
        self.assertTrue(self.call('suite_skill_manage', **edit)['ok'])
        self.assertIn('all tests', self.call('suite_skill_view', **key(SKILL))['content'])
        self.save(dict(SKILL, content='Changed in another window.'))
        self.assertIn('error', self.call('suite_skill_manage', action='replace', **SKILL))
        self.assertIn('error', self.call('suite_skill_view', **key(SKILL)))
        self.assertEqual(self.call('suite_skills_list').get('ok'), False)
        self.assertNotIn(MEMORY['content'], str(self.plan.activity))
        self.assertIn('Changed in another window.', str(self.library().read()))

    def test_global_sharing_requires_project_opt_in_and_a_separate_desktop_write_decision(self):
        self.enable()
        global_skill = dict(SKILL, scope='global')
        self.save(global_skill)
        self.turn()
        self.assertNotIn(global_skill['name'], str(self.call('suite_skills_list')))
        self.assertIn('error', self.call('suite_skill_view', **key(global_skill)))
        self.enable(global_enabled=True)
        self.turn(custom_worker=True)
        self.assertTrue(self.call('suite_skill_view', **key(global_skill))['ok'])
        self.assertIn('error', self.call('suite_skill_manage', action='replace', **global_skill))
        self.turn()
        memory = dict(MEMORY, scope='global')
        self.approve.return_value = False
        self.assertIn('error', self.call('suite_memory', action='create', **memory))
        self.assertEqual(self.approve.call_args.args[0], 'learning_global')
        self.assertNotIn(MEMORY['content'], str(self.library().read()))
        self.approve.return_value = True
        self.turn()
        self.assertTrue(self.call('suite_memory', action='create', **memory)['ok'])
        self.assertIn(MEMORY['content'], self.approve.call_args.args[2])

    def test_each_change_to_a_user_entry_needs_a_fresh_desktop_decision(self):
        self.enable(global_enabled=True)
        for scope in ('project', 'global'):
            with self.subTest(scope=scope):
                item = dict(SKILL, scope=scope)
                self.save(item)
                self.approve.reset_mock()
                self.approve.return_value = True
                self.turn()
                self.call('suite_skill_view', **key(item))
                self.assertTrue(self.call('suite_skill_manage', **key(item), action='patch',
                                          old_string='tests', new_string='all tests')['ok'])
                self.assertIn('all tests', self.call('suite_skill_view', **key(item))['content'])
                updated = dict(item, content='Verify the release twice.')
                self.assertTrue(self.call('suite_skill_manage', action='replace', **updated)['ok'])
                self.assertEqual([c.args[0] for c in self.approve.call_args_list], ['learning_global'] * 2)
                self.assertIn(updated['content'], self.approve.call_args.args[2])
                saved = self.library().read()
                self.turn()
                self.assertEqual(self.call('suite_skill_view', **key(item))['origin'], 'user')
                self.approve.return_value = False
                self.assertIn('error', self.call('suite_skill_manage', action='replace', **item))
                self.assertEqual(self.approve.call_count, 3)
                self.assertEqual(self.library().read(), saved)

    def test_workers_cannot_take_over_a_user_entry_after_an_approved_edit(self):
        self.enable()
        item = dict(MEMORY, kind='memory')
        self.save(item)
        self.turn()
        self.call('suite_skill_view', **key(item))
        changed = dict(MEMORY, content='Use compact, focused diffs.')
        self.assertTrue(self.call('suite_memory', action='replace', **changed)['ok'])
        saved = self.library().read()
        self.approve.reset_mock()
        for options in (dict(custom_worker=True), dict(gated=True, stage_id='01-check')):
            self.turn(**options)
            view = self.call('suite_skill_view', **key(item))
            self.assertEqual(view['content'], changed['content'])
            self.assertIn('error', self.call('suite_memory', action='replace', **MEMORY))
            self.approve.assert_not_called()
            self.assertEqual(self.library().read(), saved)

    def test_hidden_entries_are_not_available_and_stop_or_private_text_prevent_learning(self):
        self.enable()
        self.save(SKILL, False)
        self.turn()
        self.assertNotIn(SKILL['name'], self.plan.learning.context('release'))
        self.assertNotIn(SKILL['name'], str(self.call('suite_skills_list')))
        self.assertIn('error', self.call('suite_skill_manage', action='create', **SKILL))
        self.assertIn('error', self.call('suite_skill_view', **key(SKILL)))
        for content in ('ephemeral-private-marker', 'DEVTONIC_ENV_REQUEST: EXAMPLE', 'password=fixture-only'):
            item = dict(MEMORY, content=content)
            self.assertIn('error', self.call('suite_memory', action='create', **item))
            self.assertNotIn(content, str(self.messages))
        self.stop.set()
        self.assertIn('error', self.call('suite_memory', action='create', **MEMORY))
        self.assertEqual(len(self.library().read()['entries']), 1)
        self.assertFalse(self.library().read()['entries'][0]['enabled'])

    def test_strict_review_requires_an_independent_decision_before_sharing(self):
        self.enable()
        self.save(SKILL)
        self.approve.return_value = False
        self.assertFalse(TOOLS & self.turn(progress=True, strict_learning=True))
        self.assertEqual(self.approve.call_args.args[0], 'learning')
        self.assertNotIn(SKILL['content'], str(self.approve.call_args))
        self.assertIsNone(self.plan.learning)

    def test_register_exact_tested_command_and_dispatch_through_existing_command_policy(self):
        self.enable()
        self.turn()
        register = dict(HELPER, action='create')
        self.assertIn('error', self.call('suite_skill_manage', **register))
        with patch.object(workspace_command, 'run', return_value=(0, 'done')) as run:
            terminal = ('terminal', {'command': HELPER['content']})
            tested, too_soon = self.batch(terminal, ('suite_skill_manage', register))
            self.assertEqual(tested['exit_code'], 0)
            self.assertIn('error', too_soon)
            self.assertTrue(self.call('suite_skill_manage', **register)['ok'])
            self.turn(custom_worker=True, desktop_commands=True)
            self.assertIn('error', self.call('suite_run_tool', name=HELPER['name'], scope='project'))
            self.turn(custom_worker=True, desktop_commands=True)
            self.assertEqual(self.call('suite_skill_view', **key(HELPER))['content'], HELPER['content'])
            result = self.call('suite_run_tool', name=HELPER['name'], scope='project')
            self.assertEqual(result['exit_code'], 0)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(run.call_args.args[1], HELPER['content'])
            self.assertTrue(self.plan.may_have_written)
            self.assertEqual(self.plan._actions, 1)
            self.turn(gated=True, stage_id='01-check')
            self.call('suite_skill_view', **key(HELPER))
            with patch('devtonic_suite.project_command.run', side_effect=ProjectError('Unsupported check.')) as restricted:
                self.assertIn('error', self.call('suite_run_tool', name=HELPER['name'], scope='project'))
                restricted.assert_called_once()
            self.assertEqual(run.call_count, 2)
            self.assertTrue(self.plan.tool_failed)

    def test_helper_change_during_approval_aborts_before_launch_and_never_gives_credit(self):
        self.enable()
        self.save(HELPER)
        self.turn(custom_worker=True, desktop_commands=True)
        self.call('suite_skill_view', **key(HELPER))
        def change(kind, *_):
            if kind == 'shell':
                self.save(HELPER, enabled=False)
                return True
            self.fail('No output should reach review')
        self.approve.side_effect = change
        launched = []
        def command(project, text, authorize, stopped):
            authorize('shell', 'Test', text)
            launched.append(text)
            return 0, 'done'
        with patch.object(workspace_command, 'run', side_effect=command):
            self.assertIn('error', self.call('suite_run_tool', name=HELPER['name'], scope='project'))
        self.assertFalse(launched)
        self.assertTrue(self.plan.tool_failed)

    def test_follow_up_never_gains_a_generic_command_or_learning_tool(self):
        self.enable()
        self.save(HELPER)
        self.turn(custom_worker=True, desktop_commands=True)
        self.call('suite_skill_view', **key(HELPER))
        self.plan.checks.reviewing = True
        self.plan.schemas = [s for s in self.plan.schemas if s['name'] == 'terminal']
        with patch.object(workspace_command, 'run') as run:
            self.assertIn('error', self.call('suite_run_tool', name=HELPER['name'], scope='project'))
            self.assertIn('error', self.call('suite_memory', action='create', **MEMORY))
            run.assert_not_called()
        self.assertNotIn(MEMORY['content'], str(self.library().read()))
