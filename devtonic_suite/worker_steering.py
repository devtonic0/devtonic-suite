"""Revision-bound desktop instructions. Only the live lease holder consumes them."""
import re

from .project import ProjectError, check_private_text


_STALE = 'Worker or stage changed. Refresh Workers before editing this chain.'
_LIMIT = 24_000
_MODES = ('append', 'remaining', 'replace')
_PHASES = ('', 'preparing', 'working', 'publishing', 'reviewing', 'revising', 'waiting', 'merging')
NOTICE = 'The chain was edited or used a PR workflow. Review the latest instructions and Git state before restarting.'
WORKFLOW = ('Each new stage needs a clean, up-to-date main and a dedicated branch. Suite requests separate '
            'approval for Git actions, publication to the existing GitHub repository and merge. It sends the '
            'reviewed diff to this model for a separate billed review and can run one additional repair turn '
            'and review. Checks and required approvals must pass. No force push or gate bypass.')


def valid(args):
    from .worker_store import MAX_STAGES, _plain_shape, run_id
    return (isinstance(args, dict) and args.keys() == {'run', 'revision', 'stage', 'mode', 'text', 'enabled'}
            and run_id(args['run']) and type(args['revision']) is int and 0 <= args['revision'] < 2**53
            and type(args['stage']) is int and 1 <= args['stage'] <= MAX_STAGES and type(args['enabled']) is bool
            and (args['text'] == '' if args['mode'] == 'workflow' else
                 args['mode'] in _MODES and not args['enabled'] and _plain_shape(args['text'], 4000)))


def _url(url):
    return isinstance(url, str) and (not url or len(url) <= 256 and bool(re.fullmatch(
        r'https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*', url)))


def valid_state(row):
    from .worker_store import _plain
    d = row['directions']
    if (row['status'] not in ('running', 'pausing', 'paused', 'gate', 'stopping') or not isinstance(d, dict)
            or d.keys() != {'queue', 'accepting', 'begun', 'workflowFrom', 'phase', 'pr', 'pending', 'ongoing',
                            'delivered', 'serial'} or d['phase'] not in _PHASES or not _url(d['pr'])
            or not all(type(d[k]) is bool for k in ('queue', 'accepting', 'begun'))
            or not all(type(d[k]) is int and 0 <= d[k] < 2**53 for k in ('workflowFrom', 'delivered', 'serial'))
            or d['workflowFrom'] > len(row['labels']) or not isinstance(d['pending'], list)
            or not isinstance(d['ongoing'], list) or len(d['ongoing']) > d['delivered']
            or len(d['pending']) + d['delivered'] > 64 or not all(_plain(s, 4000) for s in d['ongoing'])):
        return False
    for item in d['pending']:
        if (not isinstance(item, dict) or item.keys() != {'stage', 'mode', 'text'}
                or type(item['stage']) is not int or not len(row['results']) < item['stage'] <= len(row['labels'])
                or item['mode'] not in _MODES or d['queue'] and item['mode'] == 'replace'
                or not _plain(item['text'], 4000)):
            return False
    return _size(d) <= _LIMIT


def _size(d):
    return sum(len(s.encode()) for s in [*d['ongoing'], *(n['text'] for n in d['pending'])])


def project_row(row):
    # Never return the editable journal itself to the renderer, Chat or phone.
    d = row.pop('directions', None)
    if d:
        summary = {k: d[k] for k in ('queue', 'accepting', 'workflowFrom', 'phase', 'pr', 'delivered')}
        # A running queue can still be selecting its first unstarted stage.
        summary['nextStage'] = len(row['results']) + 1 + int(d['begun'])
        summary['accepting'] &= row['status'] in ('running', 'pausing', 'paused')
        row['steering'] = dict(summary, workflow=bool(d['workflowFrom']), pending=len(d['pending']))
    return row


def retire(row):
    d = row.pop('directions', None)
    if d and (d['delivered'] or d['pending'] or d['workflowFrom']) and row['status'] != 'done':
        # A launch-time recovery draft is no longer the operator's plan.
        extra = (f"\nLast PR: {d['pr']}" if d['pr'] else '')
        row['detail'] = (NOTICE + extra + '\n' + row['detail']).strip()[:4000]


def advance(row):
    d = row.get('directions')
    if d:
        if not d['begun'] or d['accepting']:
            raise ProjectError('Worker instructions have not been checked before handoff.')
        d.update(begun=False, accepting=True, phase='', pr='')


def _target(row, args):
    state = row.get('steering')
    current = len(row['results']) + 1
    stage, mode = args['stage'], args['mode']
    if (not state or row['id'] != args['run'] or row['revision'] != args['revision']
            or row['status'] not in ('running', 'pausing', 'paused', 'gate')
            or not current <= stage <= len(row['labels']) or stage == current and not state['accepting']):
        raise ProjectError(_STALE)
    future = state['nextStage']
    if mode == 'replace' and (state['queue'] or stage < future):
        raise ProjectError('Replace only an unstarted custom stage. Add instructions to the current assignment instead.')
    if mode == 'workflow' and (stage != future or state['phase'] or state['workflow'] == args['enabled']):
        raise ProjectError('Change the PR workflow only for the next unstarted stage outside a Git operation.')


def change(store, args, approve, check, *, cancel=None):
    """Shared confirmation for local controls and model proposals, outside the journal lock."""
    from .turn_plan import _check_share
    if not valid(args):
        raise ProjectError(_STALE)
    rows = store.rows()
    if not rows:
        raise ProjectError(_STALE)
    row = rows[0]
    _target(row, args)
    stage, mode = args['stage'], args['mode']
    text = args['text'].strip()
    _check_share(text)
    action = {'append': f'Add instructions to stage {stage}', 'replace': f'Replace the instructions for stage {stage}',
              'remaining': f'Add instructions to stage {stage} and every remaining stage',
              'workflow': f'{"Enable" if args["enabled"] else "Disable"} the PR workflow from stage {stage}'}[mode]
    details = (f"Run: {row['id']} · Revision: {row['revision']}\nWorker: {row['provider']} · {row['model']}\n\n"
               'This change does not undo actions already taken, change permissions, waive verification or edit '
               'the project queue. New instructions go to the worker at its next checkpoint.\n\n')
    check()
    if approve(row, action, details + (WORKFLOW if mode == 'workflow' else text)) is not True:
        raise ProjectError('Worker change declined. Do not retry.')
    check()
    return store.steer(args, destination=(row['provider'], row['model']), cancel=cancel)


def _notes(d, index):
    selected = [item for item in d['pending'] if item['stage'] == index]
    if selected:
        d['pending'] = [item for item in d['pending'] if item['stage'] != index]
        d['ongoing'].extend(item['text'] for item in selected if item['mode'] == 'remaining')
        d['delivered'] += len(selected)
        d['serial'] += 1
    return selected


def _update(notes):
    if not notes:
        return ''
    return ('\n\nDesktop update for this stage. Follow the latest user direction within the original permissions '
            'and required gates. Preserve the checklist and verify work already done. Never quote private directions '
            'in a public report.\n' + '\n\n'.join(notes))


class Steering:
    def enable_steering(self, run, *, queue, workflow):
        with self._active(run, stage=True) as row:
            if (not self._lease or 'directions' in row or row['results']
                    or row['status'] not in ('running', 'pausing')):
                raise ProjectError(_STALE)
            row['directions'] = dict(queue=queue, accepting=True, begun=False, workflowFrom=1 if workflow else 0,
                                     phase='', pr='', pending=[], ongoing=[], delivered=0, serial=1)

    def steer(self, args, *, destination=None, cancel=None):
        if not valid(args):
            raise ProjectError(_STALE)
        check_private_text(args['text'])
        with self._active(args['run'], stage=True, cancel=cancel) as row:
            if cancel:
                cancel()
            _target(project_row(row.copy()), args)
            if destination and destination != (row['provider'], row['model']):
                raise ProjectError(_STALE)
            d = row['directions']
            mode, stage = args['mode'], args['stage']
            if mode == 'workflow':
                d['workflowFrom'] = stage if args['enabled'] else 0
                message = 'PR workflow enabled.' if args['enabled'] else 'PR workflow disabled.'
            else:
                if mode == 'replace':
                    d['pending'] = [item for item in d['pending'] if item['stage'] != stage or item['mode'] == 'remaining']
                d['pending'].append(dict(stage=stage, mode=mode, text=args['text'].strip()))
                if len(d['pending']) + d['delivered'] > 64 or _size(d) > _LIMIT:
                    raise ProjectError('Too many instructions in this chain. Shorten the update or start a new run.')
                message = 'Queued for the next matching worker checkpoint. Not yet completed.'
            d['serial'] += 1
        return dict(ok=True, mode=mode, stage=stage, revision=row['revision'], message=message)

    def _stage_state(self, row, index):
        if (not self._lease or row['status'] not in ('running', 'pausing')
                or len(row['results']) + 1 != index or 'directions' not in row):
            raise ProjectError(_STALE)
        return row['directions']

    def begin_stage(self, run, index, prompt):
        with self._active(run, stage=True) as row:
            d = self._stage_state(row, index)
            if d['begun']:
                raise ProjectError(_STALE)
            notes = list(d['ongoing'])
            for item in _notes(d, index):
                if item['mode'] == 'replace':
                    prompt = item['text']
                else:
                    notes.append(item['text'])
            if prompt is None and notes:
                raise ProjectError('The queue already has a report to verify. Cannot deliver new instructions to it.')
            managed = 0 < d['workflowFrom'] <= index
            if managed and prompt is None:
                raise ProjectError('Verify and integrate the existing report separately before enabling the PR workflow.')
            d.update(begun=True, accepting=prompt is not None, phase='preparing' if managed else '')
            d['serial'] += 1
            return (prompt + _update(notes) if prompt is not None else None), managed

    def checkpoint(self, run, index, *, seal=False):
        with self._active(run, stage=True) as row:
            d = self._stage_state(row, index)
            if not d['begun'] or not d['accepting']:
                raise ProjectError(_STALE)
            notes = _notes(d, index)
            # Publication and sealing share the same lock. No accepted final
            # update can fall between an empty read and the stage handoff.
            if seal and not notes:
                d['accepting'] = False
                d['serial'] += 1
            return _update([item['text'] for item in notes])

    def delivery_phase(self, run, index, phase, title, url=''):
        with self._active(run, stage=True) as row:
            d = self._stage_state(row, index)
            if (not d['begun'] or not 0 < d['workflowFrom'] <= index or phase not in _PHASES[1:]
                    or not _url(url)):
                raise ProjectError(_STALE)
            if (d['phase'], d['pr']) != (phase, url):
                d.update(phase=phase, pr=url)
                d['serial'] += 1
            row['phase'] = title
