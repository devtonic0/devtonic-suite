"""Desktop-only Git workflow tools: close the gap between inspection and authorization."""
import json
import sys
from threading import Event
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from devtonic_suite.turn_plan import TurnPlan
from test_learning import LearningFixture


class WorkflowToolsTests(LearningFixture):
    def setUp(self):
        super().setUp()
        self.plan = TurnPlan()
        self.plan.bind(self.project, self.approve, Event(), progress=True, desktop_commands=True, git_setup=True)
        self.pr = dict(login='fixture', number=7, head='a' * 40, base='main')
        self.merge = dict(self.pr, baseHead='b' * 40)
        self.perform = Mock(side_effect=self.workflow)
        mod = NS(perform=self.perform)
        self.enterContext(patch('devtonic_suite.git_workflow', mod, create=True))
        self.enterContext(patch.dict(sys.modules, {'devtonic_suite.git_workflow': mod}))
        self.serial = 0

    def workflow(self, project, name, args, confirm, stopped, check_share, *, review=None):
        self.assertIs(confirm('Review', name), True)
        if name == 'github_review_pr':
            if review is not None:
                review['remote'] = 'private host identity'
            return dict(**args, baseHead='b' * 40, diff='reviewable', ready=True)
        if name == 'github_merge_pr' and review != {'remote': 'private host identity'}:
            raise AssertionError('Missing host-only PR identity')
        return {'message': 'verified'}

    def batch(self, *calls):
        tools, results = [], []
        for name, args in calls:
            self.serial += 1
            tools.append(NS(id=str(self.serial), function=NS(name=name, arguments=json.dumps(args))))
        self.plan.execute(NS(tool_calls=tools), results, 'fixture')
        return [json.loads(row['content']) for row in results]

    def test_merge_needs_previous_review_of_exact_head_base_and_account(self):
        review = 'github_review_pr', self.pr
        merge = 'github_merge_pr', self.merge
        self.assertIn('error', self.batch(merge)[0])
        self.assertIn('error', self.batch(review, merge)[1])
        for mismatch in (dict(login='other'), dict(number=8), dict(baseHead='c' * 40), dict(head='d' * 40)):
            self.assertTrue(self.batch(review)[0]['ok'])
            self.assertIn('error', self.batch((merge[0], self.merge | mismatch))[0])
        response = self.batch(review)[0]
        self.assertTrue(response['ok'])
        self.assertNotIn('private host identity', str(response))
        self.assertTrue(self.batch(merge)[0]['ok'])
        self.assertIn('error', self.batch(merge)[0])
        self.assertEqual([c.args[1] for c in self.perform.call_args_list].count('github_merge_pr'), 1)
        self.assertEqual(self.approve.call_args.args[0], 'git_setup')

    def test_bad_review_cannot_reuse_a_previous_success(self):
        review = 'github_review_pr', self.pr
        self.assertTrue(self.batch(review)[0]['ok'])
        self.assertIn('error', self.batch((review[0], {'head': 'bad'}))[0])
        self.assertIn('error', self.batch(('github_merge_pr', self.merge))[0])
        self.assertEqual(self.perform.call_count, 1)

    def test_active_worker_and_direct_shell_git_mutations_are_rejected(self):
        from devtonic_suite.worker_store import WorkerStore
        WorkerStore(self.project).reserve('custom', 'demo', ['Build the project'])
        push = 'git_push', dict(branch='feat/demo', head='a' * 40)
        self.assertIn('error', self.batch(push)[0])
        self.perform.assert_not_called()
        tools = self.plan.project_tools
        with patch.object(tools, '_terminal') as command:
            for text in ('git switch main', 'git branch topic', 'git pull', 'gh pr merge 7'):
                self.assertIn('error', tools.call('terminal', {'command': text}))
            command.assert_not_called()
