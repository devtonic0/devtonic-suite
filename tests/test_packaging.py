"""Packaging boundary tests. These also run in the isolated wheel-test job."""
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import re
import tarfile
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build = script('build_native')
smoke = script('smoke_native')


class PackagingTests(unittest.TestCase):
    def test_renderer_is_built_and_copied_from_an_explicit_allowlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            assets, out = root / 'ui/dist', root / 'payload'
            assets.mkdir(parents=True)
            out.mkdir()
            with patch.object(build, 'ROOT', root):
                with self.assertRaises(ValueError):
                    build.copy_ui(out)
                for name in ['index.html', 'THIRD-PARTY.txt', 'debug.map', 'settings.json']:
                    (assets / name).write_text('fixture', encoding='utf-8')
                build.copy_ui(out)
                self.assertCountEqual([f.name for f in (out / 'ui').iterdir()],
                                      ['index.html', 'THIRD-PARTY.txt'])

    def test_suite_includes_tracked_modules_but_no_local_helpers_or_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / 'devtonic_suite'
            package.mkdir()
            modules = ['__init__.py', '__main__.py', 'app.py', 'workspace.py', 'extra.py']
            tracked = [*modules, 'settings.json', '._app.py']
            for name in [*tracked, 'local.py']:
                (package / name).write_text('fixture', encoding='utf-8')
            paths = b''.join(f'devtonic_suite/{name}\0'.encode() for name in tracked)
            with patch.object(build, 'ROOT', root), patch.object(build.subprocess, 'check_output', return_value=paths):
                build.copy_suite(root / 'out')
            self.assertCountEqual([f.name for f in (root / 'out/devtonic_suite').iterdir()], modules)

    def test_agent_archive_is_a_runtime_allowlist_not_a_checkout_copy(self):
        keep = ['LICENSE', 'uv.lock', 'pyproject.toml', 'pm/lock.json', 'run_agent.py',
                'hermes_state.py', 'devtonic/__init__.py', 'devtonic/session.py',
                'agent/runtime_cwd.py', 'tools/registry.py', 'plugins/sample/plugin.yaml',
                'hermes_cli/data/plugin_api.json', 'locales/en.yaml', 'hermes_agent/__init__.py',
                'utils/__init__.py', 'persistence/sqlite/_state/holders.py', 'session_rules/__init__.py',
                'lineage_adoption.py', 'persistence_assembly.py', 'process_identity.py', 'session_keys.py',
                'session_rescue.py', 'session_retention.py', 'sqlite_support.py', 'storage_errors.py',
                'storage_limits.py', 'storage_user_copy.py', 'storage_space.py',
                'approval/__init__.py', 'bots/__init__.py', 'browser/__init__.py',
                'hermes_sdk/__init__.py', 'hermes_secret_port/__init__.py',
                'speech/__init__.py', 'terminal_backends/local.py']
        reject = ['.git/config', '.env', '.hermes/config.yaml', 'setup.py', 'notes.py',
                  'apps/desktop/main.js', 'scripts/hook.py', 'skills/example/SKILL.md',
                  'tests/fixture.py', 'agent/__pycache__/module.pyc', 'tools/.private.py',
                  'devtonic/config.yaml', 'plugins/x/.env', 'plugins/x/token.json',
                  'hermes_cli/session.db', 'agent/../../escape.py', 'tools/keys.pem',
                  'persistence/sqlite/_state/session.db', 'session_rules/.profile.py', 'utils/.env',
                  'terminal_backends/.env', 'bots/credentials.json', 'browser/cookies.txt', 'evals/runner.py']
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode='w') as archive:
            for name in keep + reject:
                archive.addfile(tarfile.TarInfo(name))
            link = tarfile.TarInfo('tools/external.py')
            link.type = tarfile.SYMTYPE
            link.linkname = '/outside'
            archive.addfile(link)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / 'agent'
            build.unpack_agent(buffer.getvalue(), dest)
            files = [p.relative_to(dest).as_posix() for p in dest.rglob('*') if not p.is_dir()]
            self.assertCountEqual(files, keep)
            self.assertFalse((Path(tmp) / 'escape.py').exists())

    def test_unmatched_or_unpinned_agent_is_rejected_before_packaging(self):
        with patch.object(build.subprocess, 'check_output', return_value=b'a' * 40 + b'\n'):
            for ref in ('main', 'REPLACE_ME', 'a' * 7, 'b' * 40):
                with self.subTest(ref=ref), self.assertRaises(ValueError):
                    build.agent_revision(ROOT, ref)
            self.assertEqual(build.agent_revision(ROOT, 'a' * 40), 'a' * 40)

    def test_agent_archive_selects_only_runtime_paths_present_at_the_pin(self):
        for paths in (b'devtonic\0agent\0', b'devtonic\0agent\0terminal_backends\0'):
            with patch.object(build.subprocess, 'check_output', side_effect=[paths + b'not_runtime\0', b'archive']) as git:
                self.assertEqual(build.agent_archive(ROOT, 'a' * 40), b'archive')
                listing, archive = [c.args[0] for c in git.call_args_list]
                self.assertIn('ls-tree', listing)
                self.assertIn('a' * 40, listing)
                self.assertIn('a' * 40, archive)
                self.assertIn('devtonic', archive)
                self.assertNotIn('not_runtime', archive)
                self.assertEqual('terminal_backends' in archive, b'terminal_backends' in paths)

    def test_rejects_unsupported_interpreter_or_partial_runtime(self):
        for path in ('python/pythonw.exe', 'python/DLLs/tcl90.dll', 'python/DLLs/tcl9tk90.dll',
                     'python/bin/python3.14', 'python/lib/tcl9.0/init.tcl', 'python/lib/tk9.0/tk.tcl'):
            self.assertTrue(build.standalone_member(tarfile.TarInfo(path)), path)
        for path in ('python/python.pdb', 'python/bin/pip', 'python/Lib/site-packages/pip/__init__.py',
                     'python/lib/python3.14/ensurepip/__init__.py', 'python/lib/../escape'):
            self.assertFalse(build.standalone_member(tarfile.TarInfo(path)), path)
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode='w') as archive:
            for name in ('LICENSE', 'uv.lock', 'pyproject.toml', 'pm/lock.json', 'devtonic/__init__.py'):
                archive.addfile(tarfile.TarInfo(name))
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, 'devtonic/session.py'):
            build.unpack_agent(data.getvalue(), Path(tmp))

    def test_cached_python_is_checked_before_use(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            body = b'archive'
            pin = {'url': 'https://github.com/astral-sh/python-build-standalone/releases/download/1/python.tar.gz',
                   'sha256': hashlib.sha256(body).hexdigest()}
            with patch.object(build.urllib.request, 'urlopen', return_value=io.BytesIO(body)):
                result = build.download(pin, cache)
            self.assertEqual(result.read_bytes(), body)
            result.write_bytes(b'tampered')
            with self.assertRaises(ValueError):
                build.download(pin, cache)

    def test_bad_download_does_not_poison_the_build_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp)
            pin = {'url': 'https://github.com/astral-sh/uv/releases/download/1/uv.zip',
                   'sha256': '0' * 64}
            with patch.object(build.urllib.request, 'urlopen', return_value=io.BytesIO(b'incomplete')):
                with self.assertRaises(ValueError):
                    build.download(pin, cache)
            self.assertEqual(list(cache.iterdir()), [])

    def test_launch_configures_relocated_tcl_and_not_a_system_install(self):
        launch = script('native/launch')
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            'TCL_LIBRARY': 'old', 'TK_LIBRARY': 'old', 'TCLLIBPATH': 'untrusted',
        }):
            python = Path(tmp) / 'relocated Suite' / 'python'
            for name in ('lib/tcl9.0/init.tcl', 'lib/tk9.0/tk.tcl'):
                path = python / name
                path.parent.mkdir(parents=True)
                path.touch()
            launch.configure_tk(python)
            self.assertEqual(Path(os.environ['TCL_LIBRARY']), python / 'lib/tcl9.0')
            self.assertEqual(Path(os.environ['TK_LIBRARY']), python / 'lib/tk9.0')
            self.assertNotIn('TCLLIBPATH', os.environ)
            # The Windows build embeds both script libraries in the DLLs.
            launch.configure_tk(Path(tmp) / 'embedded')
            self.assertNotIn('TCL_LIBRARY', os.environ)
            self.assertNotIn('TK_LIBRARY', os.environ)

    def test_smoke_profile_is_disposable_and_does_not_inherit_provider_config(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            'OPENAI_API_KEY': 'untrusted', 'HERMES_HOME': '/old', 'PYTHONPATH': '/old',
            'HERMES_PROFILE': 'old', 'HTTPS_PROXY': 'old', 'TCL_LIBRARY': '/old',
        }):
            home = Path(tmp).resolve()
            env = smoke.isolated_environment(home)
            for key in ('HOME', 'USERPROFILE', 'HERMES_HOME', 'APPDATA', 'XDG_CONFIG_HOME'):
                self.assertTrue(Path(env[key]).resolve().is_relative_to(home), key)
            for key in ('OPENAI_API_KEY', 'PYTHONPATH', 'HERMES_PROFILE', 'HTTPS_PROXY', 'TCL_LIBRARY'):
                self.assertNotIn(key, env)

    def test_installed_probe_requires_history_without_cancelled_or_cross_project_turns(self):
        self.assertEqual(smoke.expected_history(1), [('user', 'Remember a number.')])
        self.assertEqual(smoke.expected_history(2), [
            ('user', 'Remember a color.'), ('assistant', 'Cobalt.'), ('user', 'Which color?')])
        self.assertEqual(smoke.expected_history(3), [
            ('user', 'Remember a number.'), ('assistant', 'Seven.'), ('user', 'Which number?')])
        after_stop = smoke.expected_history(5)
        self.assertEqual(after_stop[:-1], smoke.expected_history(2) + [('assistant', 'You chose cobalt.')])
        self.assertEqual(after_stop[-1], ('user', smoke.TURNS[5][0]))
        self.assertEqual(smoke.expected_history(6), [('user', smoke.TURNS[6][0])])

    def test_loopback_probe_cannot_use_a_remote_provider_or_cli(self):
        smoke.offline('socket.connect', (None, ('127.0.0.1', 12345)))
        for event, args in [('socket.getaddrinfo', ('example.com',)),
                            ('socket.connect', (None, ('192.0.2.1', 443))),
                            ('subprocess.Popen', ('hermes',))]:
            with self.subTest(event=event), self.assertRaises(OSError):
                smoke.offline(event, args)

    def test_ci_checks_companion_and_both_phone_exports_without_publish_access(self):
        workflow = (ROOT / '.github/workflows/tests.yml').read_text(encoding='utf-8')
        self.assertIn('  companion:\n', workflow)
        for package in ('mobile', 'relay'):
            self.assertIn(f'npm --prefix {package} ci --ignore-scripts', workflow)
            self.assertIn(f'npm --prefix {package} test', workflow)
        self.assertIn('npm --prefix mobile run export', workflow)
        self.assertNotIn(': write', workflow)
        self.assertNotIn('secrets.', workflow)
        for action in re.findall(r'uses:\s+(\S+)', workflow):
            self.assertRegex(action, r'@[a-f0-9]{40}$')

    def test_installed_phone_probe_refuses_missing_transport_tests(self):
        studio = script('smoke_studio')
        result = unittest.TestResult()
        with self.assertRaises(RuntimeError):
            studio.require_phone_tests(result)
        result.testsRun = 1
        result.addSkip(self, 'transport unavailable')
        with self.assertRaises(RuntimeError):
            studio.require_phone_tests(result)
        result.skipped.clear()
        studio.require_phone_tests(result)
        result.failures.append((self, 'private failure'))
        with self.assertRaises(RuntimeError) as denied:
            studio.require_phone_tests(result)
        self.assertNotIn('private failure', str(denied.exception))

    def test_ci_pins_actions_and_smokes_before_upload(self):
        workflow = (ROOT / '.github/workflows/native.yml').read_text(encoding='utf-8')
        builds, marker, publisher = workflow.partition('\n  release:\n')
        self.assertTrue(marker)
        self.assertIn('needs: [installer, verify]', publisher)
        self.assertIn("github.ref == 'refs/heads/main'", publisher)
        self.assertIn("github.event_name == 'push'", publisher)
        self.assertIn("github.repository == 'devtonic0/devtonic-suite'", publisher)
        self.assertIn('environment: desktop-updates', publisher)
        self.assertIn('contents: write', publisher)
        self.assertNotIn('secrets.', builds)
        self.assertIn('uses: ./.github/workflows/tests.yml', builds)
        actions = re.findall(r'uses:\s+(\S+)', workflow)
        self.assertTrue(actions)
        for action in actions:
            if action != './.github/workflows/tests.yml':
                self.assertRegex(action, r'@[a-f0-9]{40}$')
        self.assertIn('contents: read', workflow)
        self.assertNotIn(': write', builds)
        self.assertEqual(builds.count('persist-credentials: false'), 2)
        self.assertIn('persist-credentials: false', publisher)
        self.assertIn('repository: devtonic0/devtonic-agent', workflow)
        self.assertIn('ref: ${{ env.AGENT_SHA }}', workflow)
        self.assertRegex(workflow, r'(?m)^  AGENT_SHA: [0-9a-f]{40}$')
        self.assertIn('  pull_request:', workflow)
        self.assertIn('  push:\n    branches: [main]', workflow)
        self.assertIn('  workflow_dispatch:', workflow)
        self.assertNotIn('--agent-sha "${{', workflow)
        self.assertIn('--agent-sha "$AGENT_SHA"', workflow)
        self.assertLess(workflow.rindex('smoke_native.py'), workflow.index('actions/upload-artifact@'))


if __name__ == '__main__':
    unittest.main()
