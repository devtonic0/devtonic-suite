"""Only disposable project files and synthetic values; no Agent, account or GUI required."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from devtonic_suite import project
from devtonic_suite import project_env as env
from devtonic_suite.project import ProjectError


class RequestTests(unittest.TestCase):
    def test_name_only_marker_works_with_embedded_redaction(self):
        line = 'DEVTONIC_ENV_REQUEST: EXAMPLE_SERVICE_URL'
        self.assertEqual(env.requests('Set the project endpoint.\n' + line), ['EXAMPLE_SERVICE_URL'])
        for text in (line + '=value', line + ': value', 'Example:\n' + line, '```\n' + line + '\n```'):
            self.assertEqual(env.requests(text), [])

    def test_exact_lines_and_narrow_missing_variable_errors_in_first_seen_order(self):
        text = ('Need access.\r\nDEVTONIC_SECRET_REQUEST: SERVICE_TOKEN\r\n'
                'Missing required environment variable: REGION.\n'
                'Error: `STORE_API_KEY` is not set.\n'
                'DEVTONIC_SECRET_REQUEST: REGION\n'
                'Environment variable not found: STORE_URL\n'
                "KeyError: 'STORE_PASSWORD'\n"
                'Error: process.env.SERVICE_TOKEN is undefined\n'
                'Missing env var: CUSTOMER_ID\n'
                'APP_SECRET is missing.')
        self.assertEqual(env.requests(text), ['SERVICE_TOKEN', 'REGION', 'STORE_API_KEY',
                                              'STORE_URL', 'STORE_PASSWORD', 'CUSTOMER_ID', 'APP_SECRET'])

    def test_no_values_syntax_examples_assignments_or_speculation(self):
        marker = 'DEVTONIC_SECRET_REQUEST: APP_KEY'
        for text in (None, {'message': marker}, 'Request: ' + marker, marker + '=fixture',
                     marker + ', APP_SECRET', marker + ' # comment', marker + '.',
                     marker.lower(), 'DEVTONIC_SECRET_REQUEST:  APP_KEY', f'`{marker}`',
                     '    ' + marker, '> ' + marker, 'Example:\n\n' + marker,
                     'Here is a sample:\n' + marker, 'Syntax:\nMissing env var: APP_KEY',
                     f'````text\n```\n{marker}\n````', f'~~~\n```\n{marker}\n~~~',
                     '```sh\nMissing environment variable: APP_KEY\n```',
                     f'<pre>\n{marker}\n</pre>', f'<!--\n{marker}\n-->',
                     'Missing environment variable: APP_KEY=fixture', 'export APP_KEY=demo',
                     'If APP_KEY is missing, ask again.', 'APP_KEY is not missing.',
                     'I need APP_KEY.', 'Missing DEPENDENCY', "KeyError: 'ROW_COUNT'",
                     'No missing environment variable: APP_KEY', 'Error: APP_KEY is missing (fixed)',
                     'Please paste APP_KEY here.', 'APP_KEY=fixture is missing'):
            with self.subTest(text=text):
                self.assertEqual(env.requests(text), [])

    def test_bounded_even_across_long_lines_and_unclosed_fences(self):
        markers = [f'DEVTONIC_SECRET_REQUEST: APP_KEY_{i}' for i in range(50)]
        self.assertEqual(env.requests('\n'.join(markers)), [f'APP_KEY_{i}' for i in range(16)])
        self.assertEqual(env.requests('```txt\n' + 'x' * 100_000 + '\n' + markers[0]), [])
        self.assertEqual(env.requests(markers[0] + 'x' * 100_000), [])
        self.assertEqual(env.requests('~~~\n' + markers[0] + '\n~~~\n' + markers[1]), ['APP_KEY_1'])

    def test_exact_bridge_shapes_only_and_strict_chat_scope(self):
        args = dict(id=1, version=0, key='APP_KEY', target='.env.local')
        for target in ('.env', '.env.local'):
            self.assertTrue(env.valid_request('env.prompt', {**args, 'target': target}))
            self.assertTrue(env.valid_request('env.list', {'target': target}))
        for bad in (None, True, -1, 1.0, '1', 2**53, []):
            for field in ('id', 'version'):
                self.assertFalse(env.valid_request('env.prompt', {**args, field: bad}))
        for name, payload in (('env.prompt', {}), ('env.prompt', None), ('env.prompt', {'target': '.env'}),
                              ('env.prompt', {**args, 'value': 'fixture'}), ('env.list', args),
                              ('env.list', {'target': '.env', 'path': '/tmp'}), ('env.read', args),
                              ('env.save', args), ('env.list', [])):
            self.assertFalse(env.valid_request(name, payload))
        for target in ('', '../.env', './.env', '.ENV', '.env/', '.env.example', 'sub/.env',
                       '.env.production', '.env\n', '.env\x00', [], {}, None):
            self.assertFalse(env.valid_request('env.prompt', {**args, 'target': target}))
            self.assertFalse(env.valid_request('env.list', {'target': target}))

    def test_one_key_policy_for_explicit_requests_fallback_and_native_bridge(self):
        for key in ('', 'AB', 'A' * 97, 'APP_TOKEN=fixture', 'APP_TOKEN\n', 'mixed_Key',
                    '_BAD_NAME', '1_BAD', 'BAD-NAME', 'APP_ＫEY', 'PATH', 'HOME', 'USER',
                    'HERMES_HOME', 'DEVTONIC_SUITE_PROFILE', 'BASH_ENV', 'NODE_ENV', 'NODE_OPTIONS',
                    'LD_PRELOAD', 'DYLD_INSERT_LIBRARIES', 'PYTHONPATH', 'SSH_AUTH_SOCK', 'GIT_DIR',
                    'XDG_CONFIG_HOME', 'ELECTRON_RUN_AS_NODE', 'COMSPEC', 'RUBYOPT', 'PROMPT_COMMAND', 'ZDOTDIR',
                    'MODULE_NOT_FOUND', 'AKIA' + 'Z' * 16, [], None):
            with self.subTest(key=key):
                self.assertFalse(env.valid_request('env.prompt', dict(id=1, version=0, target='.env', key=key)))
                if isinstance(key, str) and '\n' not in key:
                    self.assertEqual(env.requests(f'DEVTONIC_SECRET_REQUEST: {key}'), [])
                    self.assertEqual(env.requests(f'Missing environment variable: {key}'), [])


class Fixture(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.root = self.home / 'work'
        self.root.mkdir(mode=0o700)
        self.project = project.Project(self.root)
        self.path = self.root / '.env'
        self.local = self.root / '.env.local'


class NamesTests(Fixture):
    def test_invalid_requests_rejected_before_native_prompt_or_file_access(self):
        with patch.object(self.project, '_folder', side_effect=AssertionError('No file access')):
            for key, target in (('PATH', '.env'), ('STORAGE_TOKEN', 'sub/.env'), (None, '.env')):
                with self.assertRaises(ProjectError):
                    env.ask(None, self.project, key, target)

    def test_unverifiable_permissions_fail_closed_before_requesting_a_value(self):
        with patch.object(env, 'review_writes_supported', return_value=False), self.assertRaisesRegex(ProjectError, 'permissions'):
            env.ask(None, self.project, 'STORE_TOKEN', '.env')
        self.assertFalse(self.path.exists())

    def test_names_only_selected_file_no_discovery_and_no_editor_access(self):
        self.path.write_bytes(b'# APP_KEY=hidden\nexport STORE_URL = "fixture"\nPATH=ignored\n'
                              b'lowercase=ignored\nAPP_TOKEN=\n')
        self.local.write_bytes(b'APP_TOKEN=one\nAPP_TOKEN=two')
        with patch('os.scandir', side_effect=AssertionError('No scans')):
            self.assertEqual(env.names(self.project, '.env'), ['STORE_URL', 'APP_TOKEN'])
            with self.assertRaises(ProjectError):
                env.names(self.project, '.env.local')
        self.assertEqual(self.project.listing()[0], [])
        for name in ('.env', '.env.local'):
            with self.assertRaises(ProjectError):
                self.project.read(name)
        self.path.unlink()
        self.assertEqual(env.names(self.project, '.env'), [])
        self.assertFalse(self.path.exists())

    def test_exact_paths_and_pinned_project_including_profile_exclusions(self):
        for target in ('../.env', '.env.production', 'sub/.env', self.path, '.ENV', [], None):
            with self.assertRaises(ProjectError):
                env.names(self.project, target)
        with self.assertRaises(ProjectError):
            env.names(None, '.env')
        with patch.dict(os.environ, {'DEVTONIC_SUITE_EXCLUDE': str(self.path)}):
            with self.assertRaises(ProjectError):
                env.names(project.Project(self.root), '.env')
        self.root.rename(self.home / 'original')
        self.root.mkdir()
        with self.assertRaises(ProjectError):
            env.names(self.project, '.env')

    def test_invalid_files_never_return_partial_names_or_diagnostics_containing_data(self):
        for raw in (b'APP_KEY=one\nexport APP_KEY = two', b'APP_KEY=one\napp_key=two',
                    b'OTHER=one\nAPP_KEY="open\nNESTED_KEY=two\n"', b'APP_KEY=abc\\\n',
                    b'APP_KEY="value" extra', b'APP_KEY=\xff', b'APP_KEY=\x00', b'APP_KEY=abc\rBAD=123',
                    b'APP_KEY: value', b'APP_KEY=\'unclosed', b'X' * project.MAX_BYTES):
            self.path.write_bytes(b'FIRST_KEY=fixture-private\n' + raw)
            with self.assertRaises(ProjectError) as caught:
                env.names(self.project, '.env')
            self.assertNotIn('fixture-private', repr(caught.exception))
            self.assertIsNone(caught.exception.__context__)

    def test_public_errors_do_not_retain_private_parser_or_native_frames(self):
        self.path.write_bytes(b'APP_TOKEN=fixture-private\nbad line')
        with patch.object(env, '_dialog', side_effect=RuntimeError('fixture-private')):
            for action in (lambda: env.names(self.project, '.env'),
                           lambda: env.ask(None, self.project, 'APP_TOKEN', '.env')):
                try:
                    action()
                except ProjectError as error:
                    self.assertNotIn('fixture-private', str(error))
                    self.assertIsNone(error.__context__)
                    trace = error.__traceback__
                    while trace:
                        if trace.tb_frame.f_globals.get('__name__') == env.__name__:
                            self.assertNotIn('raw', trace.tb_frame.f_locals.keys())
                            self.assertNotIn('text', trace.tb_frame.f_locals.keys())
                        trace = trace.tb_next
                else:
                    self.fail('Unexpected success')

    @unittest.skipUnless(os.name == 'posix', 'POSIX fixture')
    def test_refuses_even_internal_links_broken_links_hardlinks_directories_and_fifos(self):
        self.local.write_bytes(b'APP_TOKEN=fixture\n')
        for create in (lambda: self.path.symlink_to(self.local), lambda: self.path.symlink_to('absent'),
                       lambda: self.path.hardlink_to(self.local), lambda: os.mkfifo(self.path), self.path.mkdir):
            create()
            with self.assertRaises(ProjectError):
                env.names(self.project, '.env')
            if self.path.is_dir():
                self.path.rmdir()
            else:
                self.path.unlink()


@unittest.skipUnless(project.review_writes_supported(), 'Needs verifiable owner-only staging')
class SaveTests(Fixture):
    def edit(self, key='APP_TOKEN', target='.env'):
        return env._snapshot(self.project, target, key)

    def test_create_is_private_and_does_not_touch_a_sibling_or_export_values(self):
        self.path.write_bytes(b'APP_TOKEN=fixture-before\n')
        self.enterContext(patch.dict(os.environ, {'APP_TOKEN': 'unchanged'}))
        edit = self.edit(target='.env.local')
        self.assertFalse(edit.replacing)
        self.assertEqual(edit.path, self.local)
        self.assertFalse(self.local.exists())
        env._save(edit, 'fixture-base64==')
        self.assertEqual(self.local.read_bytes(), b'APP_TOKEN=fixture-base64==\n')
        self.assertEqual(stat.S_IMODE(self.local.stat().st_mode), 0o600)
        self.assertEqual(self.local.stat().st_nlink, 1)
        self.assertEqual(self.path.read_bytes(), b'APP_TOKEN=fixture-before\n')
        self.assertEqual(os.environ['APP_TOKEN'], 'unchanged')
        self.assertCountEqual(self.root.iterdir(), [self.path, self.local])

    def test_unsafe_staging_is_rejected_before_writing_a_single_byte(self):
        fdopen = os.fdopen
        owner = os.geteuid()
        for mode, uid, attrs in ((0o640, owner, []), (0o400, owner, []), (0o4600, owner, []),
                                 (0o600, owner + 1, []), (0o600, owner, ['user.label']),
                                 (0o600, owner, ['system.posix_acl_access'])):
            with self.subTest(mode=oct(mode), uid=uid, attrs=attrs):
                self.path.unlink(missing_ok=True)
                staged = []

                def watch(fd, access):
                    if 'w' in access:
                        os.fchmod(fd, mode)
                        staged.append(os.dup(fd))  # Inspect the actual inode even after cleanup.
                        self.addCleanup(os.close, staged[-1])
                    return fdopen(fd, access)

                with patch('os.fdopen', watch), patch('os.geteuid', return_value=uid), \
                        patch('os.listxattr', return_value=attrs), self.assertRaises(ProjectError):
                    env._save(self.edit(), 'fixture-after')
                self.assertEqual([os.fstat(fd).st_size for fd in staged], [0])
                self.assertEqual(list(self.root.iterdir()), [])

    def test_linked_staging_never_receives_private_bytes(self):
        fdopen = os.fdopen

        def link(fd, access):
            if 'w' in access:
                self.local.hardlink_to(next(self.root.iterdir()))
            return fdopen(fd, access)

        with patch('os.fdopen', link), self.assertRaises(ProjectError):
            env._save(self.edit(), 'fixture-after')
        self.assertEqual(self.local.read_bytes(), b'')
        self.assertEqual(list(self.root.iterdir()), [self.local])

    def test_unquoted_attached_hash_is_ambiguous_not_a_comment(self):
        for value in (b'pass#fragment', b'https://example.invalid/#fragment', b'#fragment', b'#'):
            with self.subTest(value=value):
                raw = b'APP_TOKEN=%s\n' % value
                self.path.write_bytes(raw)
                with self.assertRaises(ProjectError):
                    self.edit()
                with self.assertRaises(ProjectError):
                    env.names(self.project, '.env')
                self.assertEqual(self.path.read_bytes(), raw)

    def test_quoted_hash_and_whitespace_separated_comments_are_preserved(self):
        raw = b"OTHER='abc#123'\nAPP_TOKEN=plain\t# keep #more\nEMPTY= # keep\n"
        self.path.write_bytes(raw)
        env._save(self.edit(), '#new')
        env._save(self.edit(key='EMPTY'), 'added')
        self.assertEqual(self.path.read_bytes(), raw.replace(b'plain', b"'#new'").replace(b'EMPTY=', b'EMPTY= added'))

    def test_only_selected_assignment_changes_preserving_bom_spacing_comments_and_line_endings(self):
        raw = (b'\xef\xbb\xbf# comment\r\nOTHER="quoted # text"\r\n'
               b' export APP_TOKEN  =  "<old>"  # keep\r\nPATH=/example')
        self.path.write_bytes(raw)
        self.path.chmod(0o644)
        edit = self.edit()
        self.assertTrue(edit.replacing)
        self.assertNotIn('<old>', repr(edit))
        env._save(edit, 'one # two')
        result = raw.replace(b'"<old>"', b"'one # two'")
        self.assertEqual(self.path.read_bytes(), result)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        env._save(self.edit(key='STORE_URL'), 'https://example.invalid/db?a=1&b=2')
        self.assertEqual(self.path.read_bytes(), result + b"\r\nSTORE_URL='https://example.invalid/db?a=1&b=2'")
        self.assertEqual(env.names(self.project, '.env'), ['OTHER', 'APP_TOKEN', 'STORE_URL'])

    def test_refuse_unsafe_input_without_editing_or_including_the_value_in_errors(self):
        self.path.write_bytes(b'APP_TOKEN=unchanged\n')
        for key in ('PATH', 'NODE_OPTIONS', 'BAD\nKEY', 'OTHER=VALUE', 'lowercase'):
            with self.assertRaises(ProjectError):
                self.edit(key)
        for value in ('', ' ', ' leading', 'trailing ', 'x\nY=1', 'x\rY=2', 'x\x00', 'x\u2028', 'x\u202e',
                      'APP_TOKEN=fixture-private', 'APP_TOKEN=', 'export OTHER=thing', '$(command)', '${HOME}', '`cmd`',
                      'a\\b', "x'y", 'x"y', 'x;cmd', 'x' * 4097, None, True):
            with self.assertRaises(ProjectError) as caught:
                env._save(self.edit(), value)
            self.assertNotIn('fixture-private', repr(caught.exception))
        self.assertEqual(self.path.read_bytes(), b'APP_TOKEN=unchanged\n')
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_refuse_case_collision_read_only_special_modes_and_unsupported_metadata(self):
        self.path.write_bytes(b'app_token=fixture\n')
        with self.assertRaises(ProjectError):
            self.edit()
        for mode in (0o400, 0o755, 0o4600):
            self.path.chmod(mode)
            with self.assertRaises(ProjectError):
                self.edit(key='OTHER_KEY')
        self.path.chmod(0o600)
        with patch('os.listxattr', return_value=['system.posix_acl_access']), self.assertRaises(ProjectError):
            self.edit(key='OTHER_KEY')

    def test_recheck_bytes_version_and_project_identity_before_replacing(self):
        self.path.write_bytes(b'APP_TOKEN=fixture\n')
        for change in ('same-bytes', 'update', 'removed', 'link', 'changed-folder'):
            edit = self.edit()
            if change == 'same-bytes':
                self.local.write_bytes(self.path.read_bytes())
                self.local.replace(self.path)
            elif change == 'update':
                self.path.write_bytes(b'OTHER=update\n')
            elif change == 'removed':
                self.path.unlink()
            elif change == 'link':
                self.path.symlink_to('absent')
            else:
                self.root.rename(self.home / 'original')
                self.root.mkdir()
            with self.subTest(change=change), self.assertRaises(ProjectError):
                env._save(edit, 'fixture-after')
            if change == 'link':
                self.assertTrue(self.path.is_symlink())
                self.path.unlink()
            self.assertNotIn(b'fixture-after', self.path.read_bytes() if self.path.exists() else b'')

    def test_conflicts_while_staging_never_replace_a_new_file_or_publish_changed_staging(self):
        stage = project._Folder.stage
        for change in ('new', 'existing', 'stage'):
            @contextmanager
            def race(folder, *args, **kwargs):
                with stage(folder, *args, **kwargs) as staged:
                    path = self.root / staged[0] if change == 'stage' else self.path
                    path.write_bytes(b'OTHER=concurrent\n')
                    yield staged

            with patch.object(project._Folder, 'stage', race), self.assertRaises(ProjectError):
                env._save(self.edit(), 'fixture-after')
            self.assertEqual(self.path.read_bytes(), b'OTHER=concurrent\n')
            self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_busy_project_directory_rejects_save_before_snapshot_or_staging(self):
        import fcntl

        edit = self.edit()
        with self.project._folder(Path()) as folder:
            fcntl.flock(folder.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(env, '_snapshot', side_effect=AssertionError), self.assertRaises(ProjectError):
                env._save(edit, 'fixture-after')
        self.assertEqual(list(self.root.iterdir()), [])

    def test_other_window_cannot_save_during_first_creation_replacement_or_readback(self):
        other = project.Project(self.root)
        snapshot = env._snapshot

        def compete(phase):
            # Reopen the current target, including the new inode after replacement.
            edit = snapshot(other, '.env', 'APP_TOKEN')
            with patch.object(os, operation, publish), self.assertRaises(ProjectError) as conflict:
                env._save(edit, 'fixture-other')
            self.assertNotIn('fixture-other', str(conflict.exception))
            attempts.append(phase)

        def race(*args, **kwargs):
            compete('publish')
            publish(*args, **kwargs)

        def verify(owner, *args):
            if owner is self.project and attempts == ['publish']:
                compete('readback')
            return snapshot(owner, *args)

        for operation in ('link', 'replace'):
            with self.subTest(operation=operation):
                attempts = []
                publish = getattr(os, operation)
                edit = self.edit()
                with patch.object(os, operation, race), patch.object(env, '_snapshot', verify):
                    env._save(edit, 'fixture-' + operation)
                self.assertEqual(attempts, ['publish', 'readback'])
                self.assertEqual(self.path.read_bytes(), f'APP_TOKEN=fixture-{operation}\n'.encode())
                self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_new_publication_is_no_clobber_even_after_last_check(self):
        link = os.link

        def create_then_link(*args, **kwargs):
            self.path.write_bytes(b'OTHER=concurrent\n')
            link(*args, **kwargs)

        with patch('os.link', create_then_link), self.assertRaises(ProjectError):
            env._save(self.edit(), 'fixture-after')
        self.assertEqual(self.path.read_bytes(), b'OTHER=concurrent\n')
        self.assertEqual(list(self.root.iterdir()), [self.path])


@unittest.skipUnless(os.getenv('SUITE_TEST_ENV_DIALOG') == '1' and project.review_writes_supported(),
                     'Opt in with packaged wx and a private display')
class DialogTests(Fixture):
    @classmethod
    def setUpClass(cls):
        import wx
        cls.wx = wx
        cls.app = wx.App.Get() or wx.App(False)

    def prompt(self, accept, *, switch=False):
        wx = self.wx
        self.path.write_bytes(b'APP_TOKEN=fixture-private\n')
        frame = wx.Frame(None, size=(900, 640))
        self.addCleanup(frame.Destroy)
        frame.Show()
        checked = []

        def children(parent):
            for child in parent.GetChildren():
                yield child
                yield from children(child)

        def interact():
            try:
                self.assertFalse(any(isinstance(d, wx.Dialog) and d.IsModal() for d in wx.GetTopLevelWindows()))
                dialog = frame.FindWindowByName('Suite review', frame)
                controls = list(children(dialog))
                secret = next(w for w in controls if isinstance(w, wx.TextCtrl) and w.HasFlag(wx.TE_PASSWORD))
                self.assertEqual(secret.GetValue(), '')
                text = ' '.join(w.GetLabelText() for w in controls if isinstance(w, wx.StaticText))
                self.assertIn('APP_TOKEN', text)
                self.assertIn('authentication token', text)
                self.assertIn('replace', text.lower())
                self.assertIn('agent', text.lower())
                self.assertNotIn('fixture-private', text)
                self.assertTrue(any(isinstance(w, wx.TextCtrl) and str(self.path) == w.GetValue() for w in controls))
                if switch:
                    secret.ChangeValue('discard-on-switch')
                    choice = next(w for w in controls if isinstance(w, wx.Choice))
                    choice.SetStringSelection('.env.local')
                    choice.ProcessWindowEvent(wx.CommandEvent(wx.EVT_CHOICE.typeId, choice.GetId()))
                    self.assertEqual(secret.GetValue(), '')
                    self.assertTrue(any(isinstance(w, wx.TextCtrl) and str(self.local) == w.GetValue() for w in controls))
                self.assertFalse(dialog.FindWindow(wx.ID_OK).IsEnabled())
                secret.SetValue('OTHER_KEY=not-a-plain-value')
                self.assertFalse(dialog.FindWindow(wx.ID_OK).IsEnabled())
                secret.SetValue('fixture-supplied')
                self.assertTrue(dialog.FindWindow(wx.ID_OK).IsEnabled())
                button = dialog.FindWindow(wx.ID_OK if accept else wx.ID_CANCEL)
                event = wx.CommandEvent(wx.EVT_BUTTON.typeId, button.GetId())
                event.SetEventObject(button)
                self.assertTrue(button.ProcessWindowEvent(event))
                checked.append(True)
            except Exception as error:
                checked.append(error)
                frame.Close()

        wx.CallAfter(interact)
        saved = env.ask(frame, self.project, 'APP_TOKEN', '.env')
        self.assertEqual(checked, [True])
        self.assertIs(saved, accept)
        self.assertEqual(self.path.read_bytes(), b'APP_TOKEN=fixture-private\n')

    def test_real_masked_dialog_cancel_is_a_no_op(self):
        self.prompt(False)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_switch_reconfirms_and_writes_only_the_selected_file(self):
        self.prompt(True, switch=True)
        self.assertEqual(self.local.read_bytes(), b'APP_TOKEN=fixture-supplied\n')
        self.assertEqual(stat.S_IMODE(self.local.stat().st_mode), 0o600)
