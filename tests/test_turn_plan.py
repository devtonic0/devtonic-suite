"""Only the in-memory checklist may run; only validated public rows can reach the UI."""
import json
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite.turn_plan import TurnPlan, wants_plan


def item(key, label='Inspect inputs', status='pending'):
    return {'id': key, 'content': label, 'status': status}


class TurnPlanTests(unittest.TestCase):
    def test_automatic_mode_does_not_require_tools_for_simple_chat(self):
        for prompt in ('Plan the upgrade', '1. check\n2. design\n3. implement', 'Refactor and verify everything'):
            self.assertTrue(wants_plan('auto', prompt))
        self.assertFalse(wants_plan('auto', 'Remember a color.'))
        self.assertFalse(wants_plan('never', 'plan it all'))
        self.assertTrue(wants_plan('always', 'Hello'))

    def test_only_current_successful_public_todo_writes_appear(self):
        plan = TurnPlan()
        store = []
        def todo_tool(todos=None, merge=False, store=None):
            if todos and todos[0]['id'] == 'fail':
                return '{"error":"not saved"}'
            if todos is not None:
                prior = {row['id']: row for row in store} if merge else {}
                prior.update({row['id']: row for row in todos})
                store[:] = prior.values()
            return json.dumps({'todos': list(store)})
        def execute(name, args, call_id):
            tool = NS(id=call_id, function=NS(name=name, arguments=json.dumps(args)))
            messages = []
            plan.execute(NS(tool_calls=[tool]), messages, 'fixture')
            self.assertEqual(messages[0]['tool_call_id'], call_id)
            return json.loads(messages[0]['content'])
        with patch.dict(sys.modules, {
            'tools.todo_tool': NS(todo_tool=todo_tool, TodoStore=lambda: store),
            'agent.redact': NS(redact_sensitive_text=lambda text, **kwargs: text),
        }):
            self.assertIn('error', execute('terminal', {'command': 'ignored'}, '1'))
            self.assertIn('error', execute('todo_list', {'todos': [item('a', 'password=private')]}, '2'))
            self.assertIn('error', execute('todo_list', {'todos': [item('bad', '<think>hidden</think>')]}, '3'))
            self.assertFalse(plan.rows)
            execute('todo_list', {'todos': [item('first', status='in_progress'), item('second', 'Write tests')]}, '4')
            self.assertEqual([row['status'] for row in plan.rows], ['in_progress', 'pending'])
            before = plan.rows
            execute('todo_list', {'todos': [item('fail')]}, '5')
            execute('todo_list', {}, '6')
            self.assertEqual(plan.rows, before)
            execute('todo_list', {'todos': [item('first', status='completed')], 'merge': True}, '7')
            self.assertEqual(plan.rows[0]['status'], 'completed')
            self.assertEqual(before[0]['status'], 'in_progress')
            self.assertEqual(len(plan.rows), 2)
            self.assertNotIn('private', repr(plan.rows))
            self.assertFalse(TurnPlan().rows)

    def test_chat_only_checklist_never_mutates_on_rejected_or_repeated_ids(self):
        plan = TurnPlan()
        todo = Mock(return_value=json.dumps({'todos': [item('a')]}))
        args = json.dumps({'todos': [item('a')]})
        with patch.dict(sys.modules, {
            'tools.todo_tool': NS(todo_tool=todo, TodoStore=list),
            'agent.redact': NS(redact_sensitive_text=lambda text, **kwargs: text),
        }):
            calls = [NS(id='denied', function=NS(name='terminal', arguments='{}'))]
            calls.extend(NS(id=ident, function=NS(name='todo_list', arguments=args))
                         for ident in ('denied', '', None, 'x' * 257, 'fresh', 'fresh'))
            messages = []
            plan.execute(NS(tool_calls=calls), messages, 'fixture')
            self.assertEqual([m['tool_call_id'] for m in messages], [c.id for c in calls])
            self.assertEqual(['error' in json.loads(m['content']) for m in messages],
                             [True, True, True, True, True, False, True])
            todo.assert_called_once()
            self.assertEqual(plan.rows, [item('a')])

    def test_forced_agent_redaction_rejects_private_fields_before_write_and_publication(self):
        marker = 'npm_' + 'x' * 24

        def redact(text, *, force, redact_url_credentials):
            self.assertIs(force, True)
            self.assertIs(redact_url_credentials, True)
            return text.replace(marker, '***')

        tool = Mock()
        with patch.dict(sys.modules, {
            'tools.todo_tool': NS(todo_tool=tool, TodoStore=list),
            'agent.redact': NS(redact_sensitive_text=redact),
        }):
            for field in ('content', 'id', 'parent'):
                for source in ('input', 'result'):
                    with self.subTest(field=field, source=source):
                        plan = TurnPlan()
                        public = item('first')
                        private = {**public, field: marker}
                        tool.reset_mock()
                        tool.return_value = json.dumps({'todos': [private if source == 'result' else public]})
                        args = {'todos': [private if source == 'input' else public], 'merge': True}
                        call = NS(id='call', function=NS(name='todo_list', arguments=json.dumps(args)))
                        messages = []
                        plan.execute(NS(tool_calls=[call]), messages, 'fixture')
                        self.assertTrue('error' in json.loads(messages[0]['content']))
                        self.assertTrue(marker not in messages[0]['content'])
                        self.assertEqual(len(plan.rows), 0)
                        self.assertEqual(tool.call_count, int(source == 'result'))

    def test_stream_preview_never_accumulates_or_publishes_raw_content(self):
        plan = TurnPlan()
        plan.delta('a secret fragment')
        plan.delta(None)
        self.assertGreater(plan.received, 0)
        self.assertNotIn('secret', repr(vars(plan)))
