"""One confirmed Git operation on the selected primary checkout, never a shell."""
from dataclasses import dataclass
from pathlib import Path
import tempfile

from . import git_github as github, git_repository as local, git_setup, git_sync, studio_git as panel
from .git_repository import _require
from .project import MAX_BYTES, ProjectError, _check_stopped, _local_stop


_CHANGED = 'The checkout, branch or origin changed. Check Git status before continuing.'
_MAIN = 'This workflow needs main matching origin/main. Check Git status before updating main.'
_FEATURE = 'Select a feature branch, not main, master or the default branch.'
_UNSAFE = 'Cannot verify the entire change safely. Review it in Git on the computer.'
_FAILED = 'Could not verify the Git action. Check Git and GitHub on the computer before retrying.'
_REVIEW = 'Review this exact pull request and checkout again before proposing a merge.'
_LOCAL = {'git_create_branch', 'git_switch_branch', 'git_pull', 'git_push'}
_READ = {'login', 'number', 'head', 'base'}
_FIELDS = {'github_create_pr': {'login', 'head', 'base', 'title', 'body'},
           'github_pr_status': _READ, 'github_review_pr': _READ, 'github_merge_pr': _READ | {'baseHead'}}

# Resolve the live refs, latest PR commit, checks and reviews together. Never
# treat a successful aggregate as evidence for missing or truncated contexts.
_IDENTITY = 'isCrossRepository headRepository{id} baseRepository{id}'
_STATUS = _IDENTITY + '''
    baseRefOid headRef{name target{oid}}
    baseRef{name target{oid} branchProtectionRule{requiresApprovingReviews requiredApprovingReviewCount}}
    mergeStateStatus reviewDecision autoMergeRequest{enabledAt}
    commits(last:1){nodes{commit{oid statusCheckRollup{state contexts(first:100){
        totalCount pageInfo{hasNextPage} nodes{__typename ... on CheckRun{status conclusion isRequired(pullRequestNumber:$number)}
        ... on StatusContext{state}}}}}}}
    latestOpinionatedReviews(first:100){totalCount pageInfo{hasNextPage} nodes{state commit{oid} %s}}
    reviewThreads(first:100){totalCount pageInfo{hasNextPage} nodes{isResolved %s}}
'''
_MERGED = _IDENTITY + '''
    merged baseRef{name target{oid}} mergeCommit{oid tree{oid} parents(first:2){totalCount nodes{oid}}}
'''


def _checkout(project, *, keep_changes=False):
    controller = panel.GitController(project)
    if keep_changes:
        repo = controller.branch_source()
        _require(repo.head, 'Make your first commit before creating a branch.')
        _require(not repo.branch or local.valid_branch(repo.branch), _CHANGED)
        _require(repo._state, repo.info.get('unavailableReason', _CHANGED))
        repo.check()
    else:
        controller.handle('git.status', {})
        repo = controller.repository
        _require(repo and local.valid_branch(repo.branch) and repo.head, _CHANGED)
        _clean(repo)
    return repo


def _clean(repo):
    # The editor's visible listing cannot establish a clean checkout. Check the
    # complete index and untracked set without trusting project config or hooks.
    _require(not repo._visible, local._DIRTY)
    with local._view(repo) as reader:
        _require(all(mode != b'160000' for mode, _ in local._entries(reader).values()), _UNSAFE)
        local._clean(reader)
    repo.check()


def _feature(repo, branch):
    _require(local.valid_branch(branch) and branch.casefold() not in
             ('main', 'master', repo.info['base'].casefold()), _FEATURE)


def _delta(reader, before, after, check_share):
    names = sorted(local._delta(before, after))
    _require(len(names) <= panel._MAX_CHANGES, _UNSAFE)
    git_setup.checked_paths(reader.project, [name.decode() for name in names], check_share)
    ids = set()
    for name in names:
        for entries in (before, after):
            if name in entries:
                mode, oid = entries[name]
                _require(mode in (b'100644', b'100755'), _UNSAFE)
                ids.add(oid.encode())
    blobs = reader.blobs(ids)
    _require(not reader.limited and not reader.skipped and ids == blobs.keys(), _UNSAFE)
    for text in blobs.values():
        git_setup.checked_text(text, check_share)
    return names


def _outgoing(repo, base, check_share):
    # Inspect each outgoing commit, not just the final diff. An intermediate
    # version deleted before HEAD would still be published. No merged histories.
    with local._view(repo) as reader:
        commits = reader.run('rev-list', '--parents', '--max-count=33', base + '..' + repo.head, '--').splitlines()
        _require(0 < len(commits) <= 32, _UNSAFE)
        previous = base
        before = local._entries(reader, base)
        for row in reversed(commits):
            fields = row.split()
            _require(len(fields) == 2 and fields[1] == previous.encode(), _UNSAFE)
            previous = local._oid(fields[0])
            git_setup.checked_text(reader.run('cat-file', 'commit', previous).decode(), check_share)
            after = local._entries(reader, previous)
            _delta(reader, before, after, check_share)
            before = after
        _require(previous == repo.head, _CHANGED)


def _origin(repo):
    _require(repo.origin and repo.info['upstream'] in ('', 'origin/' + repo.branch), _CHANGED)
    # Don't accept a second destination, repository-provided command or
    # nonstandard fetch mapping. The panel transport also verifies effective URLs.
    with local._view(repo) as reader:
        data = panel._metadata(repo.project, panel._GIT / 'config', MAX_BYTES)
        config = local._config(reader, data)
        _require(not any(key.startswith(('include.', 'includeif.', 'url.', 'credential.', 'filter.',
                                         'core.sshcommand', 'core.gitproxy', 'core.askpass', 'http.'))
                         or key.startswith('remote.origin.') and key not in ('remote.origin.url', 'remote.origin.fetch')
                         for key in config), _CHANGED)
        _require(config.get('remote.origin.fetch') == '+refs/heads/*:refs/remotes/origin/*', _CHANGED)


def _live_main(remote, branch, *, creating=False):
    # origin/HEAD can be stale, or absent on an initially published project.
    # Ask the approved origin which ref is its default before any publication.
    ref = 'refs/heads/' + branch
    _, raw = remote.call('ls-remote', '--quiet', '--symref', 'origin', 'HEAD', 'refs/heads/main', ref)
    refs = {}
    for line in raw.splitlines():
        oid, name = line.decode().split('\t')
        if oid.startswith('ref: '):
            _require(name == 'HEAD' and oid[5:].casefold() != ref.casefold(), _FEATURE)
        else:
            _require(name not in refs, _CHANGED)
            refs[name] = github._oid(oid)
    main = refs.get('refs/heads/main')
    _require(main and main == remote.repo._state.refs.get('refs/heads/main'), _MAIN)
    _require(not creating or ref not in refs, 'Choose a new feature branch not already on origin.')
    return main


@dataclass(eq=False, repr=False)
class _Review:
    checkout: tuple
    remote: tuple
    owner: dict | None = None

    def __deepcopy__(self, memo):
        # Copying host state must not manufacture a second unspent receipt.
        return self


class _Request:
    def __init__(self, project, args, confirm, stopped, check_share, *, keep_changes):
        self.project, self.confirm, self.stopped, self.share = project, confirm, stopped, check_share
        self.keep_changes = keep_changes
        self.guard()
        self.repo = _checkout(project, keep_changes=keep_changes)
        _require(self.repo.head == github._oid(args['head']), _CHANGED)
        check_share(self.repo.branch)
        self.current()

    def guard(self):
        _check_stopped(self.stopped)
        with self.project._folder(Path()):
            _local_stop(self.stopped)

    def current(self):
        self.guard()
        self.repo.check()
        _local_stop(self.stopped)

    def approve(self, prompt):
        summary, _, detail = prompt.partition('\n\n')
        _require(len(detail.encode()) <= 128 * 1024, _UNSAFE)
        self.current()
        _require(self.confirm(summary, detail) is True, 'Git action declined. Do not retry.')
        self.current()
        if not self.keep_changes:
            _clean(self.repo)
            self.current()
        return True

    def remote(self):
        remote = git_sync._Remote(self.repo, self.guard)
        if self.stopped is not None:
            remote.stop = self.stopped
        return remote

    def update(self, remote, target):
        if remote.branch == 'main':
            # Fetch changed tracking refs. Inspect the pinned fast-forward before
            # Git writes any working files, retaining the original scope guard.
            repo = _checkout(self.project)
            remote.verify()
            _require((repo.branch, repo.head) == ('main', self.repo.head), _CHANGED)
            with local._view(repo) as reader:
                _delta(reader, local._entries(reader, repo.head), local._entries(reader, target), self.share)
        else:
            _outgoing(self.repo, _live_main(remote, remote.branch), self.share)
            _clean(self.repo)
            self.current()

    def git(self, name, args):
        repo, branch = self.repo, args['branch']
        _require(local.valid_branch(branch), local._INVALID)
        self.share(branch)
        local_only = args.get('localOnly', False)
        if self.keep_changes and not local_only:
            _require(repo.origin and repo.branch == 'main', 'For recovery at the current HEAD without checking '
                     'origin, request git_create_branch with localOnly=true.')
        if name != 'git_switch_branch' and not local_only:
            _origin(repo)
        if name in ('git_push', 'git_pull'):
            _require(branch == repo.branch, _CHANGED)
            if name == 'git_push':
                _feature(repo, branch)
            else:
                _require(branch == 'main', _MAIN)
            result = git_sync.synchronize(repo, name[4:], self.approve, self.current, self.guard,
                                          stopped=self.stopped, check_update=self.update)
            target = result['head']
        else:
            create = name == 'git_create_branch'
            if create:
                _require(local_only or repo.branch == 'main', _MAIN)
                _feature(repo, branch)
                target = repo.head
                if not local_only:
                    remote = self.remote()
            else:
                target = repo._state.refs.get('refs/heads/' + branch)
                _require(target and branch != repo.branch, local._INVALID)
                with local._view(repo) as reader:
                    _delta(reader, local._entries(reader, repo.head), local._entries(reader, target), self.share)

            def approve(prompt):
                prompt += f'\nCurrent HEAD: {repo.head}\nTarget: {target}'
                if local_only:
                    prompt += '\nLocal only. No network access. The remote branch name and origin/main are not checked.'
                elif create:
                    prompt += (f'\nVerify main and the new branch name on origin: {repo.origin}\n'
                               'Uses your configured Git transport. No commits will be pushed.')
                self.approve(prompt)
                if create and not local_only:
                    remote.check_origin()
                    _require(_live_main(remote, branch, creating=True) == target, _MAIN)
                    self.current()
                return True

            def check():
                self.current()
                if create and not self.keep_changes:
                    # A managed stage must not adopt edits that arrived during
                    # the remote check. Also runs under the index and HEAD locks.
                    _clean(repo)
                    _local_stop(self.stopped)

            result = local.perform(repo, 'createBranch' if create else 'switchBranch', {'branch': branch},
                                   approve, check, stopped=self.stopped)
            if local_only:
                result['message'] += ' Local only; origin was not checked.'
        self.guard()
        after = _checkout(self.project, keep_changes=self.keep_changes)
        _require(after.draft_identity[:2] == repo.draft_identity[:2] and (after.branch, after.head) == (branch, target),
                 _CHANGED)
        if self.keep_changes:
            _require(after._state.index == repo._state.index, _CHANGED)
        return dict(branch=after.branch, head=after.head, message=result['message'])


def _patch(repo, main, check_share):
    with local._view(repo) as reader:
        names = _delta(reader, local._entries(reader, main), local._entries(reader, repo.head), check_share)
        raw = reader.run('diff', '--no-color', '--no-ext-diff', '--no-textconv', '--no-renames', '--text',
                         '--full-index', main, repo.head, '--')
        _require(names and len(raw) <= 64 * 1024 and raw.count(b'\n') <= 1500
                 and sum(line.startswith(b'diff --git ') for line in raw.splitlines()) == len(names), _UNSAFE)
        diff = raw.decode()
        git_setup.checked_text(diff, check_share)
        return diff


def _nodes(connection):
    if not isinstance(connection, dict):
        return None
    nodes = connection.get('nodes')
    if (isinstance(nodes, list) and len(nodes) <= 100 and all(isinstance(n, dict) for n in nodes)
            and type(connection.get('totalCount')) is int and len(nodes) == connection['totalCount']
            and connection.get('pageInfo', {}).get('hasNextPage') is False):
        return nodes
    return None


def _checks(row, head):
    commits = row.get('commits', {}).get('nodes')
    unknown = dict(state='UNKNOWN', total=None, passed=0)
    if not isinstance(commits, list) or len(commits) != 1:
        return unknown
    commit = commits[0]['commit']
    rollup = commit.get('statusCheckRollup')
    if commit.get('oid') != head or not isinstance(rollup, dict):
        return unknown
    checks = _nodes(rollup.get('contexts'))
    if not checks:
        return unknown
    passed = sum(c.get('__typename') == 'CheckRun' and c.get('status') == 'COMPLETED'
                 and c.get('conclusion') == 'SUCCESS'
                 or c.get('__typename') == 'StatusContext' and c.get('state') == 'SUCCESS' for c in checks)
    # Push-only release jobs can be skipped on PRs. Never count them as a
    # pass, infer optionality, or accept a head without a successful check.
    skipped = sum(c.get('__typename') == 'CheckRun' and c.get('status') == 'COMPLETED'
                  and c.get('conclusion') == 'SKIPPED' and c.get('isRequired') is False for c in checks)
    state = rollup.get('state')
    if state not in ('SUCCESS', 'FAILURE', 'PENDING', 'ERROR', 'EXPECTED') or (
            state == 'SUCCESS' and (not passed or passed + skipped != len(checks))):
        state = 'UNKNOWN'
    return dict(state=state, total=len(checks), passed=passed, skipped=skipped)


def _reviews(row, head, opinions):
    decision = row.get('reviewDecision', 'UNKNOWN')
    rule = row['baseRef'].get('branchProtectionRule', {})
    required = 0 if rule is None else rule.get('requiredApprovingReviewCount')
    if rule is not None and rule.get('requiresApprovingReviews') is False and required is None:
        required = 0
    if (type(required) is not int or required < 0 or rule is not None and
            rule.get('requiresApprovingReviews') is not (required > 0)):
        required = None
    if decision not in ('APPROVED', 'REVIEW_REQUIRED', 'CHANGES_REQUESTED', None):
        decision = 'UNKNOWN'
    approvals = sum(r.get('state') == 'APPROVED' and (r.get('commit') or {}).get('oid') == head
                    for r in opinions or [])
    # reviewDecision also covers rulesets/code owners. An explicit null is
    # allowed only when no required reviews or outstanding objections exist.
    passed = (required is not None and opinions is not None
              and all(r.get('state') == 'APPROVED' for r in opinions)
              and (decision == 'APPROVED' and approvals >= max(1, required) or decision is None and not required))
    return dict(decision=decision, required=required, approvals=approvals, passed=passed)


def _feedback(request, threads, opinions):
    # Repository text is untrusted data. Never copy author identities, URLs
    # from API metadata, control characters, hidden paths or partial bodies.
    feedback = []
    pending = [r for r in opinions or [] if r.get('state') == 'CHANGES_REQUESTED']
    open_threads = [t for t in threads or [] if t.get('isResolved') is False]
    for item in (open_threads + pending)[:10]:
        try:
            if 'isResolved' in item:
                path = item['path']
                git_setup.checked_paths(request.project, [path], request.share)
                body = item['comments']['nodes'][0]['body']
            else:
                path, body = '', item['body']
            body = github._body(body)
            _require(body.strip() and len(body.encode()) <= 2048, _UNSAFE)
            git_setup.checked_text(body, request.share)
            feedback.append(dict(path=path, body=body))
        except (ProjectError, TypeError, KeyError, IndexError):
            continue
    return feedback, threads is None or opinions is None or len(feedback) != len(open_threads) + len(pending)


def _matches(repo, remote_id, row, pull):
    _require(row['isCrossRepository'] is False and row['headRepository']['id'] == remote_id
             and row['baseRepository']['id'] == remote_id
             and (pull['base'], pull['head'], pull['oid']) == ('main', repo.branch, repo.head)
             and row['baseRef']['name'] == 'main', github._CHANGED)


def _report(request, row, pull, main, diff):
    repo = request.repo
    base = github._oid(row['baseRefOid'])
    state = row['state']
    _require(state in ('OPEN', 'CLOSED', 'MERGED'), github._FAILED)
    if state == 'OPEN' or diff:
        _require(row['headRef']['name'] == repo.branch and row['headRef']['target']['oid'] == repo.head
                 and row['baseRef']['target']['oid'] == base, github._CHANGED)
    if diff:
        _require(base == main, _MAIN)
    checks = _checks(row, repo.head)
    opinions = _nodes(row.get('latestOpinionatedReviews'))
    reviews = _reviews(row, repo.head, opinions)
    threads = _nodes(row.get('reviewThreads'))
    unresolved = None
    if threads is not None and all(type(t.get('isResolved')) is bool for t in threads):
        unresolved = sum(not t['isResolved'] for t in threads)
    reason = ''
    if state != 'OPEN' or pull['draft'] or row.get('autoMergeRequest', False) is not None:
        reason = 'A direct merge needs an open, non-draft PR without auto-merge.'
    elif base != main:
        reason = 'The PR base moved. Update from main and review again.'
    elif unresolved != 0:
        reason = 'Unresolved or unverified review threads.'
    elif not reviews['passed']:
        reason = 'Required reviews are missing, outdated or changes were requested.'
    elif checks['state'] != 'SUCCESS':
        reason = 'CI is pending, missing, unsuccessful or incomplete on this head.'
    elif pull['mergeable'] != 'MERGEABLE' or row.get('mergeStateStatus') != 'CLEAN':
        reason = 'GitHub has not confirmed a clean, mergeable PR.'
    result = dict(number=pull['number'], url=pull['url'], branch=repo.branch, head=repo.head, base='main',
                  baseHead=base, state=state, ready=not reason, reason=reason, checks=checks, reviews=reviews,
                  unresolved=unresolved)
    if diff:
        feedback, withheld = _feedback(request, threads, opinions)
        result.update(diff=diff, feedback=feedback, feedbackWithheld=withheld)
    return result


def _merge(gh, current, repo, login, remote_id, row, result, tree):
    _require(result['ready'], result['reason'])
    number = result['number']
    values = dict(pullRequestId=row['id'], expectedHeadOid=repo.head, mergeMethod='SQUASH')
    current()
    receipt = gh.graphql(github._MERGE, {'input': values})['mergePullRequest']['pullRequest']
    _require(receipt['id'] == row['id'] and github._number(receipt['number']) == number
             and receipt['merged'] is True, github._FAILED)
    oid = github._oid(receipt['mergeCommit']['oid'])
    _require(oid not in (repo.head, result['baseHead']), github._FAILED)
    current()
    after_id, after, pull = gh.view(repo.info['github'], login, number, _MERGED)
    _matches(repo, after_id, after, pull)
    # The API pins only the head. Verify both the actual squash parent and the
    # resulting tree as well as the live main ref; never retry an uncertain write.
    commit = after['mergeCommit']
    _require(after_id == remote_id and after['id'] == row['id'] and after['state'] == 'MERGED'
             and after['merged'] is True and commit['oid'] == oid and after['baseRef']['target']['oid'] == oid
             and commit['tree']['oid'] == tree and commit['parents']['totalCount'] == 1
             and commit['parents']['nodes'] == [{'oid': result['baseHead']}], github._FAILED)
    return dict(mergeHead=oid, number=number, url=pull['url'], head=repo.head, base='main',
                message=f'Squash-merged #{number} into main.')


def _github(request, name, args, reviewed):
    repo, login = request.repo, github._login(args['login'])
    _require(args['base'] == 'main', _MAIN)
    _feature(repo, repo.branch)
    _origin(repo)
    target = repo.info['github']
    github._repository(target)
    request.share(target)
    request.share(args)
    exe = github._executable(request.project)
    _require(exe, github._MISSING)
    with tempfile.TemporaryDirectory(prefix='suite-gh-', dir=panel._scratch(request.project)) as tmp:
        gh = github._GitHub(exe, tmp)
        remote = request.remote()

        def current():
            # A worker journal poll may block. Check it before binding the
            # active account and clean checkout, then only the local Stop flag.
            request.current()
            _require(gh.accounts()[0] == login, github._CHANGED)
            _clean(repo)
            _local_stop(request.stopped)

        def approve(prompt):
            request.approve(prompt)
            remote.check_origin()
            return True

        if name == 'github_create_pr':
            _require(isinstance(args['body'], str) and args['body'].strip(), github._INVALID)
            create = dict(login=login, base='main', draft=False, title=args['title'], body=args['body'])
            result = github._create(gh, repo, create, approve, current, for_tools=True)
            current()
            return result

        number = github._number(args['number'])
        main = github._oid(repo._state.refs.get('refs/heads/main'))
        merge = name == 'github_merge_pr'
        review = name == 'github_review_pr'
        if merge:
            _require(github._oid(args['baseHead']) == main, _MAIN)
        with local._view(repo) as reader:
            _require(repo.head != main, _MAIN)
            reader.run('merge-base', '--is-ancestor', main, repo.head)
            tree = local._oid(reader.run('rev-parse', '--verify', repo.head + '^{tree}'))
        # draft_identity includes the metadata directory, all origin destinations
        # and the branch. Equal commit pairs alone do not identify a checkout.
        checkout = (repo.project.root, repo.project.identity, repo.draft_identity, repo._state.config,
                    repo._state.executable, exe, gh.version, target, login, number, repo.head, main, tree)
        if reviewed is not None:
            _require(reviewed.checkout == checkout, _REVIEW)
        diff = _patch(repo, main, request.share) if review else ''
        detail = (f'https://github.com/{target}/pull/{number}\nAccount: @{login}\n'
                  f'From: {repo.branch} at {repo.head}\nBase: main at {main}')
        if merge:
            summary = 'Recheck GitHub and squash-merge this PR into main immediately if all checks and reviews pass?'
        elif review:
            summary = 'Check GitHub and share this diff and checked, untrusted review feedback with the model?'
            detail += '\n\n' + diff
        else:
            summary = 'Check GitHub and share PR, CI and review status with the model?'
        approve(summary + '\n\n' + detail)
        current()
        extra = _STATUS % (('body', 'path comments(first:1){nodes{body}}') if review else ('', ''))
        remote_id, row, pull = gh.view(target, login, number, extra)
        _matches(repo, remote_id, row, pull)
        identity = remote_id, row['id'], pull['url']
        if reviewed is not None:
            _require(reviewed.remote == identity, _REVIEW)
        result = _report(request, row, pull, main, diff)
        if review:
            request.review = _Review(checkout, identity)
        if merge:
            result = _merge(gh, current, repo, login, remote_id, row, result, tree)
        current()
        return result


def perform(project, name, args, confirm, stopped, check_share, *, review=None, stage_start=False):
    """Pass a fresh host-only dict on review and the same dict on the one merge attempt."""
    try:
        reviewed = None
        if review is not None:
            _require(type(review) is dict and name in ('github_review_pr', 'github_merge_pr'), _REVIEW)
            if name == 'github_merge_pr':
                # Claim before validation, consent or I/O. Even a refused or
                # ambiguous attempt must not leave reusable merge authority.
                reviewed = review.pop('receipt', None)
                _require(isinstance(reviewed, _Review) and reviewed.owner is review, _REVIEW)
                reviewed.owner = None
                _require(not review, _REVIEW)
            else:
                _require(not review, _REVIEW)
        fields = {'branch', 'head'} if name in _LOCAL else _FIELDS.get(name)
        _require(isinstance(args, dict) and fields, local._INVALID)
        # Only an interactive create can carry existing work. A managed stage
        # always verifies a clean synchronized main; no model field can opt out.
        keep_changes = name == 'git_create_branch' and not stage_start
        if keep_changes and 'localOnly' in args:
            _require(type(args['localOnly']) is bool, local._INVALID)
            fields = fields | {'localOnly'}
        _require(args.keys() == fields, local._INVALID)
        request = _Request(project, args, confirm, stopped, check_share, keep_changes=keep_changes)
        result = request.git(name, args) if name in _LOCAL else _github(request, name, args, reviewed)
        check_share(result)
        request.guard()
        if review is not None and name == 'github_review_pr':
            # Pending checks still pin the PR across a managed stage's wait,
            # but only a fully checked ready review grants merge authority.
            if result['ready'] is True:
                request.review.owner = review
            review['receipt'] = request.review
        return result
    except ProjectError:
        raise
    except Exception:
        raise ProjectError(_FAILED) from None
