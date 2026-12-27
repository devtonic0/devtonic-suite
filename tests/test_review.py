"""Suite's one-shot file protocol, not a live provider, repository or profile."""
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtonic_suite.project import Project, ProjectError, review_writes_supported


class ReviewTests(unittest.TestCase):
    def setUp(self):
        from devtonic_suite import review
        self.review = review
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.root = home / 'work'
        (self.root / 'src').mkdir(parents=True)
        self.path = self.root / 'src/one.txt'
        self.original = 'α\r\nlocal edits'.encode('utf-8-sig')
        self.path.write_bytes(self.original)
        self.other = self.root / 'two.txt'
        self.other.write_bytes(b'unselected data')
        self.project = Project(self.root)
        self.first = self.project.read('src/one.txt')
        self.second = self.project.read('two.txt')
        self.request = review.Request(self.project, 'local', 'test/m', 'improve this', (self.first,))

    def response(self, *edits, answer='Done'):
        return json.dumps({'answer': answer, 'edits': [{'path': path, 'text': text} for path, text in edits]})

    def proposal(self, text='replacement\n'):
        result = self.request.parse(self.response(('src/one.txt', text)))
        self.assertEqual(result.answer, 'Done')
        change, = result.changes
        return change

    def test_exact_review_is_bounded_to_selected_text_without_absolute_paths(self):
        with patch.object(self.project, 'read', wraps=self.project.read) as read:
            self.request.recheck()
            read.assert_called_once_with(Path('src/one.txt'))
        wire = self.request.message
        for text in ('improve this', 'src/one.txt', 'α\nlocal edits'):
            self.assertIn(text, wire)
        for text in (str(self.root), 'unselected data', 'two.txt', '\r', '\ufeff'):
            self.assertNotIn(text, wire)
        for pair in (('', 'demo'), ('bad/id', 'demo'), ('local', 'https://invalid.example'), ('auto', 'm')):
            with self.assertRaises(ProjectError):
                replace(self.request, provider=pair[0], model=pair[1])
        for prompt in ('', '   ', 'x' * 8193, 'never\u202eshow', 'pass' + 'word: fixture'):
            with self.assertRaises(ProjectError):
                replace(self.request, prompt=prompt)

    def test_selection_limits_duplicates_progress_and_private_or_confusing_text(self):
        for docs in ((), (self.first,) * 2, tuple(replace(self.first, path=Path(str(i))) for i in range(5))):
            with self.assertRaises(ProjectError):
                replace(self.request, documents=docs)
        for name in ('devtonic-progress.json', 'DEVTONIC-PROGRESS.JSON', 'src/devtonic-progress.json', '.env', 'credentials.json',
                     'private.key', 'src/../two.txt', 'C:example', 'netrc', 'dotenv.txt'):
            with self.subTest(name=name), self.assertRaises(ProjectError):
                replace(self.request, documents=(replace(self.first, path=Path(name)),))
        for text in ('x' * 32769, 'é' * 20000, '\n' * 1025, 'hidden\u2066', '\u200b',
                     'Basic ' + 'A' * 20, 'access_' + 'token: fixture', 'https://name:demo@invalid.example/',
                     'SECRET_' + 'KEY = fixture', 'AWS_SECRET_' + 'ACCESS_KEY=fixture', 'glpat-' + 'x' * 24,
                     'Authorization: ' + 'Basic fixture', 'DATABASE_' + 'URL=fixture',
                     'eyJ' + 'x' * 16 + '.payload.signature', r'{"pass\u0077ord":"fixture"}'):
            with self.subTest(length=len(text)), self.assertRaises(ProjectError):
                replace(self.request, documents=(replace(self.first, text=text),))

    def test_review_never_reassembles_a_mutated_selection_after_preview(self):
        selection = [self.first]
        request = replace(self.request, documents=selection)
        preview = request.message
        selection.append(self.second)
        self.assertEqual(request.message, preview)
        with self.assertRaises(ProjectError):
            request.parse(self.response(('two.txt', 'not authorized')))

    def test_recheck_denies_same_content_replacement_and_reselected_root(self):
        self.other.write_bytes(self.original)
        self.other.replace(self.path)
        with self.assertRaises(ProjectError):
            self.request.recheck()
        self.root.rename(self.root.parent / 'retired')
        (self.root / 'src').mkdir(parents=True)
        self.path.write_bytes(self.original)
        with self.assertRaises(ProjectError):
            self.request.recheck()

    def test_no_model_path_is_ever_opened_even_for_a_mixed_response(self):
        with patch.object(self.project, 'read') as read, patch.object(self.project, 'save') as save:
            for name in ('../outside', str(self.path), 'two.txt', 'src//one.txt', './src/one.txt',
                         'SRC/ONE.TXT', r'src\one.txt', '.env', 'C:/file', 'src/one.txt'):
                with self.subTest(name=name), self.assertRaises(ProjectError):
                    self.request.parse(self.response(('src/one.txt', 'okay'), (name, 'unexpected')))
                if name != 'src/one.txt':
                    with self.assertRaises(ProjectError):
                        self.request.parse(self.response((name, 'unexpected')))
            request = replace(self.request, documents=(self.first, self.second))
            with self.assertRaises(ProjectError):
                request.parse(self.response(('two.txt', 'okay'), ('two.txt', 'second')))
            with self.assertRaises(ProjectError):
                request.parse(self.response(('src/one.txt', 'okay'), ('../outside', 'not allowed')))
            read.assert_not_called()
            save.assert_not_called()
        self.assertEqual(self.other.read_bytes(), b'unselected data')

    def test_malformed_commands_binary_credentials_and_ambiguous_output_fail_closed(self):
        valid = self.response(('src/one.txt', 'fine'))
        bad = [valid + ' prose', '```json\n' + valid + '\n```', '{}', '[]', 'null',
               '{"answer":"ok","edits":[],"edits":[]}', '{"answer":"ok","edits":{},"command":"any"}',
               '{"answer":true,"edits":[]}', '{"answer":"ok","edits":[{"text":"x","path":"src/one.txt",'
               '"path":"src/one.txt"}]}', '{"answer":"ok","edits":[null]}', '[' * 3000,
               ' ' * 300000 + valid, self.response(answer='api_' + 'key: fixture')]
        for text in ('line\rend', 'x\x00', '\ud800', 'spoof\u202e', '\ufeffhidden', '%PDF-data',
                     'pass' + 'word=fixture', 'x' * 32769, None, 2, {}):
            bad.append(self.response(('src/one.txt', text)))
        for raw in bad:
            with self.subTest(length=len(raw)), self.assertRaises(ProjectError) as error:
                self.request.parse(raw)
            self.assertNotIn('fixture', str(error.exception))
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_no_change_answer_and_multiple_proposals_are_only_previews(self):
        self.assertFalse(self.request.parse(self.response()).changes)
        request = replace(self.request, documents=(self.first, self.second))
        self.assertIn('unselected data', request.message)
        result = request.parse(self.response(('two.txt', ''), ('src/one.txt', 'α\nnew\n')))
        self.assertEqual([p.before for p in result.changes], [self.second, self.first])
        self.assertIn('-unselected data', result.changes[0].diff)
        self.assertIn('--- a/src/one.txt\n+++ b/src/one.txt', result.changes[1].diff)
        self.assertIn('-local edits\n\\ No newline at end of file\n+new\n', result.changes[1].diff)
        self.assertFalse(self.request.parse(self.response(('src/one.txt', self.first.text))).changes)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.other.read_bytes(), b'unselected data')

    def test_link_to_outside_and_hard_link_cannot_be_sent_or_replaced(self):
        outside = self.root.parent / 'outside'
        outside.write_bytes(b'outside')
        proposal = self.proposal()
        self.path.unlink()
        try:
            self.path.symlink_to(outside)
        except OSError as exc:
            self.skipTest(f'Symlink creation unavailable: {exc.errno}')
        for kind in ('link', 'hard link', 'directory link'):
            with self.subTest(kind=kind):
                with self.assertRaises(ProjectError):
                    self.request.recheck()
                with self.assertRaises(ProjectError):
                    proposal.apply(1)
                self.assertEqual(outside.read_bytes(), b'outside')
                if kind == 'link':
                    self.path.unlink()
                    os.link(outside, self.path)
                elif kind == 'hard link':
                    self.path.unlink()
                    self.path.parent.rmdir()
                    outside.rename(self.root.parent / self.path.name)
                    self.path.parent.symlink_to(self.root.parent, target_is_directory=True)
                    outside = self.root.parent / self.path.name

    @unittest.skipUnless(review_writes_supported(), 'review writes need POSIX metadata support')
    def test_verified_diff_is_from_dirty_baseline_not_later_working_tree(self):
        before = self.path.stat()
        proposal = self.proposal('α\naccepted\n')
        receipt = proposal.apply(7)
        self.assertEqual(receipt.turn, 7)
        self.assertEqual(receipt.saved, self.project.read(self.first.path))
        self.assertEqual(self.path.read_bytes(), 'α\r\naccepted\r\n'.encode('utf-8-sig'))
        self.assertEqual(before.st_mode, self.path.stat().st_mode)
        self.assertIn('-local edits', receipt.diff)
        self.assertIn('+accepted', receipt.diff)
        self.assertIn('No changes', receipt.compare())
        self.path.write_bytes(b'changed later\n')
        now = receipt.compare()
        self.assertIn('-accepted', now)
        self.assertIn('+changed later', now)
        self.assertIn('CRLF', now)
        self.assertNotIn('changed later', receipt.diff)
        with self.assertRaises(ProjectError):
            proposal.apply(7)
        self.assertEqual(self.path.read_bytes(), b'changed later\n')
        self.path.write_bytes(b'Bearer ' + b'fixture')
        with self.assertRaises(ProjectError):
            receipt.compare()
        self.path.unlink()
        with self.assertRaises(ProjectError):
            receipt.compare()
        self.assertEqual(receipt.diff, proposal.diff)

    @unittest.skipUnless(review_writes_supported(), 'review writes need POSIX metadata support')
    def test_unverified_or_external_writes_are_not_receipts(self):
        proposal = self.proposal()
        with patch.object(self.project, 'save', return_value=self.first), self.assertRaises(ProjectError):
            proposal.apply(1)
        with patch.object(self.project, 'save', return_value=replace(self.first, text=proposal.text)), \
                self.assertRaises(ProjectError):
            proposal.apply(1)
        with patch('os.fsync', side_effect=lambda _fd: self.path.write_bytes(b'edited during save')):
            with self.assertRaises(ProjectError):
                proposal.apply(1)
        self.assertEqual(self.path.read_bytes(), b'edited during save')
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
