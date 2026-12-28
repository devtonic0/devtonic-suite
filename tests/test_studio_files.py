"""Studio file requests against disposable, guarded projects only."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtonic_suite.project import MAX_BYTES, Project, ProjectError
from devtonic_suite.studio_files import FilesController


class StudioFilesTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.root = home / 'work'
        (self.root / 'src').mkdir(parents=True)
        self.note = self.root / 'src' / 'note.txt'
        self.note.write_bytes('first\r\nα .* here'.encode('utf-8-sig'))
        (self.root / 'other.txt').write_bytes(b'other')
        with patch('os.getenv', return_value=None):
            self.project = Project(self.root)
        self.files = FilesController(self.project)

    def request(self, name, **args):
        reply = self.files.handle('files.' + name, args)
        self.assertEqual(json.loads(json.dumps(reply, allow_nan=False)), reply)
        self.assertNotIn(str(self.root), repr(reply))
        return reply

    def search(self, seq=1, query='.*', names=False):
        return self.request('search', seq=seq, query=query, names=names)

    def test_listing_is_shallow_relative_filtered_and_bounded(self):
        (self.root / '.hidden').mkdir()
        (self.root / 'src' / '.hidden').write_bytes(b'hidden')
        self.assertIsNone(self.files.document)
        with patch.object(self.project, 'read') as read:
            self.assertEqual(self.request('list', path=''), {'entries': [
                {'path': 'src', 'name': 'src', 'folder': True},
                {'path': 'other.txt', 'name': 'other.txt', 'folder': False},
            ], 'limited': False})
            self.assertEqual(self.request('list', path='src'), {'entries': [
                {'path': 'src/note.txt', 'name': 'note.txt', 'folder': False},
            ], 'limited': False})
            with patch('devtonic_suite.project.MAX_ENTRIES', 1):
                self.assertTrue(self.request('list', path='')['limited'])
            read.assert_not_called()
        self.assertIsNone(self.files.document)

    def test_explicit_save_uses_the_open_snapshot_and_preserves_format(self):
        opened = self.request('open', path='src/note.txt')
        self.assertEqual(opened['path'], 'src/note.txt')
        self.assertEqual(opened['text'], 'first\nα .* here')
        self.assertEqual((opened['encoding'], opened['newline']), ('utf-8-sig', '\r\n'))
        self.assertIsNone(opened['line'])
        self.assertIsInstance(opened['revision'], str)
        self.assertTrue(opened['revision'])
        self.assertEqual(self.files.document, self.project.read('src/note.txt'))
        self.assertEqual(self.files.revision, opened['revision'])
        with patch.object(self.project, 'save', wraps=self.project.save) as save:
            before = self.files.document
            saved = self.request('save', path=opened['path'], revision=opened['revision'], text='first\nβ')
            save.assert_called_once_with(before, 'first\nβ')
        self.assertEqual(saved['path'], opened['path'])
        self.assertNotEqual(saved['revision'], opened['revision'])
        self.assertEqual(self.files.revision, saved['revision'])
        self.assertEqual(self.files.document, self.project.read('src/note.txt'))
        self.assertEqual(self.note.read_bytes(), 'first\r\nβ'.encode('utf-8-sig'))
        with self.assertRaises(ProjectError):
            self.request('save', path=opened['path'], revision=opened['revision'], text='stale')
        self.request('save', path=saved['path'], revision=saved['revision'], text='')
        self.assertEqual(self.note.read_bytes(), ''.encode('utf-8-sig'))

    def test_save_rejects_reopened_swapped_and_foreign_document_handles(self):
        path = 'src/note.txt'
        foreign = FilesController(self.project).handle('files.open', {'path': path})
        with self.assertRaises(ProjectError):
            self.request('save', path=path, revision=foreign['revision'], text='no file')
        first = self.request('open', path=path)
        other = self.request('open', path='other.txt')
        current = self.request('open', path=path)
        with patch.object(self.project, 'save') as save:
            for wrong in (first, other, foreign):
                with self.assertRaises(ProjectError):
                    self.request('save', path=path, revision=wrong['revision'], text='stale')
            for wrong in ('other.txt', 'src/./note.txt', 'SRC/note.txt', '', None):
                with self.assertRaises(ProjectError):
                    self.request('save', path=wrong, revision=current['revision'], text='mismatch')
            save.assert_not_called()
        self.assertEqual(self.files.revision, current['revision'])

    def test_conflict_and_failed_reload_preserve_the_buffer_until_explicit_reopen(self):
        opened = self.request('open', path='src/note.txt')
        before = self.files.document
        self.note.write_bytes(b'new on disk')
        for _ in range(2):
            with self.assertRaisesRegex(ProjectError, 'changed'):
                self.request('save', path=opened['path'], revision=opened['revision'], text='mine')
            self.assertEqual(self.note.read_bytes(), b'new on disk')
        self.note.write_bytes(b'\x00')
        with self.assertRaises(ProjectError):
            self.request('open', path=opened['path'])
        self.assertIs(self.files.document, before)
        self.assertEqual(self.files.revision, opened['revision'])
        self.note.write_bytes(b'updated')
        reloaded = self.request('open', path=opened['path'])
        self.assertEqual(reloaded['text'], 'updated')
        self.assertNotEqual(reloaded['revision'], opened['revision'])

    def test_malformed_commands_and_edits_do_not_reach_disk(self):
        for name, args in ((None, {}), ([], {}), ('open', {}), ('files.delete', {}),
                           ('files.list', None), ('files.open', []), ('files.save', 'bad'),
                           ('files.list', {}), ('files.open', {'path': ''}),
                           ('files.open', {'path': 'other.txt', 'line': 4})):
            with self.subTest(name=name), self.assertRaises(ProjectError):
                self.files.handle(name, args)
        with self.assertRaises(ProjectError):
            FilesController(None).handle('files.list', {'path': ''})
        for path in (None, False, 1, {}, [], str(self.note), '.hidden', '.', '..', '../other.txt',
                     'src/./note.txt', './src', 'src/', 'src//note.txt', r'src\note.txt',
                     'C:relative', 'bad\0name', '\ud800', 'a' * 100000):
            for action in ('open', 'list'):
                with self.subTest(action=action), self.assertRaises(ProjectError):
                    self.request(action, path=path)
        opened = self.request('open', path='src/note.txt')
        args = {'path': opened['path'], 'revision': opened['revision'], 'text': 'edit'}
        for invalid in ({'revision': None}, {'revision': []}, {'text': None}, {'text': 1},
                        {'text': []}, {'text': '\ud800'}, {'text': '\r'}, {'text': '\0'},
                        {'text': 'x' * (MAX_BYTES + 1)}, {'force': True}, {'reviewed': True}):
            with self.assertRaises(ProjectError):
                self.files.handle('files.save', args | invalid)
        self.assertEqual(self.files.document, self.project.read(opened['path']))
        self.assertEqual(self.files.revision, opened['revision'])

    def test_text_search_and_quick_open_reopen_guarded_files_not_previews(self):
        (self.root / 'src' / 'note.bin').write_bytes(b'.*\x00')
        result = self.search()
        self.assertEqual(result['hits'], [{'path': 'src/note.txt', 'line': 2, 'preview': 'α .* here'}])
        self.assertTrue(result['skipped'])
        self.assertFalse(result['limit'])
        self.assertIsNone(self.files.document)
        hit = self.request('open', search=result['search'], index=0)
        self.assertEqual((hit['path'], hit['line'], hit['text']), ('src/note.txt', 2, 'first\nα .* here'))
        with patch('devtonic_suite.search.MAX_RESULTS', 1):
            quick = self.search(2, 'SRC/Not', names=True)
        self.assertTrue(quick['limit'])
        self.assertEqual(quick['hits'], [{'path': 'src/note.txt', 'line': None, 'preview': ''}])
        self.note.write_bytes(b'latest')
        reopened = self.request('open', search=quick['search'], index=0)
        self.assertEqual(reopened['text'], 'latest')
        self.note.write_bytes(b'\x00')
        with self.assertRaises(ProjectError):
            self.request('open', search=quick['search'], index=0)
        self.assertEqual(self.files.document.text, 'latest')

    def test_changed_or_forged_hit_never_replaces_the_current_document(self):
        opened = self.request('open', path='other.txt')
        result = self.search()
        args = {'search': result['search'], 'index': 0}
        with patch.object(self.project, 'read') as read:
            for invalid in ({'index': -1}, {'index': 1}, {'index': False}, {'index': '0'},
                            {'index': None}, {'path': 'other.txt'}, {'line': 1}, {'search': []},
                            {'search': None}, {'search': 'expired'}):
                with self.assertRaises(ProjectError):
                    self.files.handle('files.open', args | invalid)
            read.assert_not_called()
        self.note.write_bytes(b'.* moved\nno longer here')
        with self.assertRaisesRegex(ProjectError, 'changed'):
            self.files.handle('files.open', args)
        self.assertEqual(self.files.revision, opened['revision'])
        self.assertEqual(self.files.document.text, 'other')

    def test_out_of_order_duplicate_and_failed_search_requests(self):
        old = self.search(2)
        current = self.search(4)
        with self.assertRaises(ProjectError):
            self.request('open', search=old['search'], index=0)
        with patch.object(self.project, 'listing') as listing:
            for invalid in (1, 3, 4, True, [], '5', 2**53):
                with self.assertRaises(ProjectError):
                    self.search(invalid)
            listing.assert_not_called()
        self.request('open', search=current['search'], index=0)
        with patch.object(self.project, 'listing') as listing:
            for seq, invalid in enumerate((None, [], {}, 0, '  ', 'a\nb', 'x' * 257, '\ud800'), 5):
                with self.assertRaises(ProjectError):
                    self.search(seq, invalid)
            for seq, names in enumerate((0, 1, 'false', None), 20):
                with self.assertRaises(ProjectError):
                    self.search(seq, names=names)
            listing.assert_not_called()
        with self.assertRaises(ProjectError):
            self.request('open', search=current['search'], index=0)

    def test_superseded_search_and_hit_completions_do_not_publish(self):
        # Start another search during a read, just before the older request returns.
        old = self.search()
        newer = []
        read = self.project.read

        def supersede(path):
            with patch.object(self.project, 'read', read):
                newer.append(self.search(3, 'other'))
            return read(path)

        with patch.object(self.project, 'read', supersede), self.assertRaises(ProjectError):
            self.request('open', search=old['search'], index=0)
        self.assertIsNone(self.files.document)
        self.request('open', search=newer[-1]['search'], index=0)
        self.assertEqual(self.files.document.text, 'other')
        listing = self.project.listing

        def slow_listing(path):
            with patch.object(self.project, 'listing', listing):
                newer.append(self.search(5))
            return listing(path)

        with patch.object(self.project, 'listing', slow_listing), self.assertRaises(ProjectError):
            self.search(4, 'other')
        self.request('open', search=newer[-1]['search'], index=0)
        self.assertEqual(self.files.document.path, Path('src/note.txt'))
