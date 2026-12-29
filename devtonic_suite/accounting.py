"""Best-effort, counters-only accounting for the embedded Agent's turns."""
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
import sqlite3
from time import time

from .prices import money, normalize_route
from .runtime import valid_route
from .usage import _database, _usd, usage_path


_COUNTERS = ('session_input_tokens', 'session_output_tokens', 'session_cache_read_tokens',
             'session_cache_write_tokens', 'session_api_calls')
_SCHEMA = '''CREATE TABLE sessions(
    id INTEGER PRIMARY KEY, started_at REAL NOT NULL, billing_provider TEXT NOT NULL, model TEXT NOT NULL,
    input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
    api_call_count INTEGER, estimated_cost_usd REAL
) STRICT'''


@dataclass(frozen=True)
class _Sample:
    counts: tuple[int | None, ...]
    estimate: Decimal | None


def _counter(value):
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def sample(session):
    """Copy only normalized cumulative counters. A lazy Agent starts at zero."""
    try:
        agent = session._agent
        if agent is None:
            return _Sample((0,) * len(_COUNTERS), Decimal(0))
        counts = tuple(_counter(getattr(agent, key, None)) for key in _COUNTERS)
        return _Sample(counts, money(getattr(agent, 'session_estimated_cost_usd', None)))
    except Exception:
        # An inaccessible Agent is not evidence of a zero baseline.
        return None


def _delta(start, end):
    return end - start if start is not None and end is not None and end >= start else None


def turn_stats(provider, before, after):
    """Display only complete deltas. Do not infer a charge from a subscription estimate."""
    if not isinstance(before, _Sample) or not isinstance(after, _Sample):
        return None
    *buckets, calls = (_delta(a, b) for a, b in zip(before.counts, after.counts))
    estimate = _delta(before.estimate, after.estimate)
    cost = 'Included' if provider == 'openai-codex' else '≈' + _usd(estimate) if estimate else 'Unknown'
    return {'tokens': sum(buckets) if None not in buckets else None, 'calls': calls, 'cost': cost}


def _append(path, values):
    root = Path.home() / '.devtonic'
    if not path.is_absolute() or '..' in path.parts or not path.is_relative_to(root):
        return False
    files = _database(path, create_under=root)
    if files:
        return _insert(path, files, values, new=False)
    path.touch(mode=0o600, exist_ok=False)
    files = _database(path)
    if files.keys() != {''} or files[''][2] != 0:
        return False
    try:
        return _insert(path, files, values, new=True)
    finally:
        # A failed first open must not leave an unusable placeholder. Only
        # remove the unchanged empty file we just exclusively created.
        if _database(path) == files:
            path.unlink()


def _insert(path, files, values, *, new):
    with closing(sqlite3.connect(path.as_uri() + '?mode=rw', uri=True, timeout=.2)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA temp_store=MEMORY')
        # Defer the write lock: SQLite may create a journal immediately on
        # an empty database, before we have rechecked the file identity.
        db.execute('BEGIN')
        if _database(path) != files or db.execute('PRAGMA journal_mode').fetchone() != ('delete',):
            return False
        # Do not migrate another database, append to a lookalike table or
        # execute triggers. The row id is local, not an Agent session id.
        if new:
            db.execute(_SCHEMA)
        elif db.execute('SELECT type, name, sql FROM sqlite_schema LIMIT 2').fetchall() != [
                ('table', 'sessions', _SCHEMA)]:
            return False
        db.execute('INSERT INTO sessions VALUES (NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)', values)
        db.commit()
    return True


def record(provider, model, before, after) -> bool:
    """Append a single nonempty turn, without affecting the result of ask()."""
    try:
        if not isinstance(before, _Sample) or not isinstance(after, _Sample) or not valid_route(provider, model):
            return False
        provider, model = normalize_route(provider, model)
        counts = tuple(_delta(a, b) for a, b in zip(before.counts, after.counts))
        estimate = _delta(before.estimate, after.estimate)
        if not any(counts) and not estimate:
            return False
        # Zero is the Agent's default, not a recorded free turn. The existing
        # reader treats Codex estimates as equivalents, never billed spend.
        values = (time(), provider, model, *counts, float(estimate) if estimate else None)
        path = usage_path()
        return path is not None and _append(path, values)
    except Exception:
        # Accounting must not interrupt chat or expose profile/provider errors.
        return False
