"""Anonymous approval channels and disposable journals only; no selectors or sessions."""
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import current_thread, Event, Thread
import unittest
from unittest.mock import Mock, patch

from devtonic_suite import home, worker_queue, worker_runner
from devtonic_suite.project import Project, ProjectError
from devtonic_suite.worker_store import WorkerStore


class WorkerCancellationTests(unittest.TestCase):
    def setUp(self):
        user = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=user))
        keep = {k: os.environ[k] for k in ('SYSTEMROOT', 'PATH', 'TMPDIR', 'TEMP', 'TMP') if k in os.environ}
        self.enterContext(patch.dict(os.environ, keep, clear=True))
        self.enterContext(patch.object(home, '_bound', None))
        home.initialize()
        root = user / 'Fixture'
        root.mkdir()
        (root / 'scripts').mkdir()  # Gate preflight checks for a devnet launcher.
        self.project = Project(root)
        self.window = WorkerStore(self.project)
        self.run = self.window.reserve('custom', 'demo', ['Read the project queue'])
        job = dict(root=str(root), identity=self.window.identity, profile=home.current_profile(),
                   revision=list(home.revision()[1]), route=['custom', 'demo'], run=self.run, steps=None)
        self.payload = json.dumps(job).encode() + b'\n'
        self.accepted = []
        self.script = self.enterContext(patch.object(Project, 'read', return_value='pinned selector'))
        self.enterContext(patch.dict(sys.modules, {'agent.redact': Mock(redact_sensitive_text=lambda s, **kw: s)}))
        self.enterContext(patch.object(worker_queue, 'ProjectTools', side_effect=self.tools))
        self.stage = self.enterContext(patch.object(worker_runner, '_stage', side_effect=AssertionError))
        self.spawn = self.enterContext(patch('subprocess.Popen', side_effect=AssertionError))

    def tearDown(self):
        self.spawn.assert_not_called()
        self.stage.assert_not_called()

    def tools(self, project, permission, stopped):
        def call(name, args):
            for kind in ('read', 'terminal', 'output'):
                if permission(kind, args['command'], 'fixture') is not True:
                    return {'ok': False, 'error': 'Declined'}
                self.accepted.append(kind)
            return {'ok': True, 'output': '0/1 gated\nblocked  01-first: First'}
        return Mock(call=call)

    def stop_while_pending(self, mode):
        reader, writer = os.pipe()
        owner_read = self.enterContext(os.fdopen(reader, 'rb', buffering=0))
        owner_write = self.enterContext(os.fdopen(writer, 'wb', buffering=0))
        waiting = Event()
        pending_thread = None
        target = BytesIO()

        def exchange():
            fd = reader if mode == 'rb' else writer
            with worker_runner._PermissionPipe(fd, mode) as pipe:
                def pending(data):
                    nonlocal pending_thread
                    pending_thread = current_thread()
                    waiting.set()
                    if mode == 'rb':
                        return pipe.readline(data)
                    # An owner which stopped draining stdout before the prompt.
                    return pipe.write(data.ljust(2 * 1024 * 1024))

                if mode == 'rb':
                    owner_write.write(self.payload)
                    source = Mock(readline=lambda size: pipe.readline(size) if size > 8 else pending(size))
                    worker_runner.request(source, target)
                else:
                    worker_runner.request(BytesIO(self.payload), Mock(write=pending, flush=pipe.flush))

        thread = Thread(target=exchange, daemon=True)
        thread.start()
        try:
            self.assertTrue(waiting.wait(2))
            self.window.control(self.run, 'stop')
            thread.join(2)
            self.assertFalse(thread.is_alive(), 'Stop waited for owner I/O or pipe close')
            row, = self.window.rows()
            self.assertEqual((row['status'], row['results']), ('stopped', []))
            self.assertTrue(pending_thread.is_alive())
            self.assertTrue(pending_thread.daemon)
            if mode == 'rb':
                self.assertEqual(json.loads(target.getvalue())[0], 'terminal')
        finally:
            if mode == 'rb':
                owner_write.write(b'yes\n')
            else:
                owner_read.close()
            thread.join(2)
            if pending_thread:
                pending_thread.join(2)
        self.assertFalse(pending_thread.is_alive())
        self.assertEqual(self.accepted, ['read'])
        self.assertEqual(self.window.rows(), [row])

    def test_stop_from_another_window_does_not_wait_for_owner_or_accept_late_yes(self):
        self.stop_while_pending('rb')

    def test_stop_can_close_even_while_writing_to_an_unresponsive_owner(self):
        self.stop_while_pending('wb')

    def test_stopping_progress_never_requests_readiness_or_gate_approval(self):
        tool = Mock()
        tool.call.return_value = {'ok': True, 'output': '0/1 gated\nneeds gate  01-first: First'}
        approve = Mock(return_value=True)
        with patch.object(worker_queue, 'ProjectTools', return_value=tool), \
                patch('devtonic_suite.worker_gate.supported', return_value=True), \
                patch('devtonic_suite.worker_gate.run_gate', return_value=None) as gate:
            cursor = worker_queue.project_queue(self.project, approve, Mock(), progress=lambda _: 'stopping')
            with self.assertRaisesRegex(ProjectError, 'stopped'):
                cursor.repair()
        self.assertEqual([call.args[1]['command'] for call in tool.call.call_args_list],
                         ['node scripts/chain/queue.mjs --list'])
        approve.assert_not_called()
        gate.assert_not_called()

    def test_replaced_run_during_output_approval_never_shares_or_selects(self):
        waiting, reply, stale = Event(), Event(), Event()
        store = WorkerStore(self.project)
        rows = store.rows

        def snapshot():
            result = rows()
            if stale.is_set():
                # Only the run ID changed; status and route still look valid.
                result[0]['id'] = 'ab' * 16
            return result

        def approve(kind, summary, detail):
            if kind == 'output':
                waiting.set()
                reply.wait(5)
            return True

        self.enterContext(patch.object(store, 'rows', side_effect=snapshot))
        thread = Thread(target=worker_runner.execute, args=(store, self.run, None, approve),
                        kwargs={'route': ['custom', 'demo']}, daemon=True)
        thread.start()
        try:
            self.assertTrue(waiting.wait(2))
            stale.set()
            thread.join(2)
            self.assertFalse(thread.is_alive(), 'A stale selector still waited for output permission')
        finally:
            reply.set()
            thread.join(2)
        self.assertEqual(self.window.rows()[0]['detail'], 'Worker stopped.')
        self.assertEqual(self.accepted, ['read', 'terminal'])

    def test_decisions_stay_separate_and_selector_is_rechecked_after_yes(self):
        approve = Mock(side_effect=[True, True, True, False])
        cursor = worker_queue.project_queue(self.project, approve, Mock())
        self.assertEqual(cursor.remaining, ['01-first: First'])
        with self.assertRaisesRegex(ProjectError, 'Declined'):
            cursor.next()
        self.assertEqual(self.accepted, ['read', 'terminal', 'output'])

        def change(kind, summary, detail):
            if kind == 'terminal':
                self.script.return_value = 'changed'
            return True

        with self.assertRaisesRegex(ProjectError, 'queue changed'):
            worker_queue.project_queue(self.project, change, Mock())
        self.assertEqual(self.accepted, ['read', 'terminal', 'output', 'read'])

    def test_ordinary_tool_decisions_remain_exact_and_fail_closed(self):
        class ShortWrites(BytesIO):
            def write(self, data):
                return super().write(data[:5])

        target = ShortWrites()
        with patch.object(worker_runner, 'execute') as execute:
            worker_runner.request(BytesIO(self.payload + b'yes\nno\nyes!\n'), target)
        approve = execute.call_args.args[3]
        self.assertTrue(approve('read', 'read?', ''))
        self.assertTrue(approve('terminal', 'command?', '[]'))
        self.assertFalse(approve('output', 'share?', 'text'))
        self.assertFalse(approve('edit', 'edit?', 'diff'))
        self.assertFalse(approve('edit', 'again?', 'diff'))
        self.assertEqual(target.getvalue(), b'["terminal", "command?", "[]"]\n["output", "share?", "text"]\n'
                                            b'["edit", "edit?", "diff"]\n["edit", "again?", "diff"]\n')
