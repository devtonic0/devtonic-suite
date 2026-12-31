"""Project backlog and opt-in profile accounting for one native workspace."""
from datetime import date, datetime
from secrets import token_hex
from threading import Lock

from . import prices, usage
from .mission import Mission
from .progress import Item, MAX_ITEMS, load_progress
from .project import PROGRESS_FILE, ProjectError


_INVALID = 'Invalid panel request. Reopen the panel and try again.'


def _count(value, known):
    # Format before crossing the bridge: counters can exceed JS integer precision.
    if not known and not value:
        return '—'
    return f'{value:,}' + ('' if known else '+')


def _stats(stats):
    return {
        'tokens': _count(stats.tokens, stats.tokens_known),
        'calls': _count(stats.calls, stats.calls_known),
        'auxCalls': _count(stats.aux_calls, stats.calls_known),
        'buckets': {key: _count(value, known) for key, value, known in
                    zip(prices.FIELDS, stats.buckets, stats.bucket_known)},
        'cost': stats.cost,
        'equivalent': stats.api_equivalent if stats.equivalent is not None or stats.missing_equivalent else None,
        'unknown': stats.unknown or stats.missing_equivalent,
        'incomplete': not stats.tokens_known or not stats.calls_known,
        'estimated': stats.estimated,
    }


def _parse(value, parser=prices.parse_amount):
    if isinstance(value, str) and len(value) <= 20:
        try:
            return parser(value)
        except ValueError as exc:
            raise ProjectError(str(exc)) from None
    raise ProjectError('Enter a non-negative USD amount or leave blank.')


def _rates(values):
    return {key: format(rate, 'f') for key, rate in values.items()}


def _item(row):
    if not isinstance(row, dict) or row.keys() != {'title', 'done'}:
        raise ProjectError('Check the title and completion of each task.')
    return Item(row['title'], row['done'])


class InsightsController:
    """Only find_prices runs concurrently with the serialized panel commands."""

    def __init__(self, project):
        self.project = project
        self.mission = Mission(project)
        self._explicit_suite = False
        self._legacy = None
        self._backlog = None
        self._revision = None
        self._lock = Lock()
        self._clear_usage()

    def handle(self, name, args):
        if not isinstance(name, str) or not isinstance(args, dict):
            raise ProjectError(_INVALID)
        if name.startswith('progress.'):
            return self._progress(name, args)
        if name == 'usage.close' and not args:
            self._clear_usage()
            return {}
        if name in ('usage.report', 'usage.rates', 'usage.alerts') and self._snapshot is None:
            raise ProjectError('Load usage first.')
        if name in ('usage.load', 'usage.report') and args.keys() <= {'period'}:
            period = args.get('period', self._period)
            if type(period) is not int or period not in usage.PERIODS:
                raise ProjectError('Choose Today, 7, 14 or 30 days.')
            if name == 'usage.load':
                self._load_usage()
            self._period = period
        elif name == 'usage.rates' and args.keys() == {'provider', 'model', 'rates'}:
            self._set_rates(args['provider'], args['model'], args['rates'])
        elif name == 'usage.alerts' and args.keys() == {'warn', 'limit'}:
            self._thresholds = _parse(args['warn']), _parse(args['limit'])
        else:
            # Never dispatch a network operation on the ordinary command worker.
            raise ProjectError(_INVALID)
        return self._report()

    def _check_backlog_target(self):
        if self._explicit_suite:
            return
        if self.project.read_mission():
            raise ProjectError('Project config appeared. Copy your edits before using Reload.')
        if not self._backlog.document and self.project.read_mission(legacy=True) != self._legacy:
            raise ProjectError('Legacy project changed. Copy your edits before using Reload.')

    def _progress(self, name, args):
        if self.project is None:
            raise ProjectError('Open a project folder first.')
        if name == 'progress.load' and (not args or args == {'source': 'suite'}):
            if not args:
                shared = self.mission.progress()
                if shared is not None:
                    self._revision = shared['revision']
                    self._backlog = None
                    return shared
            backlog = load_progress(self.project)
            self._legacy = self.project.read_mission(legacy=True) if not args and not backlog.document else None
            self._explicit_suite = bool(args)
        elif name == 'progress.title' and args.keys() == {'title'} and self._revision is not None:
            if self._backlog is None:
                return {'title': self.mission.title(args['title'])}
            return {'title': Item(args['title']).title}
        elif name == 'progress.save' and args.keys() in ({'revision', 'items'}, {'revision', 'items', 'createShared'}):
            if not isinstance(args['revision'], str) or args['revision'] != self._revision:
                raise ProjectError('Progress changed. Copy your edits before using Reload.')
            if 'createShared' in args:
                if (args['createShared'] is not True or self._backlog is None or self._backlog.document
                        or self._explicit_suite or self._legacy):
                    raise ProjectError(_INVALID)
                self.mission.create_from_tasks(args['items'])
                return self._progress('progress.load', {})
            if self._backlog is None:
                shared = self.mission.progress(args)
                self._revision = shared['revision']
                return shared
            self._check_backlog_target()
            rows = args['items']
            if not isinstance(rows, list) or len(rows) > MAX_ITEMS:
                raise ProjectError('Progress supports a list of up to 1,000 tasks.')
            backlog = self._backlog.save(self.project, tuple(_item(row) for row in rows),
                                         check_source=self._check_backlog_target)
        else:
            raise ProjectError(_INVALID)
        # Failed loads and conflicts never replace the original document.
        self._backlog = backlog
        self._revision = token_hex(16)
        return {'source': PROGRESS_FILE, 'hasSuite': self._explicit_suite,
                'createShared': not (self._explicit_suite or self._legacy or backlog.document),
                'revision': self._revision, 'exists': backlog.document is not None, 'maxItems': MAX_ITEMS,
                'items': [{'title': item.title, 'done': item.done} for item in backlog.items]}

    def _clear_usage(self):
        with self._lock:
            self._lookup = None
            self._snapshot = None
            self._routes = set()
            self._listed = {}
            self._updated = ''
        self._path = None
        self._manual = {}
        self._thresholds = None, None
        self._period = 7

    def _load_usage(self):
        with self._lock:
            self._lookup = None
            self._snapshot = None
            self._routes = set()
        if self._path is None:
            self._path = usage.usage_path()
        if self._path is None:
            raise ProjectError('Select a local Devtonic profile.')
        try:
            snapshot = usage.read_usage(self._path)
        except usage.UsageError as exc:
            raise ProjectError(str(exc)) from None
        routes = {route for _, route, *_ in snapshot.groups if all(route)}
        with self._lock:
            self._snapshot = snapshot
            self._routes = routes

    def _set_rates(self, provider, model, rates):
        route = provider, model
        if (not isinstance(provider, str) or not isinstance(model, str) or route not in self._routes):
            raise ProjectError('Choose a model from the loaded usage report.')
        if not isinstance(rates, dict) or not rates.keys() <= set(prices.FIELDS):
            raise ProjectError('Use only input, output and cache token rates.')
        self._manual[route] = {k: value for k, text in rates.items()
                               if (value := _parse(text, prices.parse_rate)) is not None}

    def _report(self):
        snapshot = self._snapshot
        with self._lock:
            listed, updated = self._listed, self._updated
        report = snapshot.report(self._period, manual=self._manual, listed=listed)
        # A rate can only affect complete, nonempty buckets with no recorded amount.
        unpriced = {route for (day, route, *_), (counts, amount) in snapshot.groups.items()
                    if day in report.days and amount is None and counts.tokens_known and counts.tokens}
        peak = max(1, max(day.tokens for day in report.days.values()))
        stale = snapshot.now.date() != date.today()
        warn, limit = self._thresholds
        return {
            'period': self._period, 'asOf': snapshot.now.isoformat(' ', 'seconds'), 'stale': stale,
            'canFind': bool(self._routes), 'updated': updated,
            'warn': '' if warn is None else format(warn, 'f'),
            'limit': '' if limit is None else format(limit, 'f'),
            'alert': '' if stale else report.today.alert(warn, limit),
            'total': _stats(report.total),
            'days': [{'day': day, 'percent': stats.tokens * 100 / peak, **_stats(stats)}
                     for day, stats in report.days.items()],
            'models': [{'provider': route[0], 'model': route[1], **_stats(stats),
                        'needsRates': route in unpriced and route in self._routes,
                        'manual': _rates(self._manual.get(route, {})), 'listed': _rates(listed.get(route, {}))}
                       for route, stats in report.models.items()],
        }

    def find_prices(self):
        """Match all snapshot routes locally; never hold the lock across HTTPS."""
        with self._lock:
            if not self._routes:
                raise ProjectError('Load usage with a known provider and model first.')
            if self._lookup is not None:
                raise ProjectError('Price lookup in progress. Wait for it to finish.')
            ticket = self._lookup = object()
            routes = self._routes
        try:
            try:
                matched = prices.find_prices(routes)
            except Exception:
                raise ProjectError('Could not load models.dev. Previous rates kept. Retry or set rates manually.') from None
            with self._lock:
                if self._lookup is not ticket:
                    raise ProjectError('Usage changed. Find prices again.')
                if not matched:
                    raise ProjectError('No matching prices. Previous rates kept. Set rates by model below.')
                self._listed = matched
                self._updated = datetime.now().isoformat(' ', 'seconds')
                return {'matches': len(matched), 'updated': self._updated}
        finally:
            with self._lock:
                if self._lookup is ticket:
                    self._lookup = None
