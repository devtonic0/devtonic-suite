"""An authenticated pairing can route only to the live, requested window."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from devtonic_suite import home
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
        from devtonic_suite.phone_windows import WindowBus
        self.bus = WindowBus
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
        window = self.bus(PhoneStore(store), handler or receive)
        self.addCleanup(window.close)
        return window

    def forward(self, target, name='state', args=None):
        return self.anchor.forward(self.link, lambda: True, target, name, args or {})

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
        actions = NS(controls=True, epoch=1)
        local = []
        def queue(owner, channel, name, args, result):
            local.append((name, args))
            result.set_result({'slot': 1})
        host.queue_phone = queue
        def ask(name, **args):
            return host._dispatch_phone(self.link, actions, name, args)
        original = ask('state')
        self.assertEqual(original['window'], self.anchor.id)
        self.assertEqual(len(original['windows']), 2)
        selected = ask('state', window=self.remote.id)
        self.assertEqual(selected['window'], self.remote.id)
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
        self.assertNotIn('windows', ask('state'))
        self.assertEqual(local, [('state', {})] * 3)
