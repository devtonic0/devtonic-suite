"""File review bridge with disposable editor snapshots and an injected Workspace."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from devtonic_suite.project import Project, ProjectError, review_writes_supported
from devtonic_suite.review import MAX_HISTORY, Request
from devtonic_suite.studio import Studio
from devtonic_suite.studio_chat import ChatController
from devtonic_suite.studio_files import FilesController
from devtonic_suite.studio_review import ReviewController
from devtonic_suite.workspace import Workspace


class Chat:
    def __init__(self, project, factory, active=1):
        self.project = project
        self.workspace = Workspace(factory)
        self.provider, self.model = 'local', 'demo/model'
        self.active, self.turn = active, 0

    @property
    def blocked(self):
        return self.workspace.busy or bool(self.workspace.pending)

    def send_review(self, request):
        self.workspace.send_review(request)
        self.turn += 1


class StudioReviewTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.enterContext(patch('devtonic_suite.project.os.getenv', return_value=str(home / 'runtime')))
        self.root = home / 'project'
        (self.root / 'src').mkdir(parents=True)
        self.first = 'src/first.txt'
        self.second = 'second.txt'
        self.original = 'one α\r\nlast'.encode('utf-8-sig')
        (self.root / self.first).write_bytes(self.original)
        (self.root / self.second).write_bytes(b'two\n')
        self.project = Project(self.root)
        self.files = FilesController(self.project)
        self.files.handle('files.open', {'path': self.first})
        self.agent = Mock()
        self.factory = Mock(return_value=self.agent)
        self.chat = Chat(self.project, self.factory)
        self.panel = ReviewController()
        self.draft = '  review this\n'

    def state(self):
        return json.loads(json.dumps(self.panel.state(self.chat)))

    def act(self, name, **args):
        args.setdefault('version', self.state()['version'])
        self.panel.handle('review.' + name, args, self.chat, self.files)

    def add(self, path):
        opened = self.files.handle('files.open', {'path': path})
        self.act('add', path=path, revision=opened['revision'], dirty=False)

    def preview(self, *paths):
        for path in paths or (self.first,):
            self.add(path)
        self.act('preview', draft=self.draft, dirty=False)
        return self.state()['preview']

    def send(self, **overrides):
        self.act('send', **{'draft': self.draft, 'dirty': False, 'confirmed': True, **overrides})

    def finish(self, expected='review', *, deliver=True):
        for _ in range(400):
            result = self.chat.workspace.receive()
            if result is not None:
                kind, value = result
                self.assertEqual(kind, expected)
                if kind == 'review' and deliver:
                    self.panel.receive(self.chat, self.chat.turn, value)
                return value
            time.sleep(.01)
        self.fail('Review thread timed out')

    def propose(self, *edits):
        self.agent.ask.return_value = json.dumps({'answer': 'Check these lines.', 'edits': [
            {'path': path, 'text': text} for path, text in edits]})
        self.preview(*(path for path, _ in edits))
        self.send()
        return self.finish()

    def test_only_the_explicit_saved_selection_is_previewed_and_sent_once(self):
        self.add(self.first)
        self.add(self.second)
        self.act('remove', path=self.second)
        self.assertFalse(self.state()['locked'])  # Code must be able to open the next file.
        self.assertEqual([item['path'] for item in self.state()['files']], [self.first])
        self.assertNotIn('one α', str(self.state()))
        self.act('preview', draft=self.draft, dirty=False)
        state = self.state()
        self.assertTrue(state['locked'])
        req = Request(self.project, 'local', 'demo/model', self.draft, (self.project.read(self.first),))
        self.assertEqual(state['preview'], {'message': req.message, 'draft': self.draft,
                                            'provider': 'local', 'model': 'demo/model'})
        self.assertNotIn('second.txt', req.message)
        self.assertNotIn(str(self.root), str(state))
        self.factory.assert_not_called()
        self.agent.ask.return_value = '{"answer":"No edits", "edits":[]}'
        self.send()
        self.assertTrue(self.state()['running'] and self.state()['locked'])
        self.assertFalse(self.state()['preview'] or self.state()['files'])
        with self.assertRaises(ProjectError):
            self.send(version=state['version'])
        self.finish()
        self.agent.ask.assert_called_once_with(req.message)
        self.agent.close.assert_called_once_with()
        self.assertFalse(self.chat.workspace.can_retry or self.state()['locked'])
        self.assertEqual(self.state()['reply'], {'turn': 1, 'answer': 'No edits'})
        with self.assertRaises(ProjectError):
            self.send()

    def test_studio_can_open_multiple_files_and_locks_only_from_preview_through_decisions(self):
        with patch('devtonic_suite.studio_chat.route_defaults', return_value=('local', 'demo')):
            studio = Studio(ChatController(self.factory))
        self.addCleanup(studio.chat.close)
        studio.choose(self.root)
        chat_id = studio.chat.active

        def dispatch(name, **args):
            if name.startswith('review.'):
                args['version'] = studio.state()['review']['version']
            return studio.handle(studio.epoch, name, args)

        for path in (self.first, self.second):
            opened = dispatch('files.open', path=path)
            dispatch('review.add', path=path, revision=opened['revision'], dirty=False)
        dispatch('review.preview', draft=self.draft, dirty=False)
        with self.assertRaises(ProjectError):
            dispatch('chat.new', id=chat_id)
        self.agent.ask.return_value = '{"answer":"Suggestion", "edits":[{"path":"second.txt", "text":"other"}]}'
        dispatch('review.send', draft=self.draft, confirmed=True, dirty=False)
        for _ in range(400):
            studio.tick()
            if not studio.chat.blocked:
                break
            time.sleep(.01)
        self.assertTrue(studio.state()['review']['locked'])
        self.assertNotIn('one α', str(studio.state()['chat']))
        with self.assertRaises(ProjectError):
            dispatch('chat.new', id=chat_id)
        dispatch('review.show', path=self.second)
        dispatch('review.reject', path=self.second)
        dispatch('chat.new', id=chat_id)
        self.assertIsNone(studio.state()['review']['reply'])
        dispatch('chat.select', id=studio.chat.active, target=chat_id)
        self.assertEqual(studio.state()['review']['reply']['answer'], 'Suggestion')
        self.assertFalse(studio.state()['review']['locked'])

    def test_do_not_read_a_renderer_path_or_select_a_dirty_stale_or_missing_document(self):
        stale = self.files.revision
        self.files.handle('files.open', {'path': self.first})
        args = {'path': self.first, 'revision': self.files.revision, 'dirty': False}
        with patch.object(self.project, 'read', side_effect=AssertionError):
            for bad in ({'path': '../outside'}, {'path': self.second}, {'path': [self.first]},
                        {'revision': stale}, {'revision': True}, {'dirty': True}, {'dirty': 0}, {'text': 'replace'}):
                with self.subTest(bad=bad), self.assertRaises(ProjectError):
                    self.act('add', **{**args, **bad})
            with self.assertRaises(ProjectError):
                self.panel.handle('review.add', {**args, 'version': self.state()['version']}, self.chat, None)
        (self.root / self.first).write_bytes(b'not the open revision')
        with self.assertRaises(ProjectError):
            self.act('add', **args)
        self.assertFalse(self.state()['files'] or self.state()['locked'])
        self.chat.project = None
        with self.assertRaises(ProjectError):
            self.act('add', **args)
        self.factory.assert_not_called()

    def test_selection_limits_and_every_edit_attempt_retires_consent(self):
        self.preview()
        old = self.state()['version']
        self.act('edit')
        self.assertFalse(self.state()['locked'] or self.state()['preview'])
        self.assertEqual([d['path'] for d in self.state()['files']], [self.first])
        self.act('preview', draft=self.draft, dirty=False)
        with self.assertRaises(ProjectError):
            self.add(self.first)
        self.assertIsNone(self.state()['preview'])
        self.act('preview', draft=self.draft, dirty=False)
        with self.assertRaises(ProjectError):
            self.send(version=old)
        for index in range(4):
            path = f'file{index}.txt'
            (self.root / path).write_bytes(b'file text')
            if index == 3:
                with self.assertRaises(ProjectError):
                    self.add(path)
            else:
                self.add(path)
        self.assertIsNone(self.state()['preview'])
        self.assertEqual(len(self.state()['files']), 4)
        self.act('cancel')
        self.assertFalse(self.state()['files'] or self.state()['locked'])
        self.factory.assert_not_called()

    def test_preview_and_send_recheck_all_snapshots_including_same_text_replacement(self):
        def replace():
            other = self.root / 'swap.txt'
            other.write_bytes(self.original)
            other.replace(self.root / self.first)

        self.add(self.first)
        self.add(self.second)
        replace()
        with self.assertRaises(ProjectError):
            self.act('preview', draft=self.draft, dirty=False)
        self.assertFalse(self.state()['preview'] or self.state()['files'])
        self.preview(self.first, self.second)
        replace()
        with self.assertRaises(ProjectError):
            self.send()
        self.assertFalse(self.state()['preview'] or self.state()['files'])
        self.factory.assert_not_called()

    def test_consent_cannot_survive_changed_draft_recipient_session_or_dirty_code(self):
        for changed in ({'confirmed': 1}, {'confirmed': False}, {'dirty': True}, {'dirty': None},
                        {'draft': self.draft.strip()}, {'draft': {}}, {'provider': 'other'}):
            self.preview()
            with self.subTest(changed=changed), self.assertRaises(ProjectError):
                self.send(**changed)
            self.assertFalse(self.state()['preview'])
            self.act('cancel')
        for key in ('provider', 'model', 'active', 'turn', 'project'):
            self.preview()
            previous = getattr(self.chat, key)
            setattr(self.chat, key, {'active': 2, 'turn': 3, 'project': Project(self.root)}.get(key, 'changed'))
            with self.subTest(key=key), self.assertRaises(ProjectError):
                self.send()
            self.assertFalse(self.state()['locked'])
            setattr(self.chat, key, previous)
        self.factory.assert_not_called()

    def test_bad_envelopes_untrusted_text_and_queue_never_authorize_a_request(self):
        for name, args in [('review.send', None), ('review.add', []), ('review.open', {}),
                           ('review.cancel', {'version': True}), ([], {}), ('review.cancel', {'version': 1.0})]:
            with self.subTest(name=name), self.assertRaises(ProjectError):
                self.panel.handle(name, args, self.chat, self.files)
        self.chat.workspace.busy = True
        self.chat.workspace.enqueue('plain prompt')
        self.chat.workspace.busy = False
        with self.assertRaises(ProjectError):
            self.add(self.first)
        self.chat.workspace.remove(0)
        self.add(self.first)
        for draft in (True, {}, '  ', '\ud800', 'hidden\u202e', 'x' * 8193):
            with self.assertRaises(ProjectError):
                self.act('preview', draft=draft, dirty=False)
        self.assertIsNone(self.state()['preview'])
        self.act('cancel')
        self.chat.provider = 'auto'
        with self.assertRaises(ProjectError):
            self.preview()
        self.factory.assert_not_called()

    def test_closing_review_retires_pending_consent_or_decisions_for_that_chat_only(self):
        self.preview()
        version = self.state()['version']
        for args in ({'id': True}, {'id': 2}, {'id': 1, 'path': self.first}, None):
            with self.assertRaises(ProjectError):
                self.panel.handle('review.close', args, self.chat, self.files)
        self.assertTrue(self.state()['locked'])
        self.panel.handle('review.close', {'id': self.chat.active}, self.chat, self.files)
        with self.assertRaises(ProjectError):
            self.send(version=version)
        self.factory.assert_not_called()
        self.propose((self.first, 'suggestion'))
        self.act('show', path=self.first)
        with patch.object(self.chat.workspace, 'stop') as stop:
            self.panel.handle('review.close', {'id': self.chat.active}, self.chat, self.files)
            stop.assert_not_called()
        self.assertFalse(self.state()['locked'] or self.state()['view'] or self.state()['changes'])
        self.assertEqual(self.state()['reply']['answer'], 'Check these lines.')
        self.assertEqual((self.root / self.first).read_bytes(), self.original)

    def test_only_a_matching_completion_may_publish_suggestions(self):
        self.agent.ask.return_value = '{"answer":"late", "edits":[]}'
        self.preview()
        self.send()
        reply = self.finish(deliver=False)
        self.panel.receive(self.chat, self.chat.turn + 1, reply)
        self.assertFalse(self.state()['reply'] or self.state()['locked'])
        self.preview()
        self.send()
        self.finish(deliver=False)
        foreign = Request(self.project, 'local', 'demo/model', self.draft, (self.project.read(self.second),))
        reply = foreign.parse('{"answer":"other", "edits":[{"path":"second.txt", "text":"changed"}]}')
        self.panel.receive(self.chat, self.chat.turn, reply)
        self.assertFalse(self.state()['changes'] or self.state()['reply'] or self.state()['locked'])

    def test_stop_and_bad_model_output_release_lock_without_receipts_or_late_proposals(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def wait(_):
            entered.set()
            release.wait(4)
            return '{"answer":"late", "edits":[]}'

        self.agent.ask.side_effect = wait
        self.preview()
        self.send()
        self.assertTrue(entered.wait(2))
        self.act('cancel')
        self.agent.cancel.assert_called_once_with()
        self.assertTrue(self.state()['locked'] and self.state()['stopping'])
        release.set()
        self.finish('stopped')
        self.assertFalse(self.state()['locked'])
        self.agent.ask.side_effect = None
        self.agent.ask.return_value = '{"answer":"untrusted", "edits":[{"path":"second.txt", "text":"overwrite"}]}'
        self.preview()
        self.send()
        self.finish('error')
        state = self.state()
        self.assertFalse(state['locked'] or state['changes'] or state['reply'] or state['history'])
        self.assertNotIn('untrusted', str(state))
        self.assertEqual((self.root / self.second).read_bytes(), b'two\n')

    def test_decisions_require_one_shown_diff_and_reject_cannot_drift_to_another_file(self):
        reply = self.propose((self.first, 'proposed\n'), (self.second, 'another'))
        self.assertEqual(len(self.state()['changes']), 2)
        self.assertTrue(self.state()['locked'])
        with self.assertRaises(ProjectError):
            self.act('accept', path=self.first, dirty=False)
        self.act('show', path=self.first)
        shown = self.state()
        self.assertEqual(shown['view']['diff'], reply.changes[0].diff)
        self.assertIn('\\ No newline', shown['view']['diff'])
        self.act('show', path=self.second)
        for bad in ({'version': shown['version']}, {'path': self.first}, {'path': '../outside'},
                    {'text': 'unapproved'}, {'dirty': True}, {'dirty': 0}):
            with self.subTest(bad=bad), self.assertRaises(ProjectError):
                self.act('accept', **{'path': self.second, 'dirty': False, **bad})
        self.act('reject', path=self.second)
        self.assertEqual([c['path'] for c in self.state()['changes']], [self.first])
        self.assertIsNone(self.state()['view'])
        self.act('cancel')
        self.panel.receive(self.chat, self.chat.turn, reply)
        self.assertFalse(self.state()['changes'] or self.state()['locked'] or self.state()['history'])
        self.assertEqual((self.root / self.first).read_bytes(), self.original)
        self.assertEqual((self.root / self.second).read_bytes(), b'two\n')

    def test_no_write_when_platform_or_route_changes(self):
        self.propose((self.first, 'new text'))
        self.act('show', path=self.first)
        with patch('devtonic_suite.studio_review.review_writes_supported', return_value=False):
            self.assertFalse(self.state()['writable'])
            with self.assertRaises(ProjectError):
                self.act('accept', path=self.first, dirty=False)
        self.chat.model = 'other'
        with self.assertRaises(ProjectError):
            self.act('accept', path=self.first, dirty=False)
        self.assertFalse(self.state()['changes'] or self.state()['history'])
        self.assertEqual((self.root / self.first).read_bytes(), self.original)

    @unittest.skipUnless(review_writes_supported(), 'review writes need POSIX metadata support')
    def test_verified_per_file_write_history_is_chat_local_and_comparison_does_not_mutate_it(self):
        reply = self.propose((self.first, 'new α\n'), (self.second, 'another'))
        self.act('show', path=self.first)
        with patch.object(self.project, 'save', wraps=self.project.save) as save:
            self.act('accept', path=self.first, dirty=False)
            save.assert_called_once_with(reply.changes[0].before, 'new α\n', reviewed=True)
        self.assertEqual((self.root / self.first).read_bytes(), 'new α\r\n'.encode('utf-8-sig'))
        self.assertEqual((self.root / self.second).read_bytes(), b'two\n')
        self.assertTrue(self.state()['locked'])
        self.act('cancel')
        receipt = {'turn': 1, 'path': self.first}
        self.assertEqual(self.state()['history'], [receipt])
        with patch.object(self.project, 'read', side_effect=AssertionError):
            self.act('saved', **receipt)
            self.assertEqual(self.state()['view']['diff'], reply.changes[0].diff)
            for bad in ({'turn': True}, {'turn': 2}, {'path': self.second}, {'path': '../other'}):
                with self.assertRaises(ProjectError):
                    self.act('compare', **{**receipt, **bad})
        (self.root / self.first).write_bytes(b'later edit')
        self.act('compare', **receipt)
        self.assertIn('+later edit', self.state()['view']['diff'])
        (self.root / self.first).unlink()
        with self.assertRaises(ProjectError):
            self.act('compare', **receipt)
        self.assertNotIn('later edit', str(self.state()))
        self.act('saved', **receipt)
        self.assertEqual(self.state()['view']['diff'], reply.changes[0].diff)
        first = self.chat
        self.chat = Chat(self.project, self.factory, active=2)
        self.assertFalse(self.state()['reply'] or self.state()['history'] or self.state()['view'])
        with self.assertRaises(ProjectError):
            self.act('saved', **receipt)
        self.chat = first
        self.assertEqual(self.state()['reply']['answer'], reply.answer)
        self.assertEqual(self.state()['history'], [receipt])
        self.assertFalse(self.state()['changes'] or self.state()['view'])

    @unittest.skipUnless(review_writes_supported(), 'review writes need POSIX metadata support')
    def test_failed_verification_consumes_proposal_without_overwrite_or_receipt(self):
        self.propose((self.first, 'replacement'))
        self.act('show', path=self.first)
        (self.root / self.first).write_bytes(b'changed elsewhere')
        with self.assertRaises(ProjectError):
            self.act('accept', path=self.first, dirty=False)
        self.assertFalse(self.state()['locked'] or self.state()['changes'] or self.state()['history'])
        self.assertEqual((self.root / self.first).read_bytes(), b'changed elsewhere')

    @unittest.skipUnless(review_writes_supported(), 'review writes need POSIX metadata support')
    def test_history_is_bounded_and_selects_the_requested_turn_not_the_latest_file(self):
        for n in range(MAX_HISTORY + 1):
            self.propose((self.first, f'edit {n}\n'))
            self.act('show', path=self.first)
            self.act('accept', path=self.first, dirty=False)
        history = self.state()['history']
        self.assertEqual(len(history), MAX_HISTORY)
        self.assertEqual([r['turn'] for r in history], list(range(MAX_HISTORY + 1, 1, -1)))
        self.act('saved', **history[-1])
        self.assertIn('-edit 0\n+edit 1\n', self.state()['view']['diff'])
        with self.assertRaises(ProjectError):
            self.act('saved', turn=1, path=self.first)
