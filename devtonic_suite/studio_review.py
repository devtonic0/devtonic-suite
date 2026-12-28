"""One-shot file review for the native Studio bridge, without GUI dependencies."""
from dataclasses import dataclass, field
from secrets import token_hex
from weakref import finalize

from .project import ProjectError, review_writes_supported
from .review import MAX_FILES, MAX_HISTORY, Proposal, Receipt, Reply, Request, validate_selection
from .runtime import valid_route


_STALE = 'Review changed. Check the current selection and try again.'
_CLEAN = 'Save or discard unsaved edits in Code first.'
_SELECT = {
    'review.add': {'path', 'revision', 'dirty'},
    'review.remove': {'path'},
    'review.edit': set(),
    'review.preview': {'draft', 'dirty'},
    'review.send': {'draft', 'dirty', 'confirmed'},
}
_FIELDS = {
    **_SELECT,
    'review.cancel': set(),
    'review.show': {'path'},
    'review.reject': {'path'},
    'review.accept': {'path', 'dirty'},
    'review.saved': {'turn', 'path'},
    'review.compare': {'turn', 'path'},
}


@dataclass
class _History:
    turn: int = 0
    answer: str | None = None
    receipts: list[Receipt] = field(default_factory=list)


def _scope(chat):
    return chat.active, chat.turn, chat.provider, chat.model


def _destination(chat):
    return (isinstance(chat.provider, str) and isinstance(chat.model, str)
            and valid_route(chat.provider, chat.model)
            and 'auto' not in (chat.provider.casefold(), chat.model.casefold()))


def _summary(proposal):
    # The first two lines are filenames, not edits. Content can itself start with +++ or ---.
    lines = proposal.diff.splitlines()[2:]
    return {'path': proposal.before.path.as_posix(), 'added': sum(s.startswith('+') for s in lines),
            'removed': sum(s.startswith('-') for s in lines)}


def _key(receipt):
    return {'turn': receipt.turn, 'path': receipt.saved.path.as_posix()}


class ReviewController:
    """Only validated answers and verified saves survive a conversation switch."""

    def __init__(self):
        self._project = self._scope = None
        self._history = {}
        self._clear()

    def _clear(self):
        self._version = token_hex(16)
        self._documents = self._changes = ()
        self._preview = self._sent = self._shown = self._comparison = None

    def _sync(self, chat):
        if self._project is not chat.project:
            self._history.clear()
            self._project = chat.project
            self._scope = None
        # Only successful reviews have a receive callback. Stop and errors also
        # retire their snapshots, but not until Workspace releases the slot.
        if self._scope != _scope(chat) or (self._sent is not None and not chat.workspace.reviewing):
            self._clear()
            self._scope = _scope(chat)

    def state(self, chat):
        self._sync(chat)
        history = self._history.get(chat.active, _History())
        request, shown = self._preview, self._shown
        running = chat.workspace.reviewing
        view = None
        if isinstance(shown, Proposal):
            view = {'kind': 'proposal', 'path': shown.before.path.as_posix(), 'turn': chat.turn, 'diff': shown.diff}
        elif isinstance(shown, Receipt):
            view = {**_key(shown), 'kind': 'compare' if self._comparison is not None else 'saved',
                    'diff': self._comparison if self._comparison is not None else shown.diff}
        return {
            'version': self._version, 'turn': chat.turn,
            # Keep Code available to open the next file while assembling a selection.
            'locked': bool(request or self._changes or running),
            'blocked': chat.blocked, 'running': running, 'stopping': running and chat.workspace.stopping,
            'writable': review_writes_supported(), 'routeReady': _destination(chat), 'limit': MAX_FILES,
            'files': [{'path': d.path.as_posix(), 'bytes': len(d.text.encode())} for d in self._documents],
            'preview': None if request is None else {
                'provider': request.provider, 'model': request.model, 'draft': request.prompt, 'message': request.message,
            },
            'reply': None if history.answer is None else {'turn': history.turn, 'answer': history.answer},
            'changes': [_summary(item) for item in self._changes],
            'history': [_key(item) for item in history.receipts], 'view': view,
        }

    def handle(self, name, args, chat, files):
        self._sync(chat)
        if chat.project is None:
            raise ProjectError('Open a project folder first.')
        # Dock removal can queue behind a request whose next version has not
        # reached the renderer. It may only discard work in the originating chat.
        if name == 'review.close':
            if (not isinstance(args, dict) or args.keys() != {'id'}
                    or type(args['id']) is not int or args['id'] != chat.active):
                raise ProjectError(_STALE)
            name, args = 'review.cancel', {'version': self._version}
        if (not isinstance(name, str) or name not in _FIELDS or not isinstance(args, dict)
                or args.get('version') != self._version):
            raise ProjectError(_STALE)
        # A second selection attempt, even a failed one, must retire the exact
        # preview it came from. A delayed event from an older view cannot do so.
        preview = self._preview
        if name in _SELECT and preview is not None:
            self._preview = None
            self._version = token_hex(16)
        if (args.keys() != _FIELDS[name] | {'version'}
                or 'path' in args and not isinstance(args['path'], str)
                or 'turn' in args and type(args['turn']) is not int):
            raise ProjectError(_STALE)
        if 'dirty' in args and args['dirty'] is not False:
            raise ProjectError(_CLEAN)
        if name == 'review.cancel':
            if chat.workspace.reviewing:
                chat.workspace.stop()
            self._clear()
            return
        if chat.workspace.reviewing:
            raise ProjectError('Wait for this review to finish or stop it.')
        if name in ('review.saved', 'review.compare'):
            self._saved(name, args, chat)
        elif chat.blocked:
            raise ProjectError('Finish chat and clear the queue before reviewing files.')
        elif name in _SELECT and not self._changes:
            self._select(name, args, chat, files, preview)
        elif name in ('review.show', 'review.accept', 'review.reject'):
            self._decide(name, args['path'], chat)
        else:
            raise ProjectError(_STALE)

    def _select(self, name, args, chat, files, preview):
        if name == 'review.edit':
            if preview is None:
                raise ProjectError(_STALE)
            return  # handle() retired the preview without dropping its selection.
        if name == 'review.add':
            if (files is None or files.project is not chat.project or files.document is None
                    or args['revision'] != files.revision or args['path'] != files.document.path.as_posix()):
                raise ProjectError('Open the saved file in Code and add it again.')
            document = files.document
            documents = (*self._documents, document)
            validate_selection(documents)
            if chat.project.read(document.path) != document:
                raise ProjectError('Open file changed. Reload it in Code first.')
            self._documents = documents
        elif name == 'review.remove':
            documents = tuple(d for d in self._documents if d.path.as_posix() != args['path'])
            if len(documents) == len(self._documents):
                raise ProjectError(_STALE)
            self._documents = documents
        else:
            if not _destination(chat):
                raise ProjectError('Enter an explicit provider and model ID before review.')
            request = Request(chat.project, chat.provider, chat.model, args['draft'], self._documents)
            if name == 'review.send' and (args['confirmed'] is not True or request != preview):
                raise ProjectError('Check the full message and destination in a fresh preview.')
            try:
                request.recheck()
            except ProjectError:
                self._clear()
                raise ProjectError('Selected file changed or unavailable. Reload and add the files again.') from None
            if name == 'review.preview':
                self._preview = request
            else:
                chat.send_review(preview)
                self._scope = _scope(chat)
                self._sent, self._documents = preview, ()
        self._shown = self._comparison = None
        self._version = token_hex(16)

    def receive(self, chat, turn: int, reply: Reply):
        """Admit only the parsed completion of our one outstanding review. Never write here."""
        request = self._sent
        if (request is None or request.project is not chat.project or _scope(chat) != self._scope
                or type(turn) is not int or turn != chat.turn):
            return
        self._clear()
        if (not isinstance(reply, Reply) or not isinstance(reply.answer, str)
                or not isinstance(reply.changes, tuple) or len(reply.changes) > len(request.documents)):
            return
        remaining = list(request.documents)
        for proposal in reply.changes:
            if (not isinstance(proposal, Proposal) or proposal.project is not chat.project
                    or proposal.before not in remaining):
                return
            remaining.remove(proposal.before)
        if chat.active not in self._history:
            # Each chat owns its Workspace. Do not keep receipts from closed chats.
            self._history[chat.active] = _History()
            finalize(chat.workspace, self._history.pop, chat.active, None)
        history = self._history[chat.active]
        history.turn, history.answer = turn, reply.answer
        self._changes = reply.changes

    def _decide(self, name, path, chat):
        proposal = next((p for p in self._changes if p.before.path.as_posix() == path), None)
        if proposal is None:
            raise ProjectError(_STALE)
        if name == 'review.show':
            self._shown = proposal
            self._version = token_hex(16)
            return
        if proposal is not self._shown:
            raise ProjectError('Show this diff before deciding.')
        if name == 'review.accept' and not review_writes_supported():
            raise ProjectError('Review writes unavailable: cannot verify file permissions here.')
        # Consume this exact decision even on failure: a failed read-back may
        # follow a successful replace. Never retry it or invent a receipt.
        self._version = token_hex(16)
        self._shown = None
        self._changes = tuple(p for p in self._changes if p is not proposal)
        if name == 'review.accept':
            receipt = proposal.apply(chat.turn)
            receipts = self._history[chat.active].receipts
            receipts.insert(0, receipt)
            del receipts[MAX_HISTORY:]
            if not self._changes:
                self._shown = receipt

    def _saved(self, name, args, chat):
        history = self._history.get(chat.active)
        if not history or self._documents or self._changes:
            raise ProjectError('Finish the current review and choose a verified save.')
        receipt = next((r for r in history.receipts if r.turn == args['turn']
                        and r.saved.path.as_posix() == args['path']), None)
        if receipt is None:
            raise ProjectError('Choose a verified save from this chat.')
        self._version = token_hex(16)
        self._shown = self._comparison = None
        if name == 'review.compare':
            self._comparison = receipt.compare()
        self._shown = receipt
