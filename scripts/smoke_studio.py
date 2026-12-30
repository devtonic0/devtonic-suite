"""Drive the real installed system webview. This file is not shipped."""
from base64 import b64encode
from contextlib import ExitStack
from copy import deepcopy
from hashlib import sha256
from http.server import ThreadingHTTPServer
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch


def offline_updates(payload):
    """Check the shipped crypto and update UI, never contact GitHub or execute a file."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from devtonic_suite import updates
    private = Ed25519PrivateKey.generate()
    der = private.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    updates._KEY = b64encode(der).decode()
    version = '0.1.0a999999'
    name = updates._FILES[updates._target()].format(version)
    data = b'not an executable'
    metadata = {'size': len(data), 'sha256': sha256(data).hexdigest()}
    body = json.dumps({'schema': 1, 'repo': 'devtonic0/devtonic-suite', 'version': version,
                       'commit': 'a' * 40, 'assets': {name: metadata}}).encode()
    feed = json.dumps({'payload': b64encode(body).decode(),
                       'signature': b64encode(private.sign(body)).decode()}).encode()

    def connect(host, timeout):
        connection = Mock()

        def get():
            method, path = connection.request.call_args.args
            if method != 'GET' or host != 'github.com':
                raise ValueError
            result = {'/devtonic0/devtonic-suite/releases/latest/download/update.json': feed,
                      f'/devtonic0/devtonic-suite/releases/download/v{version}/{name}': data}[path]
            stream = BytesIO(result)
            stream.status = 200
            stream.getheader = {'Content-Length': str(len(result))}.get
            return stream
        connection.getresponse.side_effect = get
        return connection

    return updates.Updater(payload, connect=connect)


def _create_history_fixture(home, project):
    electron = home / '.hermes-mission-control.json'
    fixture = json.dumps({'chatActiveByProject': {str(project): 'My chat'}, 'chatHistory': {
        f'{project}::My chat': [{'who': 'user', 'text': 'Old question'}, {'who': 'hermes', 'text': 'Desktop reply'}],
        f'{home}::My chat': [{'who': 'hermes', 'text': 'Other project'}]}})
    # Never open the destination for writing: Windows can follow a dangling
    # symlink even with 'x'. Link the completed fixture without replacing a name.
    with TemporaryDirectory(dir=home) as scratch:
        staged = Path(scratch) / 'history.json'
        staged.write_text(fixture, encoding='utf-8')
        os.link(staged, electron)
    return electron, fixture


def require_phone_tests(result):
    # Optional wheel dependencies are mandatory in every standalone build.
    if not result.testsRun or result.skipped or not result.wasSuccessful():
        failed = [case.id() for case, _ in result.errors + result.failures + result.skipped]
        raise RuntimeError(f'Installed phone checks failed or skipped: {failed}')


def check_phone_runtime():
    tests = Path(__file__).resolve().parents[1] / 'tests'
    for name in ('test_phone_link', 'test_phone_pairing', 'test_phone_store', 'test_phone_windows'):
        spec = importlib.util.spec_from_file_location(name, tests / (name + '.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        result = unittest.TestResult()
        unittest.TestLoader().loadTestsFromModule(module).run(result)
        require_phone_tests(result)


def check_worker_session(server, model):
    """Exercise the pinned Agent's actual compaction boundary without dispatching a chain."""
    from agent.conversation_compression import compress_context
    from devtonic_suite import connections, preferences
    from devtonic_suite.project import Project
    from devtonic_suite.studio_agent import StudioSession
    from devtonic_suite.turn_plan import TurnPlan

    root = Path.cwd() / 'worker fixture'
    root.mkdir()
    source = root / 'example.md'
    source.write_text('fixture original', encoding='utf-8')
    expected = {'read_file', 'edit_file', 'write_file', 'list_files', 'terminal', 'search_files', 'todo_list'}
    requests = []
    remaining = []

    def respond(peer, body, tools):
        messages = body['messages']
        index = len(requests)
        requests.append((set(tools), len(messages)))
        if index in (1, 2):
            # Check what reached the next provider request, not just the plan's counter.
            results = [m for m in messages if m['role'] == 'tool']
            if results and results[-1].get('tool_call_id') == f'step{index - 1}':
                remaining.append(json.loads(results[-1]['content']).get('model_rounds_remaining'))
        if index == 3 and (tools or 'fixture original' in str(messages) or any(m['role'] == 'tool' for m in messages)):
            return peer.send_error(400, 'Old worker access reached a chat-only turn')
        if index < 2 and tools:
            args = {'path': source.name}
            if index:
                args.update(old_string='original', new_string='updated')
            call = {'id': f'step{index}', 'type': 'function', 'function': {
                'name': 'edit_file' if index else 'read_file', 'arguments': json.dumps(args)}}
            return peer.respond(body, {'role': 'assistant', 'content': '', 'tool_calls': [call]},
                                'tool_calls', f'step{index}')
        peer.respond(body, {'role': 'assistant', 'content': 'Checked.'}, 'stop', f'step{index}')

    server.worker_request = respond
    options = {**preferences.Preferences().runtime(), 'agent.max_turns': 3, 'agent.tool_use_enforcement': 'auto',
               'compression.enabled': True}
    with StudioSession(root, model, connections.runtime_provider('custom', model)) as session:
        plan = TurnPlan()
        plan.bind(Project(root), lambda kind, *_: kind in ('read', 'edit'), threading.Event(),
                  gated=True, stage_id='01-baseline')
        execute = plan.execute

        def after_read(message, messages, task_id, api_call_count=0):
            execute(message, messages, task_id, api_call_count)
            if api_call_count != 1:
                return
            agent = session._agent

            def summarize(items, **kwargs):
                # Replace summary generation only. Let Agent rebuild and commit the new request state.
                agent.context_compressor._last_compression_made_progress = True
                return deepcopy(items[-3:])

            with patch.object(agent.context_compressor, 'compress', side_effect=summarize):
                shorter, _ = compress_context(agent, messages, '', task_id=task_id, force=True)
            messages[:] = shorter

        plan.execute = after_read
        session.resume([(role, 'Older context. ' * 120) for _ in range(10) for role in ('user', 'assistant')])
        session.configure(options, plan)
        if (session.ask('Check the worker assignment.') != 'Checked.' or len(requests) != 3
                or requests[1][1] >= requests[0][1] or any(names != expected for names, _ in requests)
                or plan.tool_failed or plan.edits != [source.name] or source.read_text() != 'fixture updated'):
            raise RuntimeError('Installed worker lost project tools or edit state across compaction')
        if remaining != [2, 1]:
            raise RuntimeError('Installed worker lost model-round warnings across compaction')
        session.configure({**options, 'agent.tool_use_enforcement': 'never'}, TurnPlan())
        if (session.ask('Hello again.') != 'Checked.' or len(requests) != 4 or requests[-1][0]
                or session._agent._execute_tool_calls is not None):
            raise RuntimeError('Installed worker retained project access on a chat-only turn')


def probe(payload):
    home = Path.cwd().resolve()
    profile = home / 'hermes_home'
    if (Path.home().resolve() != home or Path(os.environ['HERMES_HOME']).resolve() != profile
            or Path(sys.prefix).resolve() != payload / 'python' or not sys.flags.isolated):
        raise RuntimeError('Expected isolated home and installed interpreter')
    helpers = runpy.run_path(str(Path(__file__).with_name('smoke_native.py')))
    sys.addaudithook(helpers['offline'])
    os.environ.update(OPENAI_API_KEY='fixture-only', HERMES_DATA_DIR_SUFFIX='-other')
    runpy.run_path(str(payload / 'launch.py'))['prepare']()
    import wx
    import wx.html2 as html
    from devtonic_suite.desktop import Desktop
    from devtonic_suite.window_chrome import create_app
    from devtonic_suite import home as suite_home
    if 'OPENAI_API_KEY' in os.environ or Path(os.environ['HERMES_HOME']) != home / '.devtonic':
        raise RuntimeError('Inherited another account')
    check_phone_runtime()

    project = home / 'sample project'
    project.mkdir()
    (project / 'hello.py').write_text('greeting = "Hello"\n', encoding='utf-8')
    (project / 'example').write_text('#!/usr/bin/env python3\ngreeting_label = "Hello"\nvalue = ', encoding='utf-8')
    (project / 'large.js').write_text('let count = ;\n' + 'count += 1;\n' * 13000, encoding='utf-8')
    tracker = project / 'devtonic.config.json'
    tracker.write_text(json.dumps({'notes': 'Desktop note', 'todos': [], 'untouched': [1, 2],
        'phases': [{'name': 'Ship', 'id': 'stable', 'status': 'active'}],
        'architecture': {'layers': [{'name': 'App', 'items': [{'name': 'Entry point',
            'refs': [{'file': 'hello.py', 'line': 1}]}]}]}, 'features': [{'name': 'Conversation'}]}), encoding='utf-8')
    electron, fixture = _create_history_fixture(home, project)
    suite_home._write(suite_home.active_home() / 'electron-history', 'on')
    script = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
    release = threading.Event()
    finish_plan = threading.Event()
    rounds = []
    access_rounds = []
    decisions = []
    worker_prompts = []

    class QueuedTurn(helpers['Loopback']):
        def do_POST(self):
            if not self.server.requests:
                return super().do_POST()
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            index = len(rounds)
            messages = body['messages']
            users = [m['content'] for m in messages if m['role'] == 'user']
            tools = [row['function']['name'] for row in body.get('tools', [])]
            if hasattr(self.server, 'worker_request'):
                return self.server.worker_request(self, body, tools)
            if users and users[0] == 'Update the greeting.':
                return self.project_request(body, users, tools)
            if (self.path != '/v1/chat/completions' or body['model'] != helpers['OTHER_MODEL']
                    or users != ['Plan the work.'] or tools != ['todo_list'] or index > 2
                    or not any(m['role'] == 'system' and 'Give a direct, short answer' in m['content'] for m in messages)):
                return self.send_error(400, 'Unexpected tool surface, history, personality or model')
            if index == 1 and not finish_plan.wait(30):
                return self.send_error(408, 'No live task update')
            rounds.append(index)
            if index < 2:
                row = {'id': 'check', 'content': 'Verify the checklist', 'status': 'completed' if index else 'in_progress'}
                call = {'id': f'call_{index}', 'type': 'function', 'function': {'name': 'todo_list',
                        'arguments': json.dumps({'todos': [row], 'merge': bool(index)})}}
                message = {'role': 'assistant', 'content': '', 'tool_calls': [call]}
                reason = 'tool_calls'
            else:
                message = {'role': 'assistant', 'content': 'Plan ready.\nDEVTONIC_ENV_REQUEST: EXAMPLE_SERVICE_URL'}
                reason = 'stop'
            self.respond(body, message, reason, f'plan{index}')

        def project_request(self, body, users, tools):
            index = len(access_rounds)
            followup = index >= 3
            expected = ['Update the greeting.'] + (['Read again.'] if followup else [])
            if (users != expected or body['model'] != helpers['MODEL'] or index > 4 or set(tools) != {
                    'list_files', 'search_files', 'read_file', 'edit_file', 'write_file', 'terminal',
                    'start_worker_chain'}):
                return self.send_error(400, 'Wrong project tools, conversation or model')
            results = [json.loads(m['content']) for m in body['messages'] if m['role'] == 'tool']
            if (len(results) != (index - 3 if followup else index)
                    or index == 1 and results[-1].get('content') != 'greeting = "Hello"\n'
                    or index == 2 and not results[-1].get('ok')
                    or index == 4 and 'denied' not in results[-1].get('error', '').lower()):
                return self.send_error(400, 'Wrong tool result, denial or history')
            access_rounds.append(index)
            if index in (2, 4):
                text = 'Greeting updated.' if index == 2 else 'Read declined.'
                return self.respond(body, {'role': 'assistant', 'content': text}, 'stop', f'access{index}')
            args = {'path': 'hello.py'}
            if index == 1:
                args.update(old_string='Hello', new_string='Welcome')
            call = {'id': f'file_{index}', 'type': 'function', 'function': {
                'name': 'edit_file' if index == 1 else 'read_file', 'arguments': json.dumps(args)}}
            self.respond(body, {'role': 'assistant', 'content': '', 'tool_calls': [call]}, 'tool_calls', f'access{index}')

        def respond(self, body, message, reason, identifier):
            response = {'id': 'chatcmpl-' + identifier, 'model': body['model'], 'created': 1}
            usage = {'prompt_tokens': 17, 'completion_tokens': 4, 'total_tokens': 21}
            if body.get('stream'):
                if reason == 'tool_calls':
                    message['tool_calls'][0]['index'] = 0
                response['object'] = 'chat.completion.chunk'
                frames = []
                for delta, end in [(message, None), ({}, reason)]:
                    response['choices'] = [{'index': 0, 'delta': delta, 'finish_reason': end}]
                    frames.append('data: ' + json.dumps(response) + '\n\n')
                frames.append('data: ' + json.dumps({**response, 'choices': [], 'usage': usage}) + '\n\n')
                self.reply((''.join(frames) + 'data: [DONE]\n\n').encode(), 'text/event-stream')
            else:
                response.update(object='chat.completion', usage=usage,
                                choices=[{'index': 0, 'message': message, 'finish_reason': reason}])
                self.reply(json.dumps(response).encode())

        def complete(self, index, body):
            if not release.wait(45):
                self.send_error(408, 'Queue probe not completed')
                return
            super().complete(index, body)

    with ThreadingHTTPServer(('127.0.0.1', 0), QueuedTurn) as server, ExitStack() as cleanup:
        server.requests = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cleanup.callback(server.shutdown)
        endpoint = f'http://127.0.0.1:{server.server_port}/v1'
        script = script.replace('LOCAL_TEST_ENDPOINT', endpoint)
        app = create_app(wx)
        temp = home / 'temp'
        temp.mkdir()
        os.environ.update(TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp))
        updates = offline_updates(payload)
        updates.start()
        window = Desktop(payload, project=project, updates=updates)
        window.worker.studio.chains.spawn = Mock(side_effect=AssertionError('No worker launches in smoke tests'))
        review = window.decision

        def decline_chain():
            # Exercise the shipped panel on each OS, never a renderer-supplied decision.
            frame = window.frame
            panel = frame.FindWindowByName('Suite review', frame)
            if not panel or not panel.IsShownOnScreen() or panel.GetParent() != frame:
                frame.Close(True)
                return
            deny = panel.FindWindow(wx.ID_CANCEL)
            worker_prompts.append(not window.view.GetParent().IsEnabled() and deny.IsShownOnScreen()
                                  and not panel.FindWindow(wx.ID_YES))
            event = wx.CommandEvent(wx.EVT_BUTTON.typeId, deny.GetId())
            event.SetEventObject(deny)
            deny.ProcessWindowEvent(event)

        def decide(title, description, label, *, always=None):
            if title == 'Start this worker chain?':
                wx.CallLater(150, decline_chain)
                rejected = review(title, description, label, always=always) is False
                worker_prompts.append(rejected and window.view.GetParent().IsEnabled() and always is None
                                      and 'scripts/chain/queue.mjs' in description and str(project) in description
                                      and helpers['MODEL'] in description)
                return False
            # No dialog for the initial read + edit. The later turn explicitly
            # enables strict review and declines the read in the same chat.
            if (always != 'Always allow' or str(project) not in description or helpers['MODEL'] not in description
                    or len(access_rounds) != 4 or label != 'Allow reads this turn'):
                raise AssertionError('Unexpected permission prompt')
            decisions.append(label)
            return False
        window.decision = decide  # Only for this isolated fixture, never the installed launcher.
        if not window.state['agent']:
            raise RuntimeError('Missing installed Agent provenance')
        if sys.platform == 'linux':
            import ctypes
            gtk = ctypes.CDLL('libgtk-3.so.0')
            gtk.g_get_prgname.restype = gtk.gdk_get_program_class.restype = ctypes.c_char_p
            # GetIcon() queries the system size, not the installed 256 px icon.
            icon = window.frame.GetIcons().GetIcon(wx.Size(256, 256))
            if (gtk.g_get_prgname() != b'devtonic-suite' or gtk.gdk_get_program_class() != b'Devtonic-suite'
                    or not icon.IsOk()):
                raise RuntimeError('Installed workspace does not match the Suite desktop launcher')
        results = []

        def close_saved(retries=60):
            if not window.closed:
                if (window.pending or window.dirty) and retries:
                    wx.CallLater(60, close_saved, retries - 1)
                else:
                    window.frame.Close(True)

        def on_title(event):
            title = event.GetString()
            if title.startswith('probe:'):
                print(title, flush=True)
                results.append(title)
                if title == 'probe: Agent reply':
                    release.set()
                if title == 'probe: finish checklist':
                    finish_plan.set()
                if title.startswith(('probe: passed', 'probe: failed')):
                    release.set()
                    finish_plan.set()
                    if title == 'probe: passed':
                        wx.CallLater(500, close_saved)
                    else:
                        wx.CallAfter(window.frame.Close, True)

        def start():
            if window.ready:
                window.view.RunScriptAsync(script)
            elif not window.closed:
                wx.CallLater(80, start)

        window.view.Bind(html.EVT_WEBVIEW_TITLE_CHANGED, on_title)
        timeout = wx.CallLater(80000, window.frame.Close, True)
        wx.CallLater(80, start)
        app.MainLoop()
        updates.stop()
        timeout.Stop()
        if not results or results[-1] != 'probe: passed' or server.requests != [helpers['expected_history'](0)]:
            raise RuntimeError(f'Installed webview failed: {results[-3:]} ({len(server.requests)} requests)')
        if updates.action('status')['enabled']:
            raise RuntimeError('Unable to turn off updates from Settings')
        if worker_prompts != [True, True] or window.worker.studio.chains.spawn.called:
            raise RuntimeError('Expected exactly one declined queue prompt and no dispatch')
        saved = json.loads(tracker.read_text(encoding='utf-8'))
        if (saved['todos'][0]['text'] != 'Check the installed build' or saved['notes'] != 'Shared note'
                or saved['phases'] != [{'name': 'Ship', 'id': 'stable', 'status': 'done'}]
                or saved['untouched'] != [1, 2] or (project / 'devtonic-progress.json').exists()
                or electron.read_text(encoding='utf-8') != fixture):
            raise RuntimeError('Project continuity failed')
        from agent.credential_sources import adopt_external_logins_enabled
        from hermes_cli.auth import _global_auth_file_path
        if adopt_external_logins_enabled() or _global_auth_file_path() is not None or any(profile.iterdir()):
            raise RuntimeError('Unexpected external credential fallback')
        if suite_home.settings() != (True, 'custom', helpers['MODEL'], endpoint):
            raise RuntimeError('Setup did not persist the selected local model')
        from devtonic_suite.usage import read_usage, usage_path
        totals = read_usage(usage_path()).report(7).total
        if not (project / 'example').read_text(encoding='utf-8').endswith('value = greeting_label'):
            raise RuntimeError('Editor did not save the accepted prediction')
        if access_rounds != list(range(5)) or decisions != ['Allow reads this turn'] or 'Welcome' not in (project / 'hello.py').read_text():
            raise RuntimeError('Project tools/turn consent failed')
        calls = 1 + len(rounds) + len(access_rounds)
        if rounds != [0, 1, 2] or totals.buckets != (17 * calls, 4 * calls, 0, 0) or totals.calls != calls:
            raise RuntimeError(f'Unexpected installed usage counters: {totals.buckets}, {totals.calls}')
        if window.dirty or window.worker.thread.is_alive():
            raise RuntimeError('Workspace could not save before close')
        from devtonic_suite.workspace_store import WorkspaceStore
        from devtonic_suite.studio import Studio
        from devtonic_suite.studio_chat import ChatController
        restored = Studio(ChatController(approve=decide), store=WorkspaceStore())
        try:
            restored.reopen()
            state = restored.state()
            view = state['workspace']['view']
            if (state['project'] != project.name or len(state['chat']['chats']) != 2
                    or state['chat']['chats'][0]['name'] != 'Colour notes'
                    or not any(m['text'] == 'Cobalt.' for m in state['chat']['messages'])
                    or view['drafts'].get(str(state['chat']['id'])) != 'Reopen this draft'
                    or view['editor']['path'] != 'hello.py' or 'code' not in view['layout']
                    or state['chat']['busy'] or state['chat']['pending']):
                raise RuntimeError('Workspace not restored correctly')
        finally:
            restored.close()
        print('Restored installed workspace, both chats, draft, layout and file without dispatch.')
        from devtonic_suite.preferences import Preferences
        if not Preferences().read()['routes']['custom']['enabled'] or (project / '.env').exists():
            raise RuntimeError('Unexpected Config or project variable state')
        check_worker_session(server, helpers['MODEL'])
        print('Installed worker session passed: tools and edit after compaction, then chat-only isolation.')
        print('Installed webview passed: setup, update notice, editor, Git, Map, Notes, Usage, Progress, Mission, History, Browser panel, queue, chats, Config, Auto, Tasks, variable requests, automatic edit, strict read denial, Google setup, permission controls, QR and loopback link.')


if __name__ == '__main__':
    probe(Path(sys.argv[1]).resolve(strict=True))
