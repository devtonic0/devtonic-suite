"""Only disposable profiles. Never fall back to the host's database or logs."""
from contextlib import closing
from datetime import datetime, timedelta
from decimal import Decimal
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from devtonic_suite.usage import UsageError, read_usage, usage_path


SCHEMA = '''
    CREATE TABLE sessions(id TEXT PRIMARY KEY, started_at REAL, model TEXT, billing_provider TEXT,
        input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER DEFAULT 0,
        cache_write_tokens INTEGER DEFAULT 0, api_call_count INTEGER, estimated_cost_usd REAL,
        actual_cost_usd REAL, cost_status TEXT, title TEXT DEFAULT 'private title');
    CREATE TABLE session_model_usage(session_id TEXT, model TEXT, billing_provider TEXT, task TEXT,
        input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER,
        reasoning_tokens INTEGER, api_call_count INTEGER, estimated_cost_usd REAL, actual_cost_usd REAL,
        cost_status TEXT);
    CREATE TABLE messages(session_id TEXT, content TEXT);
    INSERT INTO messages VALUES ('private id', 'private prompt');
'''
INSERT = '''INSERT INTO sessions(id,started_at,model,billing_provider,input_tokens,output_tokens,
            api_call_count,estimated_cost_usd,actual_cost_usd,cost_status) VALUES (?,?,?,?,?,?,?,?,?,?)'''
NOW = datetime(2025, 3, 9, 23, 50)
STAMP = NOW.timestamp()
ROUTE = ('openai', 'demo')


class UsageTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='profile #'))).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=home))
        self.profile = home / '.devtonic'
        self.profile.mkdir()
        self.path = self.profile / 'state.db'
        self.enterContext(patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='default'))

    def seed(self, *rows, schema=SCHEMA):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(schema)
            if rows:
                db.executemany(INSERT, rows)
            db.commit()

    def snapshot(self):
        return read_usage(self.path, NOW)

    def test_only_the_selected_launch_profile(self):
        with patch.dict(os.environ, {'HERMES_DATA_DIR_SUFFIX': '-dev'}):
            self.assertEqual(usage_path(), self.path)
            os.environ['HERMES_HOME'] = 'relative'
            self.assertEqual(usage_path(), self.path)
            os.environ['HERMES_HOME'] = ''
            os.environ['DEVTONIC_SUITE_PROFILE'] = 'work'
            with patch('sys.platform', 'win32'):
                os.environ['LOCALAPPDATA'] = str(self.profile)
                self.assertEqual(usage_path(), self.profile / 'accounts/work/state.db')
            os.environ['DEVTONIC_SUITE_PROFILE'] = '/../other'
            self.assertIsNone(usage_path())

    def test_route_rows_replace_main_only_and_never_read_transcripts(self):
        self.seed(('private id', STAMP, 'last', 'p', 120, 24, 3, 2, None, 'estimated'),
                  ('old', STAMP, 'legacy', 'q', 1, 3, 1, 1.25, None, 'estimated'),
                  ('idle', STAMP, 'unused', 'q', 0, 0, 0, 0, 0, None))
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript('''
                INSERT INTO session_model_usage VALUES
                  ('private id','first','p','',100,20,50,15,10,2,2,1.5,'actual'),
                  ('private id','last','p','',20,4,60,0,0,1,0,0,'included'),
                  ('private id','helper','p','private task',10,1,5,0,0,1,0,0,'unknown'),
                  ('old','helper',' P ','private task',10,1,5,0,0,1,0,0,'unknown');
            ''')
        before = self.path.read_bytes()
        original = sqlite3.connect
        columns = set()

        def audit(action, table, column, *args):
            if action == sqlite3.SQLITE_READ:
                columns.add((table, column))
            return sqlite3.SQLITE_OK

        def connect(database, **kwargs):
            self.assertIn('mode=ro', database)
            db = original(database, **kwargs)
            db.set_authorizer(audit)
            return db

        with patch('sqlite3.connect', side_effect=connect):
            data = self.snapshot()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertNotIn('private', repr(data))
        self.assertIn(('sessions', 'started_at'), columns)
        self.assertFalse(any(t == 'messages' or c in ('title', 'content', 'reasoning_tokens')
                             for t, c in columns))
        report = data.report(7)
        self.assertEqual(len(report.models), 4)
        self.assertEqual(report.models['p', 'helper'].calls, 2)
        self.assertEqual((report.total.calls, report.total.aux_calls), (6, 2))
        self.assertEqual(report.total.buckets, (141, 29, 120, 15))
        self.assertEqual(report.total.tokens, 305)
        self.assertEqual(report.total.cost, '≈$2.75 partial')
        self.assertEqual(report.models['p', 'last'].cost, 'Included')
        self.assertEqual(report.today, report.total)

    def test_calendar_windows_future_and_empty_days(self):
        start = NOW.replace(hour=0, minute=0)
        times = [start - timedelta(days=d) for d in (0, 1, 6, 7, 13, 29, 30)] + [NOW + timedelta(seconds=1)]
        self.seed(*[(str(i), t.timestamp(), 'm', 'p', 1, 2, 1, None, 1, None) for i, t in enumerate(times)])
        data = self.snapshot()
        for period, count in ((1, 1), (7, 3), (14, 5), (30, 6)):
            report = data.report(period)
            self.assertEqual(len(report.days), period)
            self.assertEqual(report.total.calls, count)
            self.assertEqual(report.total.amount, count)
            self.assertEqual(report.today.amount, 1)
            self.assertFalse(report.today.alert(2, 4))
        self.assertEqual(data.report(7).days['2025-03-07'].tokens, 0)

    def test_last_fraction_of_a_second_does_not_move_spend_to_tomorrow(self):
        previous = NOW.replace(hour=0, minute=0) - timedelta(microseconds=100)
        self.seed(('one', previous.timestamp(), 'demo', 'p', 1, 2, 1, 0, 10, 'actual'))
        report = self.snapshot().report(7)
        self.assertFalse(report.today.alert(1, 5))
        self.assertEqual(report.days['2025-03-08'].amount, 10)

    def test_pre_cache_schema_prices_its_recorded_buckets_only(self):
        self.seed(schema='''CREATE TABLE sessions(id TEXT, started_at REAL, model TEXT,
                  billing_provider TEXT, input_tokens INTEGER, output_tokens INTEGER,
                  estimated_cost_usd REAL, actual_cost_usd REAL, cost_status TEXT)''')
        with closing(sqlite3.connect(self.path)) as db:
            db.executemany('INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?,?)', [
                ('a', STAMP, 'demo', 'OpenAI-Codex', 1000000, 0, 12, 0, 'included'),
                ('b', STAMP, 'demo', 'openai-codex', 1000000, 0, 0, 0, 'included'),
                ('c', STAMP, 'demo', 'openai-codex', 1000000, 0, 12, 3, 'included'),
                ('d', STAMP, 'demo', ' OpenAI-Codex ', 1000000, 0, 0, 0, None)])
            db.commit()
        report = self.snapshot().report(7, listed={('openai-codex', 'demo'): {'input': 2}})
        self.assertEqual(report.total.cost, '$3.00')
        self.assertEqual(report.total.api_equivalent, '≈$16.00')
        self.assertFalse(report.today.alert(4, 10))

    def test_explicitly_missing_counter_only_marks_that_bucket_incomplete(self):
        self.seed(('a', STAMP, 'demo', 'p', 10, None, 1, 0, 0, 'unknown'),
                  ('b', STAMP, 'demo', 'p', 25, 7, 1, 0, 2, 'actual'))
        total = self.snapshot().report(1, listed={('p', 'demo'): {'input': 3}}).total
        self.assertEqual(total.cost, '$2.00 partial')
        self.assertEqual(total.bucket_known, (True, False, True, True))
        self.assertFalse(total.tokens_known)

    def test_status_whitespace_does_not_turn_recorded_equivalent_into_cost(self):
        self.seed(('a', STAMP, 'demo', 'p', 10, 2, 1, 99, 0, ' Included '))
        today = self.snapshot().report(1).today
        self.assertFalse(today.alert(1, 10))
        self.assertEqual(today.api_equivalent, '≈$99.00')

    def test_missing_unrecognized_or_disguised_db_is_not_empty_usage(self):
        with self.assertRaises(UsageError):
            self.snapshot()
        self.assertFalse(self.path.exists())
        for schema in ('CREATE TABLE other(id)', SCHEMA + 'DROP TABLE session_model_usage; '
                       'CREATE TABLE session_model_usage(session_id TEXT)',
                       '''CREATE TABLE messages(content TEXT);
                          CREATE VIEW sessions AS SELECT 1 AS id, 1 AS started_at, content AS model,
                          1 AS input_tokens, 1 AS output_tokens FROM messages'''):
            self.seed(schema=schema)
            with self.assertRaises(UsageError):
                self.snapshot()
            self.path.unlink()
        self.seed()
        self.assertFalse(self.snapshot().report(7).models)

    def test_legacy_tokens_do_not_invent_calls_or_costs(self):
        self.seed(schema=f'''CREATE TABLE sessions(id TEXT, started_at REAL, model TEXT,
                            input_tokens INTEGER, output_tokens INTEGER);
                            INSERT INTO sessions VALUES ('one',{STAMP},'demo',7,4)''')
        total = self.snapshot().report(1).total
        self.assertEqual(total.tokens, 11)
        self.assertFalse(total.calls_known)
        self.assertEqual(total.cost, 'Unknown')
        self.assertFalse(total.alert(1, 2))

    def test_live_wal_is_visible_and_reading_closed_wal_creates_no_sidecars(self):
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute('PRAGMA journal_mode=WAL')
            writer.executescript(SCHEMA)
            writer.execute(INSERT, ('one', STAMP, 'demo', 'p', 5, 1, 1, 0, 0, None))
            writer.commit()
            self.assertEqual(self.snapshot().report(1).total.tokens, 6)
        files = set(self.profile.iterdir())
        self.assertEqual(self.snapshot().report(1).total.tokens, 6)
        self.assertEqual(set(self.profile.iterdir()), files)

    def test_links_do_not_select_a_different_profile(self):
        self.seed()
        other = self.profile / 'other.db'
        self.path.rename(other)
        try:
            self.path.symlink_to(other)
        except OSError:
            self.skipTest('cannot create symlink')
        with self.assertRaises(UsageError):
            self.snapshot()

    def test_actuals_explicit_zero_and_per_field_overrides_beat_catalog(self):
        self.seed(('a', STAMP, 'demo', 'OpenAI', 1000000, 0, 1, 3, 2, 'estimated'),
                  ('b', STAMP, 'demo', 'openai', 1000000, 0, 1, 0, 0, 'actual'),
                  ('c', STAMP, 'demo', 'openai', 1000000, 0, 1, 0, 0, 'estimated'),
                  ('d', STAMP, 'demo', ' OPENAI ', 1000000, 0, 1, 1, None, None))
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(f'''INSERT INTO sessions(id, started_at) VALUES ('e',{STAMP});
                INSERT INTO session_model_usage VALUES
                    ('e','demo',' openai ','',1000000,1000000,1000000,1000000,10,1,0,0,'unknown');''')
        data = self.snapshot()
        rates = {ROUTE: {'input': 2, 'output': 10, 'cache_read': .5, 'cache_write': 3}}
        self.assertEqual(data.report(7, listed=rates).total.amount, Decimal('18.5'))
        report = data.report(7, manual={ROUTE: {'input': 0, 'cache_write': 1}}, listed=rates)
        self.assertEqual(report.total.cost, '≈$14.50')
        self.assertEqual(report.models[ROUTE], report.total)
        self.assertEqual(report.today.alert(10, 15), 'Warning')
        self.assertEqual(report.today.alert(10, 14), 'Limit')
        self.assertFalse(report.today.alert(0, 0))
        self.assertEqual(rates[ROUTE]['input'], 2)

    def test_subscription_defaults_and_missing_equivalents_never_trigger_alerts(self):
        self.seed(('a', STAMP, 'demo', ' OpenAI-Codex ', 1000000, 0, 1, 12, 0, 'included'),
                  ('b', STAMP, 'demo', 'OPENAI-CODEX', 1000000, 0, 1, 0, 0, 'estimated'),
                  ('c', STAMP, 'demo', 'openai-codex', 1000000, 0, 1, 0, 0, None),
                  ('d', STAMP, 'demo', 'p', 0, 1, 1, 5, 0, 'included'))
        data = self.snapshot()
        total = data.report(1).today
        self.assertEqual((total.cost, total.api_equivalent), ('Included', '≈$17.00 partial'))
        listed = {('openai-codex', 'demo'): {'input': 2}}
        total = data.report(1, listed=listed).today
        self.assertEqual((total.cost, total.api_equivalent), ('Included', '≈$21.00'))
        self.assertFalse(total.alert(1, 10))
        self.seed(('charge', STAMP, 'demo', ' openAI-codex ', 10, 0, 1, 22, 3, 'included'), schema='')
        paid = self.snapshot().report(1, listed=listed).today
        self.assertEqual((paid.cost, paid.api_equivalent), ('$3.00', '≈$21.00'))
        self.assertEqual(paid.alert(3, 9), 'Warning')

    def test_incomplete_rates_do_not_erase_other_estimates_or_imply_free_calls(self):
        self.seed(('a', STAMP, 'demo', 'openai', 1000000, 0, 1, 0, 0, 'unknown'),
                  ('b', STAMP, 'demo', 'openai', 1, 2, 1, 0, 0, 'unknown'),
                  ('c', STAMP, 'demo', 'openai', 0, 0, 1, 0, 0, 'unknown'),
                  ('d', STAMP, 'other', 'p', 0, 1, 1, -1, float('inf'), None))
        data = self.snapshot()
        self.assertEqual(data.report(1).total.cost, 'Unknown')
        for rate in (None, -1, False, '2', float('nan'), float('inf')):
            report = data.report(1, listed={ROUTE: {'input': 1, 'output': rate}})
            self.assertEqual(report.total.cost, '≈$1.00 partial')
            self.assertEqual(report.models['p', 'other'].cost, 'Unknown')
        self.assertEqual(data.report(1, manual={ROUTE: {'input': 0}}).total.cost, '≈$0.00 partial')

    def test_unknown_route_and_invalid_counters_do_not_become_prices(self):
        self.seed(('a', STAMP, 'https://private.invalid', 'p', -10, 5, None, None, None, None),
                  ('b', STAMP, 'demo', 'p', 2, None, 0, 0, 0, None),
                  ('c', STAMP, 'small', 'p', 1, 1, 1, 0, .000001, None))
        data = self.snapshot()
        self.assertNotIn('private', repr(data))
        report = data.report(1, listed={('p', 'demo'): {'input': 1}})
        self.assertFalse(report.total.tokens_known)
        self.assertEqual(report.total.cost, '<$0.0001 partial')
        self.assertFalse(report.today.alert(.01, .02))
