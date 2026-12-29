"""Native panel commands against disposable accounting and project files only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from devtonic_suite.project import PROGRESS_FILE, Project, ProjectError
from devtonic_suite.studio_insights import InsightsController


NOW = datetime(2025, 3, 9, 17, 45)
CATALOG = {'openai': {'models': {'demo': {'cost': {
    'input': 2, 'output': 10, 'cache_read': .5, 'cache_write': 3}}}}}


class InsightsTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        profile = home / '.devtonic'
        profile.mkdir()
        self.db = profile / 'usage.db'
        self.enterContext(patch.dict(os.environ, {'HERMES_HOME': str(profile)}))
        self.enterContext(patch('devtonic_suite.usage.datetime', wraps=datetime)).now.return_value = NOW
        self.today = self.enterContext(patch('devtonic_suite.studio_insights.date')).today
        self.today.return_value = NOW.date()
        network = self.enterContext(patch('http.client.HTTPSConnection', side_effect=AssertionError))
        self.addCleanup(network.assert_not_called)
        self.root = home / 'work'
        self.root.mkdir()
        self.path = self.root / PROGRESS_FILE
        self.controller = InsightsController(None)
        self.call = self.controller.handle

    def seed(self, *, empty=False):
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('''CREATE TABLE sessions(id TEXT, started_at REAL, model TEXT, billing_provider TEXT,
                input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
                api_call_count INTEGER, estimated_cost_usd REAL, actual_cost_usd REAL, cost_status TEXT,
                title TEXT DEFAULT 'private title')''')
            if not empty:
                db.executemany('''INSERT INTO sessions VALUES ('private id', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                                   'private title')''', [
                    (NOW.timestamp(), 'demo', ' OpenAI ', 1000000, 1000000, 1000000, 1000000, 2, 0, 0, 'unknown'),
                    (NOW.timestamp(), 'demo', 'openai', 4, 0, 0, 0, 1, 1.25, 0, 'estimated'),
                    (NOW.timestamp(), 'demo-900k', 'OpenAI-Codex', 1000000, 0, 0, 0, 1, 0, 0, None),
                    *[((NOW - timedelta(days=n)).timestamp(), 'demo', 'openai', 5, 0, 0, 0, 1, 99, price, 'actual')
                      for n, price in ((1, 5), (7, 3), (29, 3))]])
            db.commit()

    def test_only_explicit_load_reads_fixed_database_and_never_requires_project(self):
        self.seed()
        before = self.db.read_bytes()
        with patch('sqlite3.connect') as connect:
            panel = InsightsController(None)
            for name, args in [('usage.load', {'path': 'other.db'}), ('usage.load', {'period': True}),
                               ('usage.load', {'period': 31}), ('usage.report', {}), ('usage.prices', {}),
                               ('usage.alerts', {}), ('progress.load', {}), ('chat.send', {}), ([], {}),
                               ('usage.load', None), ('usage.load', []), ('usage.load', {'epoch': False})]:
                with self.subTest(name=name, args=args), self.assertRaises(ProjectError):
                    panel.handle(name, args)
            with self.assertRaises(ProjectError):
                panel.find_prices()
            connect.assert_not_called()
        report = panel.handle('usage.load', {})
        self.assertNotIn('private', json.dumps(report, allow_nan=False))
        self.assertNotIn(str(self.db.parent), str(report))
        self.assertEqual(report['period'], 7)
        self.assertEqual(report['total']['cost'], '≈$6.25 partial')
        self.assertEqual(report['total']['equivalent'], 'Unknown')
        self.assertEqual(report['total']['tokens'], '5,000,009')
        self.assertEqual(report['total']['calls'], '5')
        self.assertEqual(report['days'][0]['day'], '2025-03-09')
        self.assertEqual(report['days'][0]['buckets']['cache_write'], '1,000,000')
        self.assertEqual(report['models'][1]['cost'], 'Included')
        self.assertEqual(self.db.read_bytes(), before)

    def test_rejected_commands_cannot_set_a_period_or_supply_a_nested_epoch(self):
        self.seed()
        with self.assertRaises(ProjectError):
            self.call('usage.report', {'period': 30})
        self.assertEqual(self.call('usage.load', {})['period'], 7)
        with self.assertRaises(ProjectError):
            self.call('usage.close', {'epoch': 0})
        self.assertEqual(self.call('usage.report', {})['period'], 7)

    def test_profile_pinned_until_close_and_auxiliary_details_stay_private(self):
        self.seed(empty=True)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('INSERT INTO sessions(id, started_at) VALUES (?, ?)', ('private id', NOW.timestamp()))
            db.execute('''CREATE TABLE session_model_usage(session_id TEXT, task TEXT, model TEXT,
                       billing_provider TEXT, input_tokens INTEGER, output_tokens INTEGER, api_call_count INTEGER)''')
            db.execute('''INSERT INTO session_model_usage VALUES
                       ('private id', 'private task', 'helper', 'openai', 9, 5, 2)''')
            db.commit()
        report = self.call('usage.load', {})
        self.assertEqual(report['models'][0]['auxCalls'], '2')
        self.assertNotIn('private', str(report))
        os.environ['DEVTONIC_SUITE_PROFILE'] = '../relative'
        self.assertEqual(self.call('usage.load', {})['total'], report['total'])
        self.call('usage.close', {})
        with self.assertRaisesRegex(ProjectError, 'Devtonic profile'):
            self.call('usage.load', {})

    def test_ranges_rates_and_alerts_use_snapshot_not_profile_or_subscription_spend(self):
        self.seed()
        self.call('usage.load', {'period': 1})
        with patch('sqlite3.connect', side_effect=AssertionError), \
                patch('devtonic_suite.prices._catalog', return_value=CATALOG) as catalog:
            self.assertEqual(self.controller.find_prices()['matches'], 2)
            for period, cost in [(30, '≈$27.75'), (14, '≈$24.75'), (7, '≈$21.75'), (1, '≈$16.75')]:
                data = self.call('usage.report', {'period': period})
                self.assertEqual(len(data['days']), period)
                self.assertEqual(data['total']['cost'], cost)
                self.assertEqual(data['total']['equivalent'], '≈$2.00')
                self.assertEqual(data['models'][0]['listed']['cache_read'], '0.5')
                json.dumps(data, allow_nan=False)
            self.assertEqual(self.call('usage.alerts', {'warn': '14', 'limit': '16'})['alert'], 'Limit')
            args = {'provider': 'openai', 'model': 'demo', 'rates': {'input': '0', 'output': '', 'cache_write': '1'}}
            data = self.call('usage.rates', args)
            self.assertEqual(data['models'][0]['manual'], {'input': '0', 'cache_write': '1'})
            self.assertEqual(data['total']['cost'], '≈$12.75')
            self.assertEqual(data['alert'], '')
            self.assertEqual(self.call('usage.alerts', {'warn': '12.75', 'limit': '0'})['alert'], 'Warning')
            self.assertEqual(self.call('usage.rates', {**args, 'rates': {}})['total']['cost'], '≈$16.75')
            self.today.return_value = NOW.date() + timedelta(days=1)
            stale = self.call('usage.report', {})
            self.assertTrue(stale['stale'])
            self.assertEqual(stale['alert'], '')
            catalog.assert_called_once_with()

    def test_rate_guard_does_not_cap_alerts_or_replace_good_prices(self):
        self.seed()
        self.call('usage.load', {})
        self.call('usage.alerts', {'warn': '25000', 'limit': '50000'})
        route = {'provider': 'openai', 'model': 'demo'}
        before = self.call('usage.rates', {**route, 'rates': {'input': '0', 'cache_read': '.5'}})
        with self.assertRaisesRegex(ProjectError, 'per million'):
            self.call('usage.rates', {**route, 'rates': {'input': '1', 'cache_read': '100000000'}})
        self.assertEqual(self.call('usage.report', {}), before)
        self.assertEqual(before['warn'], '25000')
        self.assertEqual(before['limit'], '50000')

    def test_offline_rates_validate_before_changing_any_override_or_threshold(self):
        self.seed()
        self.call('usage.load', {})
        route = {'model': 'demo', 'provider': 'openai'}
        data = self.call('usage.rates', {**route, 'rates': {'input': '0', 'output': '10', 'cache_read': '.5',
                                                          'cache_write': '1'}})
        self.assertEqual(data['total']['cost'], '≈$17.75')
        data = self.call('usage.alerts', {'warn': '10', 'limit': ''})
        self.assertEqual(data['alert'], 'Warning')
        for rates in ([], {'other': '1'}, {'input': True}, {'input': 1}, {'output': []},
                      {'input': '1', 'output': '-1'}, {'input': 'NaN'}, {'cache_read': '1e300'}):
            with self.subTest(rates=rates), self.assertRaises(ProjectError):
                self.call('usage.rates', {**route, 'rates': rates})
        for model in (None, [], 'not-in-report', ''):
            with self.assertRaises(ProjectError):
                self.call('usage.rates', {**route, 'model': model, 'rates': {}})
        with self.assertRaises(ProjectError):
            self.call('usage.alerts', {'warn': '', 'limit': False})
        self.assertEqual(self.call('usage.report', {}), data)
        self.assertEqual(self.call('usage.load', {})['total'], data['total'])
        self.call('usage.close', {})
        with self.assertRaises(ProjectError):
            self.call('usage.report', {})
        fresh = self.call('usage.load', {})
        self.assertEqual(fresh['models'][0]['manual'], {})
        self.assertEqual(fresh['alert'], '')

    def test_missing_empty_incomplete_and_unsafe_routes_are_distinct(self):
        with self.assertRaisesRegex(ProjectError, 'unavailable'):
            self.call('usage.load', {})
        self.assertFalse(self.db.exists())
        self.seed(empty=True)
        data = self.call('usage.load', {})
        self.assertEqual(data['models'], [])
        self.assertFalse(data['canFind'])
        with closing(sqlite3.connect(self.db)) as db:
            db.execute('''INSERT INTO sessions(id, started_at, model, billing_provider, input_tokens)
                          VALUES ('private id', ?, 'private model', 'p', 7)''', (NOW.timestamp(),))
            db.commit()
        data = self.call('usage.load', {})
        self.assertNotIn('private', str(data))
        self.assertEqual(data['total']['tokens'], '7+')
        self.assertEqual(data['total']['buckets']['output'], '—')
        self.assertEqual(data['total']['calls'], '—')
        self.assertEqual(data['total']['cost'], 'Unknown')
        self.assertFalse(data['canFind'])
        self.db.unlink()
        with self.assertRaises(ProjectError):
            self.call('usage.load', {})
        with self.assertRaises(ProjectError):
            self.call('usage.report', {})

    def test_failed_or_empty_catalog_does_not_drop_good_rates_or_expose_errors(self):
        self.seed()
        self.call('usage.load', {})
        with patch('devtonic_suite.prices._catalog', side_effect=[CATALOG, OSError('private detail'), {}]):
            json.dumps(self.controller.find_prices(), allow_nan=False)
            priced = self.call('usage.report', {})
            for _ in range(2):
                with self.assertRaisesRegex(ProjectError, 'kept') as error:
                    self.controller.find_prices()
                self.assertNotIn('private', str(error.exception))
                self.assertEqual(self.call('usage.report', {}), priced)

    def test_refresh_or_close_retires_slow_lookup_without_blocking_other_commands(self):
        self.seed()
        for action in ('usage.load', 'usage.close'):
            entered, release = Event(), Event()

            def slow():
                entered.set()
                release.wait(5)
                return {'openai': {'models': {'demo': {'cost': {'input': 999}}}}}

            self.call('usage.load', {})
            with ThreadPoolExecutor(max_workers=1) as pool, patch('devtonic_suite.prices._catalog', side_effect=slow):
                old = pool.submit(self.controller.find_prices)
                try:
                    self.assertTrue(entered.wait(2))
                    with self.assertRaises(ProjectError):
                        self.controller.find_prices()
                    self.call(action, {})
                    if action == 'usage.close':
                        self.call('usage.load', {})
                    with patch('devtonic_suite.prices._catalog', return_value=CATALOG):
                        self.controller.find_prices()
                    self.assertFalse(old.done())
                finally:
                    release.set()
                with self.assertRaises(ProjectError):
                    old.result(timeout=2)
            self.assertEqual(self.call('usage.report', {})['total']['cost'], '≈$21.75')

    def test_progress_explicit_save_only_preserves_duplicates_and_original_order(self):
        call = InsightsController(Project(self.root)).handle
        with self.assertRaises(ProjectError):
            call('progress.save', {'revision': 0, 'items': []})
        first = call('progress.load', {})
        self.assertEqual(first['items'], [])
        self.assertFalse(first['exists'])
        self.assertEqual(call('progress.title', {'title': 'Review π'}), {'title': 'Review π'})
        self.assertFalse(self.path.exists())
        rows = [{'title': 'Review π', 'done': False}, {'title': 'Review π', 'done': True}]
        saved = call('progress.save', {'revision': first['revision'], 'items': rows})
        self.assertTrue(saved['exists'])
        self.assertEqual(json.loads(self.path.read_bytes()), {'version': 1, 'items': rows})
        self.assertEqual(saved['items'], rows)
        json.dumps(saved, allow_nan=False)
        with self.assertRaises(ProjectError):
            call('progress.save', {'revision': first['revision'], 'items': []})
        self.assertEqual(call('progress.load', {})['items'], rows)
        self.assertEqual(list(self.root.iterdir()), [self.path])

    def test_progress_rejects_invalid_payloads_without_creating_or_retargeting(self):
        call = InsightsController(Project(self.root)).handle
        for args in ({'path': 'other'}, {'items': []}):
            with self.assertRaises(ProjectError):
                call('progress.load', args)
        revision = call('progress.load', {})['revision']
        item = {'title': 'One', 'done': False}
        for title in (None, [], ' ', 'x\ny', 'z' * 241, '\u202ebad'):
            with self.assertRaises(ProjectError):
                call('progress.title', {'title': title})
        for items in (None, {}, [None], [{}], [item] * 1001, [{**item, 'title': 'x' * 241}],
                      [{**item, 'done': 1}], [{**item, 'path': 'other'}]):
            with self.assertRaises(ProjectError):
                call('progress.save', {'revision': revision, 'items': items})
        for bad in (None, True, 1, 1.0, revision + 'x', []):
            with self.assertRaises(ProjectError):
                call('progress.save', {'revision': bad, 'items': [item]})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_progress_external_creation_edit_and_failed_reload_keep_conflict_guards(self):
        call = InsightsController(Project(self.root)).handle
        draft = {'revision': call('progress.load', {})['revision'], 'items': [{'title': 'Local', 'done': False}]}
        self.path.write_bytes(b'not a backlog')
        with self.assertRaisesRegex(ProjectError, 'changed'):
            call('progress.save', draft)
        with self.assertRaisesRegex(ProjectError, 'Unrecognized'):
            call('progress.load', {})
        self.assertEqual(self.path.read_bytes(), b'not a backlog')
        self.path.unlink()
        saved = call('progress.save', draft)
        external = self.path.read_bytes().replace(b'Local', b'Other')
        self.path.write_bytes(external)
        with self.assertRaisesRegex(ProjectError, 'changed'):
            call('progress.save', {'revision': saved['revision'], 'items': []})
        self.assertEqual(self.path.read_bytes(), external)
        self.assertEqual(call('progress.load', {})['items'][0]['title'], 'Other')
