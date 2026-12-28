"""Run only against disposable user data. No installer is opened."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from devtonic_suite import update_install as install


class InstallTests(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.folder = Path(private.name)
        self.home = self.folder / '.devtonic'
        self.home.mkdir(mode=0o700)
        user = patch.object(Path, 'home', return_value=self.folder)
        user.start()
        self.addCleanup(user.stop)
        self.root = self.folder / 'Devtonic Suite.app' / 'Contents' / 'Resources'
        self.root.mkdir(parents=True)
        self.file = self.home / 'update.dmg'
        self.file.write_bytes(b'fixture')
        self.digest = hashlib.sha256(b'fixture').hexdigest()

    def lease(self):
        lease = install.register(self.root)
        self.addCleanup(lease.close)
        return lease

    def test_only_last_window_can_apply_even_after_another_window_exits(self):
        a, b = self.lease(), self.lease()
        self.assertFalse(a.last())
        a.close()
        self.assertTrue(b.last())
        self.assertIsNone(self.lease().file)
        b.close()
        self.assertIsNotNone(self.lease().file)

    def test_no_install_from_changed_cache_or_missing_lock(self):
        with patch.object(install.subprocess, 'Popen') as spawn:
            self.assertFalse(install.handoff(self.root, self.file, self.digest, '0.1.0a6', None))
            self.file.write_bytes(b'changed')
            self.assertFalse(install.handoff(self.root, self.file, self.digest, '0.1.0a6', self.lease()))
            spawn.assert_not_called()

    @unittest.skipIf(install.os.name == 'nt', 'POSIX descriptor handoff')
    def test_macos_lease_survives_the_helpers_fd_three_redirection(self):
        lease = self.lease()
        with patch.object(install.sys, 'platform', 'darwin'), patch.object(install.subprocess, 'Popen') as spawn:
            self.assertTrue(install.handoff(self.root, self.file, self.digest, '0.1.0a6', lease))
        self.assertIs(spawn.call_args.kwargs['stdin'], lease.file)

    def test_helper_uses_fixed_paths_and_argument_vector(self):
        for platform, suffix in [('win32', 'ps1'), ('darwin', 'sh'), ('linux', 'sh')]:
            with self.subTest(platform=platform):
                args = install.command(platform, self.root, self.file, self.digest, '0.1.0a5', 'cHVibGlj')
                self.assertTrue(any(str(p).endswith('install-update.' + suffix) for p in args))
                self.assertIn(str(self.file), args)
                self.assertIn(self.digest, args)
                self.assertIn('0.1.0a5', args)
                self.assertEqual('cHVibGlj' in args, platform == 'linux')
                self.assertNotIn('-Command', args)
                self.assertNotIn('-c', args)
                self.assertNotIn('Bypass', args)

    def test_fails_closed_when_another_profile_is_active(self):
        a, b = self.lease(), self.lease()
        with patch.object(install.subprocess, 'Popen') as spawn:
            self.assertFalse(install.handoff(self.root, self.file, self.digest, '0.1.0a6', a))
            spawn.assert_not_called()
        b.close()

    def test_symlinked_lock_is_refused(self):
        try:
            (self.home / 'windows.lock').symlink_to(self.file)
        except OSError:
            self.skipTest('Symlinks unavailable')
        lease = self.lease()
        self.assertFalse(lease.last())
        self.assertEqual(self.file.read_bytes(), b'fixture')
