"""Explicit Git panel actions. GitHub CLI owns authentication, never the webview."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Timer

from .project import ProjectError, _version, check_private_text


_MISSING = 'Install a current GitHub CLI (gh) to use GitHub in Suite.'
_FAILED = 'Could not verify the GitHub result. Check GitHub before retrying.'
_CHANGED = 'The project, branch or GitHub account changed. Refresh and review again.'
_INVALID = 'Choose a valid GitHub action and review its details.'
_ERRORS = (KeyError, TypeError, OSError, ValueError, RuntimeError, subprocess.SubprocessError)
_LIMIT = 512 * 1024
_TIMEOUT = 45
_LOGIN_TIMEOUT = 300
_CODE = re.compile(rb'\bone-time code:\s*([A-Z0-9]{4}-[A-Z0-9]{4})\s*$')
_PR = 'id number title state url headRefName headRefOid baseRefName isDraft mergeable'
_LIST = 'pullRequests(first:10, states:[OPEN], orderBy:{field:CREATED_AT, direction:DESC}) {nodes {' + _PR + '}}'
_REFS = 'head:ref(qualifiedName:$head){name target{oid}} base:ref(qualifiedName:$base){name}'
_CREATE = '''mutation($input:CreatePullRequestInput!) {
    createPullRequest(input:$input) {pullRequest {id number}}
}'''
# gh pr merge can implicitly enable auto-merge or enqueue a PR. Request only
# a direct, SHA-conditional squash, never a queue, admin override or deletion.
_MERGE = '''mutation($input:MergePullRequestInput!) {
    mergePullRequest(input:$input) {pullRequest {id number merged mergeCommit {oid}}}
}'''


def _require(condition, message=_INVALID):
    if not condition:
        raise ProjectError(message)


def _public(value, limit):
    _require(isinstance(value, str) and 0 < len(value) <= limit and value.isprintable())
    check_private_text(value, for_tools=True)
    return value


def _login(value):
    _require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,38}', _public(value, 39)))
    return value


def _repository(value):
    owner, _, name = _public(value, 140).partition('/')
    _login(owner)
    _require(re.fullmatch(r'[A-Za-z0-9_.-]{1,100}', name) and name not in ('.', '..'))
    return owner, name


def _branch(value):
    _public(value, 255)
    _require(value not in ('@', 'HEAD') and not value.startswith(('-', 'refs/')) and not value.endswith('.')
             and not re.search(r'[\s~^:?*\[\\]|\.\.|@\{', value)
             and all(p and not p.startswith('.') and not p.endswith('.lock') for p in value.split('/')))
    return value


def _number(value):
    _require(type(value) is int and 0 < value <= 2147483647)
    return value


def _oid(value):
    _require(isinstance(value, str) and re.fullmatch('[0-9a-f]{40}', value) and value != '0' * 40)
    return value


def _pull(row, target):
    _require(isinstance(row, dict) and type(row.get('isDraft')) is bool
             and row.get('mergeable') in ('MERGEABLE', 'CONFLICTING', 'UNKNOWN'))
    number = _number(row.get('number'))
    url = f'https://github.com/{target}/pull/{number}'
    _require(row.get('url') == url)
    return dict(number=number, title=_public(row.get('title'), 256), head=_branch(row.get('headRefName')),
                base=_branch(row.get('baseRefName')), oid=_oid(row.get('headRefOid')), draft=row['isDraft'],
                mergeable=row['mergeable'], url=url)


def _executable(project):
    # Packaged desktop launches often have a minimal PATH. Don't search the cwd,
    # project, Agent environment, shell aliases or Windows command wrappers.
    home = Path.home()
    paths = [home / '.local/bin']
    if os.name == 'nt':
        paths += [Path(os.getenv('ProgramFiles', 'C:/Program Files')) / 'GitHub CLI',
                  home / 'AppData/Local/Programs/GitHub CLI', home / 'AppData/Local/Microsoft/WinGet/Links']
    else:
        paths += [Path(p) for p in ('/opt/homebrew/bin', '/usr/local/bin', '/usr/bin', '/opt/local/bin', '/snap/bin')]
    for folder in paths:
        path = folder / ('gh.exe' if os.name == 'nt' else 'gh')
        if not path.is_absolute() or path.is_relative_to(project.root) or not path.is_file():
            continue
        resolved = path.resolve(strict=True)
        if (not resolved.is_relative_to(project.root) and not project._in_profile(resolved)
                and os.access(resolved, os.X_OK)):
            return path
    return None


def _environment(cwd):
    # Keep OS login/keyring access. Never adopt shell credentials, project Git
    # settings, proxy, debug logging, executable overrides or a different host.
    env = {key: value for key, value in os.environ.items() if key.upper() in {
        'HOME', 'USER', 'LOGNAME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'SYSTEMROOT', 'WINDIR',
        'USERNAME', 'HOMEDRIVE', 'HOMEPATH', 'DBUS_SESSION_BUS_ADDRESS', 'XDG_RUNTIME_DIR'}}
    env.update(PATH=os.defpath, LC_ALL='C', NO_COLOR='1', TERM='dumb', TMP=cwd, TEMP=cwd, TMPDIR=cwd,
               GH_PROMPT_DISABLED='1', GH_TELEMETRY='0', GH_NO_UPDATE_NOTIFIER='1',
               GH_NO_EXTENSION_UPDATE_NOTIFIER='1', GH_BROWSER=os.devnull, GIT_TERMINAL_PROMPT='0',
               GIT_CEILING_DIRECTORIES=str(Path(cwd).parent), GIT_CONFIG_NOSYSTEM='1',
               GIT_CONFIG_GLOBAL=str(Path(cwd) / 'gitconfig'))
    return env


def _device_login(stream, device):
    # Non-TTY gh writes the prompt to stderr. Only the native host knows how
    # to open the device page; do not use URLs from this stream.
    remaining, shown = 32768, False
    while line := stream.readline(remaining + 1):
        remaining -= len(line)
        _require(remaining >= 0, _FAILED)
        match = _CODE.search(line)
        if match:
            _require(not shown, _FAILED)
            if device(match[1].decode('ascii')) is not True:
                return False
            shown = True
    _require(shown, 'Could not start GitHub device sign-in. Check your GitHub CLI version.')
    return True


class _GitHub:
    def __init__(self, exe, cwd):
        self.exe, self.version = exe, _version(exe.stat())
        self.cwd, self.env = cwd, _environment(cwd)

    def run(self, *args, packet=None, device=None):
        _require(_version(self.exe.stat()) == self.version, _CHANGED)
        command = [str(self.exe), *args, '--hostname', 'github.com']
        source = subprocess.PIPE if packet is not None else subprocess.DEVNULL
        login = device is not None
        discard = args[:2] in (('auth', 'switch'), ('auth', 'logout'))
        with subprocess.Popen(command, cwd=self.cwd, env=self.env, stdin=source,
                              stdout=subprocess.DEVNULL if discard else subprocess.PIPE,
                              stderr=subprocess.STDOUT if login else subprocess.DEVNULL,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)) as p:
            timer = Timer(_LOGIN_TIMEOUT if login else _TIMEOUT, p.kill)
            timer.start()
            try:
                if login and not _device_login(p.stdout, device):
                    return False
                if discard or login:
                    _require(p.wait() == 0, 'GitHub CLI could not finish the account change. Refresh GitHub.')
                    return True
                if packet is not None:
                    # Free text is data, not command-line arguments or a file in the checkout.
                    with p.stdin:
                        p.stdin.write(json.dumps(packet, ensure_ascii=False).encode())
                raw = p.stdout.read(_LIMIT + 1)
                _require(len(raw) <= _LIMIT and p.wait() == 0, _FAILED)
                return json.loads(raw.decode())
            finally:
                timer.cancel()
                timer.join()
                if p.poll() is None:
                    p.kill()

    def accounts(self):
        rows = self.run('auth', 'status', '--json', 'hosts', '--no-refresh', '--jq',
                        '[.hosts["github.com"][]? | {login, active, state}]')
        _require(isinstance(rows, list) and len(rows) <= 100, _FAILED)
        active, accounts, known = '', [], set()
        for row in rows:
            _require(isinstance(row, dict), _FAILED)
            login = _login(row.get('login'))
            _require(login not in known and type(row.get('active')) is bool, _FAILED)
            known.add(login)
            if row.get('state') != 'success':
                continue
            accounts.append(login)
            if row['active']:
                _require(not active, _FAILED)
                active = login
        return active, accounts, known

    def graphql(self, query, variables):
        reply = self.run('api', 'graphql', '--method', 'POST', '--input', '-',
                         packet={'query': query, 'variables': variables})
        _require(isinstance(reply, dict) and not reply.get('errors') and isinstance(reply.get('data'), dict), _FAILED)
        return reply['data']

    def repository(self, target, login, fields, declaration='', **variables):
        owner, name = _repository(target)
        query = ('query($owner:String!, $name:String!' + declaration + ') {viewer {login} '
                 'repository(owner:$owner, name:$name) {id nameWithOwner ' + fields + '}}')
        data = self.graphql(query, dict(owner=owner, name=name, **variables))
        _require(isinstance(data.get('viewer'), dict) and data['viewer'].get('login') == login, _CHANGED)
        repo = data.get('repository')
        _require(isinstance(repo, dict) and isinstance(repo.get('nameWithOwner'), str)
                 and repo['nameWithOwner'].isascii() and repo['nameWithOwner'].lower() == target.lower(), _CHANGED)
        _public(repo.get('id'), 256)
        return repo

    def view(self, target, login, number, extra):
        fields = 'pullRequest(number:$number) {' + _PR + ' ' + extra + '}'
        repo = self.repository(target, login, fields, ', $number:Int!', number=number)
        row = repo.get('pullRequest')
        pull = _pull(row, repo['nameWithOwner'])
        _require(pull['number'] == number, _CHANGED)
        _public(row.get('id'), 256)
        return repo['id'], row, pull


def _status(gh, target):
    result = dict(available=gh is not None, login='', accounts=[], pulls=[], message=_MISSING)
    if gh is None:
        return result
    try:
        login, accounts, _ = gh.accounts()
        result.update(login=login, accounts=accounts, message='Sign in to GitHub to see pull requests.')
        if login and not target:
            result['message'] = 'This project has no GitHub origin.'
        elif login:
            repository = gh.repository(target, login, _LIST)
            rows = repository['pullRequests']['nodes']
            _require(isinstance(rows, list) and len(rows) <= 10)
            result['message'] = ''
            for row in rows:
                try:
                    _require(isinstance(row, dict) and row.get('state') == 'OPEN')
                    result['pulls'].append(_pull(row, repository['nameWithOwner']))
                except ProjectError:
                    result['message'] = 'Some pull requests could not be shown safely.'
    except _ERRORS:
        result['message'] = _FAILED
    return result


def _account(gh, action, args, confirm, check, device):
    _require(args.keys() == (set() if action == 'login' else {'login'}))
    target = '' if action == 'login' else _login(args['login'])
    before = gh.accounts()
    current, accounts, previous = before
    if action == 'login':
        question = 'Sign in to GitHub in your browser?'
        detail = ('GitHub CLI will save your sign-in and use HTTPS for github.com. Without a system keyring, '
                  'it may save credentials in plain text. Enter the code only at github.com/login/device.')
    else:
        _require(target in accounts, _CHANGED)
        if action == 'switchAccount':
            _require(current != target, _CHANGED)
            question = f'Switch GitHub CLI to @{target}?'
            detail = 'This changes the active github.com account for other projects and tools too.'
        else:
            question = f'Sign @{target} out of GitHub CLI?'
            detail = ('This removes the saved github.com sign-in and may revoke it for other tools '
                      'using the same credentials.')
    if confirm(f'{question}\n\nActive GitHub CLI account: {current or "none"}\n{detail}') is not True:
        return False
    check()
    _require(gh.accounts() == before, _CHANGED)
    check()
    if action == 'login':
        def show(code):
            check()
            try:
                return device(code)
            except Exception:
                raise ProjectError('Could not open GitHub device sign-in.') from None

        if not gh.run('auth', 'login', '--web', '--git-protocol', 'https', device=show):
            return False
    else:
        gh.run('auth', 'logout' if action == 'logout' else 'switch', '--user', target)
    active, _, known = gh.accounts()
    if action == 'logout':
        _require(known == previous - {target}, _FAILED)
        return {'message': f'Signed @{target} out of GitHub CLI.'}
    if action == 'login':
        _require(active and previous <= known, _FAILED)
    else:
        _require(active == target and previous == known, _FAILED)
    return {'message': f'Active GitHub CLI account: @{active}.'}


def _approved(gh, login, confirm, check, message):
    if confirm(message) is not True:
        return False
    check()
    _require(gh.accounts()[0] == login, _CHANGED)
    return True


def _body(text):
    _require(isinstance(text, str) and len(text) <= 65536)
    text = text.replace('\r\n', '\n')
    _require(text.replace('\n', '').replace('\t', '').isprintable())
    check_private_text(text, for_tools=True)
    return text


def _create(gh, repo, args, confirm, check, *, for_tools=False):
    _require(args.keys() == {'login', 'base', 'draft', 'title', 'body'} and type(args['draft']) is bool)
    target = repo.info.get('github')
    _repository(target)
    login, base = _login(args['login']), _branch(args['base'])
    branch, oid = _branch(repo.branch), _oid(repo.head)
    _require(branch != base, 'Choose a different base branch for the pull request.')
    title, body, draft = _public(args['title'], 256), _body(args['body']), args['draft']
    _require(title.strip() and title == title.strip(), 'Enter a pull request title without surrounding spaces.')
    kind = 'draft pull request' if draft else 'pull request'
    message = (f'Create this {kind} on GitHub?\n\nPublish as @{login} to github.com/{target}\n'
               f'From: {branch} at {oid}\nInto: {base}\n\nTitle: {title}\n\nDescription:\n{body}')
    if not _approved(gh, login, confirm, check, message):
        return False
    if for_tools:
        check()
    remote = gh.repository(target, login, _REFS, ', $head:String!, $base:String!',
                           head='refs/heads/' + branch, base='refs/heads/' + base)
    head = remote.get('head')
    _require(isinstance(head, dict) and head.get('name') == branch and isinstance(head.get('target'), dict)
             and head['target'].get('oid') == oid,
             'Push the current branch and its latest commit before creating a PR.')
    _require(isinstance(remote.get('base'), dict) and remote['base'].get('name') == base,
             'Choose an existing base branch on GitHub.')
    values = dict(repositoryId=remote['id'], headRefName=branch, baseRefName=base, draft=draft, title=title, body=body)
    check()
    receipt = gh.graphql(_CREATE, {'input': values})['createPullRequest']['pullRequest']
    number = _number(receipt['number'])
    if for_tools:
        check()
    repo_id, row, pull = gh.view(target, login, number, 'author {login} body isCrossRepository')
    _require(repo_id == remote['id'] and row['id'] == receipt['id'] and row['state'] == 'OPEN'
             and row['author']['login'] == login and row['isCrossRepository'] is False
             and (pull['base'], pull['head'], pull['oid']) == (base, branch, oid)
             and pull['draft'] is draft and pull['title'] == title
             and _body(row['body']).removesuffix('\n') == body.removesuffix('\n'), _FAILED)
    result = {'message': f'Created {kind} #{number}.', 'url': pull['url']}
    if for_tools:
        result.update(number=number, head=oid, base=base)
    return result


def _merge(gh, repo, args, confirm, check):
    _require(args.keys() == {'login', 'number', 'base', 'oid'})
    target = repo.info.get('github')
    _repository(target)
    login, base = _login(args['login']), _branch(args['base'])
    number, oid = _number(args['number']), _oid(args['oid'])
    message = (f'Squash-merge pull request #{number}?\n\nhttps://github.com/{target}/pull/{number}\n'
               f'Account: @{login}\nReviewed head: {oid}\nThis updates {base} on GitHub immediately.')
    if not _approved(gh, login, confirm, check, message):
        return False
    remote, row, pull = gh.view(target, login, number, 'mergeStateStatus reviewDecision autoMergeRequest {enabledAt}')
    _require((pull['oid'], pull['base']) == (oid, base), _CHANGED)
    _require(row['state'] == 'OPEN' and not pull['draft'] and pull['mergeable'] == 'MERGEABLE'
             and row['mergeStateStatus'] in ('CLEAN', 'HAS_HOOKS') and row['reviewDecision'] in (None, 'APPROVED')
             and row['autoMergeRequest'] is None, 'This PR is not ready for a direct squash merge. Check GitHub.')
    values = dict(pullRequestId=row['id'], expectedHeadOid=oid, mergeMethod='SQUASH')
    check()
    receipt = gh.graphql(_MERGE, {'input': values})['mergePullRequest']['pullRequest']
    _require(receipt['id'] == row['id'] and _number(receipt['number']) == number and receipt['merged'] is True, _FAILED)
    merge_oid = _oid(receipt['mergeCommit']['oid'])
    repo_id, merged, after = gh.view(target, login, number, 'merged mergeCommit {oid}')
    _require(repo_id == remote and merged['id'] == row['id'] and merged['state'] == 'MERGED'
             and merged['merged'] is True and merged['mergeCommit']['oid'] == merge_oid
             and (after['base'], after['oid'], after['head']) == (base, oid, pull['head']), _FAILED)
    return {'message': f'Squash-merged #{number} into {base}.', 'url': after['url']}


def _scope(repo):
    return (repo.project, repo.project.root, repo.branch, repo.head, repo.info.get('github'),
            repo.info.get('base'), repo.info.get('upstream'))


def perform(repo, action, args, confirm, check, device):
    """Handle one explicit panel click; nothing here runs during local Git refresh."""
    from .studio_git import _scratch
    _require(isinstance(args, dict) and isinstance(action, str))
    captured = _scope(repo)

    def current():
        check()
        _require(_scope(repo) == captured, _CHANGED)

    current()
    try:
        exe = _executable(repo.project)
        if exe is None:
            _require(action == 'github' and not args, _MISSING)
            return _status(None, '')
        with tempfile.TemporaryDirectory(prefix='suite-gh-', dir=_scratch(repo.project)) as cwd:
            gh = _GitHub(exe, cwd)
            if action == 'github' and not args:
                result = _status(gh, repo.info.get('github'))
            elif action in ('login', 'logout', 'switchAccount'):
                result = _account(gh, action, args, confirm, current, device)
            elif action == 'createPr':
                result = _create(gh, repo, args, confirm, current)
            elif action == 'mergePr':
                result = _merge(gh, repo, args, confirm, current)
            else:
                raise ProjectError(_INVALID)
            if result is not False:
                current()
            return result
    except ProjectError:
        raise
    except _ERRORS:
        raise ProjectError(_FAILED) from None
