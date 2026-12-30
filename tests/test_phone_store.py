"""A saved pairing belongs to exactly one leased window in one local profile."""
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from devtonic_suite import home, workspace_store
from devtonic_suite.project import Project, ProjectError

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
except ImportError:
    AESGCM = None


@unittest.skipUnless(AESGCM, 'requires cryptography')
class PhoneStoreTests(unittest.TestCase):
    def setUp(self):
        self.user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.user))
        required = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, required, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        self.root = home.initialize() / 'workspaces'
        folder = self.user / 'Fixture'
        folder.mkdir()
        self.project = Project(folder)
        self.key = secrets.token_bytes(32)
        self.url = 'wss://example.test/v1/' + secrets.token_hex(16)

    def open(self, project=None):
        from devtonic_suite.phone_store import PhoneStore
        store = workspace_store.WorkspaceStore()
        self.addCleanup(store.close)
        store.open(project or self.project)
        return store, PhoneStore(store)

    def test_reopen_exact_slot_without_putting_secrets_in_workspaces_or_snapshots(self):
        store, first = self.open()
        self.assertIsNone(first.load())
        first.save(self.url, self.key)
        store.save({'view': {'number': store.slot}})
        second, other = self.open()
        self.assertNotEqual(store.slot, second.slot)
        self.assertIsNone(other.load())
        # Windows byte-range locks are mandatory. Verify that the leak scan
        # can read every workspace file, including the released leases.
        second.close()
        store.close()
        self.assertIsNone(store.slot)
        self.assertIsNone(second.slot)
        for path in self.root.iterdir():
            data = path.read_bytes()
            self.assertFalse(self.url.encode() in data or self.key.hex().encode() in data or self.key in data)
            if path.suffix in ('.phone', '.phone-key') and os.name == 'posix':
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        _, restored = self.open()
        self.assertTrue(restored.load() == (self.url, self.key))
        self.assertTrue(restored.controls)
        with self.assertRaises(ProjectError):
            first.clear()  # A retired lease cannot erase its successor.
        with self.assertRaises(ProjectError):
            restored.save(self.url, secrets.token_bytes(32))
        self.assertTrue(restored.load() == (self.url, self.key))
        restored.clear()
        restored.clear()
        self.assertIsNone(restored.load())
        self.assertFalse(list(self.root.glob('*.phone*')))

    def test_optional_work_and_all_windows_permissions_are_separate_and_bound_to_the_link(self):
        for work, windows in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(work=work, windows=windows):
                store, record = self.open()
                record.work, record.windows = work, windows
                record.save(self.url, self.key)
                store.close()
                owner, reopened = self.open()
                self.assertTrue(reopened.load() == (self.url, self.key))
                self.assertEqual((reopened.work, reopened.windows), (work, windows))
                reopened.clear()
                self.assertIsNone(reopened.load())
                self.assertFalse(reopened.work or reopened.windows)
                owner.close()

    def test_controls_only_record_never_inherits_work_or_window_grants(self):
        store, record = self.open()
        encode = workspace_store._encode
        def previous(value, limit):
            if isinstance(value, dict) and 'url' in value:
                value = {k: value[k] for k in ('url', 'key', 'controls')}
            return encode(value, limit)
        with patch.object(workspace_store, '_encode', side_effect=previous):
            record.save(self.url, self.key)
        store.close()
        _, restored = self.open()
        self.assertTrue(restored.load() == (self.url, self.key))
        self.assertTrue(restored.controls)
        self.assertFalse(restored.work or restored.windows)

    def test_older_link_stays_chat_only_until_the_new_scope_is_confirmed(self):
        store, record = self.open()
        encode = workspace_store._encode
        def legacy(value, limit):
            if isinstance(value, dict) and 'url' in value:
                value = {k: value[k] for k in ('url', 'key')}
            return encode(value, limit)
        with patch.object(workspace_store, '_encode', side_effect=legacy):
            record.save(self.url, self.key)
        store.close()
        _, restored = self.open()
        self.assertTrue(restored.load() == (self.url, self.key))
        self.assertFalse(restored.controls)

    def test_invalid_record_never_restores_and_can_be_removed(self):
        _, record = self.open()
        record.save(self.url, self.key)
        path, = self.root.glob('*.phone')
        body = path.read_bytes()
        path.write_bytes(body[:-1])
        with self.assertRaises(ProjectError) as err:
            record.load()
        self.assertNotIn(self.url, str(err.exception))
        record.clear()
        self.assertIsNone(record.load())
        # Restoring a copy of the previous record after revocation cannot restore access.
        path.write_bytes(body)
        path.chmod(0o600)
        with self.assertRaises(ProjectError):
            record.load()

    def test_failed_readback_after_rename_cannot_restore_and_unlink_allows_repair(self):
        store, record = self.open()
        publish = store._publish

        def failed_readback(folder, name, *args):
            version = publish(folder, name, *args)
            if name == record.name:
                raise ProjectError('read-back failed')
            return version

        with patch.object(store, '_publish', side_effect=failed_readback), self.assertRaises(ProjectError):
            record.save(self.url, self.key)
        self.assertFalse((self.root / record.key_name).exists())
        with self.assertRaises(ProjectError):
            record.load()
        record.clear()
        record.save(self.url, self.key)
        self.assertTrue(record.load() == (self.url, self.key))

    def test_profile_and_replaced_project_cannot_inherit_a_link(self):
        store, record = self.open()
        record.save(self.url, self.key)
        with patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='other'):
            with self.assertRaises(ProjectError):
                record.load()
        folder = self.project.root
        folder.rename(self.user / 'Moved')
        folder.mkdir()
        with self.assertRaises(ProjectError):
            record.load()
        store.close()
        _, replacement = self.open(Project(folder))
        self.assertIsNone(replacement.load())

    def test_forgetting_a_closed_workspace_removes_pairing_too(self):
        store, record = self.open()
        saved_id = store.window_key()
        record.save(self.url, self.key)
        with self.assertRaises(ProjectError):
            store.forget(saved_id)
        self.assertIsNotNone(record.load())
        store.close()
        store.forget(saved_id)
        self.assertFalse(list(self.root.glob('*.phone*')))
        _, reopened = self.open()
        self.assertIsNone(reopened.load())

    def test_missing_creation_time_blocks_pairing_before_inviting_a_phone(self):
        with patch.object(workspace_store, '_birth', return_value=0):
            _, record = self.open()
            self.assertIsNone(record.load())
            for operation in (record.check_identity, lambda: record.save(self.url, self.key)):
                with self.assertRaisesRegex(ProjectError, 'stable creation time'):
                    operation()
            self.assertFalse(list(self.root.glob('*.phone*')))

    def test_unsafe_storage_and_unverifiable_project_fail_closed(self):
        _, record = self.open()
        with patch.object(workspace_store, '_birth', return_value=0):
            with self.assertRaises(ProjectError):
                record.save(self.url, self.key)
        record.save(self.url, self.key)
        path, = self.root.glob('*.phone')
        extra = self.user / 'alias'
        os.link(path, extra)
        for op in (record.load, record.clear):
            with self.assertRaises(ProjectError):
                op()
        self.assertTrue(path.exists() and extra.exists())
