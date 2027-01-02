"""One attended publication, optional correction and verified return to main per stage."""
from contextlib import contextmanager
from copy import deepcopy
from hashlib import sha256
import tempfile
from textwrap import indent

from . import git_github as github, git_repository as local, git_setup, git_sync, studio_git as panel
from .git_repository import _require
from .project import ProjectError, _check_stopped, _local_stop
from .worker_store import MAX_STAGES, run_id
from .workspace import _WorkerStop


_CHANGED = 'The checkout, branch, origin or account changed. Inspect Git and GitHub before continuing.'
_INCOMPLETE = 'Cannot review the complete set of stage changes. Check Git on the computer.'
_FAILED = 'Could not verify stage delivery. Check Git and GitHub before retrying.'
_ORDER = 'This stage is not ready for that Git action. Check the last verified result.'
_LIMIT = 128 * 1024
_GROUP = {b' M': 'unstaged', b' D': 'unstaged', b'??': 'untracked',
          b'M ': 'staged', b'A ': 'staged', b'D ': 'staged'}


def _complete(status):
    # The panel also marks skipped when it cannot decode an unchanged asset.
    # Completeness of *changes* is established by _verify_files, not that flag.
    _require(status.get('state') == 'ready' and status.get('initial') is False
             and status.get('limited') is False and type(status.get('skipped')) is bool
             and isinstance(status.get('files'), list), _INCOMPLETE)


def _verify_files(repo, source=None):
    # A panel listing can omit e.g. a dotfile without setting 'skipped'. Compare
    # all names as bytes in the isolated view; never display the omitted paths.
    source = source or repo
    with local._view(repo) as reader:
        # Status below deliberately never traverses submodules.
        _require(all(mode != b'160000' for mode, _ in local._entries(reader).values()), _INCOMPLETE)
        for path in source._targets:
            local._approved_document(source, reader, path)
        reader.env['GIT_WORK_TREE'] = str(repo.project.root)
        raw = reader.run('status', '--porcelain=v1', '-z', '--no-renames', '--untracked-files=all',
                         '--ignore-submodules=all')
        actual = {(_GROUP.get(row[:2]), row[3:]) for row in raw.split(b'\0') if row}
        _require(actual == {(group, path.encode()) for group, path in repo._visible}, _INCOMPLETE)
    repo.check()


class _ScopedStop(_WorkerStop):
    """Add a transaction preflight without modifying the watcher's shared event."""
    def __init__(self, shared, check):
        super().__init__(check)
        self._shared = shared

    def is_set(self):
        return self._shared.is_set()

    def wait(self, timeout=None):
        return self._shared.wait(timeout)

    def check_local_editor(self):
        # _local_stop deliberately bypasses is_set overrides. Its local-only
        # hook must observe the watcher's flag, never poll the journal here.
        _local_stop(self._shared)


class Delivery:
    def __init__(self, project, run, index, approve, check, check_share, *, stop_event=None):
        _require(run_id(run) and type(index) is int and 1 <= index <= MAX_STAGES, _ORDER)
        self._project = project.for_tools(git_setup=True)
        self._approve, self._share = approve, check_share
        self._stopped = _WorkerStop(check) if stop_event is None else stop_event
        if not isinstance(self._stopped, _WorkerStop):
            self._stopped = _ScopedStop(self._stopped, check)
        self._index = index
        # The journal ID and the worker prompt are not public branch names.
        suffix = sha256(f'{run}:{index}'.encode()).hexdigest()[:12]
        self._branch = f'feat/project-stage-{index}-{suffix}'
        self._phase = 'new'
        self._login = self._url = ''
        self._scope = self._number = self._review = None
        self._binding = self._remote = None
        self._revised = False

    def _check(self):
        _check_stopped(self._stopped)

    @property
    def url(self):
        return self._url

    @contextmanager
    def _step(self, expected, completed):
        # A refused, interrupted or ambiguous write must never be replayed.
        _require(self._phase == expected, _ORDER)
        self._phase = 'blocked'
        try:
            self._check()
            yield
            self._check()
        except ProjectError:
            raise
        except Exception:
            raise ProjectError(_FAILED) from None
        self._phase = completed

    def _account(self):
        # Local --no-refresh lookup only, following the explicit sign-in check.
        if self._login:
            exe = github._executable(self._project)
            _require(exe, github._MISSING)
            with tempfile.TemporaryDirectory(prefix='suite-gh-', dir=panel._scratch(self._project)) as tmp:
                _require(github._GitHub(exe, tmp).accounts()[0] == self._login, _CHANGED)

    def _checkout(self, branch, head=None, *, changes=False, tracking=False):
        self._check()
        controller = panel.GitController(self._project)
        status = controller.handle('git.status', {})
        _complete(status)
        repo = controller.repository
        _require(repo and repo.draft_identity and repo.info['github'] and repo.branch == branch
                 and repo.head and (head is None or repo.head == head), _CHANGED)
        # A sibling may have claimed main since we left it. Check before
        # publishing or merging, not just when switching back after a squash.
        repo._state.require_available('main')
        _require(changes or not repo._visible, 'Stage delivery requires a clean working tree and index. '
                 'Use Chat or Git → Branches → Create from HEAD to recover prior work and integrate it first.')
        # A push by URL can leave origin/main stale even when live main agrees.
        # Detect it before creating the branch or authorizing a remote squash.
        refs = repo._state.refs
        _require(refs.get('refs/remotes/origin/main') in (None, refs.get('refs/heads/main')),
                 'Local main and origin/main differ. Fetch origin and verify main before starting stage delivery.')
        scope = repo.draft_identity[:2], repo._state.executable
        if self._scope is None:
            self._scope, self._config = scope, repo._state.config
            self._base = github._oid(repo.head)
            self._target = repo.info['github']
            self._share(self._target)
        _require(scope == self._scope and self._target == repo.info['github'], _CHANGED)
        if tracking and repo.info['upstream'] == 'origin/' + self._branch:
            # The first verified push may have installed branch tracking.
            self._config = repo._state.config
        _require(self._config == repo._state.config and (branch == 'main' or
                 repo._state.refs.get('refs/heads/main') == self._base), _CHANGED)
        _verify_files(repo)
        return repo

    def _confirm(self, repo, summary, detail, source=None):
        detail = (f'Stage {self._index} · {self._target}\nBranch: {repo.branch} · HEAD: {repo.head}\n'
                  + (f'GitHub account: @{self._login}\n' if self._login else '') + '\n' + detail)
        _require(len(detail.encode()) <= _LIMIT, _INCOMPLETE)
        self._check()
        self._account()
        repo.check()
        allowed = self._approve('git_setup', summary, detail)
        self._check()
        _require(allowed is True, 'Git action declined. Do not retry.')
        self._account()
        _verify_files(repo, source)
        _local_stop(self._stopped)
        return True

    def _tip(self, repo, expected):
        # Called only under a native decision explicitly naming this live read.
        remote = git_sync._Remote(repo, self._check)
        remote.stop = self._stopped
        remote.check_origin()
        _require(remote.tip() == expected, _CHANGED)
        self._check()
        self._account()
        repo.check()

    def _perform(self, repo, name, args, *, source=None, remote_head=None):
        from . import git_workflow
        setup = name in ('github_status', 'git_stage', 'git_commit')
        approved_detail = None

        def confirm(summary, detail):
            nonlocal approved_detail
            if name == 'github_status':
                detail += '\nRequire this same active account throughout this stage.'
            if name in ('git_stage', 'git_commit'):
                summary += '\nApprove only if every change belongs to this stage.'
            if name == 'github_create_pr' and (args['title'] not in detail or args['body'] not in detail):
                detail += f"\n\nPublish this title and description to GitHub:\n{args['title']}\n\n{args['body']}"
            if remote_head:
                detail += f'\nFirst verify origin/{repo.branch} is still at {remote_head}.'
            self._confirm(repo, summary, detail, source)
            if remote_head:
                self._tip(repo, remote_head)
            approved_detail = detail
            return True

        self._check()
        self._share(args)
        repo.check()
        perform = git_setup.perform if setup else git_workflow.perform
        stopped = self._stopped
        if name in ('git_stage', 'git_commit', 'git_pull'):
            # Journal polling can block. Recheck the full inventory after the
            # last poll inside Git's transaction, before it publishes the lock.
            def current():
                self._check()
                if name == 'git_pull':
                    # The transport refreshes tracking refs before FF. Reject
                    # another tip even if it fast-forwards the reviewed squash.
                    state, _ = local._state(self._project, repo.git)
                    _require(state.refs.get('refs/remotes/origin/main') in (None, self._base, remote_head), _CHANGED)
                else:
                    _verify_files(repo, source)

            stopped = _ScopedStop(self._stopped, current)
        options = {}
        if name == 'git_create_branch':
            options['stage_start'] = True
        elif name == 'github_review_pr':
            self._binding = {}
            options['review'] = self._binding
        elif name == 'github_merge_pr':
            _require(self._binding, _ORDER)
            options['review'], self._binding = self._binding, None
        result = perform(self._project, name, args, confirm, stopped, self._share, **options)
        self._check()
        if name == 'github_status' and isinstance(result, dict) and result.get('available') is False:
            raise ProjectError(github._MISSING)
        _require(approved_detail is not None and isinstance(result, dict), _FAILED)
        if name == 'github_review_pr':
            # A wait or a correction can change readiness or the head, never
            # the GitHub nodes behind the same URL and pull number.
            remote = self._binding['receipt'].remote
            _require(remote and self._remote in (None, remote), _CHANGED)
            self._remote = remote
            diff = result.get('diff')
            _require(isinstance(diff, str) and (approved_detail == diff or approved_detail.endswith('\n\n' + diff)),
                     'The PR patch does not match the desktop review. Check GitHub.')
        return result

    def _git(self, repo, name, branch, target, *, remote_head=None):
        receipt = self._perform(repo, name, dict(branch=branch, head=repo.head), remote_head=remote_head)
        _require((receipt.get('branch'), receipt.get('head')) == (branch, target), _CHANGED)
        self._account()
        return self._checkout(branch, target, tracking=name == 'git_push' and not self._url)

    def begin(self) -> None:
        with self._step('new', 'working'):
            repo = self._checkout('main')
            account = self._perform(repo, 'github_status', {})
            _require(account.get('available') is True and account.get('login'),
                     'Sign in to GitHub on the computer before starting stage delivery.')
            self._login = github._login(account['login'])
            self._head = self._base
            # Creation checks the live main tip and branch absence under consent.
            self._git(repo, 'git_create_branch', self._branch, self._base)

    def _paths(self, repo, *, staged=False):
        status = git_setup.perform(self._project, 'git_status', {}, None, self._stopped, self._share)
        _complete(status)
        _require((status['branch'], status['head']) == (self._branch, self._head), _CHANGED)
        rows = status['files']
        _require(rows, 'No changes to publish for this stage. No empty pull request was created.')
        groups = ('staged',) if staged else ('unstaged', 'untracked')
        _require(all(row['group'] in groups for row in rows) and (not staged or status.get('stagedSafe') is True),
                 'Unexpected staged or unstaged changes. Inspect the index before continuing.')
        paths = sorted(row['path'] for row in rows)
        _require(len(paths) <= panel._MAX_CHANGES and {(row['group'], row['path']) for row in rows} == repo._visible,
                 _CHANGED)
        git_setup.checked_paths(self._project, paths, self._share)
        repo.check()
        return paths

    def _publish(self, answer, *, revision=False):
        _require(isinstance(answer, str) and 0 < len(answer) <= 4000 and answer.strip(),
                 'A short public handoff is required before publication.')
        git_setup.checked_text(answer, self._share)
        source = self._checkout(self._branch, self._head, changes=True)
        paths = self._paths(source)
        title = f'{"Revise" if revision else "Implement"} project stage {self._index}'
        if revision:
            self._confirm(source, 'Verify the remote feature branch before revising this pull request?',
                          f'{self.url}\nOrigin: {source.origin}\nUse your configured Git transport and credential '
                          'helpers. No changes will be pushed by this check.')
            self._tip(source, self._head)
        else:
            # Keep the handoff inert in Markdown. Never infer a test or promote a
            # worker report to independent evidence of success.
            body = '## Implementation summary and worker reported checks\n\n' + indent(answer.strip(), '    ')
            git_setup.checked_text(body, self._share)
            self._share(dict(title=title, body=body))
        self._perform(source, 'git_stage', {'paths': paths})
        staged = self._checkout(self._branch, self._head, changes=True)
        _require(self._paths(staged, staged=True) == paths, _CHANGED)
        _verify_files(staged, source)
        receipt = self._perform(staged, 'git_commit', {'message': title}, source=source)
        head = github._oid(receipt.get('head'))
        _require(head != self._head, _CHANGED)
        committed = self._checkout(self._branch, head)
        pushed = self._git(committed, 'git_push', self._branch, head, remote_head=self._head if revision else None)
        self._head = head
        if not revision:
            result = self._pr(pushed, 'github_create_pr', title=title, body=body)
            self._number, self._url = result['number'], result['url']

    def publish(self, answer) -> None:
        with self._step('working', 'published'):
            self._publish(answer)

    def revise(self, answer) -> None:
        with self._step('published', 'published'):
            _require(self._review is not None and not self._revised, _ORDER)
            self._review = self._binding = None
            self._revised = True
            self._publish(answer, revision=True)

    def _pr(self, repo, name, **fields):
        args = dict(login=self._login, head=self._head, base='main', **fields)
        if self._number is not None:
            args['number'] = self._number
        result = self._perform(repo, name, args)
        number = github._number(result.get('number'))
        url = result.get('url')
        # GitHub canonicalizes the case of the owner/repository, never the host,
        # scheme, pull number or path. Pin the exact returned URL thereafter.
        prefix, suffix = 'https://github.com/', f'/pull/{number}'
        _require(isinstance(url, str) and url.isascii() and url.startswith(prefix) and url.endswith(suffix)
                 and url[len(prefix):-len(suffix)].lower() == self._target.lower()
                 and (not self.url or (number, url) == (self._number, self.url))
                 and (result.get('head'), result.get('base')) == (self._head, 'main'), _CHANGED)
        self._share(result)
        repo.check()
        return result

    def inspect(self) -> dict:
        with self._step('published', 'published'):
            self._review = None
            repo = self._checkout(self._branch, self._head)
            result = self._pr(repo, 'github_review_pr')
            _require(result.get('branch') == self._branch and result.get('baseHead') == self._base
                     and result.get('state') == 'OPEN' and type(result.get('ready')) is bool
                     and isinstance(result.get('reason'), str) and isinstance(result.get('diff'), str)
                     and result['diff'].strip() and len(result['diff'].encode()) <= _LIMIT, _CHANGED)
            git_setup.checked_text(result['diff'], self._share)
            git_setup.checked_text(result['reason'], self._share)
            fields = ('number', 'url', 'head', 'base', 'branch', 'baseHead', 'ready', 'reason', 'state',
                      'diff', 'checks', 'reviews', 'unresolved', 'feedback', 'feedbackWithheld')
            self._review = {key: result[key] for key in fields if key in result}
            return deepcopy(self._review)

    def _return_main(self, repo, head):
        main = self._git(repo, 'git_switch_branch', 'main', self._base)
        # Pull itself verifies equality with the live tip after fast-forward.
        main = self._git(main, 'git_pull', 'main', head, remote_head=head)
        with local._view(main) as reader:
            _require(reader.run('rev-list', '--parents', '-1', head, '--').split() ==
                     [head.encode(), self._base.encode()] and
                     reader.run('rev-parse', head + '^{tree}') == reader.run('rev-parse', self._head + '^{tree}'),
                     'The merged main commit does not match the reviewed stage. Check GitHub.')
        _verify_files(main)

    def finish(self, reviewed: dict) -> str:
        with self._step('published', 'complete'):
            _require(self._review and self._review['ready'] is True and isinstance(reviewed, dict)
                     and reviewed.get('ready') is True and reviewed == self._review, _ORDER)
            repo = self._checkout(self._branch, self._head)
            merged = self._pr(repo, 'github_merge_pr', baseHead=self._base)
            head = github._oid(merged.get('mergeHead'))
            _require(head not in (self._head, self._base), _CHANGED)
            try:
                self._return_main(repo, head)
            except ProjectError as error:
                raise ProjectError(f'GitHub verified squash {head}, but local main is unverified. {error}') from None
            return head
