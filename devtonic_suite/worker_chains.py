"""Desktop admission, owner-only approvals and project-scoped worker reports."""
from contextlib import nullcontext, suppress
import json
import os
import subprocess
import sys
from threading import Thread
from time import monotonic

from . import home
from .access_controls import approve_for
from .profile import public_route
from .project import ProjectError
from .worker_store import ACTIVE, FINAL, WorkerStore, journal_head, steps_for


_UNAVAILABLE = 'Worker chains unavailable. Check the saved profile and project folder.'
_START = 'Could not start the worker chain. Check Workers before trying again.'
_STALE = 'Choose an active, project-enabled desktop chat for this chain.'


class Chains:
    def __init__(self, root, confirm, approve):
        self.root = root
        self.confirm = confirm
        self.approve = approve
        self.bind(None)

    def bind(self, project):
        self.store = None
        self.next_poll = 0
        self.state = {'runs': [], 'error': ''}
        if project:
            try:
                self.store = WorkerStore(project)
            except (OSError, ValueError):
                self.state['error'] = _UNAVAILABLE

    def poll(self, studio, *, force=False):
        if not self.store or not force and monotonic() < self.next_poll:
            return False
        previous = self.state
        self.next_poll = monotonic() + 1
        try:
            runs = self.store.rows()
        except ProjectError as error:
            # Store validation supplies public recovery instructions, not OS errors.
            self.state = {'runs': [], 'error': str(error)}
        except (ValueError, OSError):
            self.state = {'runs': [], 'error': _UNAVAILABLE}
        else:
            self.state = {'runs': runs, 'error': ''}
            # The pending receipt and the final message change in one workspace
            # snapshot. Never substitute the currently selected chat or window.
            reports = {row['id']: row for row in runs}
            saved = False
            for run in studio.chat.pending_workers():
                row = reports.get(run)
                if row is None:
                    # The bounded journal can roll over while this window is closed.
                    status = 'interrupted'
                    text = ('Report unavailable. Delivery was interrupted; the chain’s outcome is unknown. '
                            'Check the project before retrying.')
                else:
                    status = row['status']
                    if status not in FINAL:
                        continue
                    n, total = len(row['results']), len(row['labels'])
                    if status == 'done':
                        text = f'Completed {total} of {total} stages.\n{row["results"][-1]}'
                    else:
                        text = f'Chain {status} after {n} of {total} stages. {row["detail"]}'.strip()
                if studio.chat.worker_finished(run, status, text):
                    saved = True
            if saved:
                studio._save()
                return True
        return self.state != previous

    def control(self, studio, run, action, revision=None):
        if not self.store:
            raise ProjectError(_UNAVAILABLE)
        try:
            self.store.control(run, action, revision)
        finally:
            self.poll(studio, force=True)

    def start(self, studio, steps, *, plan=None, phone_admission=None, on_owner=None, check_editor=None):
        if (phone_admission is not None and plan is not None) or (on_owner is not None and plan is None):
            raise ProjectError(_STALE)  # A model can never use a phone's launch decision.

        def prepare():
            return self._prepare(studio, steps, plan, phone_admission, check_editor)

        # Only model requests arrive on a separate turn thread. Keep both
        # journal reconciliation and final admission on the serialized owner.
        confirm, admit = on_owner(prepare) if on_owner else prepare()
        if phone_admission is None:
            confirm()
        return on_owner(admit) if on_owner else admit()

    def _prepare(self, studio, steps, plan, phone_admission, check_editor):
        chat = studio.chat
        ws = chat.workspace
        store = self.store
        project, epoch = studio.project, studio.epoch
        active, turn, selected = chat.active, chat.turn, chat.model
        if steps is not None:
            steps = steps_for(steps)
        provider, model = chat.provider, ws.actual_model if plan is not None else selected
        revision = home.revision()

        def live():
            # Also called while wx is parked or pumping the decision. Never
            # poll the journal or touch review.state() outside the owner queue.
            if (not store or self.store is not store or store.project is not project or studio.project is not project
                    or ws.project is not project or ws.project_access is not True or not ws.approve
                    or ws is not chat.workspace or (chat.provider, chat.model) != (provider, selected)):
                return False
            if plan is None:
                return not chat.blocked
            if check_editor:
                check_editor(project)
            return (studio.chains is self and studio.epoch == epoch and studio.chat is chat and chat.project is project
                    and (chat.active, chat.turn) == (active, turn) and ws.plan is plan and ws.actual_model == model
                    and ws.busy and not ws.stopping and not ws.reviewing and not ws.phone_turn and not ws.phone_work)

        def check():
            if (not live() or not public_route(provider, model) or 'auto' in (provider.casefold(), model.casefold())
                    or studio.review.state(chat)['locked']):
                raise ProjectError(_STALE)
            if chat.check_connection:
                chat.check_connection(provider)
            home.check_runtime()
            if revision[1] is None or home.revision() != revision:
                raise ProjectError('Profile changed. Check the connection before starting workers.')
            if plan is not None and not live():
                raise ProjectError(_STALE)

        check()
        # Reconcile old receipts before adding one, even if the post-launch
        # poll fails or the window closes immediately after the first save.
        self.poll(studio, force=True)
        if self.state['error']:
            raise ProjectError(self.state['error'])
        rows = self.state['runs']
        if rows and rows[0]['status'] in ACTIVE:
            raise ProjectError('A worker chain is already active in this project. Open Workers.')

        previous = journal_head(rows) if plan is not None else None

        def current():
            return (not self.state['error'] and journal_head(self.state['runs']) == previous
                    and home.revision() == revision and live())

        def confirm():
            approve_for(current if plan is not None else None, self._confirm_start, store, provider, model, steps)

        def admit():
            if plan is not None and not current():
                raise ProjectError(_STALE)
            # Compare under the journal lock: even a finished run in another
            # window invalidates the model's pending launch decision.
            snapshot = {'expected_head': previous} if plan is not None else {}
            with phone_admission if phone_admission is not None else nullcontext():
                run = store.reserve(provider, model, steps or ['Read the project queue'], check=check, **snapshot)
                try:
                    if plan is not None and not current():
                        raise ProjectError(_STALE)
                    self.spawn(store, run, provider, model, steps, revision=revision,
                               desktop_commands=phone_admission is None and steps is not None)
                except Exception:
                    store.fail(run, _START)
                    self.poll(studio, force=True)
                    raise ProjectError(_START) from None
            chat.worker_started(run, len(steps) if steps else None)
            studio._save()
            self.poll(studio, force=True)
            return run

        return confirm, admit

    def _confirm_start(self, store, provider, model, steps):
        scope = ('Run this project’s scripts/chain/queue.mjs (--list, --next and --ready). Its output supplies up to '
                 '32 assignments, starting with the first ungated one, including a blocked assignment. '
                 'Only approve if you trust the selector. Suite asks separately before running the full gate '
                 '(scripts/gate.sh) and checks for exactly one new receipt. No legacy dispatcher.' if steps is None else
                 'Custom workers can request arbitrary shell commands. Full access runs them without asking.\n\n'
                 + '\n\n'.join(f'{i}. {step}' for i, step in enumerate(steps, 1)))
        description = (f'Folder: {store.project.root}\nProfile: {home.current_profile()}\n'
                       f'Model for all stages: {provider} · {model}\n\n'
                       'Start separate, billable Agent sessions in order. Each can read and share non-private '
                       'project files and receives the previous handoff, not your chat. Project access allows '
                       'file changes and sharing checked output automatically. Executing project code is not '
                       'sandboxed and uses your desktop permissions.\n\n'
                       'Workers continue after you switch projects or close Suite, but cannot get new write or '
                       'command approvals then. Use Workers to stop. Stage labels, checklists and reports are '
                       'kept in this profile even for temporary workspaces.\n\n' + scope)
        if self.confirm(description) is not True:
            raise ProjectError('Worker chain declined. Do not retry.')

    def spawn(self, store, run, provider, model, steps, *, revision, desktop_commands=False):
        # A replacement during reservation is not consent. The child checks
        # the original file identity before it can start any work.
        profile = home.current_profile()
        if home.active_home() != revision[0]:
            raise ProjectError(_START)
        # The only executable is the installed interpreter. The spec lives on
        # an anonymous pipe, not in argv, the environment or a replay queue.
        job = dict(root=str(store.project.root), identity=store.identity, profile=profile,
                   revision=list(revision[1]), route=[provider, model], run=run, steps=steps)
        allow_shell = desktop_commands is True and steps is not None
        if allow_shell:
            job['desktop_commands'] = True
        payload = json.dumps(job, ensure_ascii=False).encode() + b'\n'
        env = {key: value for key, value in os.environ.items()
               if key.upper() in home._KEEP or key.startswith(('LC_', 'XDG_'))
               or key in ('DEVTONIC_SUITE_PROFILE', 'DEVTONIC_SUITE_EXCLUDE')}
        child = subprocess.Popen([sys.executable, '-I', '-B', self.root / 'launch.py', '--worker-chain'],
                                 cwd=self.root, env=env, close_fds=True, start_new_session=os.name != 'nt',
                                 creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def current():
            # A different window can stop the run. Neither the rendered snapshot
            # nor the short display ID is authority for an outstanding decision.
            if self.store is not store or home.revision() != revision:
                return False
            rows = store.rows()
            return (self.store is store and bool(rows) and rows[0]['id'] == run
                    and rows[0]['status'] in ('running', 'pausing')
                    and (rows[0]['provider'], rows[0]['model']) == (provider, model))

        def serve():
            try:
                with child.stdin, child.stdout:
                    child.stdin.write(payload)
                    child.stdin.flush()
                    while line := child.stdout.readline(1024 * 1024):
                        if not line.endswith(b'\n'):
                            break
                        kind, summary, detail = json.loads(line)
                        if not (kind in ('edit', 'terminal', 'output', 'gate') or kind == 'shell' and allow_shell) or not all(
                                isinstance(item, str) for item in (kind, summary, detail)):
                            break
                        # Only the host knows this is a reviewed queue launch.
                        # The child also pins its selector throughout the run.
                        options = {'queue': True} if steps is None and kind == 'terminal' else {}
                        try:
                            allowed = self.store is store and approve_for(
                                current, self.approve, store.project, 'Worker ' + run[:8], provider, model,
                                kind, summary, detail, **options)
                        except Exception:
                            # An unavailable sheet or dirty editor denies this
                            # request, not the next independent decision. Broken
                            # framing or I/O still closes the channel below.
                            allowed = False
                        child.stdin.write(b'yes\n' if allowed is True and self.store is store else b'no\n')
                        child.stdin.flush()
            except Exception:
                pass  # A lost approval channel never means approval.
            finally:
                child.wait()
                with suppress(ProjectError):
                    # Query the lease before deciding whether startup failed.
                    rows = store.rows()
                    if rows and rows[0]['id'] == run and rows[0]['status'] == 'starting':
                        store.fail(run, _START)

        Thread(target=serve, name='worker-approvals', daemon=True).start()
