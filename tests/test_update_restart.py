"""Explicit restart only: disposable installation, offline offer, no real OS handoff."""
from base64 import b64encode
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import update_install as install, updates
from devtonic_suite.project import Project, ProjectError


VERSION = '0.1.0a10'
CURRENT = '0.1.0a9'
BODY = b'fixture package'
DIGEST = sha256(BODY).hexdigest()
NATIVE = Path(__file__).resolve().parents[1] / 'scripts/native'


class RestartTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        self.enterContext(patch.dict(os.environ, {'DEVTONIC_SUITE_PROFILE': 'work', 'HERMES_HOME': 'private'}, clear=True))
        self.spawn = self.enterContext(patch.object(install.subprocess, 'Popen'))
        self.root = user / 'Applications/Devtonic Suite.app/Contents/Resources'
        self.root.mkdir(parents=True)
        (user / '.devtonic').mkdir(mode=0o700)
        target = 'win32-x64' if os.name == 'nt' else 'darwin-arm64'
        if os.name != 'nt':
            self.enterContext(patch.object(sys, 'platform', 'darwin'))
        self.helper = self.root / ('install-update.ps1' if os.name == 'nt' else 'install-update.sh')
        self.helper.touch()
        self.build = self.root / 'build.json'
        self.build.write_text(json.dumps(dict(suite=CURRENT, target=target)))
        self.enterContext(patch.object(updates, 'agent_revision', return_value='1' * 40))
        self.enterContext(patch.object(updates, '_target', return_value=target))
        self.verify = Mock(return_value=True)
        self.updater = updates.Updater(self.root, verify=self.verify, connect=Mock(side_effect=AssertionError))
        self.lease = self.join()
        self.name = updates._FILES[target].format(VERSION)
        self.package = self.updater._cache / self.name
        self.package.touch(mode=0o600)
        self.package.write_bytes(BODY)
        data = dict(schema=1, repo=updates._REPO, commit='a' * 40, version=VERSION,
                    assets={self.name: dict(size=len(BODY), sha256=DIGEST)})
        raw = json.dumps(dict(payload=b64encode(json.dumps(data).encode()).decode(),
                              signature=b64encode(b's' * 64).decode())).encode()
        self.offer = updates._offer(raw, target, self.verify)
        with updates._state(self.updater._cache) as folder:
            updates._save(folder, 'ready', None, self.offer)
        self.updater._show('ready', 'Ready to install on quit.', VERSION, 100)
        self.verify.reset_mock()

    def join(self):
        lease = install.register(self.root)
        self.addCleanup(lease.close)
        return lease

    def pending(self):
        return json.loads((self.updater._cache / 'pending.json').read_bytes())['phase']

    def test_restart_claims_once_pins_profile_and_waits_for_this_pid(self):
        self.assertIs(self.updater.prepare_restart(self.lease, VERSION), True)
        self.verify.assert_called_once()
        self.assertEqual(self.pending(), 'attempted')
        self.assertIsNone(self.join().file)
        command, options = self.spawn.call_args.args[0], self.spawn.call_args.kwargs
        self.assertEqual(command[-6:], [str(self.helper), str(os.getpid()), str(self.package), DIGEST, CURRENT, VERSION])
        self.assertEqual(options['env']['DEVTONIC_SUITE_PROFILE'], 'work')
        self.assertNotIn('HERMES_HOME', options['env'])
        if os.name == 'posix':
            self.assertIs(options['stdin'], self.lease.file)
        with self.assertRaises(ProjectError):
            self.updater.prepare_restart(self.lease, VERSION)
        with patch.object(self.updater, '_pending', side_effect=AssertionError) as pending:
            self.updater.finish(self.lease)
            pending.assert_not_called()
        self.spawn.assert_called_once()

    def test_other_window_refusal_keeps_both_shared_leases_and_can_retry(self):
        other = self.join()
        with self.assertRaisesRegex(ProjectError, 'other .*window'):
            self.updater.prepare_restart(self.lease, VERSION)
        self.assertFalse(other.last(), 'the failed reservation must not discard our shared lease')
        self.assertFalse(self.lease.last(), 'the second failed reservation must also retain its lease')
        self.assertEqual(self.pending(), 'ready')
        self.assertEqual(self.updater.action('status')['phase'], 'ready')
        self.spawn.assert_not_called()
        other.close()
        self.assertTrue(self.updater.prepare_restart(self.lease, VERSION))
        self.spawn.assert_called_once()

    def test_explicit_relaunch_keeps_custom_runtime_excluded_not_enabled(self):
        folder = Path.home() / 'project'
        private = folder / 'other-data'
        private.mkdir(parents=True)
        (private / 'note.txt').write_bytes(b'fixture')
        os.environ['DEVTONIC_SUITE_EXCLUDE'] = str(private)
        self.assertTrue(self.updater.prepare_restart(self.lease, VERSION))
        env = self.spawn.call_args.kwargs['env']
        self.assertNotIn('HERMES_HOME', env)
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(os.environ.get('DEVTONIC_SUITE_EXCLUDE'), str(private))
            files = Project(folder)
            self.assertFalse(files.listing()[0])
            with self.assertRaises(ProjectError):
                files.read('other-data/note.txt')
            with self.assertRaises(ProjectError):
                Project(private)

    def test_rejects_untrusted_or_stale_version_and_non_ready_local_status(self):
        for version in (None, {}, '', CURRENT, VERSION + ' ', '0.1.0a11', ['0.1.0a10']):
            with self.subTest(version=version), self.assertRaises(ProjectError):
                self.updater.prepare_restart(self.lease, version)
        self.updater._show('downloading', 'Downloading…', VERSION, 99)
        with self.assertRaises(ProjectError):
            self.updater.prepare_restart(self.lease, VERSION)
        self.assertEqual(self.pending(), 'ready')
        self.spawn.assert_not_called()

    def test_restart_rechecks_signature_without_leaking_local_details(self):
        self.verify.side_effect = ValueError('private path')
        with self.assertRaises(ProjectError) as caught:
            self.updater.prepare_restart(self.lease, VERSION)
        self.assertNotIn('private', str(caught.exception))
        self.verify.assert_called_once()
        self.spawn.assert_not_called()

    def test_restart_rechecks_bytes(self):
        self.package.write_bytes(b'x' * len(BODY))
        with self.assertRaises(ProjectError):
            self.updater.prepare_restart(self.lease, VERSION)
        self.spawn.assert_not_called()

    def test_restart_rechecks_build(self):
        self.build.write_text(json.dumps(dict(suite=VERSION, target=self.updater._target)))
        with self.assertRaises(ProjectError):
            self.updater.prepare_restart(self.lease, VERSION)
        self.spawn.assert_not_called()

    @unittest.skipUnless(os.name == 'posix', 'POSIX bundle descriptor')
    def test_lease_for_another_installation_cannot_authorize_this_one(self):
        unrelated = install.register(self.root.parent)
        self.addCleanup(unrelated.close)
        with self.assertRaises(ProjectError):
            self.updater.prepare_restart(unrelated, VERSION)
        self.spawn.assert_not_called()
        self.assertEqual(self.pending(), 'ready')

    @unittest.skipUnless(os.name == 'posix', 'POSIX cache permissions')
    def test_file_must_still_be_private_when_claimed(self):
        reserve = self.lease.last

        def expose():
            self.package.chmod(0o644)
            return reserve()

        with patch.object(self.lease, 'last', side_effect=expose), self.assertRaises(ProjectError):
            self.updater.prepare_restart(self.lease, VERSION)
        self.spawn.assert_not_called()
        self.assertEqual(self.pending(), 'ready')

    def test_disable_during_verification_wins_over_restart(self):
        def disable(payload, signature):
            self.updater.action('disable')
            return True

        self.verify.side_effect = disable
        with self.assertRaises(ProjectError):
            self.updater.prepare_restart(self.lease, VERSION)
        self.assertFalse(self.updater.action('status')['enabled'])
        self.spawn.assert_not_called()

    def test_disabled_or_replaced_preference_cannot_be_overridden_by_restart(self):
        other = updates.Updater(self.root)
        other.action('disable')
        other.action('enable')
        with self.assertRaises(ProjectError):
            self.updater.prepare_restart(self.lease, VERSION)
        self.spawn.assert_not_called()

    def test_claim_lost_after_hash_does_not_hold_an_exclusive_lease(self):
        reserve = self.lease.last

        def invalidate():
            with updates._state(self.updater._cache) as folder:
                updates._save(folder, 'invalid', None)
            return reserve()

        with patch.object(self.lease, 'last', side_effect=invalidate), self.assertRaises(ProjectError):
            self.updater.prepare_restart(self.lease, VERSION)
        self.assertEqual(self.pending(), 'invalid')
        self.assertIsNotNone(self.join().file)
        self.spawn.assert_not_called()

    def test_spawn_failure_releases_exclusion_and_allows_manual_check(self):
        self.spawn.side_effect = OSError('private path')
        with self.assertRaisesRegex(ProjectError, 'Check now'):
            self.updater.prepare_restart(self.lease, VERSION)
        self.assertEqual(self.pending(), 'attempted')
        other = self.join()
        self.assertIsNotNone(other.file)
        self.assertFalse(other.last())
        self.assertEqual(self.updater.action('check')['phase'], 'checking')

    def test_missing_helper_cannot_close_editor(self):
        self.helper.unlink()
        with self.assertRaises(ProjectError):
            self.updater.prepare_restart(self.lease, VERSION)
        self.spawn.assert_not_called()
        self.assertIsNotNone(self.join().file)

    def test_normal_quit_does_not_request_restart(self):
        self.updater.finish(self.lease)
        self.spawn.assert_called_once()
        self.assertEqual(self.spawn.call_args.args[0][-2:], [DIGEST, CURRENT])
        self.assertNotIn('DEVTONIC_SUITE_PROFILE', self.spawn.call_args.kwargs['env'])


class NativeRestartTests(unittest.TestCase):
    @staticmethod
    def script(path, source):
        path.write_text('#!/bin/sh\nset -eu\n' + source + '\n')
        path.chmod(0o700)

    def test_windows_partial_range_failure_unlocks_only_extra_bytes(self):
        lease = install._Lease()
        lease.file = Mock()
        lease.slot = 20
        held = {20, 55}
        crt = Mock(LK_NBLCK=1, LK_UNLCK=2)

        def locking(fd, mode, count):
            start = lease.file.seek.call_args.args[0]
            region = set(range(start, start + count))
            if mode == crt.LK_UNLCK:
                self.assertNotIn(lease.slot, region)
                held.difference_update(region)
            elif region & held:
                raise OSError('occupied')
            else:
                held.update(region)

        crt.locking.side_effect = locking
        with patch.object(install.os, 'name', 'nt'), patch.dict(sys.modules, msvcrt=crt):
            self.assertFalse(lease.last())
            self.assertEqual(held, {20, 55})
            held.remove(55)
            self.assertTrue(lease.last())
            self.assertEqual(held, set(range(256)))
            lease.restore()
            self.assertEqual(held, {20})

    def test_new_argument_is_opt_in_and_does_not_replace_linux_feed(self):
        root, file = Path('installation'), Path('fixture')
        for platform in ('linux', 'win32', 'darwin'):
            args = (platform, root, file, DIGEST, CURRENT, 'signed-feed')
            normal = install.command(*args)
            self.assertEqual(normal[-1], 'signed-feed' if platform == 'linux' else CURRENT)
            self.assertEqual(install.command(*args, restart_version=VERSION), normal + [VERSION])

    @unittest.skipUnless(sys.platform == 'linux', 'Linux shell with fake package tools only')
    def test_linux_success_only_relaunches_with_lease_closed(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        file = root / 'update.deb'
        file.write_bytes(BODY)
        # Run the helper logic in scratch. Replace both fixed executables and
        # the package tools; never invoke polkit, apt or an installed launcher.
        script = (NATIVE / 'install-update.sh').read_text()
        script = script.replace('/opt/devtonic-suite', str(root)).replace('PATH=/usr/bin:', 'PATH="$PWD":/usr/bin:')
        script = script.replace('/usr/bin/pkexec', './fake-polkit').replace('/usr/bin/devtonic-suite', './fake-launch')
        tools = {
            'id': 'echo 1000',
            'dpkg-deb': ('case "$3" in Package) echo devtonic-suite;; Architecture) echo amd64;; '
                         'Version) echo 0.1.0~a10;; esac'),
            'dpkg-query': 'if [ -f done ]; then echo "install ok installed $RESULT"; else echo 0.1.0~a9; fi',
            'dpkg': 'exit 0',
            'fake-polkit': 'cat >received; touch done; exit "$EXIT"',
            'fake-launch': ('for fd in /proc/self/fd/*; do if [ "$fd" -ef ./helper-input ]; then exit 1; fi; done\n'
                            'test /dev/null -ef /proc/self/fd/0 && echo restarted'),
        }
        for name, source in tools.items():
            self.script(root / name, source)
        for restart, code, result, success in [([], '0', '0.1.0~a10', False), ([VERSION], '1', '0.1.0~a10', False),
                                               ([VERSION], '0', '0.1.0~a9', False), ([VERSION], '0', '0.1.0~a10', True)]:
            (root / 'done').unlink(missing_ok=True)
            args = ['/bin/sh', '-c', script, str(root / 'helper'), '2147483647', str(file),
                    DIGEST, CURRENT, 'feed', *restart]
            with self.subTest(restart=restart, code=code, result=result), (root / 'helper-input').open('w+b') as lease:
                process = subprocess.run(args, cwd=root, env=dict(EXIT=code, RESULT=result), stdin=lease,
                                         capture_output=True, timeout=5)
                self.assertEqual((root / 'received').read_bytes(), b'feed\n' + BODY)
                self.assertEqual(process.stdout, b'restarted\n' if success else b'', process.stderr)
                self.assertEqual(process.returncode == 0, success or not restart)

    @unittest.skipUnless(sys.platform == 'linux', 'Simulated macOS branch under Linux sh')
    def test_mac_restarts_after_matching_swap_and_cleanup_only(self):
        script = (NATIVE / 'install-update.sh').read_text().replace('$(uname -s)', 'Darwin')
        script = script.replace('PATH=/usr/bin:', 'PATH="$PWD":/usr/bin:').replace('/usr/libexec/PlistBuddy', 'plist')
        script = script.replace('/usr/bin/shasum -a 256', 'sha256sum')
        for restart, swap, expected in [([], 'ok', 0), (['0.1.0a11'], 'ok', 1),
                                        ([VERSION], 'fail', 1), ([VERSION], 'ok', 0)]:
            with self.subTest(restart=restart, swap=swap), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                resources = root / 'Applications/Devtonic Suite.app/Contents/Resources'
                resources.mkdir(parents=True)
                macos = resources.parent / 'MacOS'
                macos.mkdir()
                (resources.parent / 'Info.plist').write_text(CURRENT)
                image = root / 'fixture.dmg'
                image.write_bytes(BODY)
                self.script(macos / 'devtonic-suite',
                            'test /dev/null -ef /proc/self/fd/0\ntest ! -e /proc/self/fd/3\necho restarted')
                self.script(root / 'plist', '''case "$2" in
                    *PackageType) echo APPL;; *Identifier) echo com.devtonic0.suite;;
                    *Executable) echo devtonic-suite;; *Version) cat "$3";; esac''')
                self.script(root / 'hdiutil', '''if [ "$1" = attach ]; then
                    cp -R "$FIXTURE/Applications/Devtonic Suite.app" "$6/Devtonic Suite.app"
                    echo "$VERSION" > "$6/Devtonic Suite.app/Contents/Info.plist"
                else mv "$2" "$FIXTURE/detached"; fi''')
                self.script(root / 'ditto', 'cp -R "$1" "$2"')
                self.script(resources / 'install-update-mac', '''test "$SWAP" = ok
                    mv "$1" ./old.app; mv "$2" "$1"; mv ./old.app "$2"''')
                args = ['/bin/sh', '-c', script, str(resources / 'helper'), '2147483647', str(image),
                        DIGEST, CURRENT, *restart]
                result = subprocess.run(args, cwd=root, env=dict(FIXTURE=str(root), VERSION=VERSION, SWAP=swap),
                                        stdin=subprocess.PIPE, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual(result.stdout, b'restarted\n' if restart and expected == 0 else b'')
                self.assertFalse(list((root / 'Applications').glob('.devtonic-upgrade.*')))
