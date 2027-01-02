"""Permission prompts follow the current project; decisions stay on the computer."""
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

from devtonic_suite.desktop import Desktop
from devtonic_suite.project import ProjectError


class TabPermissionTests(unittest.TestCase):
    def setUp(self):
        self.host = h = Desktop.__new__(Desktop)
        self.project = NS(root=Path('fixture'))
        h.worker = NS(studio=NS(project=self.project, config=Mock()))
        h.worker.studio.config.state.return_value = {'suite.review_tools': False}
        h._native = lambda fn: fn()
        h.closed = h.modal = h.writing = h.code_dirty = h.restarting = False
        h.signing_in = h.switching = None
        h.permissions = Mock()
        h.decision = Mock(return_value=True)
        self.scope = self.project, 'First', 'local', 'fixture'

    def test_saved_rules_do_not_authorize_git_and_revoking_full_access_restores_review(self):
        h = self.host
        h.permissions.allows.return_value = True
        h.permissions.full_access.return_value = True
        self.assertTrue(h.approve_project(*self.scope, 'git_setup', 'Initialize?', 'Review changes'))
        h.decision.assert_not_called()
        h.permissions.full_access.return_value = False
        for answer in (True, False, 'always'):
            h.decision.return_value = answer
            self.assertIs(h.approve_project(*self.scope, 'git_setup', 'Initialize?', 'Review changes'), answer is True)
            self.assertIsNone(h.decision.call_args.kwargs['always'])
            self.assertIn('Review changes', h.decision.call_args.args[1])
        h.permissions.allows.assert_not_called()
        h.permissions.remember.assert_not_called()
        h.permissions.full_access.return_value = True
        h.code_dirty = True
        with self.assertRaises(ProjectError):
            h.approve_project(*self.scope, 'git_setup', 'Initialize?', 'Review changes')
        self.assertEqual(h.decision.call_count, 3)

    def test_routine_reads_continue_in_the_background_without_opening_a_dialog(self):
        h = self.host
        h.tabs = NS(active=object())
        h.permissions.allows.return_value = False
        self.assertTrue(h.approve_project(*self.scope, 'read', 'Check inputs', 'public text'))
        h.decision.assert_not_called()
        self.assertFalse(h.modal)
