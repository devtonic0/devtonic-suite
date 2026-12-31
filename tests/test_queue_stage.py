"""Exercise discovery, checks and publication in one long saved-queue stage."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import project_command, worker_runner
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.turn_plan import TurnPlan


_REPORT = 'docs/chain/status/repair-01-baseline.md'
_DONE = 'STATUS: DONE\nReady for verification.'


class QueueStageTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.enterContext(patch.dict(os.environ, {'HERMES_HOME': str(user / 'profile')}))
        self.enterContext(patch.dict(sys.modules, {
            'agent.redact': Mock(redact_sensitive_text=lambda text, **kwargs: text),
        }))
        self.root = user / 'workspace'
        (self.root / 'docs/chain/status').mkdir(parents=True)
        (self.root / _REPORT).write_bytes(b'STATUS: BLOCKED\n')
        self.source = self.root / 'gui.js'
        self.source.write_bytes(b'const scratch = initial;\n')
        self.approve = Mock(return_value=True)
        self.bind()

    def bind(self, *, saved=True):
        self.plan = TurnPlan()
        self.plan.bind(Project(self.root), self.approve, Event(), gated=saved,
                       stage_id='01-baseline' if saved else None)
        self.messages = []

    def call(self, name, *, call_id=None, **args):
        call = SimpleNamespace(id=call_id or str(len(self.messages)),
                               function=SimpleNamespace(name=name, arguments=json.dumps(args)))
        self.plan.execute(SimpleNamespace(tool_calls=[call]), self.messages, 'fixture')
        return json.loads(self.messages[-1]['content'])

    def publish(self):
        result = self.call('write_file', path=_REPORT, content='STATUS: DONE\nChecks: verified\n')
        self.assertTrue(result.get('ok'), result)
        self.assertEqual((self.root / _REPORT).read_bytes(), b'STATUS: DONE\nChecks: verified\n')

    def assert_hard_failure(self, reply, marker):
        # Restore a clean, editable report even when the failed lookup was an
        # alias of the report on a case-insensitive filesystem.
        (self.root / _REPORT).write_bytes(b'STATUS: BLOCKED\n')
        self.assertTrue(self.call('read_file', path=_REPORT)['ok'])
        self.publish()
        self.assertFalse(reply.get('ok'))
        self.assertIn('error', reply)
        self.assertTrue({'lookup_unavailable', 'content', 'output', 'exit_code', 'output_withheld'}.isdisjoint(reply))
        self.assertTrue(self.plan.tool_failed)
        with self.assertRaises(ProjectError) as caught:
            worker_runner.stage_result(_DONE, self.plan)
        self.assertIn(reply['error'], str(caught.exception))
        self.assertNotIn('output', [c.args[0] for c in self.approve.call_args_list])
        self.assertFalse(marker in str((self.messages, self.plan.activity, self.approve.call_args_list,
                                       caught.exception)))

    def explore(self):
        for index in range(20):
            path = f'input-{index}.md'
            (self.root / path).write_bytes(b'public build note\n')
            self.assertTrue(self.call('read_file', path=path)['ok'])

    def test_field_like_source_withheld_in_full_then_fresh_report_required(self):
        for name, sample in [('README.md', 'token' + '=makeExample()'),
                             ('README.md', 'Example: token' + '=makeExample()'),
                             ('guide.md', '  EXAMPLE:  secret' + ' = placeholder'),
                             ('client.js', 'const sample = {secret' + ': placeholder};'),
                             ('quoted.js', '''const sample = {"ToKeN": 1, 'secret': 2};'''),
                             ('escaped.js', r'{"tok\x65n": 1, "ＳＥＣＲＥＴ"： 2}'),
                             ('example.js', 'const token = makeExample();'),
                             ('return.rs', 'return token::count();'),
                             ('import.rs', 'use crate::token::Value; let mut secret = None;'),
                             ('example.rs', 'let n = token::count();')]:
            with self.subTest(name=name):
                self.bind()
                (self.root / name).write_text('not-public-marker\n' + sample, encoding='utf-8')
                result = self.call('read_file', path=name, limit=1)
                self.assertFalse(result['ok'])
                self.assertTrue(result.get('lookup_unavailable'), result)
                self.assertNotIn('content', result)
                self.assertNotIn('not-public-marker', str(self.messages))
                self.assertNotIn('not-public-marker', str(self.approve.call_args_list))
                self.assertTrue(self.call('read_file', path=_REPORT)['ok'])
                with self.assertRaisesRegex(ProjectError, 'assigned stage report'):
                    worker_runner.stage_result(_DONE, self.plan)
                self.publish()
                self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Ready for verification.')
                (self.root / _REPORT).write_bytes(b'STATUS: BLOCKED\n')

    def test_filtered_read_never_authorizes_edit_or_hides_a_specific_blocker(self):
        self.source.write_text('token' + ' = makeExample()\n', encoding='utf-8')
        self.assertIn('error', self.call('read_file', path='gui.js'))
        with self.assertRaisesRegex(ProjectError, 'No isolated compiler'):
            worker_runner.stage_result('STATUS: BLOCKED\nNo isolated compiler.', self.plan)
        self.assertIn('error', self.call('write_file', path='gui.js', content='unreviewed'))
        self.assertEqual(self.source.read_text(encoding='utf-8'), 'token' + ' = makeExample()\n')
        self.assertNotIn('edit', [c.args[0] for c in self.approve.call_args_list])
        self.assertTrue(self.plan.tool_failed)

    def test_explicit_credential_or_protected_handoff_still_fails_closed(self):
        for name, sample in [('README.md', 'token' + '=sample\nBearer ' + 'private-marker'),
                             ('README.md', 'api_' + 'key=private-marker'),
                             ('README.md', 'access_' + 'token=private-marker'),
                             ('README.md', 'token' + '=sample\n' + 'npm_' + 'x' * 20),
                             (_REPORT, 'token' + '=private-marker')]:
            with self.subTest(name=name):
                self.bind()
                (self.root / name).write_text(sample, encoding='utf-8')
                reply = self.call('read_file', path=name)
                self.assertNotIn('lookup_unavailable', reply)
                self.assertTrue(self.plan.tool_failed)
                self.assertNotIn('private-marker', str(self.messages))
                with self.assertRaises(ProjectError):
                    worker_runner.stage_result(_DONE, self.plan)

    def test_space_qualified_fields_are_fatal_even_beside_bare_fields(self):
        for index, field in enumerate(('access token=', '"Client Secret": ', 'refresh   token = ',
                                       r'access\u0020tok\x65n=', r'client\x20secr\u0065t:',
                                       'ＡＣＣＥＳＳ　ＴＯＫＥＮ＝', 'api secret: ', 'shared secret=',
                                       'webhook secret=', 'service token=', 'bot token=')):
            with self.subTest(index=index):
                self.bind()
                text = 'hidden-marker\n' + ('token=example\n' if index else '') + field + 'hidden-marker'
                self.source.write_text(text, encoding='utf-8')
                self.assert_hard_failure(self.call('read_file', path='gui.js', limit=1), 'hidden-marker')

    def test_qualified_or_unbalanced_keys_cannot_recover_after_a_report_save(self):
        for field in ('"client.secret":', "'GitHub token':", '"other/@ToKeN"=', "'  SeCrEt':",
                      'client.secret=', 'other . ToKeN =', 'item->secret:', 'arbitrary token=',
                      'service:token=', 'client: token=', 'provider example: secret=', '"Example: token":',
                      'token":', "'secret=", '"token\':', 'client."secret":',
                      r'"other\u002etok\x65n":', '＂Ａｎｙ　ＳＥＣＲＥＴ＂：', r'other\x2esecr\u0065t='):
            with self.subTest(field=field):
                self.bind()
                # The second field can be in the same run of non-whitespace as the first value.
                self.source.write_text('token=example,' + field + 'hidden-marker', encoding='utf-8')
                self.assert_hard_failure(self.call('read_file', path='gui.js'), 'hidden-marker')

    def test_package_tokens_outrank_bare_fields_in_either_form_and_in_filtered_paths(self):
        for index, prefix in enumerate(('npm_', 'pypi-', r'np\u006d_', 'ｐｙｐｉ－')):
            with self.subTest(index=index):
                self.bind()
                marker = prefix + 'x' * 20
                bare = 'token=example' if index >= 2 else r'secr\x65t=example'
                self.source.write_text(bare + '\n' + marker, encoding='utf-8')
                self.assert_hard_failure(self.call('read_file', path='gui.js', limit=1), marker)
                self.bind()
                self.assert_hard_failure(self.call('read_file', path=f'token/{marker}.js'), marker)

    def test_filtered_handoff_excludes_case_and_compatibility_aliases(self):
        for alias in ('REPAIR-01-BASELINE.MD', 'ｒｅｐａｉｒ-01-Ｂaseline.md'):
            with self.subTest(alias=alias):
                self.bind()
                path = Path(_REPORT).with_name(alias)
                (self.root / path).write_bytes(b'token=hidden-marker\n')
                self.assert_hard_failure(self.call('read_file', path=path.as_posix()), 'hidden-marker')

    def test_saving_a_case_alias_does_not_resolve_an_unavailable_source(self):
        alias = _REPORT.replace('baseline', 'BASELINE')
        (self.root / alias).write_bytes(b'prior draft')
        self.source.write_bytes(b'let n = token::count();')
        self.assertTrue(self.call('read_file', path='gui.js').get('lookup_unavailable'))
        self.assertTrue(self.call('read_file', path=alias)['ok'])
        self.assertTrue(self.call('write_file', path=alias, content='new draft')['ok'])
        with self.assertRaisesRegex(ProjectError, 'assigned stage report'):
            worker_runner.stage_result(_DONE, self.plan)
        self.assertTrue(self.call('read_file', path=_REPORT)['ok'])
        self.publish()
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Ready for verification.')

    def test_agent_withheld_read_cannot_supply_an_edit_snapshot(self):
        self.source.write_text('sensitive-marker', encoding='utf-8')
        redactor = sys.modules['agent.redact']
        redactor.redact_sensitive_text = lambda value, **kw: value.replace('sensitive-marker', 'masked')
        result = self.call('read_file', path='gui.js')
        self.assertIn('withheld', result['error'])
        self.assertNotIn('lookup_unavailable', result)
        self.assertTrue(self.plan.tool_failed)
        result = self.call('write_file', path='gui.js', content='replacement')
        self.assertIn('read_file', result.get('error', ''))
        self.assertNotIn('sensitive-marker', str((self.messages, self.approve.call_args_list)))
        self.assertEqual(self.source.read_bytes(), b'sensitive-marker')

    def test_agent_filtered_check_uses_only_the_verified_exit_status(self):
        redactor = sys.modules['agent.redact']
        redactor.redact_sensitive_text = lambda value, **kw: value.replace('sensitive-marker', 'masked')
        with patch.object(project_command, 'run', return_value=(0, 'sensitive-marker')):
            result = self.call('terminal', command='cargo test')
        self.assertTrue(result.get('output_withheld'), result)
        self.assertEqual(result['exit_code'], 0)
        self.assertNotIn('sensitive-marker', str((self.messages, self.approve.call_args_list)))
        self.assertFalse(self.plan.tool_failed)

    def test_withheld_receipt_path_never_publishes_the_edit(self):
        redactor = sys.modules['agent.redact']
        redactor.redact_sensitive_text = lambda value, **kw: value.replace('hidden-path', 'masked')
        result = self.call('write_file', path='hidden-path.txt', content='sample')
        self.assertIn('withheld', result['error'])
        self.assertFalse((self.root / 'hidden-path.txt').exists())
        self.assertFalse(self.plan.edits)
        self.assertNotIn('edit', [c.args[0] for c in self.approve.call_args_list])
        self.assertNotIn('hidden-path', str(self.messages))

    def test_stage_warns_before_model_round_exhaustion_without_extending_it(self):
        self.plan.round_limit = 12
        tool = SimpleNamespace(id='one', function=SimpleNamespace(name='list_files', arguments='{}'))
        self.plan.execute(SimpleNamespace(tool_calls=[tool]), self.messages, 'fixture', api_call_count=11)
        self.assertEqual(json.loads(self.messages[-1]['content']).get('model_rounds_remaining'), 1)
        self.assertFalse(self.plan.tool_failed)
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Ready for verification.')
        self.assertEqual(self.plan.round_limit, 12)

    def test_ordinary_turn_and_custom_chain_remain_strict(self):
        self.bind(saved=False)
        self.source.write_text('token' + ' = makeExample()\n', encoding='utf-8')
        self.assertNotIn('lookup_unavailable', self.call('read_file', path='gui.js'))
        with self.assertRaisesRegex(ProjectError, 'private data'):
            worker_runner.stage_result(_DONE, self.plan)
        for _ in range(99):
            self.assertTrue(self.call('list_files')['ok'])
        self.assertIn('error', self.call('write_file', path='not-saved', content='outside budget'))
        self.assertFalse((self.root / 'not-saved').exists())

    def test_early_approved_snapshots_survive_a_long_inventory(self):
        self.assertTrue(self.call('read_file', path=_REPORT)['ok'])
        self.assertTrue(self.call('read_file', path='gui.js')['ok'])
        self.explore()
        reply = self.call('edit_file', path='gui.js', old_string='initial', new_string='isolated')
        self.assertTrue(reply.get('ok'), reply)
        self.assertEqual(self.source.read_bytes(), b'const scratch = isolated;\n')
        self.publish()
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Ready for verification.')

    def test_old_snapshots_do_not_authorize_replacement_after_a_change(self):
        self.call('read_file', path='gui.js')
        self.explore()
        self.source.write_bytes(b'const scratch = changed;\n')
        self.assertIn('error', self.call('write_file', path='gui.js', content='overwrite'))
        self.assertEqual(self.source.read_bytes(), b'const scratch = changed;\n')
        self.assertNotIn('edit', [c.args[0] for c in self.approve.call_args_list])
        self.assertTrue(self.plan.tool_failed)

    def test_discovery_cannot_starve_checks_and_report_saves(self):
        for _ in range(105):
            self.assertTrue(self.call('read_file', path='gui.js').get('ok'))
        self.assertTrue(self.call('read_file', path=_REPORT)['ok'])
        with patch('devtonic_suite.worker_gate.run_gate', return_value=(0, 'verified')) as gate:
            result = self.call('terminal', command='bash scripts/gate.sh')
            self.assertEqual((result['exit_code'], result['output']), (0, 'verified'))
            self.assertEqual(self.approve.call_args.args[0], 'output')
            gate.assert_called_once()
        self.assertTrue(self.call('write_file', path='docs/chain/baseline.md', content='Build verified.')['ok'])
        self.publish()
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Ready for verification.')
        self.assertEqual(self.plan.edits, ['docs/chain/baseline.md', _REPORT])

    def test_discovery_limit_is_explicit_and_does_not_dispatch_extra_reads(self):
        for _ in range(256):
            reply = self.call('list_files')
            self.assertTrue(reply.get('ok'), reply)
        self.assertIn('remaining', str(reply))
        with patch.object(self.plan.project_tools, 'call') as dispatch:
            error = self.call('read_file', path='not-sent.md')
            dispatch.assert_not_called()
        self.assertIn('discovery limit', error['error'])
        self.assertNotIn('not-sent', str(error))
        self.assertTrue(self.call('write_file', path='partial.md', content='Limit reached.')['ok'])
        with self.assertRaisesRegex(ProjectError, 'discovery limit'):
            worker_runner.stage_result(_DONE, self.plan)

    def test_action_limit_is_separate_and_reused_call_ids_cannot_dispatch(self):
        self.call('list_files', call_id='once')
        result = self.call('write_file', call_id='once', path='copy', content='do not publish')
        self.assertIn('error', result)
        self.assertFalse((self.root / 'copy').exists())
        self.bind()
        with patch.object(project_command, 'run', return_value=(0, 'ok')) as runner:
            for _ in range(100):
                self.assertEqual(self.call('terminal', command='cargo test')['exit_code'], 0)
            self.assertIn('action limit', self.call('terminal', command='cargo test')['error'])
            self.assertEqual(runner.call_count, 100)
        with self.assertRaisesRegex(ProjectError, 'action limit'):
            worker_runner.stage_result(_DONE, self.plan)

    def test_include_later_failures_and_checked_blocker_but_no_raw_arguments(self):
        self.source.write_text('Bearer ' + 'private-marker', encoding='utf-8')
        self.call('read_file', path='gui.js')
        self.call('terminal', command='unsupported tool-argument-marker')
        self.approve.side_effect = lambda kind, *_: kind != 'edit'
        self.call('write_file', path='never.txt', content='unapproved text')
        with self.assertRaises(ProjectError) as caught:
            worker_runner.stage_result('STATUS: BLOCKED\nNo baseline saved.', self.plan)
        text = str(caught.exception)
        for clue in ('private data', 'supported developer command', 'Permission denied', 'No baseline saved.'):
            self.assertIn(clue, text)
        for marker in ('private-marker', 'tool-argument-marker', 'unapproved text', 'never.txt'):
            self.assertNotIn(marker, text)
        with self.assertRaisesRegex(ProjectError, 'Permission denied'):
            worker_runner.stage_result('STATUS: BLOCKED\nBearer ' + 'hidden-value', self.plan)

    def test_command_activity_distinguishes_a_refusal_from_a_real_build_failure(self):
        self.call('terminal', command='unlisted private-argument')
        self.assertEqual(self.plan.activity[-1], 'Run a command · Unsupported command')
        with patch.object(project_command, 'run', return_value=(2, 'private build output')):
            self.call('terminal', command='make -k check')
        self.assertEqual(self.plan.activity[-1], 'Run a command · Exit 2')
        self.assertNotIn('private', str(self.plan.activity))
        self.assertTrue(self.plan.tool_failed)

    def test_diagnostic_requires_shareable_output_even_after_a_zero_exit(self):
        redactor = sys.modules['agent.redact']
        redactor.redact_sensitive_text = lambda value, **kw: value.replace('redacted-marker', 'masked')
        for index, output in enumerate(('token::example hidden-marker', 'Bearer ' + 'hidden-marker',
                                        'redacted-marker', '\x1bhidden-marker', None, '', '  \n')):
            with self.subTest(index=index):
                self.bind()
                with patch('devtonic_suite.worker_gate.run_gate', return_value=(0, output)) as gate:
                    result = self.call('terminal', command='bash scripts/gate.sh')
                gate.assert_called_once()
                self.assert_hard_failure(result, 'marker')

    def test_status_only_requires_a_focused_check_and_an_integer_exit(self):
        for command, code, output in (('git status', 0, None), ('cargo test', None, None),
                                      ('cargo test', False, None), ('cargo test', '0', 'token::hidden-marker')):
            with self.subTest(command=command, code=code):
                self.bind()
                with patch.object(project_command, 'run', return_value=(code, output)):
                    result = self.call('terminal', command=command)
                self.assert_hard_failure(result, 'hidden-marker')

    def test_noisy_focused_check_reports_exit_only_with_an_output_decision(self):
        for code in (0, 13):
            with self.subTest(code=code):
                self.bind()
                self.approve.reset_mock()
                with patch.object(project_command, 'run', return_value=(code, None)) as command:
                    reply = self.call('terminal', command='cargo test --quiet')
                self.assertTrue(command.call_args.kwargs.get('queue_check'))
                self.assertEqual(reply['exit_code'], code)
                self.assertTrue(reply['output_withheld'])
                self.assertEqual(reply['ok'], code == 0)
                self.assertEqual(self.plan.tool_failed, code != 0)
                self.assertEqual([c.args[0] for c in self.approve.call_args_list], ['output'])
                if code:
                    with self.assertRaisesRegex(ProjectError, 'exit 13'):
                        worker_runner.stage_result(_DONE, self.plan)

    def test_unsafe_test_output_is_not_approved_or_sent_as_raw_text(self):
        with patch.object(project_command, 'run', return_value=(0, 'token' + '::case filter-marker')):
            reply = self.call('terminal', command='cargo test')
        self.assertTrue(reply.get('output_withheld'), reply)
        self.assertEqual(reply['exit_code'], 0)
        self.assertNotIn('filter-marker', str((self.messages, self.approve.call_args_list)))
        self.approve.return_value = False
        with patch.object(project_command, 'run', return_value=(0, None)):
            denied = self.call('terminal', command='cargo test')
        self.assertIn('declined', denied['error'])
        self.assertNotIn('exit_code', denied)
        self.assertTrue(self.plan.tool_failed)
