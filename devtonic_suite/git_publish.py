"""One approved initial publication to a new, verified private github.com repository."""
from contextlib import ExitStack
from dataclasses import replace
from hashlib import sha256
import os
import re
import shlex
import tempfile

from . import git_github as github, git_repository as local, project_command as commands, studio_git as panel
from .git_setup import checked_paths, checked_text
from .project import MAX_BYTES, ProjectError, _check_stopped, _local_stop, _version, _write_guard


_OWNER = 'query($owner:String!) {viewer {login} repositoryOwner(login:$owner) {__typename id login}}'
_CREATE = '''mutation($input:CreateRepositoryInput!) {
    createRepository(input:$input) { repository {id nameWithOwner visibility isPrivate} }
}'''
_FIELDS = 'visibility isPrivate isEmpty'
_TRACKING = 'refs/remotes/origin/main'
_INITIAL = 'Private setup requires one reviewable initial commit on main, a matching index and no origin.'
_FAILED = 'GitHub publication could not be verified. The repository may exist. Check GitHub before any retry.'
_SIGN_IN = 'No active GitHub CLI account. Sign in on the computer in Git (F8); never send credentials in Chat.'


def account_status(project, confirm, check, check_share):
    exe = github._executable(project)
    if not exe:
        return {'available': False, 'message': github._MISSING}
    with tempfile.TemporaryDirectory(prefix='suite-gh-', dir=panel._scratch(project)) as tmp:
        gh = github._GitHub(exe, tmp)
        if confirm('Check GitHub CLI sign-in?\nNo sign-in, account change or publication.',
                   'Share only the active github.com login with this model.') is not True:
            raise ProjectError('GitHub account check declined.')
        check()
        login = gh.accounts()[0]
        check_share(login)
        return {'available': True, 'login': login, **({} if login else {'message': _SIGN_IN})}


def _initial(repo, reader, check_share):
    # Validate the actual outgoing objects, not just the clean worktree or a
    # filtered diff. A parent could publish deleted secrets from earlier commits.
    raw = reader.run('cat-file', 'commit', repo.head)
    header, sep, message = raw.partition(b'\n\n')
    lines = header.split(b'\n')
    local._require(sep and len(lines) == 3 and re.fullmatch(rb'tree [0-9a-f]{40}', lines[0])
                   and lines[1].startswith(b'author ') and lines[2].startswith(b'committer ')
                   and len(header) <= 2048 and len(message) <= 8193, _INITIAL)
    identity = '\n'.join(line.decode() for line in lines[1:])
    text = message.decode()
    checked_text(identity, check_share)
    checked_text(text, check_share)
    entries = local._entries(reader, repo.head)
    local._require(0 < len(entries) <= panel._MAX_CHANGES and entries == local._entries(reader)
                   and all(mode in (b'100644', b'100755') for mode, oid in entries.values()), _INITIAL)
    names = [key.decode() for key in entries]
    checked_paths(repo.project, names, check_share)
    ids = {oid.encode() for mode, oid in entries.values()}
    blobs = reader.blobs(ids)
    local._require(ids == blobs.keys() and not reader.limited, _INITIAL)
    for value in blobs.values():
        checked_text(value, check_share)
    return f'{identity}\n\nFiles ({len(names)}):\n' + '\n'.join(names) + '\n\nCommit message:\n' + text


def _origin_config(repo, reader, url):
    raw = panel._metadata(repo.project, panel._GIT / 'config', MAX_BYTES) or b''
    config = local._config(reader, raw)
    # Don't adopt or overwrite hidden origin settings, alternate destinations,
    # an existing upstream, includes, or a configured URL rewrite.
    local._require(not any(k.lower().startswith(('remote.', 'branch.main.', 'url.', 'include.', 'includeif.'))
                           for k in config) and not any(r.startswith('refs/remotes/origin/') for r in repo._state.refs),
                   _INITIAL)
    data = raw + (f'\n[remote "origin"]\n\turl = {url}\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n'
                  '[branch "main"]\n\tremote = origin\n\tmerge = refs/heads/main\n').encode()
    local._require(len(data) <= MAX_BYTES and local._config(reader, data) == {
        **config, 'remote.origin.url': url, 'remote.origin.fetch': '+refs/heads/*:refs/remotes/origin/*',
        'branch.main.remote': 'origin', 'branch.main.merge': 'refs/heads/main'}, _INITIAL)
    return data


def _install_origin(repo, data, stopped):
    # Only after the exact private tip has been read back. Git's lock files
    # exclude cooperating writers; undo only our own bytes on a failed update.
    project = repo.project
    with ExitStack() as stack:
        meta = stack.enter_context(panel._folder(project, panel._GIT))
        stack.enter_context(_write_guard(meta))
        config = stack.enter_context(local._lock(project, panel._GIT / 'config'))
        track = local._metadata_lock(stack, project, panel._GIT / _TRACKING)
        undo = stack.enter_context(ExitStack())
        repo.check()
        track(repo.head.encode() + b'\n', undo=undo, stopped=stopped)
        expected = replace(repo._state, refs={**repo._state.refs, _TRACKING: repo.head})
        local._require(local._state(project, repo.git)[0] == expected)
        config(data, undo=undo, stopped=stopped)
        current, actual = local._state(project, repo.git)
        local._require(actual == data and current == replace(expected, config=sha256(data).digest()))
        undo.pop_all()


def _push(repo, reader, gh, login, url, stopped):
    # Use the isolated Git directory, not `git push origin` in the checkout:
    # no project/global helpers, URL rewrites, hooks, extra refs or redirects.
    # Git invokes the pinned CLI credential helper itself. No token passes
    # through Suite, a command argument, the environment or the tool result.
    helper = '!' + shlex.quote(gh.exe.as_posix()) + ' auth git-credential'
    argv = [repo.git, '--no-pager', '-c', 'core.hooksPath=' + os.devnull, '-c', 'core.fsmonitor=false',
            '-c', 'http.followRedirects=false', '-c', 'credential.helper=', '-c', 'credential.helper=' + helper,
            '-c', 'credential.username=' + login, 'push', '--quiet', '--no-follow-tags', '--no-recurse-submodules',
            url, repo.head + ':refs/heads/main']
    env = {**reader.env, **gh.env, 'GIT_ALLOW_PROTOCOL': 'https', 'GIT_REDIRECT_STDERR': 'off',
           'GIT_CONFIG_GLOBAL': os.devnull}
    env.pop('XDG_CONFIG_HOME', None)  # Match the CLI's own OS account store.

    def verify():
        repo.check()
        local._require(_version(gh.exe.stat()) == gh.version, github._CHANGED)

    with commands._job(repo.project) as job, commands._launch_folder(repo.project, stopped, verify) as folder:
        if job:
            code, _ = job.run(argv, folder.path, env, stopped, verify)
        else:
            code, _ = commands._posix(argv, folder.fd, env, stopped)
    local._require(code == 0, _FAILED)


def _private(row, target, remote_id):
    name = row['nameWithOwner']
    local._require(row['id'] == remote_id and isinstance(name, str) and name.isascii() and name.lower() == target.lower()
                   and row['visibility'] == 'PRIVATE' and row['isPrivate'] is True, _FAILED)


def publish(repo, args, confirm, stopped, check_share):
    owner, name = args['owner'], args['name']
    target = owner + '/' + name
    url = f'https://github.com/{target}'
    origin = url + '.git'
    local._require(github._repository(target) == (owner, name) and not name.lower().endswith('.git')
                   and local._origin(origin)[2] == target, github._INVALID)
    local._require(repo.branch == 'main' and repo.head == github._oid(args['commit']) and not repo.origin, _INITIAL)
    check_share(url)
    with local._view(repo) as reader, tempfile.TemporaryDirectory(
            prefix='suite-gh-', dir=panel._scratch(repo.project)) as tmp:
        data = _origin_config(repo, reader, origin)
        preview = _initial(repo, reader, check_share)
        exe = github._executable(repo.project)
        local._require(exe, github._MISSING)
        gh = github._GitHub(exe, tmp)
        login = gh.accounts()[0]
        local._require(login, _SIGN_IN)
        check_share(login)
        summary = ('Create a new private GitHub repository and publish this initial commit?\n'
                   'Uploads this commit including author information and all listed files, then sets origin and '
                   'upstream. Organization members may have access. Failure can leave a repository on GitHub.')
        detail = (f'Account: @{login}\nOwner: {owner}\nRepository: {url}\nVisibility: private\n'
                  f'Branch: main\nCommit: {repo.head}\nOrigin: {origin}\n\n' + preview)
        local._require(len(detail.encode()) <= 128 * 1024, _INITIAL)
        if confirm(summary, detail) is not True:
            raise ProjectError('Publication declined.')

        def current():
            _check_stopped(stopped)
            local._require(gh.accounts()[0] == login, github._CHANGED)
            repo.check()
            _local_stop(stopped)

        current()
        # Resolve the approved owner to a stable ID before creating anything.
        info = gh.graphql(_OWNER, {'owner': owner})
        account = info['repositoryOwner']
        # GitHub returns the canonical capitalization, even for lowercase input.
        # Validate the owner and pin its ID; keep the exact reviewed URL.
        kind = 'User' if owner.lower() == login.lower() else 'Organization'
        local._require(info['viewer']['login'] == login and github._login(account['login']).lower() == owner.lower()
                       and account['__typename'] == kind, github._CHANGED)
        values = dict(ownerId=github._public(account['id'], 256), name=name, visibility='PRIVATE')
        current()
        try:
            created = gh.graphql(_CREATE, {'input': values})['createRepository']['repository']
            remote_id = github._public(created['id'], 256)
            _private(created, target, remote_id)
            empty = gh.repository(target, login, _FIELDS)
            _private(empty, target, remote_id)
            local._require(empty['isEmpty'] is True, _FAILED)
            current()
            _push(repo, reader, gh, login, origin, stopped)
            after = gh.repository(target, login, _FIELDS + ' ref(qualifiedName:"refs/heads/main") {target {oid}}')
            _private(after, target, remote_id)
            local._require(after['isEmpty'] is False and after['ref']['target']['oid'] == repo.head, _FAILED)
        except github._ERRORS:
            raise ProjectError(_FAILED) from None
        try:
            current()
            _install_origin(repo, data, stopped)
        except github._ERRORS:
            raise ProjectError('Private GitHub push verified, but local tracking is unverified. Check origin. Do not retry.') from None
        return {'private': True, 'url': url, 'branch': 'main', 'head': repo.head, 'upstream': 'origin/main'}
