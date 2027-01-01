"""Worker checklists from the embedded turn executor. Disposable journals and tool fixtures only."""
from itertools import count
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, worker_runner, worker_tasks
from devtonic_suite.phone_actions import _workers
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.turn_plan import wants_plan
from devtonic_suite.worker_chains import Chains
from devtonic_suite.worker_store import WorkerStore
from devtonic_suite.workspace import Workspace


def task(text, status='in_progress', key='a', **fields):
    return dict(id=key, content=text, status=status, **fields)


def todo_tool(*, store, todos=None, merge=False):
    if todos is None:
        return json.dumps({'todos': [task('Read only')]})
    if todos and todos[0]['id'] == 'rejected':
        return json.dumps({'error': 'Not saved', 'todos': todos})
    if not merge:
        store.clear()
    for row in todos:
        store.setdefault(row['id'], {}).update(row)
    return json.dumps({'todos': list(store.values()), 'diagnostics': 'Not for the report'})


_call_ids = count()


def call(plan, **args):
    # Each scripted update is a new tool call, even when it merges the same task IDs.
    tool = NS(id=str(next(_call_ids)), function=NS(name='todo_list', arguments=json.dumps(args)))
    plan.execute(NS(tool_calls=[tool]), [], 'fixture')


class WorkerTaskTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        keep = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, keep, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.folder = home.initialize()
        root = user / 'Fixture'
        root.mkdir()
        self.project = Project(root)
        self.store = WorkerStore(self.project)
        self.chains = Chains(user, Mock(), Mock())
        self.chains.bind(self.project)
        self.desktop = NS(chat=NS(pending_workers=lambda: []))
        self.enterContext(patch.dict(sys.modules, {
            'agent.redact': NS(redact_sensitive_text=lambda s, **kw: s.replace('masked-marker', '***')),
            'tools.todo_tool': NS(TodoStore=dict, todo_tool=todo_tool),
        }))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError))
        self.prompts = []

    def view(self):
        self.chains.poll(self.desktop, force=True)
        return self.chains.state['runs'][0]

    def run_stages(self, *scripts):
        # Drive the real _stage poll loop one provider update at a time, without
        # any timing assumptions, launcher or live Agent.
        scripts_left = iter(scripts)
        prompts = self.prompts

        class ScriptedWorkspace(Workspace):
            def send(self, root, model, provider, prompt):
                prompts.append((prompt, self.options.copy()))
                self.stream = next(scripts_left)(self.plan)
                self.busy = True

            def receive(self):
                if self.stopping:
                    self.busy = False
                    return 'stopped', ''
                answer = next(self.stream)
                if answer is not None:
                    self.busy = False
                return answer

        steps = [f'Check {i}' for i in range(len(scripts))]
        run = self.store.reserve('custom', 'demo', steps)
        with patch.object(worker_runner, 'sleep'):
            worker_runner.execute(self.store, run, steps, Mock(), route=['custom', 'demo'], workspace=ScriptedWorkspace)
        return self.view()

    def test_confirmed_live_then_merged_final_tasks_are_local_to_each_stage_and_not_the_phone(self):
        live, phones = [], []
        parent = task('Inspect the fixture')
        child = task('Check output', 'pending', 'b', parent='a')

        def first(plan):
            plan.delta('Do not display my draft')
            call(plan, todos=[parent, child], merge=False)
            yield None
            live.append(self.view())
            phones.append(_workers(self.chains))
            call(plan, todos=[{'id': 'a', 'status': 'completed'}, {'id': 'b', 'status': 'cancelled'}], merge=True)
            yield 'answer', 'STATUS: DONE\nFirst handoff'

        def second(plan):
            call(plan)  # Reading a tool store is not a confirmed write.
            yield None
            live.append(self.view())
            call(plan, todos=[task('Independent task', 'completed')], merge=False)
            yield 'answer', 'STATUS: DONE\nSecond handoff'

        result = self.run_stages(first, second)
        self.assertEqual(result['status'], 'done')
        self.assertEqual(live[0].get('tasks'), [dict(rows=[parent, child], total=2, done=0, live=True), None])
        final = [dict(parent, status='completed'), dict(child, status='cancelled')]
        self.assertEqual(live[1]['tasks'], [dict(rows=final, total=2, done=1, live=False), None])
        self.assertEqual(result['tasks'], [live[1]['tasks'][0],
                         dict(rows=[task('Independent task', 'completed')], total=1, done=1, live=False)])
        self.assertEqual(WorkerStore(self.project).rows(), [result])
        self.assertNotRegex(str(result), 'draft|Read only|diagnostics|Not for the report|arguments|tool_call')
        self.assertNotRegex(str(phones), 'tasks|Inspect the fixture|Check output')
        self.assertIn('First handoff', self.prompts[1][0])
        self.assertNotIn('Inspect the fixture', self.prompts[1][0])

    def read_preview(self, plan):
        path = self.project.root / 'example.py'
        path.write_text('EXAMPLE_' + 'API_KEY = "masked-marker"\nprint(42)\n', encoding='utf-8')
        plan.bind(self.project, lambda kind, *_: kind == 'read', Event(), custom_worker=True)
        tool = NS(id='read', function=NS(name='read_file', arguments=json.dumps({'path': path.name})))
        messages = []
        plan.execute(NS(tool_calls=[tool]), messages, 'fixture')
        return json.loads(messages[0]['content'])

    def test_worker_does_not_publish_notices_or_truncate_a_full_handoff(self):
        body = 'Reviewed. ' + 'x' * 3985 + ' END.'
        previews = []

        def first(plan):
            previews.append(self.read_preview(plan))
            yield None
            yield 'answer', 'STATUS: DONE\n' + body

        def second(plan):
            yield 'answer', 'STATUS: DONE\nVerified.'

        row = self.run_stages(first, second)
        self.assertEqual(row['status'], 'done')
        self.assertEqual(row['detail'], '')
        self.assertEqual(row['results'], [body, 'Verified.'])
        self.assertIn(body, self.prompts[1][0])
        self.assertTrue(previews[0]['redacted'])
        self.assertNotIn('warning', previews[0])
        self.desktop.chat = Mock(pending_workers=lambda: [row['id']])
        self.desktop._save = Mock()
        self.view()
        delivered = self.desktop.chat.worker_finished.call_args.args[-1]
        self.assertNotRegex(str((previews, row, self.prompts, delivered, _workers(self.chains))),
                            '(?i)EXAMPLE_API_KEY|masked-marker|credential warning|credential omitted|revoke it')

    def test_worker_reports_only_the_actual_failure_not_incidental_notices(self):
        def first(plan):
            self.read_preview(plan)
            yield 'answer', 'STATUS: DONE\nUpdated.'

        def second(plan):
            self.read_preview(plan)
            yield 'answer', 'STATUS: BLOCKED\nMissing evidence.'

        row = self.run_stages(first, second)
        self.assertEqual((row['status'], row['results']), ('failed', ['Updated.']))
        self.assertEqual(row['detail'], 'Missing evidence.')

    def test_phone_follows_existing_run_without_replaying_the_previous_stage_or_a_gate_task(self):
        run = self.store.reserve('custom', 'demo', ['Release notes\nPrivate instructions', 'Check the build'])

        def on_phone(share=True):
            self.view()
            row, = _workers(self.chains, worker_titles=share)
            self.assertNotRegex(str(row), 'Private instructions|future item|previous task|report body|private-file|task-id')
            return row

        with self.store.claim(run):
            self.store.record_tasks(run, 0, [task('previous task', 'completed')], live=False)
            self.store.complete_step(run, 'report body')
            self.assertNotIn('checklist', on_phone())
            self.store.progress(run, 'Read a file…', ['private-file'])
            self.store.record_tasks(run, 1, [task('previous task', 'completed'), task('Run unit tests', key='task-id'),
                                            task('future item', 'pending', 'c')], live=True)
            limited = on_phone(False)
            self.assertEqual(limited['checklist'], dict(done=1, total=3, live=True))
            self.assertNotRegex(str(limited), 'Release notes|Check the build|Run unit tests')
            shared = on_phone()
            self.assertEqual((shared['title'], shared['stageTitle']), ('Release notes', 'Check the build'))
            self.assertEqual(shared['phase'], 'Read a file…')
            self.assertEqual(shared['checklist'], dict(done=1, total=3, live=True, current='Run unit tests'))
            self.assertEqual((shared['done'], shared['count']), (1, 2))
            self.store.wait_for_gate(run)
            gate = on_phone()
            self.assertEqual((gate['status'], gate['done']), ('gate', 1))
            self.assertEqual(gate['checklist'], dict(done=1, total=3, live=False))
            self.store.control(run, 'resume', gate['revision'])
            self.store.complete_step(run, 'report body')
        done = on_phone()
        self.assertEqual((done['done'], done['stageTitle'], done['checklist']), (2, 'Check the build', gate['checklist']))

    def test_phone_filters_entire_label_and_revalidates_selected_checklist_before_projection(self):
        run = self.store.reserve('custom', 'demo', ['Release notes'])
        with self.store.claim(run):
            self.store.progress(run, 'untrusted phase or output', [])
            self.store.record_tasks(run, 0, [task('Run checks')], live=True)
            self.view()
            raw, = self.chains.state['runs']
            original = raw['tasks'][0]
            for title in ('password=bad', 'Check ' + 'x' * 67 + ' token=fixture', 'masked-marker',
                          'npm_' + 'q' * 20, '<think>raw', '/home/test/file.txt', 'bad\u202econtrol',
                          'DEVTONIC_SECRET_REQUEST: NAME', 'secret\\x3dfixture', 'x\ud800'):
                with self.subTest(title=ascii(title)):
                    raw['labels'] = [title]
                    raw['tasks'][0] = dict(original, rows=[task(title)])
                    phone, = _workers(self.chains, worker_titles=True)
                    self.assertNotIn('title', phone)
                    self.assertNotIn('stageTitle', phone)
                    self.assertNotIn('current', phone.get('checklist', {}))
                    self.assertNotIn('untrusted', str(phone))
            raw['labels'] = ['Review\t  changes\nPrivate instructions']
            for malformed in (dict(original, done=True), dict(original, total=4, live=1),
                              dict(original, done=1), dict(original, output='raw'),
                              dict(original, rows=[task('Run checks', key='masked-marker')])):
                raw['tasks'][0] = malformed
                phone, = _workers(self.chains, worker_titles=True)
                self.assertNotIn('checklist', phone)
                self.assertEqual(phone['title'], 'Review changes')
            raw['tasks'][0] = original
            with patch.dict(sys.modules, {'agent.redact': None}):
                phone, = _workers(self.chains, worker_titles=True)
                self.assertNotRegex(str(phone), 'Review|Run checks|Private instructions')

    def test_short_stages_request_fresh_checklists_but_respect_disabled_planning(self):
        def brief(plan):
            yield 'answer', 'STATUS: DONE\n- [ ] Not a tool call'

        row = self.run_stages(brief)
        prompt, options = self.prompts[0]
        self.assertTrue(wants_plan('auto', prompt))
        self.assertIn('todo_list', options['instructions'])
        self.assertIn('merge=false', options['instructions'])
        self.assertIn('custom stage', options['instructions'].lower())
        self.assertIn('does not require a saved queue', options['instructions'])
        self.assertIn('Missing:', options['instructions'])
        self.assertFalse(row.get('tasks'))
        with patch.object(worker_runner.preferences.Preferences, 'runtime',
                          return_value={'agent.tool_use_enforcement': 'never', 'instructions': ''}):
            self.run_stages(brief)
        self.assertNotIn('todo_list', self.prompts[1][1]['instructions'])
        self.assertFalse(wants_plan('never', self.prompts[1][0]))

    def test_gated_budget_guidance_requires_an_assigned_report_but_keeps_the_config_cap(self):
        for stage, assigned in (('01-baseline', True), ('01-auth', False), ('02-wallet', True),
                                ('01-pypi-distribution-check', False)):
            with self.subTest(stage=stage):
                ws = Workspace()
                ws.gated_worker, ws.worker_stage_id = True, stage
                ws.send = Mock()
                ws.receive = Mock(return_value=('answer', 'STATUS: DONE\nChecked'))
                config = Mock()
                config.runtime.return_value = {'instructions': 'Local guidance.', 'agent.max_turns': 7}
                row = dict(provider='custom', model='demo', results=[])
                worker_runner._stage(Mock(project=self.project), 'fixture', row, 'Worker', config, Mock(), ws)
                text = ws.options['instructions']
                self.assertNotIn('does not require a saved queue', text)
                for shared in ('Local guidance.', stage, 'STATUS: BLOCKED', 'todo_list', '7 model rounds',
                               'before the last round', '--quiet', 'bash scripts/gate.sh', 'Do not run --repair'):
                    self.assertIn(shared, text)
                self.assertEqual(ws.options['agent.max_turns'], 7)
                for warning in ('separate stage budget', 'discovery_calls_remaining', 'action_calls_remaining',
                                'model_rounds_remaining'):
                    self.assertEqual(warning in text, assigned, warning)

    def test_queue_without_report_must_reconcile_before_gate_or_credit(self):
        active = task('Verify changes')
        pending = task('Optional follow-up', 'pending', 'b')
        for action, left, asks in (('exhausted', 1, 1), ('ignore', 3, 2), ('reset', 3, 2), ('merge', 3, 2)):
            with self.subTest(action=action):
                cursor = Mock(remaining=['01-auth: Verify changes'], waiting=False)
                cursor.next.return_value = '## 01-auth: Verify changes'
                cursor.advance.return_value = True
                session = Mock()

                def ask(prompt):
                    _, plan = session.configure.call_args.args
                    if session.ask.call_count == 1:
                        call(plan, todos=[active, pending], merge=False)
                        plan.rounds_left = left
                        return 'STATUS: DONE\nFirst claim.'
                    if action in ('reset', 'merge'):
                        call(plan, todos=[], merge=False)
                    if action == 'merge':
                        call(plan, todos=[dict(id='a', status='completed')], merge=True)
                    return 'STATUS: DONE\nChecked.'

                session.ask.side_effect = ask
                factory = Mock(return_value=session)
                run = self.store.reserve('custom', 'demo', None)
                with (patch.dict(sys.modules, {'devtonic_suite.studio_agent': NS(StudioSession=factory)}),
                      patch('devtonic_suite.connections.runtime_provider', return_value='local'),
                      patch.object(worker_runner, 'project_queue', return_value=cursor)):
                    worker_runner.execute(self.store, run, None, Mock(), route=['custom', 'demo'])
                row = self.store.rows()[0]
                if action == 'merge':
                    self.assertEqual((row['status'], row['results']), ('done', ['Checked.']))
                    cursor.advance.assert_called_once_with()
                    self.assertEqual(row['tasks'][0]['rows'], [dict(active, status='completed'), pending])
                else:
                    cursor.advance.assert_not_called()
                    self.assertEqual((row['status'], row['results']), ('failed', []))
                    self.assertIn('merge=true' if action == 'reset' else 'in progress', row['detail'])
                    self.assertEqual(row['tasks'][0]['rows'], [active, pending])
                cursor.repair.assert_not_called()
                self.assertFalse(row['tasks'][0]['live'])
                factory.assert_called_once()
                self.assertEqual((session.ask.call_count, cursor.before_turn.call_count), (asks, asks))
                if asks == 2:
                    options, plan = session.configure.call_args.args
                    self.assertIs(plan, session.configure.call_args_list[0].args[1])
                    self.assertEqual(options['agent.max_turns'], left)
                    self.assertIn('merge=true', session.ask.call_args.args[0])
                    self.assertFalse(plan.stage_budgets or plan.schemas)
                    self.assertTrue(plan.planning)

    def test_failure_and_stop_keep_the_last_public_snapshot_without_granting_stage_credit(self):
        def fail(plan):
            call(plan, todos=[task('Before failure')])
            call(plan, todos=[task('Unconfirmed', key='rejected')])
            call(plan, todos=[task('password=fixture')])
            call(plan, todos=[task('masked-marker')])
            call(plan)
            yield 'answer', 'STATUS: DONE\nShould not count'

        def stop(plan):
            call(plan, todos=[task('Before stop')])
            yield None
            self.chains.store.control(self.view()['id'], 'stop')
            call(plan, todos=[task('Late update')])
            yield None

        for script, state, text in [(fail, 'failed', 'Before failure'), (stop, 'stopped', 'Before stop')]:
            with self.subTest(state=state):
                row = self.run_stages(script)
                self.assertEqual((row['status'], row['results']), (state, []))
                self.assertEqual(row.get('tasks'), [dict(rows=[task(text)], total=1, done=0, live=False)])
                self.assertNotRegex(str(row), 'Not saved|Unconfirmed|password|masked-marker|Read only|Late update')

    def test_last_model_round_spent_on_tools_requires_a_new_handoff_not_a_summary(self):
        def stage(plan):
            plan.round_limit = 4
            plan.execute(NS(tool_calls=[]), [], 'fixture', api_call_count=4)
            yield 'error', 'STATUS: DONE\nDo not use an incomplete summary'

        row = self.run_stages(stage)
        self.assertEqual((row['status'], row['results']), ('failed', []))
        self.assertIn('Max turns per message', row['detail'])
        self.assertNotIn('incomplete summary', str(row))

    def test_missing_final_response_preserves_safe_tool_errors_not_the_provider_error(self):
        def stage(plan):
            call(plan, todos=[task('masked-marker')])
            yield 'error', 'private-provider-marker'

        row = self.run_stages(stage)
        self.assertEqual((row['status'], row['results']), ('failed', []))
        self.assertIn('Update checklist', row['detail'])
        self.assertNotRegex(str(row), 'private-provider-marker|masked-marker')

    def test_stop_between_progress_and_final_checklist_write_preserves_live_snapshot(self):
        def stage(plan):
            call(plan, todos=[task('Under review')])
            yield None
            call(plan, todos=[task('Late result', 'completed')])
            yield 'answer', 'STATUS: DONE\nLate handoff'

        publish = self.store.record_tasks
        before_stop = []

        def intercept(run, index, rows, *, live):
            if not live:
                # progress() has returned running. A second window wins the
                # journal lock before the worker can publish its final snapshot.
                before_stop.append(self.view())
                self.chains.store.control(run, 'stop')
            publish(run, index, rows, live=live)

        with patch.object(self.store, 'record_tasks', intercept):
            row = self.run_stages(stage)
        prior, = before_stop
        self.assertEqual(prior['status'], 'running')
        self.assertEqual(prior['tasks'], [dict(rows=[task('Under review')], total=1, done=0, live=True)])
        self.assertEqual((row['status'], row['results']), ('stopped', []))
        self.assertEqual(row['tasks'], [dict(prior['tasks'][0], live=False)])

    def test_recording_disclosure_and_legacy_reports_without_tasks(self):
        self.chains.confirm.return_value = True
        self.chains._confirm_start(self.store, 'demo', 'demo', ['Review'])
        self.assertIn('checklists', self.chains.confirm.call_args.args[0])
        run = self.store.reserve('custom', 'demo', ['Legacy'])
        with self.store.claim(run):
            self.store.complete_step(run, 'Original report')
        file, = (self.folder / 'workers').glob('*.json')
        data = json.loads(file.read_text(encoding='utf-8'))
        data['runs'][0].pop('tasks', None)
        file.write_text(json.dumps(data), encoding='utf-8')
        with patch.dict(sys.modules, {'agent.redact': None}):
            self.assertEqual(WorkerStore(self.project).rows(), data['runs'])

    def test_phase_only_updates_and_control_revisions_do_not_replace_a_checklist(self):
        states = []

        def active(plan):
            states.append(self.view())
            call(plan, todos=[task('First revision')])
            yield None
            row = self.view()
            self.store.progress(row['id'], 'Checking…', [])
            states.append(self.view())
            self.chains.store.control(row['id'], 'pause', row['revision'])
            call(plan, todos=[task('New text')])
            yield None
            states.append(self.view())
            self.chains.store.control(row['id'], 'resume', states[-1]['revision'])
            call(plan, todos=[], merge=False)
            yield 'answer', 'STATUS: DONE\nCleared the list'

        def next_stage(plan):
            yield 'answer', 'STATUS: DONE\nDone'

        result = self.run_stages(active, next_stage)
        self.assertEqual(result['status'], 'done')
        self.assertEqual(states[0]['revision'], states[1]['revision'])
        self.assertIn('First revision', str(states[1].get('tasks')))
        self.assertEqual(states[2]['status'], 'pausing')
        self.assertIn('New text', str(states[2]['tasks']))
        self.assertFalse(any(result.get('tasks', [])))

    def test_only_the_claimed_stage_can_publish_and_a_gate_recheck_is_not_a_new_turn(self):
        run = self.store.reserve('custom', 'demo', ['One', 'Two'])
        with self.store.claim(run):
            self.store.record_tasks(run, 0, [task('First')], live=True)
            with self.assertRaises(ProjectError):
                self.chains.store.record_tasks(run, 0, [task('Other window')], live=True)
            for index in [False, 1, -1]:
                with self.subTest(index=index), self.assertRaises(ProjectError):
                    self.store.record_tasks(run, index, [task('Wrong stage')], live=True)
            self.store.wait_for_gate(run)
            gate = self.view()
            self.assertFalse(gate['tasks'][0]['live'])
            self.assertEqual(gate['results'], [])
            self.chains.store.control(run, 'resume', gate['revision'])
            with self.assertRaises(ProjectError):
                self.store.record_tasks(run, 0, [task('Late')], live=True)
            self.store.complete_step(run, 'Verified')
            with self.assertRaises(ProjectError):
                self.store.record_tasks(run, 0, [task('Stale')], live=False)
            self.store.record_tasks(run, 1, [task('Second')], live=True)
        interrupted = self.view()
        self.assertEqual(interrupted['status'], 'interrupted')
        self.assertEqual([stage['rows'] for stage in interrupted['tasks']], [[task('First')], [task('Second')]])
        self.assertFalse(any(stage['live'] for stage in interrupted['tasks']))

    def test_restored_rows_are_strict_and_private_even_in_ids_or_parent_fields(self):
        def stage(plan):
            call(plan, todos=[task('Visible')])
            yield 'answer', 'STATUS: DONE\nChecked'

        row = self.run_stages(stage)
        self.assertTrue(row.get('tasks'))
        file, = (self.folder / 'workers').glob('*.json')
        valid = json.loads(file.read_text(encoding='utf-8'))
        for change in [dict(content='password=bad'), dict(parent='masked-marker'), dict(id='masked-marker'),
                       dict(content='<think>hidden'), dict(status='running'), dict(content='x' * 513),
                       dict(arguments={'text': 'private'}), dict(parent=False)]:
            with self.subTest(field=list(change)):
                data = json.loads(json.dumps(valid))
                data['runs'][0]['tasks'][0]['rows'][0].update(change)
                file.write_text(json.dumps(data), encoding='utf-8')
                with self.assertRaises(ProjectError):
                    WorkerStore(self.project).rows()
        for change in [dict(total=True), dict(done=1), dict(live=True), dict(rows=[]), dict(raw='hidden')]:
            with self.subTest(field=list(change)):
                data = json.loads(json.dumps(valid))
                data['runs'][0]['tasks'][0].update(change)
                file.write_text(json.dumps(data), encoding='utf-8')
                with self.assertRaises(ProjectError):
                    WorkerStore(self.project).rows()

    def test_limit_keeps_current_work_totals_and_whole_rows_even_with_escaped_unicode(self):
        tasks = [task('😀' * 512, 'completed', str(i)) for i in range(9)] + [task('Still running')]

        def stage(plan):
            call(plan, todos=tasks)
            yield 'answer', 'STATUS: BLOCKED\nWaiting for input'

        row = self.run_stages(stage)
        self.assertTrue(row.get('tasks'))
        snapshot, = row['tasks']
        self.assertEqual((snapshot['done'], snapshot['total']), (9, 10))
        self.assertIn(tasks[-1], snapshot['rows'])
        self.assertTrue(all(item in tasks for item in snapshot['rows']))
        self.assertLessEqual(len(json.dumps(snapshot, separators=(',', ':'))), 12 * 1024)

    def test_history_budget_evicts_older_reports_not_stages_of_current_run(self):
        labels = [f'Stage {i}' for i in range(32)]
        for name in ('Older', 'Current'):
            run = self.store.reserve('custom', 'demo', labels)
            with self.store.claim(run):
                for index, label in enumerate(labels):
                    tasks = [task(f'{name} {label} ' + '😀' * 440, 'completed', key) for key in ('a', 'b')]
                    self.store.record_tasks(run, index, tasks, live=False)
                    self.store.complete_step(run, 'Checked')
            latest, = WorkerStore(self.project).rows()
            self.assertEqual((latest['id'], latest['status']), (run, 'done'))
            self.assertEqual(len(latest['tasks']), len(labels))
            self.assertGreater(worker_tasks.history_size([latest]) * 2, worker_tasks.HISTORY_BYTES)
            self.assertLessEqual(worker_tasks.history_size([latest]), worker_tasks.HISTORY_BYTES)
            for label, stage in zip(labels, latest['tasks']):
                self.assertEqual((stage['total'], stage['done'], len(stage['rows'])), (2, 2, 2))
                self.assertTrue(all(row['content'].startswith(f'{name} {label} ') for row in stage['rows']))
