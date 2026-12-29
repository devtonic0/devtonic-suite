"""Counter-only accounting against disposable Suite profiles, never a live Agent."""
from contextlib import closing
from decimal import Decimal
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from devtonic_suite.accounting import record, sample, turn_stats
from devtonic_suite.usage import read_usage, usage_path


def snapshot(**fields):
    return sample(SimpleNamespace(_agent=SimpleNamespace(**fields)))


class AccountingTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='suite #'))).resolve()
        self.enterContext(patch.object(Path, 'home', return_value=self.home))
        self.enterContext(patch.dict(os.environ, DEVTONIC_SUITE_PROFILE='work', HERMES_HOME=str(self.home)))
        catalog = self.enterContext(patch('devtonic_suite.prices._catalog', side_effect=AssertionError))
        self.addCleanup(catalog.assert_not_called)
        self.path = self.home / '.devtonic/accounts/work/usage.db'
        self.initial = sample(SimpleNamespace(_agent=None))
        self.one = snapshot(session_api_calls=1)

    def save(self):
        return record('openai', 'demo', self.initial, self.one)

    def test_per_turn_badge_never_adds_partial_data_or_bills_included_usage(self):
        start = snapshot(session_input_tokens=2, session_output_tokens=1, session_cache_read_tokens=5,
                         session_cache_write_tokens=0, session_api_calls=1, session_estimated_cost_usd=.25)
        end = snapshot(session_input_tokens=4, session_output_tokens=2, session_cache_read_tokens=6,
                       session_cache_write_tokens=0, session_api_calls=2, session_estimated_cost_usd=.5)
        self.assertEqual(turn_stats('openai-codex', start, end), {'tokens': 4, 'calls': 1, 'cost': 'Included'})
        self.assertEqual(turn_stats('openai-api', start, end)['cost'], '≈$0.25')
        self.assertIsNone(turn_stats('openai-api', None, end))
        self.assertIsNone(turn_stats('openai-api', self.initial, self.one)['tokens'])
        self.assertEqual(turn_stats('custom', self.initial, self.one)['cost'], 'Unknown')

    def test_lazy_then_reused_session_only_stores_turn_deltas(self):
        self.assertEqual(usage_path(), self.path)
        self.path.parent.mkdir(parents=True)
        state = self.path.with_name('state.db')
        state.write_bytes(b'not a database')
        agent = SimpleNamespace(session_input_tokens=10, session_output_tokens=3, session_cache_read_tokens=4,
                                session_cache_write_tokens=2, session_api_calls=1, session_estimated_cost_usd=.5,
                                messages=['private prompt'], session_id='private id', api_key='private key')
        session = SimpleNamespace(_agent=agent, project_root='private folder')
        first = sample(session)
        self.assertNotIn('private', repr(first))
        self.assertTrue(record('openai', 'demo', self.initial, first))
        agent.session_input_tokens += 6
        agent.session_output_tokens += 2
        agent.session_api_calls += 1
        agent.session_estimated_cost_usd += .25
        self.assertTrue(record('openai', 'demo', first, sample(session)))
        self.assertEqual(state.read_bytes(), b'not a database')
        self.assertNotIn(b'private', self.path.read_bytes())
        self.assertEqual(set(self.path.parent.iterdir()), {self.path, state})
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT name FROM sqlite_schema').fetchall(), [('sessions',)])
            self.assertEqual(db.execute("SELECT strict FROM pragma_table_list WHERE name='sessions'").fetchone(), (1,))
            self.assertEqual({r[1] for r in db.execute('PRAGMA table_info(sessions)')}, {
                'id', 'started_at', 'billing_provider', 'model', 'input_tokens', 'output_tokens',
                'cache_read_tokens', 'cache_write_tokens', 'api_call_count', 'estimated_cost_usd'})
            self.assertEqual(db.execute('''SELECT input_tokens,output_tokens,cache_read_tokens,cache_write_tokens,
                api_call_count,estimated_cost_usd FROM sessions ORDER BY id''').fetchall(),
                [(10, 3, 4, 2, 1, .5), (6, 2, 0, 0, 1, .25)])
        total = read_usage(self.path).report(1, manual={('openai', 'demo'): {'input': 100}}).total
        self.assertEqual((total.buckets, total.calls, total.cost), ((16, 5, 4, 2), 2, '≈$0.75'))

    def test_zero_estimate_allows_pricing_and_codex_only_has_equivalent(self):
        data = snapshot(session_input_tokens=1000000, session_output_tokens=0, session_cache_read_tokens=0,
                        session_cache_write_tokens=0, session_estimated_cost_usd=0)
        self.assertTrue(record('openai', 'demo', self.initial, data))
        self.assertTrue(record('OpenAI-Codex', 'demo', self.initial, data))
        self.assertTrue(record('openai-codex', 'demo', data, snapshot(session_estimated_cost_usd=5)))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT estimated_cost_usd FROM sessions ORDER BY id').fetchall(),
                             [(None,), (None,), (5,)])
        total = read_usage(self.path).report(1, listed={('openai', 'demo'): {'input': 2},
                                                       ('openai-codex', 'demo'): {'input': 3}}).total
        self.assertEqual((total.amount, total.api_equivalent), (Decimal(2), '≈$8.00'))
        self.assertFalse(total.calls_known)
        self.assertFalse(total.alert(3, 4))

    def test_partial_invalid_or_decreasing_counters_remain_unknown(self):
        before = snapshot(session_input_tokens=10, session_output_tokens=3, session_estimated_cost_usd=.5)
        after = snapshot(session_input_tokens=5, session_output_tokens=8, session_cache_read_tokens=3,
                         session_cache_write_tokens=True, session_api_calls='1', session_estimated_cost_usd=.25)
        self.assertTrue(record('openai', 'demo', before, after))
        total = read_usage(self.path).report(1, manual={('openai', 'demo'): {'output': 1}}).total
        self.assertEqual(total.buckets, (0, 5, 0, 0))
        self.assertEqual(total.bucket_known, (False, True, False, False))
        self.assertFalse(total.calls_known)
        self.assertEqual(total.cost, 'Unknown')

    def test_empty_invalid_or_unavailable_samples_do_not_create_profile(self):
        class Broken:
            @property
            def _agent(self):
                raise RuntimeError('private detail')

        invalid = snapshot(session_input_tokens=True, session_output_tokens=-1, session_api_calls=1.5,
                           session_cache_read_tokens=2**70, session_estimated_cost_usd=float('inf'))
        for start, end in [(self.initial, self.initial), (self.initial, invalid), (self.one, self.one),
                           (self.initial, snapshot()), (sample(Broken()), self.one), (self.one, sample(Broken())),
                           (self.initial, snapshot(session_estimated_cost_usd=float('nan')))]:
            self.assertFalse(record('openai', 'demo', start, end))
        self.assertFalse((self.home / '.devtonic').exists())

    def test_invalid_routes_or_profile_never_touch_disk(self):
        for provider, model in [('openai', 'org/sk-example'), ('https://private.invalid', 'demo'),
                                ('openai', '/private/folder'), ('openai', 'private prompt'), (None, 'demo')]:
            with self.subTest(provider=provider, model=model):
                self.assertFalse(record(provider, model, self.initial, self.one))
        os.environ['DEVTONIC_SUITE_PROFILE'] = '../outside'
        self.assertFalse(self.save())
        self.assertEqual(list(self.home.iterdir()), [])

    def test_calls_only_and_default_profile(self):
        os.environ['DEVTONIC_SUITE_PROFILE'] = 'default'
        self.assertTrue(self.save())
        self.assertEqual(usage_path(), self.home / '.devtonic/usage.db')
        total = read_usage(usage_path()).report(1).total
        self.assertEqual((total.calls, total.tokens_known, total.cost), (1, False, 'Unknown'))

    def test_never_create_missing_directories_above_suite_root(self):
        missing = self.home / 'missing'
        with patch.object(Path, 'home', return_value=missing):
            self.assertFalse(self.save())
        self.assertFalse(missing.exists())

    def test_reject_linked_ancestors_before_creating_any_subdirectories(self):
        outside = self.home / 'other'
        outside.mkdir()
        for folder in (self.home / '.devtonic', self.path.parent.parent, self.path.parent):
            try:
                folder.symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest('cannot create symlink')
            self.assertFalse(self.save())
            self.assertEqual(list(outside.iterdir()), [])
            folder.unlink()
            folder.mkdir()

    def test_reject_linked_database_and_sidecars_before_open(self):
        self.path.parent.mkdir(parents=True)
        target = self.home / 'other'
        target.write_bytes(b'untouched')
        with patch('sqlite3.connect') as connect:
            for suffix in ('', '-wal', '-shm', '-journal'):
                path = self.path.with_name(self.path.name + suffix)
                for link in (path.hardlink_to, path.symlink_to):
                    try:
                        link(target)
                    except OSError:
                        self.skipTest('cannot create link')
                    self.assertFalse(self.save())
                    self.assertEqual(target.read_bytes(), b'untouched')
                    path.unlink()
                    self.assertFalse(self.path.exists())
            connect.assert_not_called()

    def test_no_writes_to_unrecognized_or_modified_schema(self):
        self.path.parent.mkdir(parents=True)
        self.path.touch()
        self.assertFalse(self.save())
        self.assertEqual(self.path.read_bytes(), b'')
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TABLE other(id)')
        original = self.path.read_bytes()
        self.assertFalse(self.save())
        self.assertEqual(self.path.read_bytes(), original)
        self.path.unlink()
        self.assertTrue(self.save())
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('CREATE TRIGGER extra AFTER INSERT ON sessions BEGIN DELETE FROM sessions; END')
        original = self.path.read_bytes()
        self.assertFalse(self.save())
        self.assertEqual(self.path.read_bytes(), original)

    def test_storage_error_never_reaches_chat(self):
        with patch('sqlite3.connect', side_effect=sqlite3.OperationalError('private detail')):
            self.assertFalse(self.save())
        self.assertTrue(self.save())
