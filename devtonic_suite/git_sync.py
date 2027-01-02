"""Explicit origin-only synchronization. No implicit merge commits, rebase, stash, or force push."""
import os
from pathlib import Path
import tempfile
from threading import Event
import unicodedata

from . import project_command as commands
from .git_repository import _ERRORS, _checkout_names, _checkout_parents, _state, valid_branch
from .project import ProjectError, _RESERVED, _identity
from .studio_git import _GIT, _OID, _Reader, _folder, _head, _scratch


_LABEL = {'fetch': 'Fetch branches from origin', 'pull': 'Pull fast-forward changes',
          'push': 'Push the displayed commit', 'sync': 'Pull fast-forward changes and push this branch'}
_CHANGED = 'Repository changed. Inspect the local and remote branches before retrying.'
_CONNECT = 'Could not verify origin. Check your Git connection and sign-in, then refresh.'
_DIRTY = 'Pull and sync need a clean working tree. Commit or set aside your changes first.'
_DIVERGED = 'The branches diverged. Resolve the differences in a terminal. Suite did not rebase or force push.'
_PUSH = 'Could not verify the push. Check the branch on origin before retrying.'


def _transport_path(name):
    # Only for local directory checks before a confirmed fast-forward. Git can
    # update files outside the editor listing (e.g. .github). Never use this to
    # open or share their contents; assisted pulls have a separate diff review.
    path = Path(name)
    if not path.parts or path.anchor or len(name) > 1024 or path.as_posix() != name:
        raise ProjectError(_CHANGED)
    for part in path.parts:
        part = unicodedata.normalize('NFKC', part).casefold()
        if (part == '.git' or part.endswith(('.', ' ')) or not part.isprintable()
                or any(c in part for c in '/\\:*?"<>|~') or _RESERVED.match(part)):
            raise ProjectError(_CHANGED)
    return path


class _Remote:
    def __init__(self, repo, guard):
        self.repo = repo
        self.guard = guard
        self.branch = repo.branch
        self.head = repo.head
        self.ref = 'refs/heads/' + self.branch
        self.tracking = 'refs/remotes/origin/' + self.branch
        self.before, _ = _state(repo.project, repo.git)
        # Only explicitly requested operations use the user's configured Git
        # transport and credential helpers. No Agent keys, config overrides or UI input.
        self.env = {key: os.environ[key] for key in (
            'HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'SYSTEMROOT', 'WINDIR', 'USER', 'USERNAME',
            'TMP', 'TEMP', 'TMPDIR', 'LANG', 'XDG_CONFIG_HOME', 'XDG_RUNTIME_DIR', 'DBUS_SESSION_BUS_ADDRESS',
        ) if key in os.environ}
        local = Path(repo.origin).is_absolute() or repo.origin.startswith(('./', '../'))
        if local:
            path = (repo.project.root / repo.origin).resolve(strict=True)
            if not path.is_dir() or repo.project._in_profile(path):
                raise ProjectError(_CONNECT)
            self.local = path, path.stat()
        else:
            self.local = None
        paths = [Path(repo.git).parent, Path.home() / '.local/bin', *map(Path, commands._PATH.split(os.pathsep))]
        if os.name == 'nt':
            paths += [Path(self.env['SYSTEMROOT']) / 'System32', Path(repo.git).parent.parent / 'usr/bin']
        self.env.update(PATH=os.pathsep.join(str(p) for p in paths if p.is_absolute()
                                             and not p.resolve().is_relative_to(repo.project.root)),
                        GIT_ALLOW_PROTOCOL='file' if local else 'https:ssh', GIT_DIR='.git', GIT_WORK_TREE='.',
                        GIT_TERMINAL_PROMPT='0', GH_PROMPT_DISABLED='1', GCM_INTERACTIVE='never',
                        GIT_OPTIONAL_LOCKS='0', GIT_NO_REPLACE_OBJECTS='1', GIT_NO_LAZY_FETCH='1',
                        GIT_REDIRECT_STDERR='off', LC_ALL='C')
        self.stop = Event()

    def verify(self):
        # Fetch legitimately updates remote refs. Bind each subsequent process to the
        # approved installation, folder, local branch, tip and origin configuration.
        self.guard()
        current, _ = _state(self.repo.project, self.repo.git)
        before = self.before
        if (current.directory != before.directory or current.executable != before.executable
                or current.worktrees != before.worktrees
                or current.config != before.config or current.head != (self.branch or None, self.head.encode() or None)):
            raise ProjectError(_CHANGED)
        if self.local:
            path = (self.repo.project.root / self.repo.origin).resolve(strict=True)
            if self.local[0] != path or not os.path.samestat(self.local[1], path.stat()):
                raise ProjectError(_CHANGED)

    def call(self, *args, failure=_CONNECT, accept=(0,), checkout=None):
        argv = [self.repo.git, '--no-pager', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=' + os.devnull,
                '-c', 'gc.auto=0', '-c', 'maintenance.auto=false', '-c', 'submodule.recurse=false',
                '-c', 'remote.origin.mirror=false', '-c', 'fetch.prune=false', '-c', 'push.followTags=false', *args]
        project = self.repo.project

        def verify():
            self.verify()
            if checkout is None:
                return
            # The editor/worker guard can block. Check after it, including
            # immediately before resuming a suspended Windows process.
            for path in checkout:
                _checkout_parents(project, path)
            # Even an empty delta advances a ref. Recheck the merge destination
            # after the scan without another host wait or full refs walk.
            with _folder(project, _GIT) as meta:
                if (_identity(meta.stat('.')) != self.before.directory
                        or _head(project) != (self.branch, self.head.encode())):
                    raise ProjectError(_CHANGED)

        with commands._job(project) as job, commands._launch_folder(project, self.stop, verify) as folder:
            if job:
                code, output = job.run(argv, folder.path, self.env, self.stop, verify)
            else:
                code, output = commands._posix(argv, folder.fd, self.env, self.stop)
        if code not in accept:
            raise ProjectError(failure)
        return code, bytes(output).rstrip(b'\r\n')

    def check_origin(self):
        for flags in ([], ['--push']):
            _, destination = self.call('remote', 'get-url', *flags, '--all', 'origin')
            if destination != self.repo.origin.encode():
                raise ProjectError('Use a single origin without URL rewrites or a separate push destination.')

    def tip(self):
        _, result = self.call('ls-remote', '--exit-code', '--refs', '--quiet', 'origin', self.ref)
        oid, _, ref = result.partition(b'\t')
        if ref != self.ref.encode() or not _OID.fullmatch(oid):
            raise ProjectError(_CONNECT)
        return oid.decode()

    def clean(self):
        _, result = self.call('status', '--porcelain=v1', '-z', '--untracked-files=normal', '--ignore-submodules=none',
                              failure=_DIRTY)
        if result:
            raise ProjectError(_DIRTY)

    def fetch(self, all_branches=False):
        spec = 'refs/heads/*:refs/remotes/origin/*' if all_branches else self.ref + ':' + self.tracking
        self.call('fetch', '--quiet', '--atomic', '--no-tags', '--no-prune', '--no-recurse-submodules',
                  '--no-write-fetch-head', '--refmap=', 'origin', spec)
        self.verify()

    def incoming(self, target):
        # Fetch updated tracking refs. Inspect only the two pinned commits in
        # a fresh isolated view, never via transport config or partial output.
        self.verify()
        project = self.repo.project
        try:
            with tempfile.TemporaryDirectory(prefix='suite-pull-', dir=_scratch(project)) as work:
                reader = _Reader(project, self.repo.git, Path(work))
                if (reader.branch, reader.commit) != (self.branch, self.head.encode()):
                    raise ProjectError(_CHANGED)
                paths = tuple(_transport_path(name) for name in _checkout_names(reader, self.head, target))
                reader.check()
                return paths
        except _ERRORS:
            raise ProjectError(_CHANGED) from None

    def pull(self, check_update=None):
        self.clean()
        self.fetch()
        target = self.tip()
        if self.call('rev-parse', '--verify', self.tracking)[1] != target.encode():
            raise ProjectError(_CHANGED)
        if target == self.head or self.call('merge-base', '--is-ancestor', target, self.head, accept=(0, 1))[0] == 0:
            return
        self.call('merge-base', '--is-ancestor', self.head, target, failure=_DIVERGED)
        conversion = ()
        if check_update:
            check_update(self, target)
            # Chat and managed stages recheck the result against an isolated
            # index. Don't let a system-wide autocrlf create apparent edits
            # on that pull. Keep repository settings and attributes in effect.
            if 'autocrlf' not in self.repo._conversion:
                conversion = ('-c', 'core.autocrlf=false')
        checkout = self.incoming(target)
        self.clean()
        self.call(*conversion, 'merge', '--ff-only', '--no-edit', '--no-stat', '--no-autostash', '--no-overwrite-ignore', target,
                  checkout=checkout, failure='Fast-forward failed. Check your saved files and local branch before retrying.')
        self.head = target
        self.verify()

    def push(self):
        # Pin the exact source commit. No automatic fallback after an uncertain write.
        self.check_origin()
        self.call('push', '--quiet', '--no-follow-tags', '--no-recurse-submodules', 'origin',
                  self.head + ':' + self.ref, failure=_PUSH)
        if self.tip() != self.head:
            raise ProjectError(_PUSH)
        self.verify()

    def track(self):
        if self.repo.info['upstream']:
            return
        # Only publish the binding if origin actually points to the verified tip.
        message = 'The branch was synchronized, but tracking is not set. Refresh and check your Git configuration.'
        if self.call('rev-parse', '--verify', self.tracking, failure=message)[1] != self.head.encode():
            raise ProjectError(message)
        self.call('branch', '--set-upstream-to=' + self.tracking, self.branch, failure=message)
        state, _ = _state(self.repo.project, self.repo.git)
        if (state.head != (self.branch, self.head.encode()) or state.directory != self.before.directory
                or state.worktrees != self.before.worktrees):
            raise ProjectError(message)
        self.before = state
        if self.call('rev-parse', '--symbolic-full-name', '@{upstream}', failure=message)[1] != self.tracking.encode():
            raise ProjectError(message)


def synchronize(repo, action, confirm, check, guard, *, stopped=None, check_update=None):
    if (action not in _LABEL or not repo.origin or action != 'fetch' and (
            not valid_branch(repo.branch) or not repo.head or repo.info['upstream'] not in ('', 'origin/' + repo.branch))):
        raise ProjectError('Select a committed branch with a matching origin branch, or publish a new one with Push.')
    remote = _Remote(repo, guard)
    if stopped is not None:
        remote.stop = stopped
    check()
    details = (f'Folder: {repo.project.root}\nOrigin: {repo.origin}\nBranch: {repo.branch or "Detached HEAD"}\n'
               f'Commit: {repo.head or "No commits yet"}\n\n'
               'This uses your Git configuration and may run credential helpers or filters. Only continue for a '
               'trusted project and remote.')
    if action in ('push', 'sync'):
        details += '\nThis can publish all outgoing commits to origin, including files not displayed in Suite.'
    if action in ('pull', 'sync'):
        details += '\nOnly fast-forward updates are applied. Saved files may change.'
        if check_update:
            details += '\nThis pull uses repository line endings, not a global autocrlf default.'
    if confirm(f'{_LABEL[action]}?\n\n{details}') is not True:
        return False
    check()
    remote.check_origin()
    if action == 'fetch':
        remote.fetch(all_branches=True)
        return {'message': 'Fetched origin. Your working files were not changed.'}
    if action in ('pull', 'sync'):
        remote.pull(check_update)
    if action in ('push', 'sync'):
        if check_update:
            check_update(remote, remote.head)
        remote.push()
        remote.track()
    label = {'push': 'Pushed', 'pull': 'Pulled', 'sync': 'Synchronized'}[action]
    result = {'message': f'{label} origin/{repo.branch} · {remote.head[:10]}.'}
    if check_update:
        # Chat needs exact equality (a local branch ahead of origin is not synced).
        if remote.tip() != remote.head:
            raise ProjectError(_CHANGED)
        result['head'] = remote.head
    return result
