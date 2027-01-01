"""Only user-facing workspace state crosses a restart, never a live Agent session."""
import json
import re

from . import preferences, profile
from .project import ProjectError, _relative, check_private_text
from .studio_files import _path
from .worker_store import FINAL, run_id


_INVALID = 'Cannot restore that workspace safely. Reopen the folder or forget its saved workspace.'
_VIEW = 'Could not save this workspace view. Check the draft length and remove private data.'
_CHAT_BYTES = 240 * 1024
_OMITTED = 'Message omitted from saved history because it exceeds 240 KiB.'


def valid_request(name, args):
    if name in ('workspace.recent', 'workspace.new', 'workspace.close'):
        return not args
    if name in ('workspace.open', 'workspace.forget'):
        return ((args.keys() == {'id'} or name == 'workspace.open' and args.keys() == {'id', 'slot'}
                 and type(args['slot']) is int and 1 <= args['slot'] <= 16) and isinstance(args['id'], str)
                and bool(re.fullmatch('[a-zA-Z0-9_-]{8,96}', args['id'])))
    return name == 'workspace.view' and args.keys() in ({'editor'}, {'layout'}, {'drafts'})


def _text(value, limit):
    if not isinstance(value, str) or len(value.encode('utf-8')) > limit or '\x00' in value:
        raise ValueError
    check_private_text(value)
    return value


def _layout(raw):
    """Persist pane geometry and module identifiers, not arbitrary tab data."""
    def node(item, depth=0):
        if not isinstance(item, dict) or depth > 24:
            raise ValueError
        output = {}
        if depth:
            size = item.get('size')
            if type(size) not in (float, int) or not 0 < size < 1_000_000:
                raise ValueError
            output['size'] = size
        if item.get('mode') in ('vertical', 'horizontal') and isinstance(item.get('children'), list):
            return dict(output, mode=item['mode'], children=[node(child, depth+1) for child in item['children']])
        tabs = item['tabs']
        if not depth or not isinstance(tabs, list) or not tabs:
            raise ValueError
        names = [row['id'] for row in tabs]
        if any(not isinstance(name, str) or not re.fullmatch('[a-z]{1,24}', name) for name in names):
            raise ValueError
        return dict(output, tabs=[{'id': name} for name in names],
                    activeId=item.get('activeId') if item.get('activeId') in names else names[0])
    data = json.loads(_text(raw, 65536), object_pairs_hook=profile._unique)
    return json.dumps({'dockbox': node(data['dockbox'])}, separators=(',', ':'))


def view_data(fields, chat_ids):
    try:
        data = {}
        if not isinstance(fields, dict) or fields.keys() - {'editor', 'drafts', 'layout'}:
            raise ValueError
        if 'drafts' in fields:
            drafts = fields['drafts']
            if not isinstance(drafts, dict) or not drafts.keys() <= {str(i) for i in chat_ids}:
                raise ValueError
            data['drafts'] = {i: _text(value, 65536) for i, value in drafts.items()}
        if 'editor' in fields:
            editor = fields['editor']
            if (not isinstance(editor, dict) or editor.keys() != {'path', 'cursor', 'recent'}
                    or type(editor['cursor']) is not int or not 0 <= editor['cursor'] <= 262144
                    or not isinstance(editor['recent'], list) or len(editor['recent']) > 10):
                raise ValueError
            for path in [editor['path'], *editor['recent']]:
                _relative(_path(path))
            data['editor'] = editor.copy()
        if 'layout' in fields:
            data['layout'] = _layout(fields['layout'])
        return data
    except (ValueError, TypeError, KeyError, RecursionError):
        raise ProjectError(_VIEW) from None


def messages_for_disk(messages):
    # Budget in UTF-8 bytes, independently per chat. Never serialize the Agent's
    # request history, intermediate replies, command results or review payloads.
    rows = []
    remaining = _CHAT_BYTES
    for row in reversed(messages[-120:]):
        who = row.get('who')
        if who not in ('user', 'hermes', 'system', 'worker'):
            continue
        text = row.get('text')
        if not isinstance(text, str) or not text:
            break
        # Only replace messages that could never fit. A non-activity system
        # notice breaks the pending question/reply pair, including on re-save.
        if len(text) > _CHAT_BYTES or len(text.encode('utf-8')) > _CHAT_BYTES:
            who, text = 'system', _OMITTED
        size = len(text.encode('utf-8'))
        if size > remaining:
            break
        _text(text, remaining)
        clean = {'who': who, 'text': text}
        if who == 'worker':
            if not run_id(row.get('run')) or row.get('status') not in ('starting', *FINAL):
                raise ValueError
            clean.update(run=row['run'], status=row['status'])
        if who == 'user' and row.get('remote') is True:
            clean['remote'] = True
        if who == 'system' and text != _OMITTED and row.get('activity') is True:
            clean['activity'] = True
        if who == 'hermes' and profile.public_route(row.get('provider'), row.get('model')):
            clean.update(provider=row['provider'], model=row['model'])
        if who == 'hermes' and run_id(row.get('gitRun')):
            clean['gitRun'] = row['gitRun']
        rows.append(clean)
        remaining -= size
    return rows[::-1]


def check_workers(items):
    """Use the same pending-ID bounds and single-chat ownership on save and restore."""
    seen = set()
    for row in items:
        pending = row.get('workers', [])
        if not isinstance(pending, list) or len(pending) > 12:
            raise ValueError
        for run in pending:
            if not run_id(run) or run in seen:
                raise ValueError
            seen.add(run)


def restore(snapshot):
    """Validate disk input before changing any controller or touching the project."""
    if not snapshot:
        return None, {}
    try:
        chat, view = snapshot['chat'], snapshot['view']
        pins = chat.get('pins', {})
        if (not isinstance(pins, dict) or pins.keys() - {'effort'} not in (set(), {'provider', 'model'})
                or 'model' in pins and not profile.public_route(pins['provider'], pins['model'])
                or 'effort' in pins and pins['effort'] not in preferences.LIVE['agent.reasoning_effort']):
            raise ValueError
        items, active = chat['items'], chat['active']
        if not isinstance(items, list) or not 1 <= len(items) <= 8 or type(active) is not int:
            raise ValueError
        ids = set()
        for row in items:
            key = row['id']
            title = _text(row['name'], 400)
            route = row['provider'], row['model']
            if (type(key) is not int or not 0 < key < 2**52 or key in ids or not title.strip()
                    or not title.isprintable() or len(title) > 80 or type(row['turn']) is not int
                    or not 0 <= row['turn'] < 2**52 or type(row['ask']) is not bool
                    or type(row.get('ownRoute', False)) is not bool or row.get('ownRoute') and not route[0]
                    or route != ('', '') and not profile.public_route(*route)
                    or not isinstance(row['messages'], list) or messages_for_disk(row['messages']) != row['messages']):
                raise ValueError
            ids.add(key)
        check_workers(items)
        if active not in ids:
            raise ValueError
        return chat, view_data(view, ids)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        raise ProjectError(_INVALID) from None


def context_for(chat):
    """Only recent, complete pairs on this exact route can be offered for review."""
    pairs = []
    budget = 32768
    question = None
    for row in chat.messages:
        if row['who'] == 'user':
            question = None if row.get('remote') else row['text']
        elif row['who'] == 'hermes':
            if (row.get('provider'), row.get('model')) != (chat.provider, chat.model):
                pairs.clear()
            elif question:
                pairs.append((question, row['text']))
            question = None
        elif row['who'] != 'worker' and not row.get('activity'):
            question = None
    history = []
    for prompt, reply in reversed(pairs[-12:]):
        budget -= len(prompt) + len(reply)
        if budget < 0:
            break
        history[:0] = [('user', prompt), ('assistant', reply)]
    return history
