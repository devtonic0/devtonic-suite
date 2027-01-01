"""Chat and worker tools withhold private content without publishing findings."""
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import project_command, worker_runner, workspace_command
from devtonic_suite.project import PrivateText, Project, ProjectError
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.turn_plan import TurnPlan


_DONE = 'STATUS: DONE\nChecked the public files.'
_FIELD = 'EXAMPLE_' + 'API_KEY'
_MARKER = 'unpublished-value-for-test'
_REFERENCE = 'let signing_' + 'key = fixture.next();'


class WorkerInputTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.enterContext(patch.dict(os.environ, {'HERMES_HOME': str(user / 'profile')}))
        self.root = user / 'workspace'
        self.root.mkdir()
        self.path = self.root / 'example.rs'
        self.approve = Mock(return_value=True)

        def redact(text, **options):
            if _MARKER in text or not options.get('code_file') and any(
                    label in text for label in ('signing_key =', 'signing_key:', 'verifying_key =')):
                return 'masked'
            return text

        self.enterContext(patch.dict(sys.modules, {'agent.redact': NS(redact_sensitive_text=redact)}))
        self.bind()

    def bind(self, **scope):
        self.plan = TurnPlan()
        self.stop = Event()
        self.approve.reset_mock()
        self.plan.bind(Project(self.root), self.approve, self.stop, **(scope or {'custom_worker': True}))
        self.messages = []

    def call(self, name, **args):
        request = NS(id=str(len(self.messages)), function=NS(name=name, arguments=json.dumps(args)))
        self.plan.execute(NS(tool_calls=[request]), self.messages, 'test')
        return json.loads(self.messages[-1]['content'])

    def finish_chat(self, question, answer):
        chat = ChatController(factory=Mock())
        self.addCleanup(chat.close)
        ws = chat.workspace
        ws.plan = self.plan
        ws.busy = True
        chat._started(question)
        ws._results.put(('answer', answer))
        self.assertTrue(chat.tick())
        return [(row['who'], row['text']) for row in chat.state()['messages']]

    def test_rust_method_call_is_readable_and_editable_in_each_scope(self):
        text = 'fn demo() { ' + _REFERENCE + ' }\n'
        self.path.write_text(text, encoding='utf-8')
        for scope in (dict(custom_worker=True), dict(custom_worker=True, desktop_commands=True),
                      dict(gated=True, stage_id='01-baseline'), dict(custom_worker=False)):
            with self.subTest(scope=scope):
                self.bind(**scope)
                self.assertEqual(self.call('read_file', path=self.path.name).get('content'), text)
                found = self.call('search_files', query='signing_')
                self.assertEqual([row['path'] for row in found.get('hits', [])], [self.path.name])
                self.assertTrue(self.call('edit_file', path=self.path.name, old_string='demo', new_string='renamed')['ok'])
                self.assertEqual(self.path.read_text(), text.replace('demo', 'renamed'))
                self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Checked the public files.')
                self.path.write_text(text, encoding='utf-8')

    def test_foreground_search_skips_private_files_without_reporting_them_to_the_model_or_chat(self):
        self.bind(desktop_commands=True)
        (self.root / 'public.rs').write_bytes(b'fn kept() {}\n')
        self.path.write_text(f'fn kept() {{}}\nconst {_FIELD} = "{_MARKER}";\n', encoding='utf-8')
        (self.root / 'other.txt').write_text('Bearer ' + _MARKER, encoding='utf-8')
        found = self.call('search_files', query='kept')
        messages = self.finish_chat('Find kept.', 'Found it in public.rs.')
        self.assertEqual(messages, [('user', 'Find kept.'), ('system', 'Search files · Done'),
                                    ('hermes', 'Found it in public.rs.')])
        self.assertEqual(found, {'ok': True, 'skipped': True, 'limit': '',
                                 'hits': [{'path': 'public.rs', 'line': 1, 'preview': 'fn kept() {}'}]})
        self.assertFalse(self.plan.tool_failed)
        self.assertNotIn(_MARKER, str((self.messages, self.approve.mock_calls)))

    def test_user_requested_credential_advice_still_reaches_chat(self):
        self.bind(desktop_commands=True)
        question = 'How do I rotate a credential?'
        answer = 'Create a replacement, switch the application to it, then revoke the old credential.'
        self.assertEqual(self.finish_chat(question, answer), [('user', question), ('hermes', answer)])

    def test_private_read_does_not_retain_the_rejected_field_name_or_value(self):
        self.path.write_text(f'const {_FIELD} = "{_MARKER}";\n', encoding='utf-8')
        project = self.plan.project_tools.project
        with self.assertRaises(PrivateText) as rejected:
            project.read(self.path.name)
        preview = project.read(self.path.name, preview=True)
        for item in (rejected.exception, preview):
            self.assertNotIn(_FIELD, repr(vars(item)))
            self.assertNotIn(_MARKER, repr((item, vars(item))))

    def test_unavailable_foreground_read_stays_an_error_without_advice_or_field_hints(self):
        self.bind(desktop_commands=True)
        for text in (_FIELD + '=' + _MARKER, _MARKER):
            self.path.write_text(text, encoding='utf-8')
            result = self.call('read_file', path=self.path.name)
            self.assertFalse(result['ok'])
            self.assertIn('withheld', result['error'])
            self.assertTrue(self.plan.tool_failed)
            self.assertFalse(self.plan.project_tools._documents)
            self.assertTrue({'content', 'warning', 'hint'}.isdisjoint(result))
            self.assertNotRegex(str(result), '(?i)credential|revoke|secure editor')
            for item in (_FIELD, _MARKER):
                self.assertNotIn(item, str((self.messages, self.approve.mock_calls, self.plan.tool_failure)))

    def test_discovery_omits_private_values_without_notices_or_edit_authority(self):
        source = 'fn kept() {}\nconst ' + _FIELD + ' = "' + _MARKER + '";\nfn after() {}\n'
        for scope in (dict(desktop_commands=True), dict(custom_worker=False),
                      dict(custom_worker=True), dict(custom_worker=True, desktop_commands=True),
                      dict(gated=True, stage_id='01-baseline'), dict(gated=True, stage_id='01-auth')):
            with self.subTest(scope=scope):
                self.bind(**scope)
                self.path.write_bytes(b'fn kept() {}\n')
                self.assertTrue(self.call('read_file', path=self.path.name)['ok'])
                self.path.write_text(source, encoding='utf-8')
                self.assertNotIn('warning', self.call('search_files', query='kept'))
                reply = self.call('read_file', path=self.path.name)
                self.assertEqual(reply.get('content'), 'fn kept() {}\n[omitted]\nfn after() {}\n')
                self.assertTrue(reply['redacted'])
                self.assertIs(reply['editable'], False)
                self.assertNotIn('warning', reply)
                self.assertNotIn('hint', reply)
                self.assertFalse(self.plan.tool_failed or self.plan.project_tools._documents)
                for item in (_FIELD, _MARKER):
                    self.assertNotIn(item, str((self.messages, self.approve.mock_calls, self.plan.activity)))
        self.bind()
        reply = self.call('read_file', path=self.path.name)
        self.assertIn('fn kept()', reply.get('content', ''))
        self.assertIn('fn after()', reply['content'])
        self.assertTrue(reply['redacted'])
        self.assertNotIn('warning', reply)
        self.assertNotIn(Path(self.path.name), self.plan.project_tools._documents)
        self.assertTrue(self.call('write_file', path='HANDOFF.md', content='Public result')['ok'])
        report = worker_runner.stage_result(_DONE, self.plan)
        self.assertEqual(report, 'Checked the public files.')
        with self.assertRaisesRegex(ProjectError, 'Missing evidence'):
            worker_runner.stage_result('STATUS: BLOCKED\nMissing evidence.', self.plan)
        self.assertFalse(self.call('write_file', path=self.path.name, content='replacement')['ok'])
        self.assertTrue(self.plan.tool_failed)
        self.assertEqual(self.path.read_text(), source)
        self.assertNotIn(_MARKER, str((report, self.messages, self.approve.call_args_list, self.plan.activity)))

    def test_bare_rust_reference_cannot_downgrade_a_withheld_credential(self):
        source = f'const {_FIELD} = "{_MARKER}";\nlet n = token::count();\n'
        self.path.write_text(source, encoding='utf-8')
        for scope in (dict(custom_worker=True), dict(gated=True, stage_id='01-baseline')):
            with self.subTest(scope=scope):
                self.bind(**scope)
                reply = self.call('read_file', path=self.path.name, limit=1)
                self.assertFalse(reply['ok'])
                self.assertNotIn('content', reply)
                self.assertFalse(self.plan.project_tools._documents)
                if self.plan.project_tools.handoff:
                    report = self.plan.project_tools.handoff
                    (self.root / report).parent.mkdir(parents=True)
                    self.assertTrue(self.call('write_file', path=report, content=_DONE)['ok'])
                    with self.assertRaisesRegex(ProjectError, 'private data'):
                        worker_runner.stage_result(_DONE, self.plan)
                    self.assertNotIn('lookup_unavailable', reply)
                else:
                    self.assertTrue(reply.get('optional_input'))
                    self.assertFalse(self.plan.tool_failed)
                self.assertNotIn('warning', reply)
                self.assertNotIn(_MARKER, str((self.messages, self.plan.activity, self.approve.call_args_list)))

    def test_agent_rejection_of_either_preview_does_not_interrupt_discovery(self):
        # CR-only lines become declarations at the sharing check, after project decoding.
        for newline in ('\n', '\r'):
            with self.subTest(newline=newline):
                self.bind()
                source = newline.join(('fn kept() {}', 'let signing_' + 'key = "unshared";',
                                       f'let other = "{_MARKER}";'))
                self.path.write_bytes(source.encode())
                reply = self.call('read_file', path=self.path.name)
                self.assertNotIn('content', reply)
                self.assertFalse(self.plan.project_tools._documents)
                self.assertNotIn('warning', reply)
                self.assertTrue(reply.get('optional_input'))
                self.assertFalse(self.plan.tool_failed)
                for marker in ('unshared', _MARKER):
                    self.assertNotIn(marker, str((self.messages, self.approve.call_args_list)))

    def test_source_references_are_not_literal_credentials(self):
        for name, code in (('binding.rs', 'let signing_' + 'key = SigningKey::from_bytes(&seed);'),
                           ('storage.blood', 'let token = bank.read_account(id)\n'),
                           ('local.blood', 'let secret = fixture.next()\nassert secret == expected\n'),
                           ('query.blood', 'let token = ready()\n    assert token == true\n'),
                           ('entry.blood', 'let signing_' + 'key = fixture.next()\n'),
                           ('struct.rs', 'struct Demo {\n    signing_' + 'key: SigningKey,\n}'),
                           ('derive.rs', 'let verifying_' + 'key = VerifyingKey::from_bytes(&public_bytes).unwrap();'),
                           ('fixed.rs', 'let signing_' + 'key = SigningKey::from_bytes(&[7u8; 32]);'),
                           ('example.js', 'const ' + _FIELD + ' = process.env.EXAMPLE_API_KEY;'),
                           ('sample.py', 'api_' + 'key = os.environ["EXAMPLE_API_KEY"]'),
                           ('standard.rs', 'let api_' + 'key = std::env::var("EXAMPLE_API_KEY").unwrap();'),
                           ('imported.rs', 'let signing_' + 'key = env::var("EXAMPLE_API_KEY")?;'),
                           ('verify.rs', 'let verifying_' + 'key = env::var("EXAMPLE_API_KEY")?;'),
                           ('inline.rs', 'fn demo() { let mut private_' + 'key = env::var("EXAMPLE_API_KEY")?; }'),
                           ('example.rs', 'let private_' + 'key = fixture.next();')):
            with self.subTest(path=name):
                self.bind()
                (self.root / name).write_text(code, encoding='utf-8')
                reply = self.call('read_file', path=name)
                self.assertEqual(reply.get('content'), code)
                self.assertNotIn('warning', reply)
                self.assertTrue(self.call('edit_file', path=name, old_string=code, new_string=code + '\n')['ok'])
                self.assertEqual((self.root / name).read_text(), code + '\n')

    def test_does_not_mistake_a_literal_argument_for_an_environment_reference(self):
        for declaration in ('let private_' + 'key = init("unshared");',
                            'assert token == "unshared"', 'let secret = init("unshared")',
                            'let token = ready()\n    assert token == true\nsecret=unshared',
                            'const ' + _FIELD + ' = process.env.EXAMPLE_API_KEY || "unshared";',
                            'let api_' + 'key = std::env::var("EXAMPLE_API_KEY").unwrap_or("unshared");',
                            'let signing_' + 'key = env::var("unshared")?;',
                            'let private_' + 'key = env::var("EXAMPLE_API_KEY", "unshared")?;',
                            'let signing_' + 'key = Key::new("unshared");',
                            'let signing_' + 'key = init(&[1, 2, 3]); // unshared'):
            self.bind()
            self.path.write_text(declaration, encoding='utf-8')
            reply = self.call('read_file', path=self.path.name)
            self.assertNotIn('unshared', str(reply))
            self.assertFalse(self.plan.project_tools._documents)

    def test_rust_environment_read_does_not_exempt_other_literals_from_either_check(self):
        reference = 'let signing_' + 'key = std::env::var("EXAMPLE_API_KEY").unwrap();\n'
        for other in ('let verifying_' + 'key = init("unshared");',
                      'let other = "' + _MARKER + '";', 'const ' + _FIELD + ' = "unshared";'):
            with self.subTest(other=other):
                self.bind()
                self.path.write_text(reference + other, encoding='utf-8')
                self.call('read_file', path=self.path.name)
                self.call('search_files', query='unshared')
                self.assertFalse(self.plan.project_tools._documents)
                self.assertFalse(self.call('write_file', path='new.rs', content=reference + other)['ok'])
                self.assertFalse((self.root / 'new.rs').exists())
                for marker in (_MARKER, 'unshared'):
                    self.assertNotIn(marker, str((self.messages, self.approve.call_args_list)))

    def test_chat_does_not_disclose_outer_or_nested_command_fields(self):
        self.bind(custom_worker=False)
        hidden = 'IN_VALUE_' + 'API_KEY'
        with patch.object(project_command, 'run', return_value=(0, _FIELD + '="' + hidden + '=nested"')):
            reply = self.call('terminal', command='make check')
        self.assertTrue(reply['output_withheld'])
        self.assertNotIn('warning', reply)
        for item in (_FIELD, hidden, 'nested'):
            self.assertNotIn(item, str((self.messages, self.approve.call_args_list)))

    def test_literal_field_is_checked_even_if_agent_does_not_recognize_its_value(self):
        name = 'CLIENT_CREDENTIAL'
        hidden = 'nonpublic-unregistered-fixture'
        text = f'const {name}: &str = "{hidden}";\nfn kept() {{}}\n'
        self.path.write_bytes(text.replace('\n', '\r\n').encode())
        reply = self.call('read_file', path=self.path.name)
        self.assertTrue(reply.get('redacted'))
        self.assertNotIn('warning', reply)
        self.assertIn('fn kept()', reply['content'])
        self.assertFalse(self.plan.project_tools._documents)
        self.call('search_files', query='nonpublic')
        self.assertNotIn(hidden, str((self.messages, self.approve.call_args_list)))
        self.assertFalse(self.call('write_file', path='new.rs', content=text)['ok'])
        self.assertNotIn(hidden, str((self.messages, self.approve.call_args_list)))
        self.assertFalse((self.root / 'new.rs').exists())

    def test_unlabelled_repetition_cannot_disclose_an_omitted_value(self):
        # The project filter normally has no way to recognise a repeated bare value.
        hidden = 'repeated-opaque-fixture'
        for quote in ('"', "'"):
            with self.subTest(quote=quote):
                self.path.write_text(f'const {_FIELD} = {quote}{hidden}{quote};\n// {hidden}', encoding='utf-8')
                reply = self.call('read_file', path=self.path.name)
                self.assertNotIn('content', reply)
                self.assertNotIn(hidden, str(self.messages))
                self.assertFalse(self.plan.project_tools._documents)

    def test_agent_only_literal_does_not_leak_through_pagination_search_or_an_edit(self):
        self.path.write_text('fn kept() {}\nlet signing_' + 'key = "' + _MARKER + '";\n', encoding='utf-8')
        reply = self.call('read_file', path=self.path.name, limit=1)
        self.assertTrue(reply.get('redacted'))
        self.assertNotIn('warning', reply)
        self.assertFalse(self.plan.project_tools._documents)
        self.call('read_file', path=self.path.name, offset=2)
        self.call('search_files', query='signing_')
        self.assertNotIn(_MARKER, str(self.messages))
        self.assertFalse(self.plan.tool_failed)
        self.assertFalse(self.call('edit_file', path=self.path.name, old_string='kept', new_string='changed')['ok'])
        self.assertNotIn(_MARKER, str(self.approve.call_args_list))

    def test_never_treat_code_like_text_as_permission_to_send_other_literals(self):
        for sample in (_REFERENCE + ' // ' + _MARKER, 'let signing_' + 'key = "' + _MARKER + '";',
                       'let signing_' + 'key = get("' + _MARKER + '");', _REFERENCE + '\n' + _MARKER,
                       _FIELD + ' = "first line\n' + _MARKER + '"', _FIELD + ' = """\n' + _MARKER + '\n"""'):
            with self.subTest(case=sample.index(_MARKER)):
                self.bind()
                self.path.write_text(sample, encoding='utf-8')
                self.call('read_file', path=self.path.name)
                self.assertNotIn(_MARKER, str((self.messages, self.approve.call_args_list)))
                self.assertFalse(self.plan.project_tools._documents)

    def test_private_leaf_is_skipped_without_opening_it_or_blocking_custom_work(self):
        for name in ('.env', '.env.local', 'credentials.json', 'private-key.pem', 'service/token.json'):
            with self.subTest(name=name), patch.object(Project, 'read', side_effect=AssertionError) as read:
                self.bind(custom_worker=True, desktop_commands=True)
                result = self.call('read_file', path=name)
                self.assertFalse(result['ok'])
                self.assertTrue(result.get('optional_input'))
                self.assertNotIn('warning', result)
                self.assertNotIn('content', result)
                read.assert_not_called()
                self.approve.assert_not_called()
                self.assertFalse(self.plan.project_tools._documents)
                self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Checked the public files.')
                with self.assertRaisesRegex(ProjectError, 'missing input'):
                    worker_runner.stage_result('STATUS: BLOCKED\nRequired missing input.', self.plan)
                self.assertFalse(self.call('write_file', path=name, content='not written')['ok'])
                self.approve.assert_not_called()
                self.assertTrue(self.plan.tool_failed)

    def test_unsafe_paths_declines_and_unverified_results_still_stop_the_chain(self):
        for name in ('../outside', '../.env', 'private/../credentials.json', '.git/config', '/tmp/.env'):
            self.bind()
            self.assertFalse(self.call('read_file', path=name)['ok'])
            self.approve.assert_not_called()
            with self.assertRaises(ProjectError):
                worker_runner.stage_result(_DONE, self.plan)
        self.bind()
        self.approve.side_effect = lambda kind, *_: kind != 'output'
        with patch.object(project_command, 'run', return_value=(0, _FIELD + '=' + _MARKER)):
            result = self.call('terminal', command='make check')
        self.assertNotIn('exit_code', result)
        self.assertIn('declined', result['error'])
        self.assertNotIn(_MARKER, str(self.approve.call_args_list))
        self.assertTrue(self.plan.tool_failed)
        self.approve.side_effect = None
        for status in (False, None, '0'):
            self.bind()
            with patch.object(project_command, 'run', return_value=(status, '\x1b[32m')):
                self.assertNotIn('exit_code', self.call('terminal', command='make check'))
            self.assertTrue(self.plan.tool_failed)

    def test_command_status_is_independent_of_whether_output_can_be_shared(self):
        for scope in (dict(custom_worker=True), dict(custom_worker=True, desktop_commands=True),
                      dict(desktop_commands=True), dict(custom_worker=False), dict(gated=True, stage_id='01-baseline')):
            for code in (0, 23):
                with self.subTest(scope=scope, code=code):
                    self.bind(**scope)
                    module = workspace_command if scope.get('desktop_commands') else project_command
                    with patch.object(module, 'run', return_value=(code, _FIELD + '=' + _MARKER)) as run:
                        result = self.call('terminal', command='make -k check')
                    run.assert_called_once()
                    self.assertEqual(result.get('exit_code'), code)
                    self.assertTrue(result['output_withheld'])
                    self.assertNotIn('warning', result)
                    self.assertNotIn(_FIELD, repr((self.messages, self.approve.call_args_list, self.plan.activity)))
                    self.assertEqual(self.approve.call_args.args[0], 'output')
                    self.assertEqual(result['ok'], not code)
                    self.assertEqual(self.plan.tool_failed, bool(code))
                    self.assertNotIn(_MARKER, repr((self.messages, self.approve.call_args_list, self.plan.activity)))
                    if code:
                        with self.assertRaisesRegex(ProjectError, 'exit 23'):
                            worker_runner.stage_result(_DONE, self.plan)
                    else:
                        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Checked the public files.')

    @unittest.skipUnless(os.name == 'posix' and shutil.which('make', path=project_command._PATH), 'requires Make')
    def test_actual_noisy_make_finishes_once_without_replaying_or_hiding_nonzero_exit(self):
        for desktop in (True, False):
            for payload in (r'\033[32mcolored\033[0m', r'\377'):
                for fail in (False, True):
                    with self.subTest(desktop=desktop, payload=payload, fail=fail):
                        self.bind(custom_worker=True, desktop_commands=desktop)
                        marker = self.root / 'ran'
                        marker.unlink(missing_ok=True)
                        (self.root / 'Makefile').write_bytes((f"check:\n\t@echo ran >> ran\n\t@printf '{payload}'\n"
                                                             + ('\t@false\n' if fail else '')).encode())
                        result = self.call('terminal', command='make -k check')
                        self.assertEqual(marker.read_text().splitlines(), ['ran'])
                        self.assertEqual(result.get('exit_code'), 2 if fail else 0)
                        self.assertTrue(result['output_withheld'])
                        self.assertNotIn('colored', str((result, self.approve.call_args_list)))
                        self.assertEqual(self.plan.tool_failed, fail)

    def test_missing_optional_file_is_not_a_permanent_failure_or_proof_of_work(self):
        reply = self.call('read_file', path='optional.rs')
        self.assertFalse(reply['ok'])
        self.assertNotIn('content', reply)
        self.assertFalse(self.plan.tool_failed)
        with self.assertRaisesRegex(ProjectError, 'Input required'):
            worker_runner.stage_result('STATUS: BLOCKED\nInput required.', self.plan)
        self.assertTrue(self.call('write_file', path='optional.rs', content='new file')['ok'])
        self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Checked the public files.')

    def test_custom_worker_can_list_or_read_below_an_absent_directory(self):
        (self.root / 'src').mkdir()
        for desktop in (False, True):
            self.bind(custom_worker=True, desktop_commands=desktop)
            for name, path in (('list_files', 'tests'), ('read_file', 'tests/example.rs'),
                               ('list_files', 'src/tests/unit'), ('read_file', 'src/tests/unit/example.rs')):
                with self.subTest(desktop=desktop, name=name, path=path):
                    reply = self.call(name, path=path)
                    self.assertFalse(reply['ok'])
                    self.assertIs(reply.get('optional_input'), True)
                    self.assertNotIn('entries', reply)
                    self.assertNotIn('content', reply)
                    self.assertFalse(self.plan.tool_failed or self.plan.unresolved_lookup)
                    self.assertFalse(self.plan.project_tools._documents)
            with self.assertRaisesRegex(ProjectError, 'Tests required'):
                worker_runner.stage_result('STATUS: BLOCKED\nTests required.', self.plan)
            self.assertEqual(worker_runner.stage_result(_DONE, self.plan), 'Checked the public files.')

    def test_optional_directories_do_not_change_other_scopes(self):
        for scope in (dict(custom_worker=False), dict(gated=True, stage_id='01-baseline')):
            for name, path in (('list_files', 'tests'), ('read_file', 'tests/example.rs')):
                with self.subTest(scope=scope, name=name):
                    self.bind(**scope)
                    reply = self.call(name, path=path)
                    self.assertNotIn('optional_input', reply)
                    self.assertEqual(self.plan.unresolved_lookup, bool(scope.get('gated')))
                    with self.assertRaises(ProjectError):
                        worker_runner.stage_result(_DONE, self.plan)

    def test_absent_directory_never_excuses_an_unsafe_or_invalid_request(self):
        self.path.write_bytes(b'public')
        (self.root / 'src').mkdir()
        for name, args in (('list_files', dict(path='tests/.env')), ('read_file', dict(path='tests/keys/demo.rs')),
                           ('list_files', dict(path='tests/../src')), ('read_file', dict(path='tests//example.rs')),
                           ('read_file', dict(path='tests/example.rs', offset=0)), ('read_file', dict(path='src')),
                           ('list_files', dict(path='example.rs')), ('read_file', dict(path='example.rs/tests/a')),
                           ('write_file', dict(path='tests/example.rs', content='not saved'))):
            with self.subTest(name=name, args=args):
                self.bind()
                reply = self.call(name, **args)
                self.assertFalse(reply['ok'])
                self.assertNotIn('optional_input', reply)
                self.call('list_files', path='tests')
                with self.assertRaises(ProjectError):
                    worker_runner.stage_result(_DONE, self.plan)
        self.assertFalse((self.root / 'tests').exists())

    def test_declined_inaccessible_and_changed_roots_are_not_optional(self):
        for name, path in (('list_files', 'tests'), ('read_file', 'tests/example.rs')):
            self.bind()
            self.approve.return_value = False
            self.assertIn('denied', self.call(name, path=path)['error'])
            self.assertTrue(self.plan.tool_failed)
            self.approve.return_value = True
            self.bind()
            self.root.rename(self.root.with_name('old'))
            self.root.mkdir()
            self.assertNotIn('optional_input', self.call(name, path=path))
            self.assertTrue(self.plan.tool_failed)
            self.root.rmdir()
            self.root.with_name('old').rename(self.root)
        (self.root / 'tests').mkdir()
        for error in (PermissionError, FileNotFoundError):
            self.bind()
            with patch('os.scandir', side_effect=error):
                self.assertNotIn('optional_input', self.call('list_files', path='tests'))
            self.assertTrue(self.plan.tool_failed)

    def test_absent_parent_does_not_make_an_excluded_destination_optional(self):
        with patch.dict(os.environ, {'DEVTONIC_SUITE_EXCLUDE': str(self.root / 'tests/cache')}):
            for name, path in (('list_files', 'tests/cache'), ('read_file', 'tests/cache'),
                               ('read_file', 'tests/cache/example.rs')):
                with self.subTest(name=name, path=path):
                    self.bind()
                    self.assertNotIn('optional_input', self.call(name, path=path))
                    self.assertTrue(self.plan.tool_failed)

    def test_dangling_directory_link_is_not_optional(self):
        try:
            (self.root / 'tests').symlink_to(self.root / 'absent', target_is_directory=True)
        except OSError as exc:
            self.skipTest(f'Symlink creation unavailable: {exc.errno}')
        for name, path in (('list_files', 'tests'), ('read_file', 'tests/example.rs')):
            self.bind()
            self.assertNotIn('optional_input', self.call(name, path=path))
            self.assertTrue(self.plan.tool_failed)

    @unittest.skipUnless(os.name == 'posix' and shutil.which('node', path=project_command._PATH), 'needs Node')
    def test_binary_output_from_another_restricted_test_keeps_its_verified_exit(self):
        (self.root / 'gui').mkdir()
        (self.root / 'gui/test.js').write_text('process.stdout.write(Buffer.from([255])); process.exitCode = 7;')
        result = self.call('terminal', command='node gui/test.js')
        self.assertEqual(result.get('exit_code'), 7)
        self.assertTrue(result['output_withheld'])
        self.assertFalse(result['ok'])
        self.assertIn('exit 7', self.plan.tool_failure)

    def test_hidden_control_codes_do_not_trigger_a_field_hint(self):
        self.bind(custom_worker=False)
        with patch.object(project_command, 'run', return_value=(0, '\x1b[32m' + _FIELD + '=' + _MARKER)):
            result = self.call('terminal', command='make check')
        self.assertNotIn('warning', result)
        self.assertNotIn(_FIELD, str((result, self.approve.call_args_list)))
        self.assertTrue(result['output_withheld'])
        self.assertNotIn(_MARKER, str((result, self.approve.call_args_list)))

    def test_unnamed_command_fields_are_withheld_quietly_in_chat_and_workers(self):
        # This value is deliberately unknown to the Agent redactor.
        token = json.dumps({'token': 'synthetic-only'})
        secret = json.dumps({'secret': 'synthetic-only'})
        for index, output in enumerate((token, secret, 'token::fixture ' + secret, token + '\nsecret::fixture',
                                        'token::fixture; secret=synthetic-only',
                                        r'{"tok\u0065n": "synthetic-only"}',
                                        '\x1b[32m' + token + '\x1b[0m',
                                        secret.replace('secret', 'se\x1b[0mcret'))):
            for worker in (False, True):
                with self.subTest(index=index, worker=worker):
                    self.bind(custom_worker=worker)
                    with patch.object(project_command, 'run', return_value=(0, output)):
                        reply = self.call('terminal', command='make check')
                    self.assertEqual(reply.get('exit_code'), 0)
                    self.assertNotIn('warning', reply)
                    self.assertTrue(reply.get('output_withheld'))
                    self.assertNotRegex(repr((self.messages, self.approve.mock_calls, self.plan.activity)),
                                        '(?i)synthetic-only|credential|revoke|field name')

    def test_only_a_symbol_or_color_has_no_warning_and_stays_withheld(self):
        for output in ('token::fixture\n', 'crate::secret::fixture', '\x1b[32mtoken::fixture\x1b[0m',
                       '\x1b[32mfixture\x1b[0m'):
            with self.subTest(output=output):
                self.bind()
                with patch.object(project_command, 'run', return_value=(0, output)):
                    reply = self.call('terminal', command='make check')
                self.assertTrue(reply.get('output_withheld'))
                self.assertNotIn('warning', reply)
                self.assertNotIn('fixture', repr((self.messages, self.approve.mock_calls)))

    def test_symbol_and_private_output_are_withheld_without_diagnostics(self):
        for prefix in ('secret=', ''):
            with self.subTest(prefix=prefix):
                self.bind(custom_worker=False)
                with patch.object(project_command, 'run', return_value=(0, 'token::fixture\n' + prefix + _MARKER)):
                    reply = self.call('terminal', command='make check')
                self.assertTrue(reply.get('output_withheld'))
                self.assertNotIn('warning', reply)
                self.assertNotIn(_MARKER, repr((self.messages, self.approve.mock_calls)))

    def test_failed_command_keeps_its_exit_without_a_foreground_notice(self):
        self.bind(desktop_commands=True)
        with patch.object(workspace_command, 'run', return_value=(5, _FIELD + '=' + _MARKER)):
            self.call('terminal', command='make check')
        with self.assertRaisesRegex(ProjectError, 'exit 5') as failed:
            worker_runner.stage_result(_DONE, self.plan)
        messages = self.finish_chat('Run checks.', 'The check failed.')
        self.assertEqual(messages, [('user', 'Run checks.'), ('system', 'Run a command · Exit 5'),
                                    ('hermes', 'The check failed.')])
        for item in (_FIELD, _MARKER):
            self.assertNotIn(item, str((messages, failed.exception, self.messages, self.approve.call_args_list)))
