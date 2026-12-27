"""One turn at a time. Tk stays on its main thread, including all error UI."""
from contextlib import suppress
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread


def open_session(**kwargs):
    from devtonic.session import Session
    return Session(**kwargs)


class Workspace:
    def __init__(self, factory=open_session):
        self.factory = factory
        self.busy = False
        self._results = SimpleQueue()
        self._stop = Event()
        self._asking = Event()
        self._session = None
        self._key = None
        self._prompt = None
        self._pending = []
        self._replacing = False
        self.cancel_failed = False
        self.paused = False

    @property
    def pending(self):
        return tuple(self._pending)

    @property
    def stopping(self):
        return self.busy and self._stop.is_set()

    @property
    def waiting_for_reply(self):
        return self.busy and self._asking.is_set()

    @property
    def can_stop(self):
        return self.busy and (not self.stopping or self._replacing)

    @property
    def can_retry(self):
        return not self.busy and self._prompt is not None

    def discard_retry(self):
        if not self.busy:
            self._prompt = None

    def reset(self):
        if self.busy:
            raise RuntimeError('Stop the current turn before changing the conversation.')
        if self._session is not None:
            with suppress(Exception):
                self._session.close()
        self._session = None
        self._key = None
        self._prompt = None
        self._replacing = False
        self._pending.clear()
        self.cancel_failed = False
        self.paused = False

    def send(self, root, model, provider, prompt):
        if self.busy or self._pending:
            raise RuntimeError('Finish or clear the current queue first.')
        if not root or not Path(root).is_dir():
            raise ValueError('Choose an existing project folder.')
        if not prompt.strip():
            raise ValueError('Enter a question first.')
        key = (Path(root).resolve(), model.strip(), provider.strip())
        if key != self._key:
            self.reset()
            self._key = key
        self._start(prompt.strip())

    def _start(self, prompt):
        self.busy = True
        self.cancel_failed = False
        self._prompt = prompt
        self._asking.clear()
        self._stop.clear()
        Thread(target=self._ask, args=(self._key, prompt), name='devtonic-turn', daemon=True).start()

    def retry(self, root, model, provider):
        if not self.can_retry:
            return None
        if (not root or not Path(root).is_dir()
                or (Path(root).resolve(), model.strip(), provider.strip()) != self._key):
            raise ValueError('Retry needs the original project, provider and model.')
        # Retrying one turn is not permission to drain a paused queue.
        self._start(self._prompt)
        return self._prompt

    def enqueue(self, prompt, *, interrupt=False):
        # Only the GUI thread changes the queue. It belongs to the same
        # resolved project, model and provider until the last item is gone.
        if not prompt.strip():
            raise ValueError('Enter a question first.')
        if not self.busy and not self._pending:
            raise ValueError('Start a conversation first.')
        if interrupt:
            if not self.busy or self.stopping:
                raise ValueError('Wait for the current turn to stop.')
            self._pending.insert(0, prompt.strip())
            self._replacing = True
            self._cancel()
        else:
            self._pending.append(prompt.strip())

    def remove(self, index):
        self._pending.pop(index)
        if index == 0 and self._replacing:
            self._replacing = False
            self.paused = True
        if not self.busy and not self._pending:
            self.paused = False

    def start_next(self, *, resume=False):
        if self.busy or not self._pending or (self.paused and not (resume or self._replacing)):
            return None
        if not self._key[0].is_dir() or self._key[0].resolve() != self._key[0]:
            self._replacing = False
            self.paused = True
            raise ValueError('Project folder unavailable. Restore it or remove queued prompts.')
        # A priority replacement may interrupt a retry, not resume its follow-ups.
        self._replacing = False
        if resume:
            self.paused = False
        prompt = self._pending.pop(0)
        self._start(prompt)
        return prompt

    def _ask(self, key, prompt):
        root, model, provider = key
        result = ('error', 'No answer returned. Check the provider and try again.')
        try:
            if self._session is None:
                self._session = self.factory(project_root=root, model=model, provider=provider)
            if not self._stop.is_set():
                self._asking.set()
                text = self._session.ask(prompt)
                if isinstance(text, str) and text.strip():
                    result = ('answer', text.strip())
        except ImportError:
            result = ('error', 'Install Devtonic Agent in the same Python environment as Suite. See Agent setup (F1).')
        except PermissionError:
            result = ('error', 'Check provider access and sign-in for this profile. See Agent setup (F1).')
        except Exception:
            # Provider exceptions can include request headers, account details and keys.
            result = ('error', 'Check your connection, provider and model. If not configured, see Agent setup (F1).')
        finally:
            self._results.put(result)

    def stop(self):
        if not self.busy:
            return
        self._replacing = False
        self.paused = True
        self._cancel()

    def _cancel(self):
        if self._stop.is_set():
            return
        self._stop.set()
        if self._session is not None:
            try:
                self._session.cancel()
            except Exception:
                # The draft is already queued. Hold it without exposing adapter
                # details or freeing the slot before ask() actually returns.
                self.cancel_failed = True
                self._replacing = False
                self.paused = True

    def receive(self):
        try:
            result = self._results.get_nowait()
        except Empty:
            return None
        self.busy = False
        if self._stop.is_set():
            result = ('stopped', 'Turn finished. Reply discarded.' if self.cancel_failed else 'Turn stopped.')
        # Only the completed worker can free the slot. Session.ask preserves
        # successful history across cancellations; don't discard that session.
        if result[0] == 'error' or (result[0] == 'stopped' and not self._replacing):
            self.paused = True
        if not self._pending:
            self.paused = False
        if result[0] == 'answer' or self._replacing or self.cancel_failed:
            self._prompt = None
        return result
