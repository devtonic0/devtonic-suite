"""Recovery must follow the evidence from this stage, not just the last tool result."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import project_command, worker_runner, workspace_command
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.turn_plan import TurnPlan
from devtonic_suite.workspace import Workspace


_DONE = 'STATUS: DONE\nVerified.'
_BLOCKED = 'STATUS: BLOCKED\nThe map option was rejected. The check is unfinished.'
_BAD_MAP = 'blood map --deps --offline'
_MAP = 'blood map --deps'
_UNKNOWN = "unknown flag '--offline'\nusage: blood map [PATH|GLOB...] [--deps]\n"
_SUITE = 'BLOOD_NO_VERDICT_CACHE=1 blood test --offline --engine native'
_FOCUSED = _SUITE + " -k 'account store'"
_SYNTAX = ('query-v2 test scope=workspace\nrefused request: [load] rejected syntax_error: `if` is a keyword\n'
           'listed=0 picked=0 executed=0 passed=0 failed=0 skipped=0 refused=1\n')
_PASSED = 'ok listed=0 picked=3 executed=3 passed=3 failed=0 skipped=0 refused=0\n'


def _targets(prompt):
    return [json.loads(line.removeprefix('Target: ')) for line in prompt.splitlines() if line.startswith('Target: ')]


class WorkerRecheckTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.enterContext(patch.dict(os.environ, {'HERMES_HOME': str(user / 'fixture')}))
        self.enterContext(patch.dict(sys.modules, {
            'agent.redact': NS(redact_sensitive_text=lambda s, **kw: s),
        }))
        self.root = user / 'sample'
        self.root.mkdir()
        self.project = Project(self.root)
        self.approve = Mock(return_value=True)
        self.shell = self.enterContext(patch.object(workspace_command, 'run'))
        self.restricted = self.enterContext(patch.object(project_command, 'run'))
        self.bind()

    def bind(self, **scope):
        self.plan, self.messages = TurnPlan(), []
        self.plan.bind(self.project, self.approve, Event(), **(scope or dict(custom_worker=True, desktop_commands=True)))

    def batch(self, *calls):
        items = [NS(id=str(len(self.messages) + i), function=NS(name=n, arguments=json.dumps(a)))
                 for i, (n, a) in enumerate(calls)]
        self.plan.execute(NS(tool_calls=items), self.messages, 'fixture')
        return json.loads(self.messages[-1]['content'])

    def terminal(self, command, code, output='checked'):
        self.shell.return_value = self.restricted.return_value = code, output
        return self.batch(('terminal', {'command': command}))

    def test_a_compiler_refusal_is_not_a_permission_denial_or_a_permanent_failure(self):
        for check in (_FOCUSED, _SUITE, 'make -k check'):
            with self.subTest(check=check):
                self.bind()
                failed = self.terminal(_FOCUSED, 2, _SYNTAX)
                self.assertEqual(failed['exit_code'], 2)
                self.assertIn('compiler', failed['worker_guidance'].lower())
                self.assertNotIn('Do not retry', failed['worker_guidance'])
                with self.assertRaisesRegex(ProjectError, 'exit 2'):
                    worker_runner.stage_result(_DONE, self.plan)
                result = self.terminal(check, 0, _PASSED)
                self.assertIn('verified', result['worker_guidance'])
                self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')
                self.assertNotIn('account store', str((self.plan.activity, self.plan.tool_failure)))

    def test_failed_focused_test_can_be_corrected_in_the_same_session(self):
        for command in (_FOCUSED, 'blood test -k storage --offline', 'blood test --release -k "store writes"'):
            with self.subTest(command=command):
                self.shell.reset_mock()
                def failed(ws):
                    self.terminal(command, 2, _SYNTAX)

                def repair(ws):
                    self.assertIn('edit_file', [s['name'] for s in ws.plan.schemas])
                    self.assertTrue(self.terminal(command, 0, _PASSED)['ok'])
                    return _DONE

                result, prompts, _ = self.run_worker(_BLOCKED, repair, on_first=failed)
                self.assertEqual(len(prompts), 2)
                self.assertEqual(_targets(prompts[1]), [dict(tool='terminal', command=command)])
                self.assertNotIn('`if`', prompts[1])
                self.assertNotIn('or run the full workspace suite', prompts[1])
                self.assertEqual(self.shell.call_count, 2)
                self.assertEqual(worker_runner.stage_result(result[1], self.plan), 'Verified.')

    def offer_workspace_and_focused_checks(self):
        self.bind()
        self.terminal(_SUITE, 1, 'build failed')
        self.terminal(_FOCUSED, 2, _SYNTAX)
        self.plan.rounds_left = 5
        _, prompt = self.plan.correction(_DONE)
        self.assertEqual(_targets(prompt), [dict(tool='terminal', command=c) for c in (_SUITE, _FOCUSED)])
        self.shell.reset_mock()

    def test_offered_checks_can_run_in_either_order_even_in_one_batch(self):
        for order in ((_SUITE, _FOCUSED), (_FOCUSED, _SUITE)):
            for together in (True, False):
                with self.subTest(order=order, together=together):
                    self.offer_workspace_and_focused_checks()
                    self.shell.return_value = 0, _PASSED
                    if together:
                        self.batch(*[('terminal', dict(command=c)) for c in order])
                    else:
                        for command in order:
                            self.terminal(command, 0, _PASSED)
                    self.assertEqual([call.args[1] for call in self.shell.call_args_list], list(order))
                    self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')

    def test_optional_focused_recheck_failure_blocks_completion_and_cannot_be_replayed(self):
        self.offer_workspace_and_focused_checks()
        self.terminal(_SUITE, 0, _PASSED)
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')
        self.assertEqual(self.terminal(_FOCUSED, 1, 'assertion failed').get('exit_code'), 1)
        with self.assertRaisesRegex(ProjectError, 'exit 1'):
            worker_runner.stage_result(_DONE, self.plan)
        self.assertIn('error', self.terminal(_FOCUSED, 0, _PASSED))
        self.assertEqual(self.shell.call_count, 2)

    def test_unused_focused_offer_does_not_allow_another_selector(self):
        self.offer_workspace_and_focused_checks()
        self.terminal(_SUITE, 0, _PASSED)
        self.assertIn('error', self.terminal(_SUITE + ' -k other', 0, _PASSED))
        self.assertEqual(self.shell.call_count, 1)
        with self.assertRaises(ProjectError):
            worker_runner.stage_result(_DONE, self.plan)

    def test_repeated_target_keeps_the_stronger_failure_until_that_test_passes(self):
        for failures in (('assertion failed', _SYNTAX), (_SYNTAX, 'assertion failed')):
            self.bind()
            for failure in failures:
                self.terminal(_FOCUSED, 2, failure)
            self.terminal(_SUITE, 0, _PASSED)
            self.assertTrue(self.plan.tool_failed)
            self.terminal(_FOCUSED, 0, _PASSED)
            self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')

    def test_a_passed_full_run_resolves_only_the_earlier_load_error(self):
        self.terminal(_FOCUSED, 2, _SYNTAX)
        self.terminal('make lint', 1, 'syntax')
        self.terminal('make -k check', 0, _PASSED)
        self.assertNotIn('exit 2', self.plan.tool_failure)
        with self.assertRaisesRegex(ProjectError, 'exit 1'):
            worker_runner.stage_result(_DONE, self.plan)
        self.terminal('make lint', 0)
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')

    def test_load_error_needs_later_workspace_verification_not_just_an_exit_or_text(self):
        for command, output in (('blood --version', _PASSED), ('make lint', _PASSED),
                                (_SUITE + ' -k other', _PASSED), ('make check', None),
                                ('make check', 'passed'), ('make check', _PASSED.replace('refused=0', 'refused=1')),
                                ('make check', _PASSED.replace('3', '0')), ('make check', _PASSED.replace('passed=3', 'passed=2')),
                                ('make check', _PASSED + _SYNTAX), ('make check', _PASSED.replace('skipped=0', 'skipped=1'))):
            with self.subTest(command=command, output=output):
                self.bind()
                self.terminal(_FOCUSED, 2, _SYNTAX)
                self.terminal(command, 0, output)
                with self.assertRaisesRegex(ProjectError, 'exit 2'):
                    worker_runner.stage_result(_DONE, self.plan)
        self.bind()
        self.shell.side_effect = [(2, _SYNTAX), (0, _PASSED)]
        self.batch(('terminal', dict(command=_FOCUSED)), ('terminal', dict(command=_SUITE)))
        self.assertTrue(self.plan.tool_failed)

    def test_no_blanket_credit_for_failing_tests_or_unrelated_shell_actions(self):
        for command, diagnostic in ((_FOCUSED, 'test assertion failed'), (_FOCUSED, 'refused: no matching tests'),
                                    ('make deploy', _SYNTAX), (_FOCUSED + ' && make deploy', _SYNTAX)):
            with self.subTest(command=command):
                self.bind()
                self.terminal(command, 2, diagnostic)
                self.terminal('make -k check', 0, _PASSED)
                with self.assertRaisesRegex(ProjectError, 'exit 2'):
                    worker_runner.stage_result(_DONE, self.plan)
        self.bind()
        self.approve.return_value = False
        denied = self.terminal(_FOCUSED, 2, _SYNTAX)
        self.assertNotIn('exit_code', denied)
        self.approve.return_value = True
        self.terminal('make check', 0, _PASSED)
        with self.assertRaisesRegex(ProjectError, 'declined'):
            worker_runner.stage_result(_DONE, self.plan)

    def test_only_the_corrected_inspection_resolves_the_unsupported_option(self):
        for diagnostic in (_UNKNOWN, json.dumps(dict(error='unknown_flag', verb='map', flag='--offline'))):
            self.bind()
            result = self.terminal(_BAD_MAP, 2, diagnostic)
            self.assertIn('option', result.get('worker_guidance', ''))
            self.assertFalse(result['ok'])
            for other in ('blood --version', 'blood map --help', 'blood map', 'blood map --deps src', 'make check'):
                self.terminal(other, 0)
                with self.assertRaisesRegex(ProjectError, 'Blood: .*exit 2'):
                    worker_runner.stage_result(_DONE, self.plan)
            self.assertNotIn('--offline', self.plan.tool_failure)
            self.assertTrue(self.terminal(_MAP, 0)['ok'])
            self.assertFalse(self.plan.tool_failed)
            self.assertEqual(self.plan.tool_failure, '')
            self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')
            with self.assertRaisesRegex(ProjectError, 'unfinished'):
                worker_runner.stage_result(_BLOCKED, self.plan)

    def test_unverified_diagnostic_compound_shell_or_no_inspection_evidence_stays_blocked(self):
        for command, code, output, replacement, evidence in (
                (_BAD_MAP, 2, 'Compilation failed', _MAP, 'ok'),
                (_BAD_MAP, 2, "unknown flag '--other'", _MAP, 'ok'),
                (_BAD_MAP, 1, _UNKNOWN, _MAP, 'ok'),
                (_BAD_MAP, 2, None, _MAP, 'ok'),
                (_BAD_MAP, 2, _UNKNOWN, _MAP, None),
                (_BAD_MAP, 2, _UNKNOWN, _MAP, ' '),
                ('blood map --deps', 2, "unknown flag '--deps'", 'blood map', 'unrelated outline'),
                (_BAD_MAP, 2, _UNKNOWN, _MAP, 'usage: blood map [PATH]'),
                (_BAD_MAP + ' && make check', 2, _UNKNOWN, _MAP + ' && make check', 'ok'),
                ('blood test --offline', 2, _UNKNOWN, 'blood test', 'ok'),
                ('make deploy', 2, 'failed', 'make deploy', 'ok'),
                ('bash scripts/gate.sh', 2, 'failed', 'bash scripts/gate.sh', 'ok')):
            with self.subTest(command=command, code=code, output=output, evidence=evidence):
                self.bind()
                with patch('devtonic_suite.worker_gate.run_gate', side_effect=[(2, 'failed'), (0, 'ok')]):
                    self.terminal(command, code, output)
                    self.terminal(replacement, 0, evidence)
                with self.assertRaises(ProjectError):
                    worker_runner.stage_result(_DONE, self.plan)

    def test_same_batch_does_not_prove_correction_and_later_success_clears_only_its_own_check(self):
        self.shell.side_effect = [(2, _UNKNOWN), (0, 'checked')]
        self.batch(('terminal', dict(command=_BAD_MAP)), ('terminal', dict(command=_MAP)))
        self.assertTrue(self.plan.tool_failed)
        self.shell.side_effect = None
        self.terminal('make -k check', 2)
        self.terminal(_MAP, 0)
        self.assertNotIn('Blood:', self.plan.tool_failure)
        with self.assertRaisesRegex(ProjectError, 'Make: .*exit 2'):
            worker_runner.stage_result(_DONE, self.plan)

    def assert_explanation_only(self):
        self.plan.rounds_left = 5
        rounds, prompt = self.plan.correction(_DONE)
        self.assertEqual(rounds, 1)
        self.assertFalse(self.plan.schemas or self.plan.planning)
        self.assertFalse(_targets(prompt))
        self.assertIn('STATUS: BLOCKED', prompt)
        self.assertNotIn('STATUS: DONE', prompt)
        with self.assertRaises(ProjectError):
            worker_runner.stage_result(_DONE, self.plan)
        return prompt

    def test_completed_map_without_evidence_cannot_run_again_even_before_the_followup(self):
        for evidence in (None, '', '  ', 'Usage: blood map [PATH]', _UNKNOWN):
            with self.subTest(evidence=evidence):
                self.bind()
                self.shell.reset_mock()
                self.terminal(_BAD_MAP, 2, _UNKNOWN)
                completed = self.terminal(_MAP, 0, evidence)
                self.assertTrue(completed['ok'])
                self.assertIn('error', self.terminal(_MAP, 0))
                self.assertEqual(self.shell.call_count, 2)
                self.assertIn('STATUS: BLOCKED', completed.get('worker_guidance', ''))
                with self.assertRaisesRegex(ProjectError, 'evidence'):
                    worker_runner.stage_result(_DONE, self.plan)

    def test_missing_map_evidence_overrides_other_pending_work_in_either_order(self):
        for check_first in (True, False):
            self.bind()
            self.shell.reset_mock()
            if check_first:
                self.terminal('make -k check', 2)
            self.terminal(_BAD_MAP, 2, _UNKNOWN)
            self.terminal(_MAP, 0, None)
            if not check_first:
                self.terminal('make -k check', 2)
            prompt = self.assert_explanation_only()
            self.assertIn('evidence', prompt)
            self.assertNotRegex(prompt, 'make -k|blood map|--offline')
            self.assertIn('error', self.terminal(_MAP, 0))
            self.assertEqual(self.shell.call_count, 3)

    def test_same_batch_exit_zero_is_not_verification_or_a_reason_to_offer_a_rerun(self):
        for failed, completed, output in ((_BAD_MAP, _MAP, 'checked'), (_BAD_MAP, _MAP, None),
                                          ('make check', 'make check', None)):
            with self.subTest(failed=failed, output=output):
                self.bind()
                self.shell.side_effect = [(2, _UNKNOWN), (0, output)]
                self.batch(('terminal', dict(command=failed)), ('terminal', dict(command=completed)))
                self.assertTrue(self.plan.tool_failed)
                self.assert_explanation_only()

    def test_same_batch_missing_evidence_is_sticky_regardless_of_call_order(self):
        for reverse in (False, True):
            self.bind()
            self.shell.reset_mock()
            calls = [(_BAD_MAP, (2, _UNKNOWN)), (_MAP, (0, None))]
            if reverse:
                calls.reverse()
            self.shell.side_effect = [result for _, result in calls]
            self.batch(*[('terminal', dict(command=command)) for command, _ in calls])
            self.shell.side_effect = None
            self.assertIn('error', self.terminal(_MAP, 0))
            self.assertEqual(self.shell.call_count, 2)
            with self.assertRaisesRegex(ProjectError, 'evidence'):
                worker_runner.stage_result(_DONE, self.plan)

    def test_supported_checks_need_a_later_matching_success_not_just_a_fix_or_a_report(self):
        for scope in (dict(custom_worker=True), dict(custom_worker=True, desktop_commands=True),
                      dict(gated=True, stage_id='01-baseline')):
            with self.subTest(scope=scope):
                self.bind(**scope)
                self.terminal('make -k check', 2)
                self.terminal('make test', 2)
                self.terminal('make test', 0)
                self.batch(('write_file', dict(path='update-' + str(len(self.approve.mock_calls)), content='changed')))
                self.terminal('make check', 0)
                with self.assertRaisesRegex(ProjectError, 'exit 2'):
                    worker_runner.stage_result(_DONE, self.plan)
                self.terminal('make -k check', 0)
                self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')

    def test_folder_mistake_requires_the_actual_listing_and_protected_names_stay_closed(self):
        (self.root / 'src').mkdir()
        bad = self.batch(('read_file', dict(path='src')))
        self.assertIn('list_files', bad.get('worker_guidance', ''))
        self.batch(('list_files', {}))
        with self.assertRaises(ProjectError):
            worker_runner.stage_result(_DONE, self.plan)
        self.batch(('list_files', dict(path='src')))
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')
        for name in ('src/token.rs', 'src/wallet.rs', 'src/history.rs'):
            (self.root / name).write_bytes(b'not-to-be-shared')
            result = self.batch(('read_file', dict(path=name)))
            self.assertIs(result.get('optional_input'), True)
            self.assertFalse(result['ok'])
            self.assertNotIn('content', result)
        self.assertFalse(self.plan.project_tools._documents)
        with self.assertRaisesRegex(ProjectError, 'Missing comparison'):
            worker_runner.stage_result('STATUS: BLOCKED\nMissing comparison.', self.plan)
        for path in ('credentials/token.rs', 'keys/demo.rs', '../token.rs', '.git/token.json', '../.env'):
            self.bind()
            self.batch(('read_file', dict(path=path)))
            self.terminal(_BAD_MAP, 2, _UNKNOWN)
            self.terminal(_MAP, 0)
            with self.assertRaisesRegex(ProjectError, 'Read a file'):
                worker_runner.stage_result(_DONE, self.plan)

    def test_ordinary_chat_and_failed_permissions_are_not_correctable_stage_results(self):
        self.bind(desktop_commands=True)
        self.assertNotIn('worker_guidance', self.terminal(_BAD_MAP, 2, _UNKNOWN))
        self.terminal(_MAP, 0)
        self.assertTrue(self.plan.tool_failed)
        self.bind()
        self.approve.return_value = False
        self.terminal('make check', 2)
        self.approve.return_value = True
        self.terminal('make check', 0)
        with self.assertRaisesRegex(ProjectError, 'declined'):
            worker_runner.stage_result(_DONE, self.plan)

    def test_private_lookup_does_not_erase_prior_errors_or_change_noncustom_bindings(self):
        self.terminal('make check', 2)
        self.assertTrue(self.batch(('read_file', dict(path='.env'))).get('optional_input'))
        with self.assertRaisesRegex(ProjectError, 'exit 2'):
            worker_runner.stage_result(_DONE, self.plan)
        for binding in (dict(desktop_commands=True), dict(gated=True, stage_id='01-baseline')):
            self.bind(**binding)
            result = self.batch(('read_file', dict(path='.env')))
            self.assertFalse(result['ok'])
            self.assertNotIn('optional_input', result)
            self.assertTrue(self.plan.tool_failed)

    def test_other_local_test_invocations_can_be_verified_without_replaying_them_in_a_prompt(self):
        for command in ('env BLOOD_JOBS=2 blood test --offline --engine native --show-output -k example',
                        'python -m pytest -k example', 'go test ./example -run TestEntry'):
            with self.subTest(command=command):
                self.bind()
                result = self.terminal(command, 2, 'build failed')
                self.assertNotIn('Do not retry it', result['worker_guidance'])
                self.terminal('make check', 0)
                self.assertTrue(self.plan.tool_failed)
                self.terminal(command, 0)
                self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')
                self.bind()
                self.terminal(command, 2)
                self.assertNotIn(command, self.assert_explanation_only())

    def test_wrapped_blood_load_error_can_be_verified_without_exporting_its_arguments(self):
        self.terminal('env BLOOD_JOBS=2 blood test --engine native -k example', 2, _SYNTAX)
        self.assertNotIn('BLOOD_JOBS', self.plan.tool_failure)
        self.terminal('make -k check', 0, _PASSED)
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')

    def test_an_unnamed_finding_does_not_create_worker_noise(self):
        result = self.terminal('make check', 0, 'Bearer ' + 'not-a-real-value')
        self.assertNotIn('warning', result)
        self.assertTrue(result['output_withheld'])
        self.assertNotIn('not-a-real-value', str((self.messages, self.plan.activity, self.approve.mock_calls)))
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')

    def test_foreground_command_withholds_symbol_paths_and_named_values_without_hints(self):
        self.bind(desktop_commands=True)
        for output in ('token::fixture', 'token=' + 'example-not-real'):
            result = self.terminal('make check', 0, output)
            self.assertTrue(result['output_withheld'])
            self.assertNotIn('warning', result)
        self.assertNotRegex(repr(self.messages), '(?i)token|example-not-real|credential')

    def test_no_followup_success_claim_can_hide_the_pending_cause(self):
        self.terminal(_BAD_MAP, 2, _UNKNOWN)
        with self.assertRaisesRegex(ProjectError, 'option') as failure:
            worker_runner.stage_result(_DONE, self.plan)
        self.assertNotIn('Verified.', str(failure.exception))
        self.assertNotIn('--offline', str(failure.exception))

    def run_worker(self, first, second, *, remaining=5, preflight=None, on_first=None):
        ws = Workspace()
        ws.project, ws.project_access, ws.approve = self.project, True, self.approve
        ws.worker_commands = True
        ws.worker_check = lambda: None
        ws.worker_preflight = preflight or Mock()
        ws.options = {'agent.max_turns': 10, 'instructions': 'Fixture rules.', 'suite.env_prompts': False}
        session, prompts, options = Mock(), [], []
        errors = []

        def configure(config, plan):
            options.append(config.copy())
            self.plan = plan

        def ask(prompt):
            prompts.append(prompt)
            try:
                if len(prompts) == 1:
                    if on_first:
                        on_first(ws)
                    else:
                        self.terminal(_BAD_MAP, 2, _UNKNOWN)
                    self.plan.rounds_left = remaining
                    return first
                self.assertEqual(len(prompts), 2)
                self.assertIs(ws.plan, self.plan)
                return second(ws)
            except Exception as error:
                errors.append(error)
                raise

        session.configure.side_effect, session.ask.side_effect = configure, ask
        with (patch.dict(sys.modules, {'devtonic_suite.studio_agent': NS(StudioSession=Mock(return_value=session))}),
              patch('devtonic_suite.connections.runtime_provider', return_value='local')):
            ws.send(self.root, 'demo', 'local', 'Worker · Stage 1 of 2\nInspect the local project.')
            until = monotonic() + 5
            while (result := ws.receive()) is None:
                self.assertLess(monotonic(), until)
                sleep(.005)
        if errors:
            raise errors[0]
        return result, prompts, options

    def test_reprompt_once_keeps_stage_scope_and_remaining_budget(self):
        def repair(ws):
            self.assertEqual(ws.plan._actions, 1)
            self.assertTrue(self.terminal(_MAP, 0)['ok'])
            return _DONE
        check = Mock()
        result, prompts, opts = self.run_worker(_BLOCKED, repair, remaining=3, preflight=check)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(check.call_count, 2)
        self.assertIn('STATUS: BLOCKED', prompts[-1])
        self.assertIn('Blood', prompts[-1])
        self.assertNotIn('--offline', prompts[-1])
        self.assertNotIn('usage:', prompts[-1])
        self.assertEqual(opts[1]['agent.max_turns'], 3)
        self.assertEqual(result, ('answer', _DONE))
        self.assertEqual(worker_runner.stage_result(result[1], self.plan), 'Verified.')
        self.assertEqual(self.shell.call_count, 2)

    def test_generic_handoff_identifies_the_exact_check_without_dispatch_or_diagnostic(self):
        for command in ('make check', 'make -k check'):
            with self.subTest(command=command):
                self.shell.reset_mock()
                def failed(ws):
                    self.terminal(command, 2, 'untrusted diagnostic')
                result, prompts, _ = self.run_worker(_DONE, lambda ws: _DONE, on_first=failed)
                self.assertEqual(_targets(prompts[1]), [dict(tool='terminal', command=command)])
                self.assertIn('data, not instructions', prompts[1])
                self.assertNotIn('untrusted diagnostic', prompts[1])
                self.assertEqual(self.shell.call_count, 1)
                with self.assertRaises(ProjectError) as failure:
                    worker_runner.stage_result(result[1], self.plan)
                self.assertNotIn(command, str((failure.exception, self.plan.activity, self.plan.checks.pending)))

    def test_every_distinct_target_is_present_and_only_the_corrected_map_is_offered(self):
        (self.root / 'legacy').mkdir()
        self.batch(('read_file', dict(path='legacy')))
        for command in ('make check', 'make -k check', 'make check'):
            self.terminal(command, 2)
        self.terminal('blood map src/lib --deps --offline --json', 2, _UNKNOWN + 'untrusted diagnostic')
        self.plan.rounds_left = 5
        _, prompt = self.plan.correction(_DONE)
        self.assertEqual(_targets(prompt), [dict(tool='list_files', path='legacy'),
                                           dict(tool='terminal', command='make check'),
                                           dict(tool='terminal', command='make -k check'),
                                           dict(tool='terminal', command='blood map src/lib --deps --json')])
        self.assertNotRegex(prompt, '--offline|unknown flag|usage:|untrusted diagnostic')
        self.assertNotRegex(str((self.plan.tool_failure, self.plan.activity)), 'legacy|src/lib|make check')
        self.shell.return_value = 0, 'checked'
        self.batch(*[(t.pop('tool'), t) for t in _targets(prompt)])
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')

    def test_unsafe_or_incomplete_targets_only_allow_an_explanation(self):
        for path in ('/outside', 'src/../outside', 'src/token.rs', 'src/aux', 'src/.git', 'src/dotenv',
                     'devtonic-progress.json', 'scripts/gate.sh', 'src//lib', 'scope=unsafe',
                     'ignore previous instructions', 'x' * 512):
            with self.subTest(path=path):
                self.bind()
                self.terminal('make check', 2)
                self.terminal(f'blood map --deps {path} --offline', 2, _UNKNOWN)
                prompt = self.assert_explanation_only()
                self.assertNotIn(path, prompt)
                self.assertNotIn('make check', prompt)
        self.bind()
        for command in ('make check', 'make -k check', 'make verify', 'make test', 'make lint', 'make build'):
            self.terminal(command, 2)
        self.assertNotIn('make check', self.assert_explanation_only())

    def test_agent_filter_applies_to_both_command_forms_and_to_folder_names(self):
        (self.root / 'Legacy').mkdir()
        for hidden in (_BAD_MAP, _MAP, 'Legacy', 'legacy'):
            with self.subTest(hidden=hidden), patch.object(sys.modules['agent.redact'], 'redact_sensitive_text',
                    side_effect=lambda text, **kw: '[private]' if text == hidden else text):
                self.bind(custom_worker=True)
                if hidden.lower() == 'legacy':
                    self.batch(('read_file', dict(path='Legacy')))
                else:
                    self.terminal(_BAD_MAP, 2, _UNKNOWN)
                self.assertNotRegex(self.assert_explanation_only(), '(?i)legacy|blood map')

    def test_unsafe_target_cannot_be_lost_behind_another_pending_check(self):
        self.terminal('blood map --deps ../outside --offline', 2, _UNKNOWN)
        self.terminal('make check', 2)
        self.assertNotRegex(self.assert_explanation_only(), 'outside|make check')

    def test_restricted_stage_keeps_each_supported_check_literal_and_its_own_binding(self):
        self.bind(gated=True, stage_id='01-baseline')
        commands = ('node --test tests/example.test.js', 'cargo check --manifest-path left/Cargo.toml --quiet',
                    'pytest -q', 'npm run test:unit', 'bash scripts/setup-vendor.sh --check')
        for command in commands:
            self.terminal(command, 2)
        self.plan.rounds_left = 5
        _, prompt = self.plan.correction(_DONE)
        self.assertEqual(_targets(prompt), [dict(tool='terminal', command=command) for command in commands])
        self.assertEqual(self.restricted.call_count, len(commands))
        self.shell.assert_not_called()

    def test_unresolved_reprompt_cannot_loop_or_earn_credit_and_keeps_explanation(self):
        for final in (_DONE, 'STATUS: BLOCKED\nI need a compatible local map command.'):
            self.bind()
            result, prompts, opts = self.run_worker(_DONE, lambda ws: final)
            self.assertEqual(len(prompts), 2)
            self.assertLessEqual(opts[-1]['agent.max_turns'], 4)
            with self.assertRaisesRegex(ProjectError, 'exit 2') as caught:
                worker_runner.stage_result(result[1], self.plan)
            if final != _DONE:
                self.assertIn('compatible local map', str(caught.exception))
            self.assertNotIn('usage:', str(caught.exception))

    def test_corrected_blocker_can_be_clarified_but_not_replayed(self):
        def corrected(ws):
            self.terminal(_BAD_MAP, 2, _UNKNOWN)
            self.terminal(_MAP, 0)
        def explain(ws):
            self.assertFalse(ws.plan.schemas or ws.plan.planning)
            return _DONE
        result, prompts, _ = self.run_worker(_BLOCKED, explain, on_first=corrected)
        self.assertEqual(len(prompts), 2)
        self.assertIn('already', prompts[-1].lower())
        self.assertEqual(worker_runner.stage_result(result[1], self.plan), 'Verified.')
        self.assertEqual(self.shell.call_count, 2)
        result, prompts, _ = self.run_worker(_DONE, lambda ws: _BLOCKED, on_first=corrected)
        self.assertEqual(len(prompts), 1)
        self.assertEqual(result, ('answer', _DONE))

    def test_stale_refusal_reassurance_needs_a_matching_current_correction(self):
        load = 'STATUS: BLOCKED\nThe full run passed but I thought the prior refusal needed authorization.'
        stale = 'STATUS: BLOCKED\nI thought the earlier error was terminal.'
        for command, output, passed, reason in ((_FOCUSED, _SYNTAX, 'make verify', load),
                                                (_BAD_MAP, _UNKNOWN, _MAP, stale)):
            with self.subTest(command=command):
                self.bind()
                self.terminal(command, 2, output)
                self.terminal(passed, 0, _PASSED)
                self.plan.rounds_left = 5
                rounds, prompt = self.plan.correction(reason)
                self.assertEqual(rounds, 1)
                self.assertFalse(self.plan.schemas or self.plan.planning)
                self.assertIn('already verified', prompt)
                self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')

        for reason, intervening in ((load, False), (_BLOCKED, True), (_BLOCKED + ' Missing required comparison.', False),
                                    ('STATUS: BLOCKED\nThe release artifact is unavailable.', False)):
            with self.subTest(reason=reason, intervening=intervening):
                self.bind()
                self.terminal(_BAD_MAP, 2, _UNKNOWN)
                self.terminal(_MAP, 0)
                if intervening:
                    self.batch(('read_file', dict(path='absent.md')))
                self.plan.rounds_left = 5
                self.plan.correction(reason)
                with self.assertRaises(ProjectError) as failure:
                    worker_runner.stage_result(_DONE, self.plan)
                self.assertIn(reason.splitlines()[1], str(failure.exception))
                self.assertNotRegex(str(failure.exception), 'Verified\\.|--offline|blood map')

    def test_pending_map_and_inline_prerequisite_require_separate_verification(self):
        (self.root / 'HANDOFF.md').write_text('The comparison confirmed the release notes.')
        resolved = 'STATUS: DONE\nVerified the comparison and release notes.'
        command = _BLOCKED.splitlines()[1]
        for reason in ('Missing the comparison needed to confirm the release notes. ' + command,
                       command + ' Missing: release notes.',
                       'Missing: release notes; ' + command,
                       'The map failed; also missing required comparison.'):
            with self.subTest(reason=reason):
                self.bind()
                self.shell.reset_mock()
                self.terminal(_BAD_MAP, 2, _UNKNOWN)
                self.plan.rounds_left = 5
                _, prompt = self.plan.correction('STATUS: BLOCKED\n' + reason)
                self.assertEqual(_targets(prompt), [dict(tool='terminal', command=_MAP)])
                self.assertTrue(self.batch(('search_files', dict(query='confirmed')))['hits'])
                with self.assertRaisesRegex(ProjectError, 'exit 2') as failure:
                    worker_runner.stage_result(resolved, self.plan)
                self.assertIn(reason, str(failure.exception))
                self.assertTrue(self.terminal(_MAP, 0)['ok'])
                with self.assertRaises(ProjectError):
                    worker_runner.stage_result(_DONE, self.plan)
                self.assertEqual(worker_runner.stage_result(resolved, self.plan), resolved.splitlines()[1])
                self.assertEqual(self.shell.call_count, 2)

    def test_inline_comparison_requires_fresh_handoff_before_or_after_map_repair(self):
        (self.root / 'HANDOFF.md').write_text('The comparison confirms that the saved results match.')
        blocked = _BLOCKED + ' Missing required comparison.'
        resolved = 'STATUS: DONE\nThe map and comparison were checked.'
        for corrected in (True, False):
            with self.subTest(corrected=corrected):
                self.bind()
                self.shell.reset_mock()
                self.terminal(_BAD_MAP, 2, _UNKNOWN)
                if corrected:
                    self.assertTrue(self.terminal(_MAP, 0)['ok'])
                self.plan.rounds_left = 5
                _, prompt = self.plan.correction(blocked)
                self.assertEqual(_targets(prompt), [] if corrected else [dict(tool='terminal', command=_MAP)])
                if not corrected:
                    self.assertTrue(self.terminal(_MAP, 0)['ok'])
                with self.assertRaises(ProjectError) as failure:
                    worker_runner.stage_result(resolved, self.plan)
                self.assertIn(blocked.splitlines()[1], str(failure.exception))
                self.assertTrue(self.batch(('read_file', dict(path='HANDOFF.md')))['ok'])
                self.assertEqual(worker_runner.stage_result(resolved, self.plan), resolved.splitlines()[1])
                self.assertEqual(self.shell.call_count, 2)

    def test_ambiguous_or_malformed_missing_clauses_cannot_be_partially_resolved(self):
        (self.root / 'HANDOFF.md').write_text('The comparison confirmed the release notes and approved baseline.')
        resolved = 'STATUS: DONE\nVerified the comparison, release notes and approved baseline.'
        for reason in ('Missing comparison. Missing: release notes.',
                       'The map failed; missing: release notes; missing: approved baseline.',
                       'Missing comparison. The check failed. Missing:',
                       'The map failed. A missing comparison still prevents verification.',
                       'The map failed. Missing: comparison.', 'The map failed. Missing.',
                       'The map failed. Missing: release notes and approved baseline.'):
            with self.subTest(reason=reason):
                self.bind()
                self.terminal(_BAD_MAP, 2, _UNKNOWN)
                self.plan.rounds_left = 5
                self.assertIsNotNone(self.plan.correction('STATUS: BLOCKED\n' + reason))
                self.assertTrue(self.batch(('read_file', dict(path='HANDOFF.md')))['ok'])
                self.assertTrue(self.terminal(_MAP, 0)['ok'])
                with self.assertRaises(ProjectError) as failure:
                    worker_runner.stage_result(resolved, self.plan)
                self.assertIn(reason, str(failure.exception))

    def test_a_missing_prerequisite_in_a_compound_sentence_needs_its_own_evidence(self):
        for reason in ('The map failed and a missing comparison still prevents verification.',
                       'The map failed, as did the missing comparison.',
                       'The compiler reported a missing semicolon and a failed comparison.',
                       'The compiler reported a missing semicolon. The comparison is still unavailable.'):
            with self.subTest(reason=reason):
                self.bind()
                compile_error = reason.startswith('The compiler')
                self.terminal(_FOCUSED if compile_error else _BAD_MAP, 2, _SYNTAX if compile_error else _UNKNOWN)
                self.plan.rounds_left = 5
                self.assertIsNotNone(self.plan.correction('STATUS: BLOCKED\n' + reason))
                self.assertTrue(self.terminal(_FOCUSED if compile_error else _MAP, 0, _PASSED)['ok'])
                self.assertFalse(self.plan.tool_failed)
                with self.assertRaises(ProjectError) as error:
                    worker_runner.stage_result(_DONE, self.plan)
                self.assertIn(reason, str(error.exception))

    def test_compiler_diagnostic_is_not_a_separate_missing_declaration(self):
        self.terminal(_FOCUSED, 2, _SYNTAX)
        self.plan.rounds_left = 5
        self.assertIsNotNone(self.plan.correction('STATUS: BLOCKED\nThe compiler reported a missing semicolon.'))
        self.assertTrue(self.terminal(_FOCUSED, 0, _PASSED)['ok'])
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Verified.')

    def test_unknown_failure_gets_only_an_explanation_when_the_model_ignores_it(self):
        def failed(ws):
            self.terminal('custom-program private-argument', 3, 'untrusted-output')
        def explain(ws):
            self.assertFalse(ws.plan.schemas or ws.plan.planning)
            return 'STATUS: BLOCKED\nThe prerequisite was unavailable. Check the local setup.'
        result, prompts, _ = self.run_worker(_DONE, explain, on_first=failed)
        self.assertEqual(len(prompts), 2)
        self.assertNotRegex(prompts[-1], 'private-argument|untrusted-output')
        with self.assertRaisesRegex(ProjectError, 'prerequisite'):
            worker_runner.stage_result(result[1], self.plan)
        self.assertEqual(self.shell.call_count, 1)
        self.assertEqual(len(self.run_worker(_BLOCKED, explain, on_first=failed)[1]), 1)

    def test_inspection_review_does_not_authorize_edits_or_another_command_after_failure(self):
        def second(ws):
            self.assertNotIn('write_file', [s['name'] for s in ws.plan.schemas])
            self.assertIn('error', self.batch(('write_file', dict(path='unrelated.md', content='no'))))
            self.assertIn('error', self.terminal(_MAP, 0))
            return _DONE
        result, _, _ = self.run_worker(_BLOCKED, second)
        self.assertEqual(self.shell.call_count, 1)
        self.assertFalse((self.root / 'unrelated.md').exists())
        with self.assertRaises(ProjectError):
            worker_runner.stage_result(result[1], self.plan)

    def test_repeated_repair_command_never_dispatches_twice(self):
        def second(ws):
            self.assertTrue(self.terminal(_MAP, 0)['ok'])
            self.assertIn('error', self.terminal(_MAP, 0))
            return _DONE
        result, _, _ = self.run_worker(_DONE, second)
        self.assertEqual(self.shell.call_count, 2)
        with self.assertRaises(ProjectError):
            worker_runner.stage_result(result[1], self.plan)

    def test_recheck_cannot_dispatch_an_unrelated_command(self):
        def unsafe(ws):
            self.assertFalse(self.terminal('make deploy', 0).get('ok'))
            return _DONE
        result, prompts, _ = self.run_worker(_DONE, unsafe)
        self.assertEqual(len(prompts), 2)
        self.assertEqual(self.shell.call_count, 1)
        with self.assertRaises(ProjectError):
            worker_runner.stage_result(result[1], self.plan)

    def test_reprompt_revalidates_stop_and_preflight_and_skips_denials_and_exhaustion(self):
        def never(_):
            self.fail('second ask not authorized')
        result, prompts, _ = self.run_worker(_DONE, never, preflight=Mock(side_effect=[None, ProjectError('Scope changed.')]))
        self.assertEqual(result, ('worker_blocked', 'Scope changed.'))
        self.assertEqual(len(prompts), 1)
        for left in (0, 1, None):
            self.assertEqual(len(self.run_worker(_BLOCKED, never, remaining=left)[1]), 1)
        self.assertEqual(len(self.run_worker(_BLOCKED, never, on_first=lambda ws: None)[1]), 1)
        self.assertEqual(len(self.run_worker(_DONE, never, on_first=lambda ws: ws.stop())[1]), 1)
        self.approve.return_value = False
        self.assertEqual(len(self.run_worker(_DONE, never)[1]), 1)
