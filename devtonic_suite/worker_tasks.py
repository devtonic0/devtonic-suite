"""Bounded presentation copies of a worker's turn-local checklist, never tool input."""
import json


# Desktop.send uses ASCII JSON, which can be much larger than the UTF-8 journal.
# Leave room for every stage of the current run, even with non-BMP task text.
_STAGE_BYTES = 12 * 1024
_MAX_ROWS = 100
HISTORY_BYTES = 512 * 1024


def _size(value):
    return len(json.dumps(value, ensure_ascii=True, separators=(',', ':')))


def history_size(runs):
    return sum(len(',"tasks":') + _size(run['tasks']) for run in runs if 'tasks' in run)


def can_report(run, index):
    return run['status'] in ('running', 'pausing') and index == len(run['results'])


def snapshot(rows, *, live):
    if not rows:
        return None
    result = dict(rows=[], total=len(rows), done=sum(item['status'] == 'completed' for item in rows), live=live)
    # Keep active work in view if a very long list needs shortening. Preserve
    # the original order and whole confirmed rows, never shorten IDs or text.
    remaining = _STAGE_BYTES - _size(result) - 1  # live=false costs one extra byte.
    selected = []
    for i in sorted(range(len(rows)), key=lambda i: rows[i]['status'] != 'in_progress')[:_MAX_ROWS]:
        size = _size(rows[i]) + 1
        if size <= remaining:
            selected.append(i)
            remaining -= size
    result['rows'] = [rows[i].copy() for i in sorted(selected)]
    return result


def valid(run):
    # Lazy: TurnPlan itself imports the chain stage limit from WorkerStore.
    from .turn_plan import _row

    stages = run['tasks']
    if not isinstance(stages, list) or len(stages) != len(run['labels']):
        return False
    for i, stage in enumerate(stages):
        if stage is None:
            continue
        if (i > len(run['results']) or run['status'] == 'starting'
                or not isinstance(stage, dict) or stage.keys() != {'rows', 'total', 'done', 'live'}
                or type(stage['live']) is not bool or stage['live'] and not can_report(run, i)
                or type(stage['total']) is not int or type(stage['done']) is not int
                or not isinstance(stage['rows'], list) or not 1 <= len(stage['rows']) <= _MAX_ROWS
                or not len(stage['rows']) <= stage['total'] < 2**53 or _size(stage) > _STAGE_BYTES):
            return False
        rows = stage['rows']
        try:
            # Recheck even retained records with the same forced redaction,
            # schema and private-text policy as a fresh successful todo write.
            if any(_row(item) != item for item in rows):
                return False
        except (ImportError, ValueError):
            return False
        shown_done = sum(item['status'] == 'completed' for item in rows)
        if (len({item['id'] for item in rows}) != len(rows)
                or not 0 <= stage['done'] - shown_done <= stage['total'] - len(rows)):
            return False
    return True
