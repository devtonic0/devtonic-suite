"""Local editor boundaries. Never enumerate a real home, system tree or profile."""
import os
import stat
import tempfile
from types import SimpleNamespace
import unittest
from pathlib import Path, PurePosixPath, PureWindowsPath
from unittest.mock import patch

from devtonic_suite import project


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.root = self.home / 'work'
        self.root.mkdir()
        self.file = self.root / 'note.txt'
        self.file.write_bytes(b'hello')
        self.files = project.Project(self.root)

    def test_root_policy_is_local_and_platform_aware(self):
        for cls, home, denied in (
            (PurePosixPath, '/home/owner', [
                '/', '/home', '/home/other', '/home/other/repo', '/etc', '/usr/local', '/root',
                '/proc/self', '/dev', '/sys', '/var/log', '/tmp', '/System', '/Library',
                '/Applications', '/Users', '/home/owner/.hermes/run', '/home/owner/.ssh',
                '/home/owner/Library/Application Support', '/tmp/../etc', 'relative',
            ]),
            (PureWindowsPath, 'C:/Users/owner', [
                'C:/', 'D:/', 'C:/Users', 'C:/Users/other', 'C:/Users/other/repo', 'C:/wiNDows/System32',
                'D:/Program Files', 'C:/ProgramData', 'C:/System Volume Information',
                'C:/Users/owner/AppData/Roaming',
                'C:/Users/owner/.config/x', '//server/share/repo', '//?/C:/work', 'C:relative',
            ]),
        ):
            with self.subTest(home=home):
                self.assertTrue(project.valid_root(cls(home) / 'Code' / 'my project', cls(home)))
                for name in denied + [home]:
                    self.assertFalse(project.valid_root(cls(name), cls(home)), name)
        self.assertTrue(project.valid_root(PurePosixPath('/tmp/repo'), PurePosixPath('/home/owner')))
        with patch('os.scandir') as scan:
            for path in (self.home, self.home.parent, self.file, self.root / 'missing', Path('.')):
                with self.assertRaises(project.ProjectError):
                    project.Project(path)
            scan.assert_not_called()

    def test_private_names_are_filtered_before_open_or_navigation(self):
        denied = ['.env.local', '.settings', 'staging.env', 'credentials.json', 'foo.PEM', 'cert.p12',
                  'id_rsa.pub', 'id_ed25519', 'server.key.bak', 'service-account.json', 'api_keys.txt',
                  'access-token.txt', 'Secrets.yaml', 'devtonic.config.json', 'config.yaml',
                  'auth.json', 'state.db-wal', 'user.sqlite3', 'history.jsonl', 'session.log',
                  'clientSecret.json', 'creds.toml', 'signing-keypair.json', 'id_ecdsa_sk',
                  'NTUSER.DAT', 'appsettings.local.json', 'staging.p8', 'deploy.pub', 'user.keytab']
        dirs = ['.git', '.hermes', '.ssh', 'profiles', 'node_modules', 'AppData', 'keys', 'User Data']
        for name in denied:
            (self.root / name).write_bytes(b'fixture')
        for name in dirs + ['src']:
            (self.root / name).mkdir()
            (self.root / name / 'child').write_bytes(b'child')
        entries, limited = self.files.listing()
        self.assertFalse(limited)
        self.assertEqual(entries, [('src', True), ('note.txt', False)])
        self.assertEqual(self.files.listing('src')[0], [('child', False)])
        self.assertEqual(self.files.read('src/child').text, 'child')
        for name in denied + [d + '/child' for d in dirs]:
            with self.subTest(name=name), self.assertRaises(project.ProjectError):
                self.files.read(name)
        for name in dirs:
            with self.subTest(name=name), self.assertRaises(project.ProjectError):
                self.files.listing(name)
            with self.assertRaises(project.ProjectError):
                project.Project(self.root / name)

    def test_nonstandard_runtime_home_is_never_a_project_or_descendant(self):
        from devtonic_suite.home import initialize
        runtime = self.root / 'other-data'
        nested = runtime / 'sub'
        nested.mkdir(parents=True)
        (nested / 'note.txt').write_bytes(b'fixture')
        with patch.dict(os.environ, {'HERMES_HOME': str(runtime)}, clear=True):
            initialize()
            self.assertNotEqual(os.environ['HERMES_HOME'], str(runtime))
            files = project.Project(self.root)
            self.assertEqual(files.listing()[0], [('note.txt', False)])
            for root in (runtime, nested):
                with self.assertRaises(project.ProjectError):
                    project.Project(root)
            with self.assertRaises(project.ProjectError):
                files.listing('other-data')
            with self.assertRaises(project.ProjectError):
                files.read('other-data/sub/note.txt')

    def test_windows_hidden_system_and_reparse_roots_are_refused(self):
        original = Path.lstat
        for flag in (stat.FILE_ATTRIBUTE_HIDDEN, stat.FILE_ATTRIBUTE_SYSTEM,
                     stat.FILE_ATTRIBUTE_REPARSE_POINT):
            def attributes(path):
                if path == self.root:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=flag, st_dev=1, st_ino=2)
                return original(path)
            with self.subTest(flag=flag), patch.object(Path, 'lstat', attributes):
                with self.assertRaises(project.ProjectError):
                    project.Project(self.root)

    def test_rejects_malformed_paths_and_escapes_even_if_the_target_exists(self):
        outside = self.home / 'elsewhere'
        outside.write_bytes(b'outside')
        for name in (outside, self.file, '../elsewhere', 'sub/../../elsewhere', 'sub/../note.txt',
                     r'..\elsewhere', r'C:\note.txt', 'C:foo', '//server/share/repo', 'note.txt:more',
                     'nul.txt', 'CON', 'LPT1.py', 'bad.', 'bad ', 'bad\x00name', 'bad\nname',
                     'bad\u202ename', 'SECRET~1', '.env/child'):
            with self.subTest(name=name), self.assertRaises(project.ProjectError):
                self.files.read(name)
            with self.assertRaises(project.ProjectError):
                self.files.listing(name)
        self.assertEqual(outside.read_bytes(), b'outside')

    def test_listing_is_shallow_and_bounded(self):
        child = self.root / 'src'
        child.mkdir()
        (child / 'nested').write_bytes(b'data')
        with patch('os.scandir', wraps=os.scandir) as scan:
            self.assertEqual(self.files.listing()[0], [('src', True), ('note.txt', False)])
            scan.assert_called_once()
        with patch.object(project, 'MAX_ENTRIES', 1):
            entries, limited = self.files.listing()
            self.assertTrue(limited)
            self.assertLessEqual(len(entries), 1)

    def test_never_follows_links_including_internal_or_root_links(self):
        child = self.root / 'src'
        child.mkdir()
        (child / 'nested').write_bytes(b'data')
        outside = self.home / 'other'
        outside.mkdir()
        (outside / 'nested').write_bytes(b'outside')
        try:
            (self.root / 'alias').symlink_to(child, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f'Symlink creation unavailable: {exc.errno}')
        (self.root / 'escape').symlink_to(outside, target_is_directory=True)
        (self.root / 'link').symlink_to(self.file)
        (self.home / 'alias').symlink_to(self.root, target_is_directory=True)
        self.assertEqual(self.files.listing()[0], [('src', True), ('note.txt', False)])
        for path in ('link', 'alias/nested', 'escape/nested'):
            with self.assertRaises(project.ProjectError):
                self.files.read(path)
        with self.assertRaises(project.ProjectError):
            self.files.listing('escape')
        for path in (self.home / 'alias', self.home / 'alias' / 'src'):
            with self.assertRaises(project.ProjectError):
                project.Project(path)

    def test_hard_links_and_special_files_are_not_editable(self):
        os.link(self.file, self.home / 'alias')
        if hasattr(os, 'mkfifo'):
            os.mkfifo(self.root / 'pipe')
            with self.assertRaises(project.ProjectError):
                self.files.read('pipe')
        self.assertEqual(self.files.listing()[0], [])
        with self.assertRaises(project.ProjectError):
            self.files.read('note.txt')

    def test_strict_bounded_text_and_content_checks(self):
        for raw in (b'', b'abc', b'a' * project.MAX_BYTES, 'é\t🎨'.encode()):
            self.file.write_bytes(raw)
            self.assertEqual(self.files.read('note.txt').text.encode(), raw)
        for raw in (b'x' * (project.MAX_BYTES + 1), b'hi\x00', b'a\x01', b'a\x7f', b'\xff',
                    'hello'.encode('utf-16'), b'\x89PNG\r\n', b'a\r\nb\n', b'%PDF-1.5',
                    b'-----BEGIN ' + b'OPENSSH PRIVATE KEY-----', b'api_key' + b' = example',
                    b'header: Bearer ' + b'example', b'ghp_' + b'x' * 32,
                    b'-----BEGIN ' + b'PGP PRIVATE KEY BLOCK-----',
                    b'-----BEGIN ' + b'PUBLIC KEY-----', b'ssh-ed25519 ' + b'A' * 20):
            self.file.write_bytes(raw)
            with self.subTest(length=len(raw)), self.assertRaises(project.ProjectError):
                self.files.read('note.txt')

    def test_read_compares_handle_and_path_metadata_with_their_own_snapshots(self):
        # Windows can report creation time by path and change time via fstat.
        stat_path = project._Folder.stat

        def path_metadata(folder, name):
            info = stat_path(folder, name)
            return SimpleNamespace(st_dev=info.st_dev, st_ino=info.st_ino, st_mode=info.st_mode,
                                   st_nlink=info.st_nlink, st_size=info.st_size,
                                   st_mtime_ns=info.st_mtime_ns, st_ctime_ns=1)

        with patch.object(project._Folder, 'stat', path_metadata):
            doc = self.files.read('note.txt')
            self.assertEqual(doc.text, 'hello')
            self.assertEqual(doc.version[-2], 1)

    def test_read_rejects_changes_to_either_snapshot(self):
        for target in ('path', 'handle'):
            with self.subTest(target=target):
                info = self.file.stat()
                changed = SimpleNamespace(st_dev=info.st_dev, st_ino=info.st_ino, st_mode=info.st_mode,
                                          st_nlink=info.st_nlink, st_size=info.st_size,
                                          st_mtime_ns=info.st_mtime_ns + 1, st_ctime_ns=info.st_ctime_ns)
                if target == 'path':
                    guard = patch.object(project._Folder, 'stat', side_effect=[info, changed])
                else:
                    real = os.fstat
                    calls = iter([info, changed])

                    def metadata(fd):
                        actual = real(fd)
                        return next(calls, changed) if os.path.samestat(info, actual) else actual

                    guard = patch('os.fstat', metadata)
                with guard, self.assertRaisesRegex(project.ProjectError, 'changed during read'):
                    self.files.read('note.txt')

    def test_saves_preserve_bom_newlines_and_file_mode_without_adding_a_line(self):
        for encoding in ('utf-8', 'utf-8-sig'):
            for newline in ('\n', '\r\n', '\r'):
                with self.subTest(encoding=encoding, newline=newline):
                    self.file.write_bytes(('α' + newline + '🍒').encode(encoding))
                    self.file.chmod(0o750)
                    mode = self.file.stat().st_mode
                    doc = self.files.read('note.txt')
                    self.assertEqual((doc.text, doc.encoding, doc.newline), ('α\n🍒', encoding, newline))
                    saved = self.files.save(doc, doc.text + '!')
                    self.assertEqual(self.file.read_bytes(), ('α' + newline + '🍒!').encode(encoding))
                    self.assertEqual(self.file.stat().st_mode, mode)
                    self.assertEqual(saved, self.files.read('note.txt'))
                    self.files.save(saved, 'end\n')
                    self.assertEqual(self.file.read_bytes(), ('end' + newline).encode(encoding))
                    self.assertEqual(list(self.root.iterdir()), [self.file])

    def test_save_refuses_unsafe_or_oversize_edits_and_read_only_targets(self):
        doc = self.files.read('note.txt')
        for text in ('\x00', '\ud800', 'é' * (project.MAX_BYTES // 2 + 1), 'x\ry', 'secret' + ': example'):
            with self.subTest(size=len(text)), self.assertRaises(project.ProjectError):
                self.files.save(doc, text)
            self.assertEqual(self.file.read_bytes(), b'hello')
        self.file.chmod(0o444)
        try:
            with self.assertRaises(project.ProjectError):
                self.files.save(self.files.read('note.txt'), 'replacement')
            self.assertEqual(self.file.read_bytes(), b'hello')
        finally:
            self.file.chmod(0o644)
        self.files.save(self.files.read('note.txt'), 'a' * project.MAX_BYTES)
        self.assertEqual(self.file.stat().st_size, project.MAX_BYTES)

    def test_same_size_rewrite_restored_mtime_replace_and_delete_all_block_save(self):
        doc = self.files.read('note.txt')
        before = self.file.stat()
        self.file.write_bytes(b'world')
        os.utime(self.file, ns=(before.st_atime_ns, before.st_mtime_ns))
        with self.assertRaisesRegex(project.ProjectError, 'changed'):
            self.files.save(doc, 'mine')
        self.assertEqual(self.file.read_bytes(), b'world')
        doc = self.files.read('note.txt')
        other = self.root / 'other'
        other.write_bytes(b'world')
        other.replace(self.file)
        with self.assertRaisesRegex(project.ProjectError, 'changed'):
            self.files.save(doc, 'mine')
        self.assertEqual(self.file.read_bytes(), b'world')
        self.file.unlink()
        with self.assertRaises(project.ProjectError):
            self.files.save(doc, 'mine')
        self.assertFalse(self.file.exists())

    def test_unchanged_save_checks_disk_without_rewriting(self):
        doc = self.files.read('note.txt')
        self.assertEqual(self.files.save(doc, doc.text), doc)
        self.file.write_bytes(b'external')
        with self.assertRaisesRegex(project.ProjectError, 'changed'):
            self.files.save(doc, doc.text)
        self.assertEqual(self.file.read_bytes(), b'external')

    def test_file_or_parent_swapped_for_a_link_cannot_redirect_save(self):
        child = self.root / 'src'
        child.mkdir()
        target = child / 'note.txt'
        target.write_bytes(b'hello')
        outside = self.home / 'other'
        outside.mkdir()
        external = outside / 'note.txt'
        external.write_bytes(b'outside')
        doc = self.files.read('src/note.txt')
        target.unlink()
        try:
            target.symlink_to(external)
        except OSError as exc:
            self.skipTest(f'Symlink creation unavailable: {exc.errno}')
        with self.assertRaises(project.ProjectError):
            self.files.save(doc, 'mine')
        self.assertTrue(target.is_symlink())
        target.unlink()
        child.rmdir()
        child.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(project.ProjectError):
            self.files.save(doc, 'mine')
        self.assertEqual(external.read_bytes(), b'outside')
        self.assertEqual(list(outside.iterdir()), [external])

    def test_write_failures_keep_original_and_clean_up_temporary_file(self):
        doc = self.files.read('note.txt')
        for operation in ('os.fsync', 'os.replace'):
            with patch(operation, side_effect=OSError('private details')), self.assertRaises(project.ProjectError) as error:
                self.files.save(doc, 'new')
            self.assertNotIn('private details', str(error.exception))
            self.assertEqual(self.file.read_bytes(), b'hello')
            self.assertEqual(list(self.root.iterdir()), [self.file])

    def test_rechecks_immediately_before_replacing(self):
        doc = self.files.read('note.txt')
        with patch('os.fsync', side_effect=lambda _: self.file.write_bytes(b'newer')):
            with self.assertRaisesRegex(project.ProjectError, 'changed'):
                self.files.save(doc, 'unsaved')
        self.assertEqual(self.file.read_bytes(), b'newer')
        self.assertEqual(list(self.root.iterdir()), [self.file])

    @unittest.skipUnless(os.name == 'posix', 'needs unlink of an open file')
    def test_a_substituted_staging_file_is_neither_published_nor_deleted(self):
        doc = self.files.read('note.txt')

        def substitute(_):
            tmp, = set(self.root.iterdir()) - {self.file}
            tmp.unlink()
            tmp.write_bytes(b'not ours')

        with patch('os.fsync', side_effect=substitute), self.assertRaises(project.ProjectError):
            self.files.save(doc, 'mine')
        self.assertEqual(self.file.read_bytes(), b'hello')
        self.assertEqual(sorted(f.read_bytes() for f in self.root.iterdir()), [b'hello', b'not ours'])

    def test_review_has_no_fallback_when_metadata_cannot_be_checked(self):
        doc = self.files.read('note.txt')
        with patch.object(os, 'listxattr', None, create=True), patch('os.replace') as replace:
            with self.assertRaises(project.ProjectError):
                self.files.save(doc, 'review', reviewed=True)
            replace.assert_not_called()
        self.assertEqual(self.file.read_bytes(), b'hello')

    @unittest.skipUnless(project.review_writes_supported(), 'needs descriptor metadata checks')
    def test_review_refuses_extended_attributes_and_inherited_acls(self):
        doc = self.files.read('note.txt')
        for attrs in (['user.test'], ['system.posix_acl_access'], OSError('sensitive details')):
            for existing in (True, False):
                with self.subTest(existing=existing), patch('os.listxattr', side_effect=(
                        [attrs] if existing else [[], attrs])) as check:
                    with self.assertRaises(project.ProjectError) as raised:
                        self.files.save(doc, 'changed', reviewed=True)
                    self.assertNotIn('sensitive details', str(raised.exception))
                    self.assertIsInstance(check.call_args.args[0], int)
                    self.assertEqual(self.file.read_bytes(), b'hello')
                    self.assertEqual(list(self.root.iterdir()), [self.file])

    @unittest.skipUnless(project.review_writes_supported(), 'needs descriptor metadata checks')
    def test_review_verifies_mode_even_if_platform_ignores_chmod(self):
        self.file.chmod(0o750)
        doc = self.files.read('note.txt')
        with patch('os.fchmod'), self.assertRaises(project.ProjectError):
            self.files.save(doc, 'changed', reviewed=True)
        self.assertEqual(self.file.read_bytes(), b'hello')
        self.assertEqual(list(self.root.iterdir()), [self.file])

    @unittest.skipUnless(project.review_writes_supported(), 'needs descriptor metadata checks')
    def test_review_never_publishes_a_same_size_change_to_the_staged_contents(self):
        doc = self.files.read('note.txt')

        def changed(_):
            tmp, = set(self.root.iterdir()) - {self.file}
            tmp.write_bytes(b'different')

        with patch('os.fsync', side_effect=changed), self.assertRaises(project.ProjectError):
            self.files.save(doc, 'suggested', reviewed=True)
        self.assertEqual(self.file.read_bytes(), b'hello')
        self.assertEqual(list(self.root.iterdir()), [self.file])

    def test_reselect_after_root_replacement(self):
        self.root.rename(self.home / 'previous')
        self.root.mkdir()
        self.file.write_bytes(b'other')
        with self.assertRaises(project.ProjectError):
            self.files.listing()
        with self.assertRaises(project.ProjectError):
            self.files.read('note.txt')
        self.assertEqual(project.Project(self.root).read('note.txt').text, 'other')
