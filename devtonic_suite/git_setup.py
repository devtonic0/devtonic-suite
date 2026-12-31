"""Turn-scoped Git setup. Reuse the Git panel's isolated, version-bound transactions."""
from pathlib import Path

from . import git_repository as local, studio_git as panel
from .project import ProjectError, _check_stopped, _check_tool_write, check_private_text
from .review import check_review_path


_INCOMPLETE = 'Cannot review this entire change safely. Check the files in Git on the computer.'


def checked_text(value, check_share):
    if not value.replace('\n', '').replace('\t', '').isprintable():
        raise ProjectError(_INCOMPLETE)
    check_private_text(value, for_tools=True)
    check_share(value)


def checked_paths(project, names, check_share):
    seen = set()
    for name in names:
        path = local._public_path(name, project)
        key = check_review_path(path)
        if key in seen or project._in_profile(project.root / path):
            raise ProjectError(_INCOMPLETE)
        seen.add(key)
        _check_tool_write(path)
        check_share(name)


def _preview(controller, paths, committing, check_share):
    lines = []
    for path in paths:
        groups = ('staged',) if committing else ('unstaged', 'untracked')
        pair = next((controller.changes[g, path] for g in groups if (g, path) in controller.changes), None)
        if pair is None:
            raise ProjectError('Select only exact, eligible changed files from git_status.')
        for text in pair:
            checked_text(text, check_share)
        diff = panel._diff(path, *pair)
        if diff['limited']:
            raise ProjectError(_INCOMPLETE)
        lines.append(diff['diff'] or f'{path}: empty file or mode/encoding change')
    return '\n'.join(lines)


def perform(project, name, args, confirm, stopped, check_share):
    def check():
        _check_stopped(stopped)
        with project._folder(Path()):
            pass

    def review(prompt):
        title, _, detail = prompt.partition('\n\n')
        if preview:
            detail += '\n\n' + preview
        if len(detail.encode()) > 128 * 1024:
            raise ProjectError(_INCOMPLETE)
        return confirm(title + '\nLocal change only. This will not publish to a remote.', detail)

    preview = ''
    if name == 'git_init':
        return local.initialize(project, review, check, stopped=stopped)
    if name == 'github_status':
        from .git_publish import account_status
        return account_status(project, confirm, check, check_share)

    controller = panel.GitController(project)
    status = controller.handle('git.status', {})
    if name == 'git_status':
        # Never expose raw remotes, paths outside the project, log subjects,
        # account details or the desktop panel's action/draft identifiers.
        fields = ('state', 'branch', 'head', 'initial', 'files', 'stagedSafe', 'limited', 'skipped')
        result = {key: status[key] for key in fields if key in status}
        check_private_text(result.get('branch', ''), for_tools=True)
        for row in result.get('files', []):
            check_private_text(row['path'], for_tools=True)
        check_share(result)
        return result

    repo = controller.repository
    if not repo or not local.valid_branch(repo.branch):
        raise ProjectError('Use git_init for a new project or select a standalone local branch on the computer.')
    repo.check()
    if name == 'github_publish_private':
        from .git_publish import publish
        return publish(repo, args, confirm, stopped, check_share)

    committing = name == 'git_commit'
    if committing:
        checked_text(args['message'], check_share)
        if not repo.info['stagedSafe']:
            raise ProjectError(local._PARTIAL)
        paths = sorted(path for group, path in controller.changes if group == 'staged')
    elif name == 'git_stage':
        paths = tuple(args['paths'])
    else:
        raise ProjectError('Unknown Git request.')
    checked_paths(project, paths, check_share)
    preview = f'Branch: {repo.branch} · HEAD: {repo.head or "no commits"}\n' + _preview(
        controller, paths, committing, check_share)
    return local.perform(repo, 'commit' if committing else 'stage', args if committing else {}, review, check,
                         selected=None if committing else paths, stopped=stopped)
