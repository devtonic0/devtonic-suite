"""Read-only runtime accounting. Only aggregated counters leave the reader."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
from time import monotonic

from .prices import FIELDS, money, normalize_route
from .runtime import valid_route


PERIODS = (1, 7, 14, 30)
_SCHEMA = 'Usage unavailable: unsupported state.db schema.'
_CHANGED = 'Usage unavailable: database changed. Try Refresh.'


class UsageError(ValueError):
    """Only fixed messages, never raw SQLite or profile errors."""


def usage_path():
    """Select one launch profile without probing it or searching for others."""
    custom = os.getenv('HERMES_HOME', '').strip()
    if custom:
        root = Path(custom)
        if root.parts[:1] == ('~',):
            root = Path.home().joinpath(*root.parts[1:])
    else:
        suffix = os.getenv('HERMES_DATA_DIR_SUFFIX', '')
        if not re.fullmatch(r'[A-Za-z0-9._-]*', suffix):
            return None
        if sys.platform == 'win32':
            base = os.getenv('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local'
            root = Path(base) / ('hermes' + suffix)
        else:
            root = Path.home() / ('.hermes' + suffix)
    if (not root.is_absolute() or not root.name or '..' in root.parts
            or root.anchor.startswith(('//', '\\\\')) or not str(root).isprintable()):
        return None
    return root / 'state.db'


def _usd(amount):
    if 0 < amount < Decimal('0.0001'):
        return '<$0.0001'
    return f'${amount:.4f}' if 0 < amount < Decimal('0.01') else f'${amount:.2f}'


@dataclass
class Counts:
    buckets: tuple = (0, 0, 0, 0)
    bucket_known: tuple = (True, True, True, True)
    calls: int = 0
    aux_calls: int = 0
    calls_known: bool = True

    @property
    def tokens(self):
        return sum(self.buckets)

    @property
    def tokens_known(self):
        return all(self.bucket_known)

    def add(self, other):
        self.buckets = tuple(a + b for a, b in zip(self.buckets, other.buckets))
        self.bucket_known = tuple(a and b for a, b in zip(self.bucket_known, other.bucket_known))
        self.calls += other.calls
        self.aux_calls += other.aux_calls
        self.calls_known &= other.calls_known

    def estimate(self, rates):
        if not self.tokens or not self.tokens_known:
            return None
        total = Decimal(0)
        for key, count in zip(FIELDS, self.buckets):
            if count:
                rate = money(rates.get(key))
                if rate is None:
                    return None
                total += count * rate
        return total / 1_000_000


@dataclass
class Totals(Counts):
    amount: Decimal | None = None
    equivalent: Decimal | None = None
    estimated: bool = False
    unknown: bool = False
    missing_equivalent: bool = False

    @property
    def cost(self):
        if self.amount is not None:
            return ('≈' if self.estimated else '') + _usd(self.amount) + (' partial' if self.unknown else '')
        if not self.unknown and (self.equivalent is not None or self.missing_equivalent):
            return 'Included'
        return 'Unknown' if self.unknown else '—'

    @property
    def api_equivalent(self):
        if self.equivalent is None:
            return 'Unknown' if self.missing_equivalent else '—'
        return '≈' + _usd(self.equivalent) + (' partial' if self.missing_equivalent else '')

    def alert(self, warn, limit):
        for threshold, label in ((limit, 'Limit'), (warn, 'Warning')):
            value = money(threshold)
            if self.amount is not None and value and self.amount >= value:
                return label
        return ''

    def include(self, counts, included, actual, amount):
        self.add(counts)
        if included:
            if amount is None:
                self.missing_equivalent = True
            else:
                self.equivalent = (self.equivalent or 0) + amount
        elif amount is None:
            self.unknown = True
        else:
            self.amount = (self.amount or 0) + amount
            self.estimated |= not actual


@dataclass
class Report:
    days: dict
    models: dict
    total: Totals

    @property
    def today(self):
        return next(iter(self.days.values()))


@dataclass
class Snapshot:
    now: datetime
    groups: dict

    def report(self, period, manual=None, listed=None):
        days = {(self.now.date() - timedelta(days=i)).isoformat(): Totals() for i in range(period)}
        models = {}
        total = Totals()
        for (day, route, included, actual, _mask), (counts, amount) in self.groups.items():
            if day not in days:
                continue
            if amount is None:
                rates = {**(listed or {}).get(route, {}), **(manual or {}).get(route, {})}
                amount = counts.estimate(rates)
            for stats in (total, days[day], models.setdefault(route, Totals())):
                stats.include(counts, included, actual, amount)
        return Report(days, dict(sorted(models.items(), key=lambda item: -item[1].tokens)), total)


def _columns(db, table):
    meta = db.execute('SELECT type, rootpage FROM sqlite_master WHERE name=?', (table,)).fetchone()
    if not meta:
        return None
    if meta[0] != 'table' or not meta[1]:  # No views or virtual tables.
        raise UsageError(_SCHEMA)
    return {row[0] for row in db.execute('SELECT name FROM pragma_table_xinfo(?) WHERE hidden=0', (table,))}


def _query(db):
    sessions = _columns(db, 'sessions')
    routes = _columns(db, 'session_model_usage')
    required = {'input_tokens', 'output_tokens'}
    if not sessions or not (required | {'id', 'started_at'}) <= sessions:
        raise UsageError(_SCHEMA)

    # Only fixed accounting columns. Session IDs stay inside the join; task
    # names become one boolean. Never select titles, endpoints or messages.
    fields = ('model', 'billing_provider', 'input_tokens', 'output_tokens', 'cache_read_tokens',
              'cache_write_tokens', 'api_call_count', 'estimated_cost_usd', 'actual_cost_usd', 'cost_status')

    def select(alias, columns):
        # Pre-cache schemas have no separate cache buckets. Explicit NULLs
        # in available counters, by contrast, mean incomplete accounting.
        missing = {'cache_read_tokens': '0', 'cache_write_tokens': '0'}
        projection = ','.join(alias + '.' + field if field in columns else missing.get(field, 'NULL')
                              for field in fields)
        # SQLite rounds fractional timestamps to milliseconds, even at midnight.
        return "SELECT date(CAST(s.started_at AS INTEGER),'unixepoch','localtime')," + projection

    period = ' WHERE s.started_at BETWEEN :since AND :now'
    query = select('s', sessions) + ',0 FROM sessions s' + period
    if routes is not None:
        if not (required | {'session_id'}) <= routes:
            raise UsageError(_SCHEMA)
        # An auxiliary row alone does not supersede a legacy session's main counters.
        main = " AND coalesce(u.task,'')=''" if 'task' in routes else ''
        aux = ",coalesce(u.task,'')<>''" if 'task' in routes else ',0'
        query += ' AND NOT EXISTS (SELECT 1 FROM session_model_usage u WHERE u.session_id=s.id' + main + ')'
        query += ' UNION ALL ' + select('u', routes) + aux
        query += ' FROM sessions s JOIN session_model_usage u ON u.session_id=s.id' + period
    return query


def _billing(provider, estimate, actual, status):
    estimate, actual = money(estimate), money(actual)
    status = status.strip().casefold() if isinstance(status, str) else ''
    # A schema default of zero is not evidence of a free request.
    if actual or (actual is not None and status == 'actual'):
        return False, True, actual
    included = provider == 'openai-codex' or status == 'included'
    if estimate or (not included and status == 'estimated'):
        return included, False, estimate
    return included, False, None


def _count(value):
    return isinstance(value, int) and value >= 0


def _aggregate(rows):
    groups = {}
    for day, model, provider, fresh, out, read, write, calls, estimate, actual, status, aux in rows:
        values = (fresh, out, read, write)
        if not day or not any((*values, calls, estimate, actual)):
            continue
        provider, model = normalize_route(provider, model)
        route = (provider if valid_route(provider, 'm') else '', model if valid_route('p', model) else '')
        included, charged, amount = _billing(provider, estimate, actual, status)
        counts = Counts(tuple(v if _count(v) else 0 for v in values), tuple(map(_count, values)),
                        calls if _count(calls) else 0, calls if aux and _count(calls) else 0, _count(calls))
        # Split unpriced buckets so a missing cache rate cannot hide another
        # estimate, or cause tokens with a recorded charge to be charged twice.
        mask = None if amount is not None else (counts.tokens_known, *map(bool, counts.buckets))
        key = day, route, included, charged, mask
        if key in groups:
            previous, recorded = groups[key]
            counts.add(previous)
            if amount is not None:
                amount += recorded
        groups[key] = counts, amount
        if len(groups) > 10000:
            raise UsageError('Too many usage groups. Cannot show a complete report.')
    return groups


def _database(path):
    for folder in reversed(path.parents):
        info = folder.lstat()
        if (not stat.S_ISDIR(info.st_mode)
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise UsageError('Select a local, non-linked runtime profile.')
    files = {}
    for suffix in ('', '-wal', '-shm', '-journal'):
        try:
            info = path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            if not suffix:
                raise UsageError('Usage unavailable: no state.db in the selected profile.') from None
            continue
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise UsageError('Usage unavailable: unsafe database path.')
        files[suffix] = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    if set(files) not in ({''}, {'', '-wal', '-shm'}):
        raise UsageError(_CHANGED)
    return files


def read_usage(path, now=None):
    now = now or datetime.now()
    since = datetime.combine(now.date() - timedelta(days=max(PERIODS) - 1), time.min)
    try:
        before = _database(path)
        # SQLite mode=ro alone can create -wal/-shm on a closed WAL database.
        # Only use immutable for a stable standalone file; it ignores live WAL.
        live = '-wal' in before
        uri = path.as_uri() + '?mode=ro' + ('' if live else '&immutable=1')
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            deadline = monotonic() + 8
            db.set_progress_handler(lambda: monotonic() > deadline, 10000)
            db.execute('PRAGMA query_only=ON')
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA temp_store=MEMORY')
            db.execute('BEGIN')
            window = {'since': since.timestamp(), 'now': now.timestamp()}
            groups = _aggregate(db.execute(_query(db), window))
        after = _database(path)
        if before[''][:2] != after[''][:2] or (not live and before != after):
            raise UsageError(_CHANGED)
        return Snapshot(now, groups)
    except (OSError, sqlite3.Error, UnicodeError, OverflowError):
        raise UsageError('Usage unavailable. Check the selected profile and try Refresh.') from None
