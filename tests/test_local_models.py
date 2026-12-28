"""No real daemon, home, project, or network required."""
import json
from pathlib import Path
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import patch

from devtonic_suite import local_models as local
from devtonic_suite.project import ProjectError
from devtonic_suite.studio import decode


SMALL = 'qwen3.5:0.8b'
LARGE = 'qwen3-coder:30b'
GIB = 1024 ** 3


class LocalTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.root))
        self.calls = []
        self.present = False
        self.hold = Event()
        self.addCleanup(self.hold.set)

    def test_recommendations_reserve_space_for_context_and_never_double_count_gpu_memory(self):
        for ram, threads, best in [(8, 4, SMALL), (128, 32, LARGE)]:
            rows = local.options(ram * GIB, 70 * GIB, threads, {})
            self.assertEqual([m['id'] for m in rows if m['suggested']], [best])
            self.assertEqual(rows[0]['id'], best)
        self.assertFalse(any(m['suggested'] for m in local.options(None, None, 4, {})))
        rows = local.options(32 * GIB, GIB, 8, {SMALL: 123})
        self.assertTrue(rows[0]['installed'])
        self.assertTrue(all(m['blocked'] for m in rows if not m['installed']))

    def test_bridge_rejects_renderer_hosts_commands_cloud_and_unknown_pull_targets(self):
        def request(action, **args):
            raw = dict(token='x', name='local.' + action, epoch=0, id=1, args=args)
            return decode(json.dumps(raw), 'x')
        for name in ('list', 'start', 'status'):
            self.assertIsNotNone(request(name))
            self.assertIsNone(request(name, endpoint='http://other.invalid'))
        self.assertIsNotNone(request('pull', model=SMALL))
        self.assertIsNotNone(request('cancel', job=1))
        self.assertIsNone(request('cancel', job=True))
        self.assertIsNone(request('start', path='project/ollama'))
        for model in ('arbitrary:1b', '../evil', 'model:cloud', 'user/model', 1, [], None):
            self.assertIsNone(request('pull', model=model))
        for model in ('http://other/a', 'abc:cloud', 'abc:1b-cloud', '-version', 'a;bad', 'x:online', 'sk-test'):
            self.assertIsNone(request('run', model=model))

    def test_inventory_ignores_remote_and_embedding_models_and_does_not_trust_model_names(self):
        models = [{'name': SMALL, 'size': 123}, {'name': 'other:latest', 'size': 456},
                  {'name': 'x:cloud', 'size': 42}, {'name': 'x:latest', 'remote_host': 'remote', 'size': 100},
                  {'name': 'x:online', 'size': 45}, {'name': 'https://host', 'size': 156},
                  {'name': 'bad name:1', 'size': 56}, {'name': 'no-size', 'size': 0}, None]
        self.assertEqual(local.installed({'models': models}), {SMALL: 123, 'other:latest': 456})
        for data in ({'capabilities': ['embedding']}, {'remote_model': 'remote'},
                     {'model_info': {'llama.context_length': 8192}}, {'parameters': 'num_ctx 4096'}):
            with self.assertRaises(ProjectError):
                local.check_model(data)

    def exchange(self, path, body=None, **kwargs):
        self.calls.append((path, body))
        if path == '/api/tags':
            return {'models': [{'name': SMALL, 'size': 123}] if self.present else []}
        if path == '/api/pull':
            self.present = True
            kwargs['progress']({'status': 'pulling', 'total': 100, 'completed': 40, 'digest': 'sha256:1234'})
            self.hold.wait(3)
            return {'status': 'success'}
        if path == '/api/show':
            return {'capabilities': ['completion'], 'model_info': {'qwen.context_length': 131072}}
        if path == '/api/generate':
            return {'done': True, 'model': SMALL}
        if path == '/api/ps':
            return {'models': [{'name': SMALL, 'context_length': 65536}]}
        raise AssertionError(path)

    def wait(self, service, phase=None):
        for _ in range(300):
            state = service.status()
            if state['phase'] == phase or not state['busy']:
                return state
            time.sleep(.01)
        self.fail('Job did not finish')

    def service(self):
        self.enterContext(patch.object(local, 'hardware', return_value=(32 * GIB, 70 * GIB, 8)))
        self.enterContext(patch.object(local, 'exchange', side_effect=self.exchange))
        return local.Library()

    def test_download_requires_consent_progress_and_verified_load(self):
        service = self.service()
        self.assertFalse(service.begin('pull', SMALL, lambda text: False))
        self.assertFalse(any(path == '/api/pull' for path, _ in self.calls))
        state = service.begin('pull', SMALL, lambda text: SMALL in text and 'GB' in text)
        self.assertTrue(state['busy'])
        self.hold.set()
        done = self.wait(service)
        self.assertEqual(done['phase'], 'ready', done)
        self.assertEqual(done['model'], SMALL)
        self.assertEqual([body['model'] for path, body in self.calls if path == '/api/pull'], [SMALL])
        warm = next(body for path, body in self.calls if path == '/api/generate')
        self.assertFalse(warm.get('prompt'))
        self.assertGreaterEqual(warm['options']['num_ctx'], 64000)
        self.assertNotIn('prompt', str(done))
        service.begin('run', SMALL, lambda text: True)
        self.assertEqual(self.wait(service)['phase'], 'ready')
        self.assertEqual(sum(path == '/api/pull' for path, _ in self.calls), 1)

    def test_cancel_and_competing_actions_cannot_launch_or_adopt_a_different_job(self):
        service = self.service()
        state = service.begin('pull', SMALL, lambda text: True)
        for _ in range(200):
            if service.status()['completed'] == 40:
                break
            time.sleep(.01)
        self.assertEqual(service.status()['completed'], 40)
        self.assertFalse(service.cancel(state['job'] + 1))
        with self.assertRaises(ProjectError):
            service.begin('run', LARGE, lambda text: True)
        self.assertTrue(service.cancel(state['job']))
        self.hold.set()
        self.assertEqual(self.wait(service)['phase'], 'cancelled')
        self.assertFalse(any(path == '/api/generate' for path, _ in self.calls))

    def test_an_absent_model_is_not_downloaded_by_run_and_transport_errors_are_redacted(self):
        service = self.service()
        service.begin('run', 'absent:latest', lambda text: True)
        self.assertEqual(self.wait(service)['phase'], 'error')
        self.assertEqual([path for path, _ in self.calls], ['/api/tags'])
        with patch.object(local, 'exchange', side_effect=OSError('confidential diagnostics')):
            service.begin('run', SMALL, lambda text: True)
            done = self.wait(service)
        self.assertEqual(done['phase'], 'error')
        self.assertNotIn('confidential', str(done))

    def test_installed_binary_only_no_shell_path_lookup_or_inherited_agent_environment(self):
        with patch.dict('os.environ', {'PATH': str(self.root), 'OPENAI_API_KEY': 'fixture', 'OLLAMA_HOST': 'bad'}):
            (self.root / 'ollama').touch(mode=0o755)
            self.assertNotEqual(local.executable(), self.root / 'ollama')
            env = local.server_env()
            self.assertEqual(env['OLLAMA_HOST'], '127.0.0.1:11434')
            self.assertEqual(env['OLLAMA_NO_CLOUD'], '1')
            self.assertNotIn('OPENAI_API_KEY', env)
            self.assertNotIn('HERMES_HOME', env)
