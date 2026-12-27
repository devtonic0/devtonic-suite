"""Project backlog files, distinct from the chat turn and its prompt queue."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtonic_suite.progress import Item, load_progress, visible_indices
from devtonic_suite.project import Project, ProjectError


class ProgressTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.root = home / 'work'
        self.root.mkdir()
        self.path = self.root / 'devtonic-progress.json'
        self.project = Project(self.root)

    def test_stable_views_map_duplicate_titles_to_original_positions(self):
        items = [Item('one', True), Item('two'), Item('two', True), Item('four')]
        original = items.copy()
        self.assertEqual(visible_indices(items, 'Unfinished first', False), [1, 3, 0, 2])
        self.assertEqual(visible_indices(items, 'Completed first', False), [0, 2, 1, 3])
        self.assertEqual(visible_indices(items, 'Completed first', True), [1, 3])
        self.assertEqual(visible_indices(items, 'Original order', False), [0, 1, 2, 3])
        self.assertEqual(items, original)
        self.assertFalse(self.path.exists())

    def test_only_explicit_save_creates_the_backlog_and_clean_save_does_not_rewrite(self):
        original = load_progress(self.project)
        self.assertEqual(original.items, ())
        items = (Item('Review π'), Item('Same', True), Item('Same'))
        self.assertFalse(list(self.root.iterdir()))
        saved = original.save(self.project, items)
        self.assertEqual(set(self.root.iterdir()), {self.path})
        self.assertEqual(load_progress(self.project).items, items)
        self.assertEqual(saved, load_progress(self.project))
        self.assertEqual(saved.save(self.project, items), saved)
        if os.name == 'posix':
            self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        updated = saved.save(self.project, items[1:])
        self.assertEqual(updated.items, items[1:])
        self.assertEqual(json.loads(self.path.read_bytes()), {'version': 1, 'items': [
            {'title': 'Same', 'done': True}, {'title': 'Same', 'done': False}]})

    def test_external_creation_even_while_syncing_never_overwrites(self):
        original = load_progress(self.project)
        with patch('os.fsync', side_effect=lambda _: self.path.write_bytes(b'other writer')):
            with self.assertRaisesRegex(ProjectError, 'changed'):
                original.save(self.project, (Item('new'),))
        self.assertEqual(self.path.read_bytes(), b'other writer')
        self.assertEqual(list(self.root.iterdir()), [self.path])
        with self.assertRaisesRegex(ProjectError, 'changed'):
            original.save(self.project, (Item('retry'),))
        self.assertEqual(self.path.read_bytes(), b'other writer')

    def test_same_size_edit_delete_and_replacement_block_save_and_keep_newer_data(self):
        saved = load_progress(self.project).save(self.project, (Item('one'),))
        old = self.path.stat()
        other = self.path.read_bytes().replace(b'"one"', b'"two"')
        self.path.write_bytes(other)
        os.utime(self.path, ns=(old.st_atime_ns, old.st_mtime_ns))
        with self.assertRaisesRegex(ProjectError, 'changed'):
            saved.save(self.project, (Item('edit'),))
        self.assertEqual(self.path.read_bytes(), other)
        self.path.unlink()
        with self.assertRaisesRegex(ProjectError, 'changed'):
            saved.save(self.project, ())
        self.assertFalse(self.path.exists())
        self.path.write_bytes(other)
        with self.assertRaisesRegex(ProjectError, 'changed'):
            saved.save(self.project, saved.items)

    def test_replaced_root_or_failed_publish_never_creates_an_unguarded_file(self):
        original = load_progress(self.project)
        for operation in ('os.fsync', 'os.link'):
            with patch(operation, side_effect=OSError('private path')):
                with self.assertRaises(ProjectError) as error:
                    original.save(self.project, (Item('new'),))
                self.assertNotIn('private path', str(error.exception))
                self.assertFalse(list(self.root.iterdir()))
        self.root.rename(self.root.with_name('retired'))
        self.root.mkdir()
        with self.assertRaises(ProjectError):
            original.save(self.project, (Item('new'),))
        self.assertFalse(list(self.root.iterdir()))

    def test_link_is_never_followed_or_replaced(self):
        original = load_progress(self.project)
        other = self.root.parent / 'other'
        other.write_bytes(b'{"version":1,"items":[]}')
        try:
            self.path.symlink_to(other)
        except OSError:
            self.skipTest('cannot create symlink')
        with self.assertRaises(ProjectError):
            load_progress(self.project)
        with self.assertRaises(ProjectError):
            original.save(self.project, (Item('no'),))
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(other.read_bytes(), b'{"version":1,"items":[]}')

    def test_malformed_or_unrecognized_content_is_not_a_new_empty_project(self):
        for raw in (b'not json', b'[]', b'{"version":true,"items":[]}', b'{"version":2,"items":[]}',
                    b'{"version":1,"other":1,"items":[]}', b'{"version":1,"items":[],"items":[]}',
                    b'{"version":1,"items":[{"title":"ok","done":1}]}',
                    b'{"version":1,"items":[{"title":"bad\\nline","done":false}]}',
                    b'{"version":1,"items":[{"title":"\\u0074oken: example","done":true}]}',
                    b'[' * 2000 + b']' * 2000, b' ' * 262145):
            self.path.write_bytes(raw)
            with self.assertRaises(ProjectError):
                load_progress(self.project)
            self.assertEqual(self.path.read_bytes(), raw)

    def test_reject_invalid_private_and_unbounded_items(self):
        for title in ('', '   ', 'a\nb', 'a\x00b', '\u202ebad', 'x' * 241, 'Bearer example'):
            with self.assertRaises(ProjectError):
                Item(title)
        with self.assertRaises(ProjectError):
            load_progress(self.project).save(self.project, (Item('x'),) * 1001)
        with self.assertRaises(ProjectError):
            load_progress(self.project).save(self.project, (Item('π' * 230),) * 900)
        self.assertFalse(list(self.root.iterdir()))
