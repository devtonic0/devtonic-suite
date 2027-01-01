"""An authenticated pairing can route only to the live, requested window."""
import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from devtonic_suite import home, phone_windows
from devtonic_suite.desktop import Desktop
from devtonic_suite.phone_link import PhoneLink
from devtonic_suite.phone_store import PhoneStore
from devtonic_suite.project import Project
from devtonic_suite.workspace_store import WorkspaceStore

try:
    from cryptography.fernet import Fernet
except ImportError:
    Fernet = None


@unittest.skipUnless(Fernet, 'requires packaged cryptography')
class OpenWindowTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        required = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, required, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.profile = home.initialize()
        self.calls = []
        self.anchor = self.start('Alpha')
        self.remote = self.start('Beta')
        self.link = PhoneLink('wss://example.test', bool, dict)
        self.link._status = 'linked'
        self.link.windows = True
        self.addCleanup(self.link.close)

    def start(self, label, handler=None):
        root = self.user / label / 'Example'
        root.mkdir(parents=True, exist_ok=True)
        store = WorkspaceStore()
        store.open(Project(root))
        self.addCleanup(store.close)
        def receive(permit, name, args):
            with permit.admission(lambda: True):
                self.calls.append((label, permit.work, name, args))
                return {'text': 'private response', 'slot': store.slot}
        window = phone_windows.WindowBus(PhoneStore(store), handler or receive)
        self.addCleanup(window.close)
        return window

    def forward(self, target, name='state', args=None):
        return self.anchor.forward(self.link, lambda: True, target, name, args or {})

    def post(self, source, target):
        # Leave a real, sealed request without a forwarder's finally block.
        call = token_hex(16)
        request = dict(source=source.id, target=target.id, channel=self.link.window_channel,
                       call=call, name='state', args={}, work=False, expires=100)
        with target.area._access() as folder:
            lease = self.enterContext(phone_windows.files._lock(folder, call + '.call'))
            incoming = target.id + '.in'
            phone_windows._remove(folder, target.id + '.out')
            target.area._publish(folder, incoming, phone_windows._seal(target.cipher, request),
                                 phone_windows.files._revision(folder, incoming), phone_windows._LIMIT)
        return call, lease

    def test_retires_abandoned_requests_before_and_after_receipt(self):
        for replied in (False, True):
            for loss in ('call', 'source', 'exit', 'expiry'):
                with self.subTest(replied=replied, loss=loss), patch.object(phone_windows, 'Thread'):
                    source, target = self.start('Source'), self.start('Target')
                    call, lease = self.post(source, target)
                    incoming = target.area._path / (target.id + '.in')
                    outgoing = incoming.with_suffix('.out')

                    # Each False advances the same receiver loop by one poll.
                    def polls():
                        if replied:
                            yield False
                            self.assertTrue(outgoing.exists())
                        if loss in ('call', 'exit'):
                            lease.close()
                        if loss in ('source', 'exit'):
                            source.lease.close()
                        if loss == 'expiry':
                            clock.return_value = 100
                        yield False
                        yield True

                    with patch.object(phone_windows, 'monotonic_ns', return_value=99) as clock, \
                            patch.object(target, 'receive', wraps=target.receive) as receive, \
                            patch.object(target.done, 'wait', side_effect=polls()):
                        target._serve()
                    self.assertEqual(receive.call_count, int(replied))
                    self.assertFalse(incoming.exists())
                    self.assertFalse(outgoing.exists())
                    with target.area._access() as folder:
                        self.assertEqual(phone_windows._held(folder, call + '.call'), not lease.closed)
                        self.assertEqual(phone_windows._held(folder, source.id + '.lock'), not source.lease.closed)

    def test_live_reply_survives_polling_and_replacement_is_delivered_once(self):
        with patch.object(phone_windows, 'Thread'):
            target, sender = self.start('Target'), self.start('Sender')
        _, first = self.post(self.anchor, target)
        outgoing = target.area._path / (target.id + '.out')

        def polls():
            yield False
            reply = outgoing.read_bytes()
            yield False
            self.assertEqual(outgoing.read_bytes(), reply)
            self.assertEqual(read.call_count, 1)
            first.close()
            # A new sender won the mailbox lock before the next poll.
            call, second = self.post(self.remote, target)
            yield False
            with target.area._access() as folder:
                result, _ = phone_windows._message(folder, outgoing.name, target.cipher)
                self.assertEqual(result['call'], call)
            second.close()
            yield False
            yield True

        with patch.object(phone_windows, 'monotonic_ns', return_value=99), \
                patch.object(phone_windows, '_message', wraps=phone_windows._message) as read, \
                patch.object(target.done, 'wait', side_effect=polls()):
            target._serve()
        self.assertEqual(len(self.calls), 2)
        self.assertFalse(outgoing.exists())
        with patch.object(sender.done, 'wait', side_effect=lambda _: target._serve()), \
                patch.object(target.done, 'wait', side_effect=[False, True]):
            self.assertEqual(sender.forward(self.link, lambda: True, target.id, 'state', {})['slot'], 1)
        self.assertEqual(len(self.calls), 3)

    def test_interrupted_sender_cleanup_leaves_no_orphan_reply(self):
        with patch.object(phone_windows, 'Thread'):
            target, sender = self.start('Target'), self.start('Sender')
        incoming = target.area._path / (target.id + '.in')
        outgoing = incoming.with_suffix('.out')
        remove = phone_windows._remove

        def interrupt(folder, name):
            both_present = incoming.exists() and outgoing.exists()
            remove(folder, name)
            if both_present:
                raise OSError('Sender interrupted after first removal')

        with patch.object(sender.done, 'wait', side_effect=lambda _: target._serve()), \
                patch.object(target.done, 'wait', side_effect=[False, True]), \
                patch.object(phone_windows, '_remove', side_effect=interrupt):
            self.assertEqual(sender.forward(self.link, lambda: True, target.id, 'state', {})['slot'], 1)
        # The receiver only wakes up for .in. It must be able to finish cleanup.
        with patch.object(target.done, 'wait', side_effect=[False, True]):
            target._serve()
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(outgoing.exists())
        self.assertFalse(incoming.exists())

    def test_live_windows_only_opaque_ids_and_private_messages(self):
        second = self.start('Alpha')
        rows = self.anchor.windows()
        self.assertEqual({row['id'] for row in rows}, {second.id, self.anchor.id, self.remote.id})
        self.assertEqual(sorted(row['slot'] for row in rows), [1, 1, 2])
        self.assertTrue(all(row.keys() == {'id', 'project', 'slot'} and row['project'] == 'Example' for row in rows))
        for row in rows:
            self.assertRegex(row['id'], '^[0-9a-f]{32}$')
        self.assertEqual(self.forward(second.id)['slot'], 2)
        args = dict(id=1, version=9, text='private prompt')
        self.link.work = True
        self.assertEqual(self.forward(self.remote.id, 'work', args)['text'], 'private response')
        self.assertEqual(self.calls, [('Alpha', False, 'state', {}), ('Beta', True, 'work', args)])
        for path in (self.profile / 'phone-windows').iterdir():
            if path.suffix != '.lock':
                content = path.read_bytes()
                self.assertNotIn(b'private prompt', content)
                self.assertNotIn(b'private response', content)
                self.assertNotIn(str(self.user).encode(), content)
        old = self.remote.id
        self.remote.close()
        reopened = self.start('Beta')
        self.assertNotIn(old, {row['id'] for row in self.anchor.windows()})
        self.assertNotEqual(old, reopened.id)
        with self.assertRaises(ValueError):
            self.forward(old, 'send', args)
        self.assertEqual(len(self.calls), 2)

    def test_revoke_while_target_waits_for_worker_prevents_admission(self):
        started, release, finished = Event(), Event(), Event()
        def held(permit, name, args):
            started.set()
            try:
                release.wait(5)
                with permit.admission(lambda: True):
                    self.calls.append('ran')
            finally:
                finished.set()
        target = self.start('Held', held)
        def call():
            try:
                self.forward(target.id, 'send', dict(id=1, version=2, text='held'))
            except ValueError:
                pass
        thread = Thread(target=call, daemon=True)
        thread.start()
        try:
            self.assertTrue(started.wait(3))
            self.link.close(unlink=True)
        finally:
            release.set()
        thread.join(4)
        self.assertFalse(thread.is_alive())
        self.assertTrue(finished.wait(3))
        self.assertEqual(self.calls, [])

    def test_a_retired_workspace_lease_refuses_handoffs_even_before_its_gui_closes(self):
        self.remote.record.store.close()
        with self.assertRaises(ValueError):
            self.forward(self.remote.id, 'send', dict(id=1, version=2, text='old project'))
        self.assertEqual(self.calls, [])

    def test_worker_title_consent_is_per_link_and_per_read_not_a_cached_window_capability(self):
        def receiving(permit, name, args):
            with permit.admission(lambda: True):
                return dict(workerTitles=permit.worker_titles, work=permit.work, args=args)

        target = self.start('Another', receiving)
        self.link.controls = True
        for shared in (False, True, False):
            self.link.set_worker_titles(shared)
            self.assertEqual(self.forward(target.id), dict(workerTitles=shared, work=False, args={}))
        with self.assertRaises(ValueError):
            self.forward(target.id, args={'workerTitles': True})

    def test_only_a_missing_selector_crosses_windows_as_a_queue_refusal(self):
        from devtonic_suite.worker_queue import MissingQueueSelector
        self.link.work = True
        for error, expected in ((MissingQueueSelector(), MissingQueueSelector), (ValueError('local detail'), ValueError)):
            with patch.object(self.remote, 'receive', side_effect=error), self.assertRaises(expected) as result:
                self.forward(self.remote.id, 'workerQueue', {'id': 1, 'version': 2})
            self.assertIs(type(result.exception), expected)
            self.assertNotIn('local detail', str(result.exception))

    def test_current_binding_and_scope_required_at_source(self):
        for name, args in [('access.full', {}), ('unlink', {}), ('state', {'window': self.anchor.id}),
                           ('workerQueue', {'id': 1, 'version': 2})]:
            with self.assertRaises(ValueError):
                self.forward(self.remote.id, name, args)
        with self.assertRaises(ValueError):
            self.anchor.forward(self.link, lambda: False, self.remote.id, 'state', {})
        self.link.windows = False
        with self.assertRaises(ValueError):
            self.forward(self.remote.id)
        self.assertEqual(self.calls, [])

    def test_dispatch_routes_reads_but_never_retargets_a_write(self):
        host = Desktop.__new__(Desktop)
        host.phone = self.link
        host._phone_windows = self.anchor
        host.closed = host.modal = host.restarting = host.writing = False
        host.switching = host.signing_in = None
        host.state = {'epoch': 1}
        host.worker = NS(studio=NS(epoch=1))
        host.wx = NS(CallAfter=lambda fn, *args: fn(*args))
        actions = NS(controls=True, epoch=1, draft_scope='ab' * 16)
        local = []
        def queue(owner, channel, name, args, result):
            local.append((name, args))
            result.set_result({'slot': 1})
        host.queue_phone = queue
        def ask(name, **args):
            return host._dispatch_phone(self.link, actions, name, args)
        original = ask('state')
        self.assertEqual(original['window'], self.anchor.id)
        self.assertNotIn('draftScope', original)
        self.assertEqual(len(original['windows']), 2)
        selected = ask('state', window=self.remote.id)
        self.assertEqual(selected['window'], self.remote.id)
        self.assertNotIn('draftScope', selected)
        self.assertEqual(len(local), 1)
        self.remote.close()
        with self.assertRaises(ValueError):
            ask('send', window=self.remote.id, id=1, version=9, text='do not deliver')
        with self.assertRaises(ValueError):
            ask('new', id=1, version=9)
        self.assertEqual(ask('state', window=self.remote.id)['window'], self.anchor.id)
        self.link.windows = False
        with self.assertRaises(ValueError):
            ask('state', window=self.anchor.id)
        with self.assertRaises(ValueError):
            ask('state', draftScope=actions.draft_scope)
        with self.assertRaises(ValueError):
            ask('state', window=actions.draft_scope)
        self.assertEqual(ask('state'), {'slot': 1, 'draftScope': actions.draft_scope})
        self.assertEqual(local, [('state', {})] * 3)
