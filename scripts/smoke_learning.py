"""Installed, display-free Skills & Tools probe. Only the HTTP peer is simulated."""
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
from threading import Event, Thread


_TOOLS = {'suite_skills_list', 'suite_skill_view', 'suite_skill_manage', 'suite_memory', 'suite_run_tool'}
_SKILL = dict(scope='project', kind='skill', name='juniper-index', description='Check the juniper-index.',
              content='Sort the juniper-index by date.')
_MEMORY = dict(scope='project', name='orchid-table', description='Preferred orchid-table layout.',
               content='Use narrow columns for the orchid-table.')
_UPDATED = dict(_SKILL, content='Sort the juniper-index by date, then title.')


def _check_request(body, calls, index, project):
    names = {tool['function']['name'] for tool in body.get('tools') or []}
    # A disabled project turn must still be a project turn, not a second Chat-only control.
    if ('read_file' in names) != project:
        return 'Unexpected project access on the learning turn'
    if not calls:
        if names & _TOOLS:
            return 'Learning tools offered without access'
        # Each fixture name is also a marker in its description and every version of its content.
        text = json.dumps(body)
        if any(item['name'] in text for item in (_SKILL, _MEMORY)):
            return 'Saved learning data reached a turn without access'
    elif not _TOOLS <= names:
        return f'Missing learning tools: {sorted(_TOOLS - names)}'
    if index > len(calls):
        return 'Unexpected extra model request'
    if index:
        # Check the next request by call ID, never the assistant arguments or injected references.
        name, args, expected = calls[index - 1]
        results = [m['content'] for m in body['messages'] if m['role'] == 'tool'
                   and m.get('tool_call_id') == f'learn_{index - 1}']
        if len(results) != 1:
            return f'Missing or duplicate {name} receipt'
        try:
            result = json.loads(results[0])
        except (TypeError, ValueError):
            return f'Invalid {name} receipt'
        if not isinstance(result, dict) or result.get('ok') is not True:
            return f'Unsuccessful {name} receipt'
        if expected is not None and result.get('content') != expected:
            return f'Wrong saved {args["kind"]} content in {name} receipt'


@contextmanager
def _peer(Loopback, model):
    class LearningModel(Loopback):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            if self.path != '/v1/chat/completions' or body.get('model') != model:
                return self.send_error(400, 'Unexpected learning route')
            server = self.server
            index = server.rounds
            server.rounds += 1
            server.error = server.error or _check_request(body, server.calls, index, server.project)
            # End the turn on a failed check so the caller sees the specific failure, not a provider retry.
            message, reason = {'role': 'assistant', 'content': 'Checked.'}, 'stop'
            if not server.error and index < len(server.calls):
                name, args, _ = server.calls[index]
                call = {'id': f'learn_{index}', 'type': 'function', 'function': {
                    'name': name, 'arguments': json.dumps(args)}}
                if body.get('stream'):
                    call['index'] = 0
                message, reason = {'role': 'assistant', 'content': '', 'tool_calls': [call]}, 'tool_calls'
            response = {'id': f'chatcmpl-learn-{index}', 'model': model, 'created': 1}
            usage = {'prompt_tokens': 17, 'completion_tokens': 4, 'total_tokens': 21}
            if body.get('stream'):
                response['object'] = 'chat.completion.chunk'
                frames = []
                for delta, end in [(message, None), ({}, reason)]:
                    choice = {'index': 0, 'delta': delta, 'finish_reason': end}
                    frames.append('data: ' + json.dumps({**response, 'choices': [choice]}) + '\n\n')
                frames.append('data: ' + json.dumps({**response, 'choices': [], 'usage': usage}) + '\n\n')
                self.reply((''.join(frames) + 'data: [DONE]\n\n').encode(), 'text/event-stream')
            else:
                response.update(object='chat.completion', usage=usage,
                                choices=[{'index': 0, 'message': message, 'finish_reason': reason}])
                self.reply(json.dumps(response).encode())

    with ThreadingHTTPServer(('127.0.0.1', 0), LearningModel) as server:
        thread = Thread(target=server.serve_forever, args=(.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def check_learning(root, Loopback, model):
    """Run after smoke_native's offline hook and launcher preparation, in a new empty project."""
    from devtonic_suite import connections, home, preferences
    from devtonic_suite.learning_store import Library
    from devtonic_suite.project import Project
    from devtonic_suite.studio_agent import StudioSession
    from devtonic_suite.turn_plan import TurnPlan

    user = Path.cwd().resolve()
    if (Path.home().resolve() != user or Path(os.environ['HERMES_HOME']) != user / '.devtonic'
            or not root.is_relative_to(user) or any(root.iterdir())):
        raise RuntimeError('Learning probe needs a disposable home and an empty project')
    original = home.settings()
    if original[:2] != (True, 'custom') or not original[3].startswith('http://127.0.0.1:'):
        raise RuntimeError('Expected the outer loopback fixture')

    def turn(text, calls=(), *, worker=False, chat_only=False, learning=True):
        plan = TurnPlan()
        if not chat_only:
            plan.bind(Project(root), lambda kind, summary, detail: True, Event(), desktop_commands=True,
                      progress=not worker, custom_worker=worker, learning=learning)
        server.project = not chat_only
        server.calls, server.rounds, server.error = calls, 0, None
        with StudioSession(root, model, connections.runtime_provider('custom', model)) as session:
            session.configure(preferences.Preferences().runtime(), plan)
            answer = session.ask(text)
        if server.error:
            raise RuntimeError(f'{text} {server.error} (request {server.rounds})')
        if answer != 'Checked.' or server.rounds != len(calls) + 1 or plan.tool_failed:
            raise RuntimeError(f'Installed learning turn failed: {text} ({server.rounds} requests)')

    def configure(enabled):
        library = Library(Project(root))
        settings = dict(enabled=enabled, globalEnabled=False, autoReview=False)
        state = library.apply('library.configure', dict(settings, revision=library.read()['revision']))
        if not settings.items() <= state.items():
            raise RuntimeError('Could not configure project learning')

    def persisted(skill):
        entries = Library(Project(root)).read()['entries']
        for item in (skill, dict(_MEMORY, kind='memory')):
            if not any(item.items() <= row.items() and row['enabled'] is True for row in entries):
                raise RuntimeError(f'Installed learning did not persist the project {item["kind"]}')

    with _peer(Loopback, model) as server:
        try:
            home.save('custom', model, f'http://127.0.0.1:{server.server_port}/v1')
            initial = Library(Project(root)).read()
            if (initial['enabled'] is not False or initial['globalEnabled'] is not False
                    or initial['autoReview'] is not True):
                raise RuntimeError('Unexpected default learning settings')
            turn('Check the default catalog.')
            configure(True)
            turn('Remember the report format.', [
                ('suite_skill_manage', dict(_SKILL, action='create'), None),
                ('suite_memory', dict(_MEMORY, action='create'), None),
            ])
            persisted(_SKILL)
            turn('Review the report format.', [
                ('suite_skills_list', {}, None),
                ('suite_skill_view', dict(scope='project', kind='memory', name=_MEMORY['name']), _MEMORY['content']),
                ('suite_skill_view', dict(scope='project', kind='skill', name=_SKILL['name']), _SKILL['content']),
                ('suite_skill_manage', dict(_UPDATED, action='replace'), None),
            ], worker=True)
            persisted(_UPDATED)
            turn('Check without learning access.', learning=False)
            turn('Keep this chat separate.', chat_only=True)
            configure(False)
            persisted(_UPDATED)
            turn('Check the disabled catalog.')
        finally:
            home.save(*original[1:])
            if home.settings() != original:
                raise RuntimeError('Failed to restore the outer loopback route')
