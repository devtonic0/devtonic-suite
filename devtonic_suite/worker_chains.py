"""Desktop admission, owner-only approvals and project-scoped worker reports."""
from collections.abc import Callable
from contextlib import nullcontext, suppress
from dataclasses import dataclass, replace
import json
import os
import subprocess
import sys
from threading import Thread
from time import monotonic

from . import home, learning, worker_steering
from .access_controls import approve_for
from .profile import public_route
from .project import ProjectError
from .worker_queue import read_selector
from .worker_store import ACTIVE, FINAL, RECOVERABLE, WorkerStore, journal_head, queue_unselected, stage_labels, steps_for


_UNAVAILABLE = 'Worker chains unavailable. Check the saved profile and project folder.'
_START = 'Could not start the worker chain. Check Workers before trying again.'
_STALE = 'Choose an active, project-enabled desktop chat for this chain.'
_CHANGED = 'Remaining stages unavailable. Check the latest report and the original chat and model.'


@dataclass(frozen=True, repr=False)
class _SteeringReview:
    """Give change() an owner snapshot and defer its journal write to the owner."""
    runs: list
    store: WorkerStore
    check: Callable

    def rows(self):
        return self.runs

    def steer(self, args, **options):
        def admit():
            self.check()
            return self.store.steer(args, **options)
        return admit


@dataclass(frozen=True, repr=False)
class _Recovery:
    store: WorkerStore
    run: str
    chat: int
    route: tuple[str, str]
    profile: tuple
    steps: tuple[str, ...]
    draft_version: int | None = None

    def matches(self, store, runs, previous):
        if self.store is not store or not runs or self.profile != home.revision():
            return False
        row = runs[0]
        if row['detail'].startswith(worker_steering.NOTICE):
            return False
        # Once offered, the terminal record must not change, even if a
        # replacement keeps its ID and revision. Never use labels as input.
        if previous.get('recovery', {}).get('run') == self.run:
            return row == previous['runs'][0]
        return (row['id'] == self.run and row['status'] not in ('done', 'stopping', 'stopped')
                and (row.get('provider'), row.get('model')) == self.route
                and row.get('labels') == stage_labels(self.steps))


class Chains:
    def __init__(self, root, confirm, approve):
        self.root = root
        self.confirm = confirm
        self.approve = approve
        self.bind(None)

    def bind(self, project):
        self.store = None
        self._recovery = None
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
            # The journal's compatibility label is not a stage or a title.
            runs = [dict(row, labels=[], phase='', queueUnselected=True) if queue_unselected(row) else row
                    for row in self.store.rows()]
            if self._recovery and not self._recovery.matches(self.store, runs, previous):
                self._recovery = None
        except ProjectError as error:
            # Store validation supplies public recovery instructions, not OS errors.
            self.state = {'runs': [], 'error': str(error)}
        except (ValueError, OSError):
            self.state = {'runs': [], 'error': _UNAVAILABLE}
        else:
            self.state = {'runs': runs, 'error': ''}
            if self._recovery and runs[0]['status'] in RECOVERABLE:
                self.state['recovery'] = {'run': self._recovery.run, 'chat': self._recovery.chat}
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
                        text = '\n'.join(filter(None, (f'Completed {total} of {total} stages.',
                                                       row.get('detail'), row['results'][-1])))
                    elif row.get('queueUnselected'):
                        text = f'Chain {status}. No assignments selected. {row["detail"]}'.strip()
                    else:
                        text = f'Chain {status} after {n} of {total} stages. {row["detail"]}'.strip()
                if studio.chat.worker_finished(run, status, text):
                    saved = True
            if saved:
                studio._save()
                return True
        if self.state['error']:
            self._recovery = None
        return self.state != previous

    def _require_recovery(self, studio, chat, args):
        expected = args['run'], args['revision'], args['status']
        saved = self._recovery
        if (not saved or saved.store is not self.store or saved.profile != home.revision()
                or saved.run != args['run'] or not self.state.get('recovery') or journal_head(self.state['runs']) != expected
                or studio.chat is not chat or saved.chat != chat.active or saved.route != (chat.provider, chat.model)
                or not (saved.store.project is studio.project is chat.project is chat.workspace.project)
                or chat.workspace.project_access is not True or not chat.workspace.approve
                or studio.review.state(chat)['locked']):
            raise ProjectError(_CHANGED)
        chat.check_scope(args['id'], args['version'])
        return saved

    def recover(self, studio, args):
        """Only a desktop review can copy exact instructions into an editable draft."""
        chat = studio.chat
        expected = args['run'], args['revision'], args['status']
        if not self.store or not self.state.get('recovery') or journal_head(self.state['runs']) != expected:
            raise ProjectError(_CHANGED)
        if chat.check_connection:
            chat.check_connection(chat.provider)
        home.check_runtime()
        self.poll(studio, force=True)
        saved = self._require_recovery(studio, chat, args)
        self._recovery = replace(saved, draft_version=args['version'])
        completed = len(self.state['runs'][0]['results'])
        return list(saved.steps[completed:])

    def control(self, studio, run, action, revision=None):
        if not self.store:
            raise ProjectError(_UNAVAILABLE)
        try:
            self.store.control(run, action, revision)
        finally:
            self.poll(studio, force=True)

    def prepare_steer(self, studio, args, *, current=None):
        store, chat, epoch, profile = self.store, studio.chat, studio.epoch, home.revision()
        ws, project = chat.workspace, studio.project
        # receive() clears stopping. Keep the original turn's cancellation
        # flag, never a previous turn's Stop when editing from an idle chat.
        stopped = ws._stop if ws.busy else None
        args = args.copy()

        def live():
            # Also read by wx and under the journal lock immediately before
            # publication. Only local flags and identities, never I/O or a wait.
            return (store is not None and store is self.store and studio.chains is self and studio.epoch == epoch
                    and studio.project is project is store.project is chat.project is ws.project
                    and studio.chat is chat and not chat._closed and chat.workspace is ws
                    and ws.project_access is True and ws.approve and (stopped is None or not stopped.is_set())
                    and (current is None or current()))

        def cancel():
            if not live():
                raise ProjectError(_STALE)

        def check():
            if chat.check_editor:
                chat.check_editor(project)
            cancel()
            if studio.review.state(chat)['locked'] or home.revision() != profile:
                raise ProjectError(_STALE)
            home.check_runtime()

        check()
        self.poll(studio, force=True)
        if self.state['error']:
            raise ProjectError(self.state['error'])
        review = _SteeringReview(self.state['runs'], store, check)
        head = journal_head(review.runs)

        def pending():
            # A phone Stop or a periodic owner poll can retire a visible
            # decision. The journal still checks the exact target under lock.
            return live() and journal_head(self.state['runs']) == head

        def approve(row, summary, detail):
            return approve_for(pending, self.approve, project, 'Worker ' + row['id'][:8], row['provider'], row['model'],
                               'steer', summary, detail)

        def confirm():
            return worker_steering.change(review, args, approve, cancel, cancel=cancel)
        return confirm

    def steer(self, studio, args):
        confirm = self.prepare_steer(studio, args)
        try:
            admit = confirm()
            return admit()
        finally:
            self.poll(studio, force=True)

    def start(self, studio, steps, *, plan=None, phone_admission=None, on_owner=None, check_editor=None, recovery=None,
              workflow=False):
        if plan is not None:
            workflow = plan.workflow is True
        if type(workflow) is not bool or workflow and phone_admission is not None:
            raise ProjectError(_STALE)
        if (phone_admission is not None and plan is not None) or (on_owner is not None and plan is None):
            raise ProjectError(_STALE)  # A model can never use a phone's launch decision.
        if recovery is not None and (phone_admission is not None or plan is not None or steps is None):
            raise ProjectError(_CHANGED)

        def prepare():
            return self._prepare(studio, steps, plan, phone_admission, check_editor, recovery, workflow)

        # Only model requests arrive on a separate turn thread. Keep both
        # journal reconciliation and final admission on the serialized owner.
        confirm, admit = on_owner(prepare) if on_owner else prepare()
        if phone_admission is None:
            confirm()
        return on_owner(admit) if on_owner else admit()

    def _prepare(self, studio, steps, plan, phone_admission, check_editor, recovery, workflow=False):
        chat = studio.chat
        ws = chat.workspace
        store = self.store
        project, epoch = studio.project, studio.epoch
        active, turn, selected = chat.active, chat.turn, chat.model
        if steps is not None:
            steps = steps_for(steps)
        provider, model = chat.provider, ws.actual_model if plan is not None else selected
        revision = home.revision()
        custom_desktop = phone_admission is None and steps is not None
        effort = ws.options.get('agent.reasoning_effort')

        def check_recovery():
            # Never infer a recovery from the currently displayed offer: a poll
            # can retire it while the edited draft is still in the renderer.
            if recovery is not None:
                saved = self._require_recovery(studio, chat, recovery)
                if saved.draft_version != recovery['version'] or studio.epoch != epoch or studio.chains is not self:
                    raise ProjectError(_CHANGED)

        def live():
            # Also called while wx is parked or pumping the decision. Never
            # poll the journal or touch review.state() outside the owner queue.
            if (not store or self.store is not store or store.project is not project or studio.project is not project
                    or ws.project is not project or ws.project_access is not True or not ws.approve
                    or ws is not chat.workspace or (chat.provider, chat.model) != (provider, selected)
                    or ws.options.get('agent.reasoning_effort') != effort):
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

        def check_reservation():
            check()
            check_recovery()

        check()
        # Reconcile old receipts before adding one, even if the post-launch
        # poll fails or the window closes immediately after the first save.
        self.poll(studio, force=True)
        if self.state['error']:
            raise ProjectError(self.state['error'])
        rows = self.state['runs']
        if rows and rows[0]['status'] in ACTIVE:
            raise ProjectError('A worker chain is already active in this project. Open Workers.')

        check_recovery()
        previous = journal_head(rows) if plan is not None or recovery is not None else None
        # Never replace a head Chat already saw with a newer, idle journal.
        # This same precondition is checked again inside reserve's transaction.
        observed = plan.worker_head() if plan is not None else None
        if observed is not None and observed != previous:
            raise ProjectError('Worker status changed since read_worker_status. Check Workers before trying again.')

        # A phone's project-work grant never authorizes access to knowledge
        # saved in the desktop profile. Do not infer this from shell rights:
        # both local and linked queues use the restricted command runner.
        library = {'learning': True} if phone_admission is None and learning.enabled(project) else {}
        options = {'steerable': True} if phone_admission is None else {}
        if effort is not None:
            options['effort'] = effort
        if workflow:
            options['workflow'] = True

        def current():
            check_recovery()
            return (not self.state['error'] and journal_head(self.state['runs']) == previous
                    and home.revision() == revision and live())

        def confirm():
            approve_for(current if plan is not None else None, self._confirm_start, store, provider, model, steps,
                        **library, workflow=workflow, effort=effort)

        def admit():
            if previous is not None and not current():
                raise ProjectError(_STALE)
            # Compare under the journal lock: even a finished run in another
            # window invalidates a pending model or recovery decision.
            snapshot = {'expected_head': previous} if previous is not None else {}
            if recovery is not None:
                snapshot['expected_report'] = rows[0]
            with phone_admission if phone_admission is not None else nullcontext():
                if steps is None:
                    # Only after consent, before a new row can displace a recovery.
                    # Discard the document; the child must pin its own checked read.
                    check()
                    read_selector(project)
                run = store.reserve(provider, model, steps, check=check_reservation, **snapshot)
                try:
                    if previous is not None and not current():
                        raise ProjectError(_STALE)
                    # The approved reservation owns the prompts even if spawning
                    # fails synchronously. Poll only offers them for its own failed head.
                    self._recovery = (_Recovery(store, run, active, (provider, model), revision, tuple(steps))
                                      if custom_desktop and self.store is store else None)
                    self.spawn(store, run, provider, model, steps, revision=revision,
                               desktop_commands=custom_desktop, **library, **options)
                except Exception:
                    try:
                        store.fail(run, _START)
                    finally:
                        self.poll(studio, force=True)  # Stop may have won before fail().
                    raise ProjectError(_START) from None
            chat.worker_started(run, len(steps) if steps else None)
            studio._save()
            self.poll(studio, force=True)
            return run

        return confirm, admit

    def _confirm_start(self, store, provider, model, steps, *, learning=False, workflow=False, effort=None):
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
        if learning:
            description = ('Skills & Tools: workers may use enabled entries and save project lessons. Automatic '
                           'review can add one billed model request per complex stage when enabled.\n\n' + description)
        if workflow:
            description = 'PR workflow: ' + worker_steering.WORKFLOW + '\n\n' + description
        if effort:
            description = f'Reasoning effort: {effort}\n' + description
        if self.confirm(description) is not True:
            raise ProjectError('Worker chain declined. Do not retry.')

    def spawn(self, store, run, provider, model, steps, *, revision, desktop_commands=False, learning=False,
              steerable=False, workflow=False, effort=None):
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
        if learning is True:
            job['learning'] = True
        if steerable is True:
            job['steerable'] = True
            if workflow is True:
                job['workflow'] = True
        if effort is not None:
            job['effort'] = effort
        payload = json.dumps(job, ensure_ascii=False).encode() + b'\n'
        env = {key: value for key, value in os.environ.items()
               if key.upper() in home._KEEP or key.startswith(('LC_', 'XDG_'))
               or key in ('DEVTONIC_SUITE_PROFILE', 'DEVTONIC_SUITE_EXCLUDE')}
        child = subprocess.Popen([sys.executable, '-I', '-B', self.root / 'launch.py', '--worker-chain'],
                                 cwd=self.root, env=env, close_fds=True, start_new_session=os.name != 'nt',
                                 creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

        def current(git=False):
            # A different window can stop the run. Neither the rendered snapshot
            # nor the short display ID is authority for an outstanding decision.
            if self.store is not store or home.revision() != revision:
                return False
            rows = store.rows()
            return (self.store is store and bool(rows) and rows[0]['id'] == run
                    and rows[0]['status'] in ('running', 'pausing')
                    and (not git or steerable is True and rows[0].get('steering', {}).get('phase')
                         in ('preparing', 'publishing', 'reviewing', 'revising', 'merging'))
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
                        if not (kind in ('edit', 'terminal', 'output', 'gate') or kind == 'shell' and allow_shell
                                or kind == 'git_setup' and steerable is True
                                or kind == 'learning' and learning is True) or not all(
                                isinstance(item, str) for item in (kind, summary, detail)):
                            break
                        # The host supplies the scope, never the model or renderer.
                        # Full access itself stays in the tab and is checked per request.
                        options = {'queue': True} if steps is None and kind == 'terminal' else {}
                        if kind == 'gate':
                            options['worker_gate'] = True
                        try:
                            allowed = self.store is store and approve_for(
                                lambda: current(kind == 'git_setup'), self.approve, store.project, 'Worker ' + run[:8], provider, model,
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
