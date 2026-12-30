"""Ordinary chat tools only ever see disposable projects and fake approvals here."""
import json
import os
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import project, project_tools


class ProjectToolsTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.home), 'HERMES_HOME': str(self.home / '.suite')}))
        self.root = self.home / 'repo'
        self.src = self.root / 'src'
        self.src.mkdir(parents=True)
        self.file = self.src / 'app.py'
        self.file.write_bytes(b'one\ntwo\n')
        self.project = project.Project(self.root)
        self.stopped = Event()
        self.requests = []
        self.decide = lambda kind: True
        self.tools = self.turn()

    def turn(self):
        def approve(kind, summary, detail):
            self.requests.append((kind, summary, detail))
            return self.decide(kind)
        return project_tools.ProjectTools(self.project, approve, self.stopped)

    def call(self, name, **args):
        result = self.tools.call(name, args)
        json.dumps(result, allow_nan=False)
        return result

    @property
    def kinds(self):
        return [kind for kind, _, _ in self.requests]

    def test_tool_definitions_are_plain_closed_functions(self):
        schemas = project_tools.SCHEMAS
        self.assertCountEqual([s['name'] for s in schemas], ['list_files', 'read_file', 'search_files',
                                                             'edit_file', 'write_file', 'terminal'])
        for schema in schemas:
            self.assertEqual(schema.keys(), {'name', 'description', 'parameters'})
            params = schema['parameters']
            self.assertEqual(params['type'], 'object')
            self.assertFalse(params['additionalProperties'])
            self.assertTrue(set(params['required']) <= params['properties'].keys())
        json.dumps(schemas)

    def test_read_consent_precedes_discovery_is_sticky_and_only_lasts_one_turn(self):
        self.decide = lambda kind: False
        with patch.object(self.project, 'listing', side_effect=AssertionError) as listing, \
                patch.object(self.project, 'read', side_effect=AssertionError) as read:
            self.assertIn('error', self.call('list_files'))
            self.decide = lambda kind: True
            self.assertIn('error', self.call('read_file', path='src/app.py'))
            self.assertIn('error', self.call('search_files', query='one'))
            listing.assert_not_called()
            read.assert_not_called()
        self.assertEqual(self.kinds, ['read'])
        self.tools = self.turn()
        self.assertEqual(self.call('list_files')['entries'], [{'path': 'src', 'folder': True}])
        self.assertEqual(self.call('list_files', path='src')['entries'], [{'path': 'src/app.py', 'folder': False}])
        self.assertEqual(self.call('read_file', path='src/app.py')['content'], 'one\ntwo\n')
        hit, = self.call('search_files', query='two')['hits']
        self.assertEqual((hit['path'], hit['line'], hit['preview']), ('src/app.py', 2, 'two'))
        self.assertEqual(self.call('search_files', query='APP', names=True)['hits'][0]['path'], 'src/app.py')
        self.assertEqual(self.kinds, ['read', 'read'])
        self.assertIn('turn', str(self.requests[-1]).lower())

    def test_worker_can_update_only_its_exact_filtered_handoff_without_exposing_it_in_search(self):
        folder = 'docs/chain/status'
        path = folder + '/repair-02-wallet.md'
        (self.root / folder).mkdir(parents=True)
        for gated, stage in ((False, '02-wallet'), (True, None), (True, '01-baseline')):
            self.tools = project_tools.ProjectTools(self.project, lambda *_: True, self.stopped,
                                                   gated=gated, stage_id=stage)
            self.assertFalse(self.call('write_file', path=path, content='Not mine')['ok'])
        self.assertFalse((self.root / path).exists())
        self.tools = project_tools.ProjectTools(self.project, lambda *_: True, self.stopped,
                                               gated=True, stage_id='02-wallet')
        result = self.call('write_file', path=path, content='STATUS: BLOCKED')
        self.assertTrue(result['ok'], result)
        self.assertTrue(result['created'])
        self.assertEqual(self.call('read_file', path=path)['content'], 'STATUS: BLOCKED')
        self.assertTrue(self.call('edit_file', path=path, old_string='BLOCKED', new_string='DONE')['ok'])
        self.assertEqual((self.root / path).read_bytes(), b'STATUS: DONE')
        self.assertEqual(self.call('list_files', path=folder)['entries'], [])
        self.assertEqual(self.call('search_files', query='STATUS: DONE')['hits'], [])
        for denied in (path + '.gate', path + '.bak', path.replace('02', '03'), 'wallet.md', './' + path):
            self.assertFalse(self.call('write_file', path=denied, content='No')['ok'], denied)
        self.assertFalse(self.call('write_file', path=path, content='Bearer ' + 'fixture')['ok'])
        self.tools = self.turn()
        self.assertFalse(self.call('read_file', path=path)['ok'])

    def test_valid_private_stage_binds_without_a_handoff_exception(self):
        from devtonic_suite.turn_plan import TurnPlan

        # TurnPlan now checks the Agent sharing boundary before remembering a read.
        self.enterContext(patch.dict('sys.modules', {
            'agent.redact': Mock(redact_sensitive_text=lambda text, **kwargs: text),
        }))
        folder = self.root / 'docs/chain/status'
        folder.mkdir(parents=True)
        for stage in ('01-auth', '02-wallet'):
            (folder / f'repair-{stage}.md').write_bytes(b'not shared')
        plan = TurnPlan()
        plan.bind(self.project.for_handoff('02-wallet'), lambda *_: True, self.stopped,
                  gated=True, stage_id='01-auth')
        self.tools = plan.project_tools
        self.assertEqual(self.call('read_file', path='src/app.py')['content'], 'one\ntwo\n')
        self.assertTrue(self.call('edit_file', path='src/app.py', old_string='one', new_string='three')['ok'])
        self.assertEqual(self.file.read_bytes(), b'three\ntwo\n')
        for stage in ('01-auth', '02-wallet'):
            path = f'docs/chain/status/repair-{stage}.md'
            self.assertFalse(self.call('read_file', path=path)['ok'])
            self.assertFalse(self.call('write_file', path=path, content='changed')['ok'])
            self.assertEqual((self.root / path).read_bytes(), b'not shared')
        with self.assertRaises(project.ProjectError):
            self.project._for_receipt('01-auth')
        with self.assertRaises(project.ProjectError):
            plan.bind(self.project, lambda *_: True, self.stopped, gated=True, stage_id='01-../auth')

    def test_manifest_distinguishes_filtered_crate_from_missing_without_opening_it(self):
        workspace = self.root / 'packages'
        crate = workspace / 'example-token'
        crate.mkdir(parents=True)
        (crate / 'Cargo.toml').write_text('not shared')
        (workspace / 'Cargo.toml').write_text('[workspace]\nmembers = ["example-token", "absent", "../escape", "credentials"]\n')
        result = self.call('read_file', path='packages/Cargo.toml')
        self.assertEqual(result.get('member_manifests'), {'example-token': True, 'absent': False})
        self.assertNotIn('not shared', str(result))
        self.assertFalse(self.call('read_file', path='packages/example-token/Cargo.toml')['ok'])
        if os.name == 'posix':
            (workspace / 'absent').symlink_to(crate, target_is_directory=True)
            self.assertIsNone(self.call('read_file', path='packages/Cargo.toml')['member_manifests']['absent'])

    def test_approval_errors_fail_closed_without_leaking_details_or_retrying(self):
        for failure in (RuntimeError, project.ProjectError):
            def failed(kind):
                raise failure('fixture-only details')
            self.decide = failed
            self.tools = self.turn()
            result = self.call('read_file', path='src/app.py')
            self.assertIn('error', result)
            self.assertNotIn('fixture-only', str(result))
            self.decide = lambda kind: True
            self.assertIn('error', self.call('list_files'))
        self.assertEqual(self.kinds, ['read', 'read'])

    def test_reject_invalid_calls_aliases_and_private_content(self):
        for args in (None, [], {'path': 1}, {'path': 'src/app.py', 'extra': 1}, {'path': 'src/app.py', 'limit': True}):
            self.assertIn('error', self.tools.call('read_file', args))
        self.assertIn('error', self.call('delete_file', path='src/app.py'))
        for query in ('', 'x\n', 'x\x1b', 'x\u202e', 'x' * 257, 4):
            self.assertIn('error', self.call('search_files', query=query))
        self.assertIn('error', self.call('search_files', query='app', names='yes'))
        self.assertEqual(self.requests, [])
        for name in ('.env', 'devtonic-progress.json', 'npmrc', 'kubeconfig', 'netrc.txt'):
            (self.root / name).write_text('fixture-only', encoding='utf-8')
        self.file.write_text('fixture-only\n' + 'api_key' + '=never-share', encoding='utf-8')
        self.assertEqual(self.call('list_files', path='.')['entries'], [{'path': 'src', 'folder': True}])
        self.assertEqual(self.call('search_files', query='fixture-only')['hits'], [])
        for path in ('src/app.py', 'src//app.py', './src/app.py', 'src/app.py/', 'src/../src/app.py',
                     '/etc/hosts', 'C:hi', 'a:b', r'src\app.py', 'NUL', 'bad\x00', 'bad\u202e', '.git/config',
                     'npmrc', 'devtonic-progress.json', '.env', 'node_modules/lib.js'):
            result = self.call('read_file', path=path)
            self.assertIn('error', result, path)
            self.assertNotIn('never-share', str(result))
        self.assertNotIn('never-share', str(self.requests))

    def test_reads_are_bounded_preserve_newlines_and_check_whole_document(self):
        self.file.write_bytes(b'abc\n' * 3000)
        first = self.call('read_file', path='src/app.py', limit=2)
        self.assertEqual((first['content'], first['next_offset']), ('abc\nabc\n', 3))
        self.assertEqual(self.call('read_file', path='src/app.py', offset=3000)['content'], 'abc\n')
        self.assertLess(len(self.call('read_file', path='src/app.py')['content']), self.file.stat().st_size)
        self.file.write_bytes(b'one\ntwo\nBearer ' + b'never-share\n')
        self.assertIn('error', self.call('read_file', path='src/app.py', limit=1))
        self.file.write_bytes(b'x' * 100000)
        self.assertIn('error', self.call('read_file', path='src/app.py'))

    def test_every_edit_requires_a_read_and_its_own_exact_diff(self):
        self.file.write_bytes(b'\xef\xbb\xbfone\r\ntwo\r\n')
        mode = self.file.stat().st_mode
        edit = {'path': 'src/app.py', 'old_string': 'two\n', 'new_string': 'three'}
        self.call('search_files', query='two')
        self.assertIn('error', self.call('edit_file', **edit))
        self.assertIn('error', self.call('write_file', path='src/app.py', content='blind'))
        self.assertEqual(self.kinds, ['read'])
        self.call('read_file', path='src/app.py')
        self.decide = lambda kind: False
        self.assertIn('error', self.call('edit_file', **edit))
        self.assertEqual(self.file.read_bytes(), b'\xef\xbb\xbfone\r\ntwo\r\n')
        self.decide = lambda kind: True
        self.assertTrue(self.call('edit_file', **edit)['ok'])
        self.assertEqual(self.file.read_bytes(), b'\xef\xbb\xbfone\r\nthree')
        self.assertEqual(self.file.stat().st_mode, mode)
        self.assertEqual(self.requests[-1][2], self.requests[-2][2])
        self.assertIn('--- a/src/app.py\n+++ b/src/app.py', self.requests[-1][2])
        self.assertIn('-two\n+three\n\\ No newline at end of file', self.requests[-1][2])
        self.assertTrue(self.call('write_file', path='src/app.py', content='four\n')['ok'])
        self.assertEqual(self.file.read_bytes(), b'\xef\xbb\xbffour\r\n')
        self.assertEqual(self.kinds, ['read', 'edit', 'edit', 'edit'])
        self.assertIn('error', self.turn().call('edit_file', edit))

    def test_unsafe_ambiguous_or_empty_edits_do_not_request_or_publish(self):
        self.call('read_file', path='src/app.py')
        for old, new in (('o', 'x'), ('', 'x'), ('none', 'x'), ('one', 'one'), ('one', '\r'),
                         ('two', '\u202e'), ('one', 'secret' + '=fixture'), ('two', 'x' * 300000)):
            result = self.call('edit_file', path='src/app.py', old_string=old, new_string=new)
            self.assertIn('error', result)
        for path in ('../new.py', 'src//new.py', 'src/..', 'devtonic-progress.json', '.env', 'netrc', 'AUX'):
            self.assertIn('error', self.call('write_file', path=path, content='ok'))
        for text in ('\x00', '\u202e', '\ud800', '%PDF-x', 'x' * 300000, 'Bearer ' + 'xxx'):
            self.assertIn('error', self.call('write_file', path='src/new.py', content=text))
        self.assertEqual(self.kinds, ['read'])
        self.assertEqual(self.file.read_bytes(), b'one\ntwo\n')
        self.assertEqual(list(self.src.iterdir()), [self.file])

    def test_no_partial_or_preview_token_disclosure_and_no_credential_edit_dialog(self):
        fixture = 'npm_' + 'x' * 36
        self.file.write_text('match me\n' + fixture, encoding='utf-8')
        (self.src / (fixture + '.txt')).touch()
        self.assertIn('error', self.call('read_file', path='src/app.py', limit=1))
        self.assertNotIn(fixture, str(self.call('list_files', path='src')))
        self.assertEqual(self.call('search_files', query='match me')['hits'], [])
        self.assertIn('error', self.call('write_file', path='src/new', content=fixture))
        self.assertEqual(self.kinds, ['read'])
        self.assertNotIn(fixture, str(self.requests))

    def test_package_like_names_stay_local_not_in_tools_or_command_arguments(self):
        for index, prefix in enumerate(('pypi-', 'npm_', 'ｐｙｐｉ－', 'ｎｐｍ＿')):
            with self.subTest(index=index):
                name = prefix + 'a' * 16 + '.js'
                path = 'src/' + name
                (self.src / name).write_bytes(b'local example')
                self.assertTrue((name, False) in self.project.listing('src')[0])
                self.assertEqual(self.project.read(path).text, 'local example')
                self.assertFalse(name in str(self.call('list_files', path='src')))
                self.assertFalse(self.call('search_files', names=True, query='.js')['hits'])
                self.assertFalse(self.call('search_files', query='local example')['hits'])
                self.assertFalse(self.call('read_file', path=path)['ok'])
                self.assertFalse(self.call('write_file', path=path + '.txt', content='example')['ok'])
                with patch('devtonic_suite.project_command.run', return_value=(0, 'ok')) as run:
                    self.assertFalse(self.call('terminal', command='node --check ' + path)['ok'])
                    run.assert_not_called()
                self.assertFalse(name in str(self.requests))
                self.assertEqual(self.kinds, ['read'])

    def test_tool_package_filter_covers_whole_files_queries_splices_and_output(self):
        for index, prefix in enumerate(('pypi-', 'npm_', r'\x70ypi-', 'ｎｐｍ＿')):
            with self.subTest(index=index):
                marker = prefix + 'a' * 16
                self.file.write_text('match me\n' + marker, encoding='utf-8')
                self.assertFalse(self.call('read_file', path='src/app.py', limit=1)['ok'])
                self.assertFalse(self.call('search_files', query=marker)['ok'])
                self.assertFalse(self.call('search_files', query='match me')['hits'])
                self.assertFalse(self.call('search_files', names=True, query='app.py')['hits'])
                self.assertFalse(self.call('write_file', path='src/new', content=marker)['ok'])
                self.file.write_text(prefix + 'replace', encoding='utf-8')
                self.assertTrue(self.call('read_file', path='src/app.py')['ok'])
                self.assertFalse(self.call('edit_file', path='src/app.py', old_string='replace',
                                           new_string='a' * 16)['ok'])
                self.assertEqual(self.file.read_text(encoding='utf-8'), prefix + 'replace')
                with patch('devtonic_suite.project_command.run', return_value=(0, marker)):
                    reply = self.call('terminal', command='npm test')
                self.assertFalse(reply['ok'])
                self.assertFalse(marker in str((reply, self.requests)))
                # A tool binding must not tighten the local editor's policy.
                self.file.write_text('public project: ' + marker, encoding='utf-8')
                try:
                    self.assertTrue(self.project.read('src/app.py').text.endswith(marker))
                except project.ProjectError:
                    self.fail('A package-like project name was rejected as local text')
        self.assertFalse((self.src / 'new').exists())
        self.assertEqual(self.kinds, ['read'])

    def test_package_filtered_script_stays_out_of_command_approval(self):
        (self.src / 'check.js').write_text('// ' + r'np\x6d_' + 'x' * 20, encoding='utf-8')
        with patch('devtonic_suite.project_command._argv', side_effect=AssertionError) as resolve:
            reply = self.call('terminal', command='node --check src/check.js')
        self.assertIn('private data', reply['error'])
        resolve.assert_not_called()
        self.assertEqual(self.kinds, ['read'])

    def test_package_like_stage_does_not_bind_a_private_handoff(self):
        self.tools = project_tools.ProjectTools(self.project, Mock(return_value=True), self.stopped,
                                               gated=True, stage_id='01-pypi-' + 'a' * 16)
        self.assertFalse(self.tools.handoff)
        self.assertNotIn('lookup_unavailable', self.call('read_file', path='token.js'))

    def test_ordinary_command_cannot_fall_back_to_exit_only(self):
        with patch('devtonic_suite.project_command.run', return_value=(0, None)):
            reply = self.call('terminal', command='npm test')
        self.assertFalse(reply['ok'])
        self.assertNotIn('exit_code', reply)
        self.assertFalse(self.requests)

    def test_overlapping_literal_matches_are_not_unique(self):
        self.file.write_bytes(b'aaaa')
        self.call('read_file', path='src/app.py')
        self.assertIn('error', self.call('edit_file', path='src/app.py', old_string='aaa', new_string='b'))
        self.assertEqual(self.file.read_bytes(), b'aaaa')
        self.assertEqual(self.kinds, ['read'])

    def test_new_nested_file_has_a_complete_diff_and_never_clobbers(self):
        path = 'src/new.py'
        text = 'first\n' + 'line\n' * 710 + 'last'
        self.assertTrue(self.call('write_file', path=path, content=text)['ok'])
        self.assertEqual(self.kinds, ['read', 'edit'])
        self.assertIn('--- /dev/null\n+++ b/src/new.py', self.requests[-1][2])
        self.assertIn('+first\n' + '+line\n' * 710 + '+last\n\\ No newline', self.requests[-1][2])
        self.assertEqual((self.root / path).read_bytes(), text.encode())
        self.assertEqual(sorted(p.name for p in self.src.iterdir()), ['app.py', 'new.py'])
        def race(kind):
            (self.src / 'race.py').write_bytes(b'external')
            return True
        self.decide = race
        self.assertIn('error', self.call('write_file', path='src/race.py', content='mine'))
        self.assertEqual((self.src / 'race.py').read_bytes(), b'external')

    def test_rechecks_even_identical_bytes_before_and_after_dialog(self):
        def replace(kind):
            temp = self.root / 'other'
            temp.write_bytes(self.file.read_bytes())
            temp.replace(self.file)
            return True
        self.call('read_file', path='src/app.py')
        replace('external')
        self.assertIn('error', self.call('write_file', path='src/app.py', content='mine'))
        self.assertEqual(self.kinds, ['read'])
        self.call('read_file', path='src/app.py')
        self.decide = replace
        self.assertIn('error', self.call('write_file', path='src/app.py', content='mine'))
        self.assertEqual(self.kinds, ['read', 'edit'])
        self.assertEqual(self.file.read_bytes(), b'one\ntwo\n')
        self.file.unlink()
        self.assertIn('error', self.call('write_file', path='src/app.py', content='mine'))
        self.assertFalse(self.file.exists())

    def test_rejects_replaced_new_file_parent_and_special_destinations(self):
        def replace(kind):
            if kind == 'edit':
                self.src.rename(self.root / 'old')
                self.src.mkdir()
            return True
        self.decide = replace
        self.assertIn('error', self.call('write_file', path='src/new.py', content='mine'))
        self.assertEqual(self.kinds, ['read', 'edit'])
        self.assertEqual(list(self.src.iterdir()), [])
        self.decide = lambda kind: True
        paths = ['src/linked.py']
        os.link(self.root / 'old/app.py', self.src / 'linked.py')
        if hasattr(os, 'mkfifo'):
            os.mkfifo(self.src / 'pipe')
            paths.append('src/pipe')
        if os.name == 'posix':
            (self.src / 'alias').symlink_to(self.root / 'old', target_is_directory=True)
            (self.src / 'dangling').symlink_to(self.home / 'outside')
            paths.extend(['src/alias/new.py', 'src/dangling'])
        for path in paths:
            self.assertIn('error', self.call('write_file', path=path, content='mine'))
        self.assertEqual(self.kinds, ['read', 'edit'])
        self.assertFalse((self.home / 'outside').exists())

    def test_stop_during_approval_or_sync_never_publishes(self):
        self.call('read_file', path='src/app.py')
        for path in ('src/app.py', 'src/new.py'):
            for where in ('approval', 'sync'):
                self.stopped.clear()
                self.decide = lambda kind: where != 'approval' or not self.stopped.set()
                with patch('os.fsync', side_effect=lambda fd: self.stopped.set()):
                    self.assertIn('error', self.call('write_file', path=path, content='mine'))
                self.assertTrue(self.stopped.is_set())
                self.assertEqual(self.file.read_bytes(), b'one\ntwo\n')
                self.assertEqual(list(self.src.iterdir()), [self.file])

    @unittest.skipUnless(project.review_writes_supported(), 'Linux metadata checks')
    def test_linux_review_checks_apply_to_existing_and_new_files(self):
        self.call('read_file', path='src/app.py')
        for path in ('src/app.py', 'src/new.py'):
            with patch('os.listxattr', return_value=['system.posix_acl_access']):
                self.assertIn('error', self.call('write_file', path=path, content='mine'))
        self.assertEqual(self.kinds, ['read', 'edit', 'edit'])
        self.assertEqual(self.file.read_bytes(), b'one\ntwo\n')
        self.assertEqual(list(self.src.iterdir()), [self.file])

    @unittest.skipUnless(os.name == 'posix', 'directory locks')
    def test_another_project_writer_cannot_enter_between_check_and_replace(self):
        other = project.Project(self.root)
        original = other.read('src/app.py')
        self.call('read_file', path='src/app.py')
        replace = os.replace
        conflicts = []
        def race(*args, **kwargs):
            with patch('os.replace', replace):
                try:
                    other.save(original, 'concurrent')
                except project.ProjectError:
                    conflicts.append(True)
            return replace(*args, **kwargs)
        with patch('os.replace', race):
            self.assertTrue(self.call('write_file', path='src/app.py', content='mine')['ok'])
        self.assertEqual(conflicts, [True])
        self.assertEqual(self.file.read_bytes(), b'mine')

    def test_stop_and_root_substitution_after_read_dialog_do_not_disclose_files(self):
        def replace(kind):
            self.root.rename(self.home / 'original')
            self.root.mkdir()
            return True
        self.decide = lambda kind: self.stopped.set() or True
        self.assertIn('error', self.call('list_files'))
        self.assertIn('error', self.call('list_files'))
        self.assertEqual(self.kinds, ['read'])
        self.stopped.clear()
        self.tools = self.turn()
        self.decide = replace
        self.assertIn('error', self.call('list_files'))
        self.assertIn('error', self.turn().call('list_files', {}))
        self.assertEqual(self.kinds, ['read', 'read'])
