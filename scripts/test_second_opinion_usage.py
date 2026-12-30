"""Unit tests for the MonoCode usage-snapshot glue in second_opinion.py."""

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
from unittest.mock import patch

import route_policy
import second_opinion

HOUR = 3_600_000
DAY = 24 * HOUR


def _now_ms():
    return int(time.time() * 1000)


def _reading(
    reading_id='default',
    plan='Pro',
    used=50,
    resets_in_ms=3 * DAY,
    window_minutes=10080,
    headroom=50,
    blocked=False,
    age_ms=0,
    label=None,
    now_ms=None,
):
    base = _now_ms() if now_ms is None else now_ms
    out = {
        'id': reading_id,
        'plan': plan,
        'usedPercent': used,
        'resetsAt': None if resets_in_ms is None else base + resets_in_ms,
        'windowMinutes': window_minutes,
        'headroom': headroom,
        'updatedAt': base - age_ms,
    }
    if blocked:
        out['blocked'] = True
    if label is not None:
        out['label'] = label
    return out


def _snapshot(meters=None, settings=None, age_ms=0, now_ms=None):
    base = _now_ms() if now_ms is None else now_ms
    return {
        'savedAt': base - age_ms,
        'meters': meters or {},
        'settings': route_policy.DEFAULT_ROUTING if settings is None else route_policy.parse_settings(settings),
    }


def _write_raw_snapshot(path, meters=None, routing=None, age_ms=0, now_ms=None):
    base = _now_ms() if now_ms is None else now_ms
    raw = {
        'v': 1,
        'savedAt': base - age_ms,
        'meters': meters or {},
    }
    if routing is not None:
        raw['routing'] = routing
    Path(path).write_text(json.dumps(raw), encoding='utf-8')


class UsageSnapshotTests(unittest.TestCase):
    def test_no_usage_env_returns_none_even_with_valid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            quota_file = Path(tmp) / 'quota.json'
            _write_raw_snapshot(quota_file, meters={'codex': [_reading()]})
            env = {
                'SECOND_OPINION_NO_USAGE': '1',
                'MONOCODE_QUOTA_FILE': str(quota_file),
            }
            with (
                mock.patch.object(route_policy, 'SNAPSHOT_FILE', route_policy._DEFAULT_SNAPSHOT_FILE),
                mock.patch.dict(os.environ, env, clear=False),
            ):
                self.assertIsNone(second_opinion.usage_snapshot())

    def test_valid_fresh_quota_file_returns_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = _now_ms()
            quota_file = Path(tmp) / 'quota.json'
            _write_raw_snapshot(
                quota_file,
                meters={'codex': [_reading(used=35, headroom=65, now_ms=now)]},
                now_ms=now,
            )
            env = {'MONOCODE_QUOTA_FILE': str(quota_file)}
            with (
                mock.patch.object(route_policy, 'SNAPSHOT_FILE', route_policy._DEFAULT_SNAPSHOT_FILE),
                mock.patch.dict(os.environ, env, clear=False),
            ):
                os.environ.pop('SECOND_OPINION_NO_USAGE', None)
                snap = second_opinion.usage_snapshot()
            self.assertIsNotNone(snap)
            self.assertEqual(snap['savedAt'], now)
            self.assertIn('codex', snap['meters'])
            self.assertEqual(snap['meters']['codex'][0]['usedPercent'], 35)

    def test_missing_and_stale_quota_files_return_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / 'does-not-exist.json'
            stale = Path(tmp) / 'stale.json'
            _write_raw_snapshot(stale, meters={'codex': [_reading()]}, age_ms=2 * HOUR)

            with (
                mock.patch.object(route_policy, 'SNAPSHOT_FILE', route_policy._DEFAULT_SNAPSHOT_FILE),
                mock.patch.dict(os.environ, {'MONOCODE_QUOTA_FILE': str(missing)}, clear=False),
            ):
                os.environ.pop('SECOND_OPINION_NO_USAGE', None)
                self.assertIsNone(second_opinion.usage_snapshot())

            with (
                mock.patch.object(route_policy, 'SNAPSHOT_FILE', route_policy._DEFAULT_SNAPSHOT_FILE),
                mock.patch.dict(os.environ, {'MONOCODE_QUOTA_FILE': str(stale)}, clear=False),
            ):
                os.environ.pop('SECOND_OPINION_NO_USAGE', None)
                self.assertIsNone(second_opinion.usage_snapshot())


class ReviewOffTests(unittest.TestCase):
    def test_deepseek_never_reviews_on_any_route(self):
        for entry in ('dsh:deepseek-flash', 'dsh', 'opencode:openrouter/deepseek/deepseek-v4.1-flash'):
            self.assertIn('not used for reviews', second_opinion.review_off(entry), entry)

    def test_other_routes_still_review(self):
        for entry in ('codex', 'codex:gpt-6.3-astra', 'grok:grok-4.7', 'vertex:gemini-4-neon'):
            self.assertEqual(second_opinion.review_off(entry), '', entry)


class HeldBackTests(unittest.TestCase):
    def test_cursor_over_share_returns_reason(self):
        snap = _snapshot(meters={
            'cursor': [_reading(reading_id='cursor', used=62, resets_in_ms=10 * DAY, window_minutes=43200, headroom=38)],
        })
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('SECOND_OPINION_USE_RESERVE', None)
            reason = second_opinion.held_back('cursor:composer-2.5', snap)
        self.assertTrue(reason)
        self.assertIn('62% used', reason)
        self.assertIn('50%', reason)

    def test_cursor_under_share_returns_empty(self):
        snap = _snapshot(meters={
            'cursor': [_reading(reading_id='cursor', used=20, resets_in_ms=10 * DAY, window_minutes=43200, headroom=80)],
        })
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('SECOND_OPINION_USE_RESERVE', None)
            self.assertEqual(second_opinion.held_back('cursor:composer-2.5', snap), '')

    def test_use_reserve_env_overrides_hold(self):
        snap = _snapshot(meters={
            'cursor': [_reading(reading_id='cursor', used=62, resets_in_ms=10 * DAY, window_minutes=43200, headroom=38)],
        })
        with mock.patch.dict(os.environ, {'SECOND_OPINION_USE_RESERVE': '1'}, clear=False):
            self.assertEqual(second_opinion.held_back('cursor:composer-2.5', snap), '')

    def test_non_protected_route_at_99_percent_is_not_held_back(self):
        snap = _snapshot(meters={
            'codex': [_reading(reading_id='default', used=99, resets_in_ms=1 * DAY, headroom=1)],
        })
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('SECOND_OPINION_USE_RESERVE', None)
            self.assertEqual(second_opinion.held_back('codex', snap), '')

    def test_none_snapshot_returns_empty(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('SECOND_OPINION_USE_RESERVE', None)
            self.assertEqual(second_opinion.held_back('cursor:composer-2.5', None), '')


class BurnLoginTests(unittest.TestCase):
    def test_burning_named_account_returns_realpath(self):
        with tempfile.TemporaryDirectory() as homes, tempfile.TemporaryDirectory() as client_dir:
            acct_dir = Path(homes) / 'account-abc123'
            acct_dir.mkdir()
            snap = _snapshot(meters={
                'codex': [
                    _reading(
                        reading_id='account-abc123',
                        plan='Plus',
                        used=35,
                        resets_in_ms=6 * HOUR,
                        window_minutes=10080,
                        headroom=65,
                    ),
                ],
            })
            with (
                mock.patch.object(second_opinion, 'ACCOUNT_HOMES', homes),
                mock.patch.object(second_opinion, 'CLIENT_CODEX_HOME', client_dir),
            ):
                got = second_opinion.burn_login('codex', snap)
                got_model = second_opinion.burn_login('codex:gpt-6.1-sol', snap)
            self.assertEqual(got, os.path.realpath(acct_dir))
            self.assertEqual(got_model, os.path.realpath(acct_dir))

    def test_free_plan_returns_none(self):
        with tempfile.TemporaryDirectory() as homes, tempfile.TemporaryDirectory() as client_dir:
            (Path(homes) / 'account-abc123').mkdir()
            for label in ('Free', 'ChatGPT Free'):
                snap = _snapshot(meters={
                    'codex': [
                        _reading(
                            reading_id='account-abc123',
                            plan=label,
                            used=20,
                            resets_in_ms=6 * HOUR,
                            window_minutes=10080,
                            headroom=80,
                        ),
                    ],
                })
                with (
                    mock.patch.object(second_opinion, 'ACCOUNT_HOMES', homes),
                    mock.patch.object(second_opinion, 'CLIENT_CODEX_HOME', client_dir),
                ):
                    self.assertIsNone(second_opinion.burn_login('codex', snap))

    def test_default_login_id_returns_none(self):
        with tempfile.TemporaryDirectory() as homes, tempfile.TemporaryDirectory() as client_dir:
            (Path(homes) / 'default').mkdir()
            snap = _snapshot(meters={
                'codex': [
                    _reading(
                        reading_id='default',
                        plan='Plus',
                        used=30,
                        resets_in_ms=6 * HOUR,
                        window_minutes=10080,
                        headroom=70,
                    ),
                ],
            })
            with (
                mock.patch.object(second_opinion, 'ACCOUNT_HOMES', homes),
                mock.patch.object(second_opinion, 'CLIENT_CODEX_HOME', client_dir),
            ):
                self.assertIsNone(second_opinion.burn_login('codex', snap))

    def test_missing_account_folder_returns_none(self):
        with tempfile.TemporaryDirectory() as homes, tempfile.TemporaryDirectory() as client_dir:
            snap = _snapshot(meters={
                'codex': [
                    _reading(
                        reading_id='account-abc123',
                        plan='Plus',
                        used=30,
                        resets_in_ms=6 * HOUR,
                        window_minutes=10080,
                        headroom=70,
                    ),
                ],
            })
            with (
                mock.patch.object(second_opinion, 'ACCOUNT_HOMES', homes),
                mock.patch.object(second_opinion, 'CLIENT_CODEX_HOME', client_dir),
            ):
                self.assertIsNone(second_opinion.burn_login('codex', snap))

    def test_symlink_to_personal_codex_home_returns_target_realpath(self):
        with (
            tempfile.TemporaryDirectory() as homes,
            tempfile.TemporaryDirectory() as personal_dir,
            tempfile.TemporaryDirectory() as client_dir,
        ):
            (Path(homes) / 'account-abc123').symlink_to(personal_dir)
            snap = _snapshot(meters={
                'codex': [
                    _reading(
                        reading_id='account-abc123',
                        plan='Plus',
                        used=35,
                        resets_in_ms=6 * HOUR,
                        window_minutes=10080,
                        headroom=65,
                    ),
                ],
            })
            with (
                mock.patch.object(second_opinion, 'ACCOUNT_HOMES', homes),
                mock.patch.object(second_opinion, 'PERSONAL_CODEX_HOMES', (personal_dir,)),
                mock.patch.object(second_opinion, 'CLIENT_CODEX_HOME', client_dir),
            ):
                self.assertEqual(second_opinion.burn_login('codex', snap), os.path.realpath(personal_dir))

    def test_symlink_to_client_codex_home_returns_none(self):
        with tempfile.TemporaryDirectory() as homes, tempfile.TemporaryDirectory() as client_dir:
            link = Path(homes) / 'account-abc123'
            link.symlink_to(client_dir)
            snap = _snapshot(meters={
                'codex': [
                    _reading(
                        reading_id='account-abc123',
                        plan='Team',
                        used=30,
                        resets_in_ms=6 * HOUR,
                        window_minutes=10080,
                        headroom=70,
                    ),
                ],
            })
            with (
                mock.patch.object(second_opinion, 'ACCOUNT_HOMES', homes),
                mock.patch.object(second_opinion, 'PERSONAL_CODEX_HOMES', (client_dir,)),
                mock.patch.object(second_opinion, 'CLIENT_CODEX_HOME', client_dir),
            ):
                self.assertIsNone(second_opinion.burn_login('codex', snap))

    def test_non_codex_route_and_none_snapshot_return_none(self):
        with tempfile.TemporaryDirectory() as homes, tempfile.TemporaryDirectory() as client_dir:
            (Path(homes) / 'account-abc123').mkdir()
            snap = _snapshot(meters={
                'codex': [
                    _reading(
                        reading_id='account-abc123',
                        plan='Plus',
                        used=30,
                        resets_in_ms=6 * HOUR,
                        window_minutes=10080,
                        headroom=70,
                    ),
                ],
                'antigravity': [
                    _reading(
                        reading_id='Gemini',
                        plan='Paid',
                        used=30,
                        resets_in_ms=6 * HOUR,
                        window_minutes=10080,
                        headroom=70,
                    ),
                ],
            })
            with (
                mock.patch.object(second_opinion, 'ACCOUNT_HOMES', homes),
                mock.patch.object(second_opinion, 'CLIENT_CODEX_HOME', client_dir),
            ):
                self.assertIsNone(second_opinion.burn_login('agy:gemini-4-neon-high', snap))
                self.assertIsNone(second_opinion.burn_login('grok:grok-4.7', snap))
                self.assertIsNone(second_opinion.burn_login('codex', None))

    # Bug in second_opinion.burn_login: it inspects only the single reading picked by
    # route_policy.route_state (earliest burnUntil), so an earlier-resetting Free Codex
    # account hides a valid burning Plus account-abc123 that resets a few hours later.
    def test_earlier_free_account_does_not_hide_burning_paid_account(self):
        with tempfile.TemporaryDirectory() as homes, tempfile.TemporaryDirectory() as client_dir:
            (Path(homes) / 'account-free1').mkdir()
            paid_dir = Path(homes) / 'account-abc123'
            paid_dir.mkdir()
            snap = _snapshot(meters={
                'codex': [
                    _reading(
                        reading_id='account-free1',
                        plan='Free',
                        used=20,
                        resets_in_ms=4 * HOUR,
                        window_minutes=10080,
                        headroom=80,
                    ),
                    _reading(
                        reading_id='account-abc123',
                        plan='Plus',
                        used=40,
                        resets_in_ms=10 * HOUR,
                        window_minutes=10080,
                        headroom=60,
                    ),
                ],
            })
            with (
                mock.patch.object(second_opinion, 'ACCOUNT_HOMES', homes),
                mock.patch.object(second_opinion, 'CLIENT_CODEX_HOME', client_dir),
            ):
                self.assertEqual(second_opinion.burn_login('codex:gpt-6.1-sol', snap), os.path.realpath(paid_dir))


class PoolPlanAndExpandTests(unittest.TestCase):
    def test_no_snapshot_matches_pool_order(self):
        pool = [
            {'route': 'codex:gpt-6.1-sol', 'weight': 1},
            {'route': 'agy:gemini-4-carbon-high', 'weight': 1},
            {'route': 'grok:grok-4.7', 'weight': 1},
            {'route': 'agy:claude-sonnet-5-5-low', 'weight': 0},
        ]
        counts = {'codex': 4, 'agy-gemini': 1, 'grok': 2, 'agy-claude': 0}
        plan = second_opinion.pool_plan(pool, counts, None)
        expected_live, expected_spare = second_opinion.pool_order(pool, counts)
        self.assertEqual(plan['live'], expected_live)
        self.assertEqual(plan['spare'], expected_spare)
        self.assertEqual(plan['held'], [])

    def test_burning_codex_comes_first_despite_highest_count(self):
        pool = [
            {'route': 'agy:gemini-4-carbon-high', 'weight': 1},
            {'route': 'grok:grok-4.7', 'weight': 1},
            {'route': 'codex:gpt-6.1-sol', 'weight': 1},
        ]
        counts = {'codex': 25, 'agy-gemini': 0, 'grok': 1}
        snap = _snapshot(meters={
            'codex': [_reading(used=55, resets_in_ms=8 * HOUR, headroom=45)],
            'antigravity': [_reading(reading_id='Gemini', used=30, resets_in_ms=4 * DAY, headroom=70)],
            'grok': [_reading(used=30, resets_in_ms=4 * DAY, headroom=70)],
        })
        plan = second_opinion.pool_plan(pool, counts, snap)
        self.assertEqual(plan['live'][0], 'codex:gpt-6.1-sol')
        self.assertIn('codex:gpt-6.1-sol', plan['notes'])

    def test_cursor_over_share_is_held_and_not_live(self):
        pool = [
            {'route': 'cursor:composer-2.5', 'weight': 1},
            {'route': 'codex:gpt-6.3-astra', 'weight': 1},
            {'route': 'agy:gemini-4-neon-high', 'weight': 1},
        ]
        snap = _snapshot(meters={
            'cursor': [_reading(reading_id='cursor', used=62, resets_in_ms=10 * DAY, window_minutes=43200, headroom=38)],
            'codex': [_reading(used=40, resets_in_ms=3 * DAY, headroom=60)],
        })
        plan = second_opinion.pool_plan(pool, {'cursor': 0, 'codex': 3, 'agy-gemini': 1}, snap)
        self.assertNotIn('cursor:composer-2.5', plan['live'])
        self.assertNotIn('cursor:composer-2.5', plan['spare'])
        self.assertEqual([r for r, _ in plan['held']], ['cursor:composer-2.5'])

    def test_weight_zero_override_moves_route_out_of_live(self):
        pool = [
            {'route': 'codex:gpt-6.3-astra', 'weight': 1},
            {'route': 'grok:grok-4.7', 'weight': 1},
            {'route': 'agy:gemini-4-neon-high', 'weight': 1},
        ]
        plan = second_opinion.pool_plan(pool, {}, None, weights={'grok:grok-4.7': 0})
        self.assertNotIn('grok:grok-4.7', plan['live'])
        self.assertEqual(plan['spare'], ['grok:grok-4.7'])

    def test_expand_pools_orders_live_omits_held_and_puts_spares_last(self):
        balance = {
            'window_days': 7,
            'weights': {'grok:grok-4.7': 0},
            'pools': {
                'frontend': [
                    {'route': 'cursor:composer-2.5', 'weight': 1},
                    {'route': 'grok:grok-4.7', 'weight': 1},
                    {'route': 'agy:gemini-4-neon-high', 'weight': 1},
                ],
                'backend': [
                    {'route': 'codex:gpt-6.1-sol', 'weight': 1},
                    {'route': 'agy:gemini-4-neon-high', 'weight': 1},
                ],
            },
        }
        snap = _snapshot(meters={
            'cursor': [_reading(reading_id='cursor', used=62, resets_in_ms=10 * DAY, window_minutes=43200, headroom=38)],
            'codex': [_reading(used=50, resets_in_ms=6 * HOUR, headroom=50)],
        })
        err_buf = io.StringIO()
        with (
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(second_opinion, 'load_balance', return_value=balance),
            mock.patch.object(second_opinion, 'recent_use', return_value={'codex': 5, 'agy-gemini': 0}),
            mock.patch.object(second_opinion, 'usage_snapshot', return_value=snap),
            contextlib.redirect_stderr(err_buf),
        ):
            os.environ.pop('SECOND_OPINION_USE_RESERVE', None)
            expanded = second_opinion.expand_pools(['pool:frontend', 'pool:backend'])
        self.assertEqual(expanded, ['agy:gemini-4-neon-high', 'codex:gpt-6.1-sol', 'grok:grok-4.7'])
        self.assertNotIn('cursor:composer-2.5', expanded)

        with (
            mock.patch.dict(os.environ, {'SECOND_OPINION_USE_RESERVE': '1'}, clear=False),
            mock.patch.object(second_opinion, 'load_balance', return_value=balance),
            mock.patch.object(second_opinion, 'recent_use', return_value={'codex': 5, 'agy-gemini': 0}),
            mock.patch.object(second_opinion, 'usage_snapshot', return_value=snap),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            expanded_override = second_opinion.expand_pools(['pool:frontend', 'pool:backend'])
        self.assertEqual(
            expanded_override,
            ['agy:gemini-4-neon-high', 'codex:gpt-6.1-sol', 'grok:grok-4.7', 'cursor:composer-2.5'],
        )

    # Bug in second_opinion.meter: route_policy.route_harness maps agy:gpt-* to Antigravity's
    # 'Claude and GPT' sub-quota (same as agy:claude-*), but second_opinion.meter checks only
    # model.startswith('claude') and misattributes agy:gpt-* builds to 'agy-gemini'.
    def test_meter_maps_agy_gpt_to_agy_claude_quota(self):
        self.assertEqual(second_opinion.meter('agy:gpt-oss-120b'), 'agy-claude')


class RunningLoginTests(unittest.TestCase):
    """A Codex route is scored by the login a run would use, not by the best of all logins."""

    def _env(self, homes, **extra):
        env = {k: v for k, v in os.environ.items() if k != 'CODEX_HOME'}
        env.update(extra)
        return patch.dict(os.environ, env, clear=True), patch.object(second_opinion, 'ACCOUNT_HOMES', homes)

    def test_pace_comes_from_the_default_login_when_no_login_is_about_to_reset(self):
        with tempfile.TemporaryDirectory() as homes:
            (Path(homes) / 'account-abc123').mkdir()
            snap = _snapshot(meters={'codex': [
                _reading(reading_id='default', used=90, resets_in_ms=3 * DAY, headroom=10),
                _reading(reading_id='account-abc123', plan='Plus', used=20, resets_in_ms=3 * DAY, headroom=80),
            ]})
            env, accounts = self._env(homes)
            with env, accounts:
                state = second_opinion.route_now('codex:gpt-6.3-astra', snap)
                merged = route_policy.route_state('codex:gpt-6.3-astra', snap)
        self.assertEqual(state['id'], 'default')
        self.assertLess(state['pace'], 1)
        self.assertGreater(merged['pace'], 1)

    def test_a_free_login_about_to_reset_does_not_put_codex_first(self):
        with tempfile.TemporaryDirectory() as homes:
            (Path(homes) / 'account-free1').mkdir()
            snap = _snapshot(meters={'codex': [
                _reading(reading_id='default', used=50, resets_in_ms=5 * DAY, headroom=50),
                _reading(reading_id='account-free1', plan='Free', used=4, resets_in_ms=10 * HOUR, headroom=96),
            ]})
            pool = [{'route': 'agy:gemini-4-neon-high', 'weight': 1}, {'route': 'codex:gpt-6.3-astra', 'weight': 1}]
            env, accounts = self._env(homes)
            with env, accounts:
                self.assertFalse(second_opinion.route_now('codex:gpt-6.3-astra', snap)['burn'])
                plan = second_opinion.pool_plan(pool, {'codex': 5, 'agy-gemini': 0}, snap, {})
        self.assertEqual(plan['live'], ['agy:gemini-4-neon-high', 'codex:gpt-6.3-astra'])

    def test_no_login_switch_where_the_run_loop_never_switches(self):
        with tempfile.TemporaryDirectory() as homes:
            (Path(homes) / 'account-abc123').mkdir()
            snap = _snapshot(meters={'codex': [
                _reading(reading_id='default', used=50, resets_in_ms=5 * DAY, headroom=50),
                _reading(reading_id='account-abc123', plan='Plus', used=40, resets_in_ms=10 * HOUR, headroom=60),
            ]})
            pool = [{'route': 'agy:gemini-4-neon-high', 'weight': 1}, {'route': 'codex:gpt-6.3-astra', 'weight': 1}]
            env, accounts = self._env(homes)
            with env, accounts:
                state = second_opinion.route_now('codex:gpt-6.3-astra', snap, None, False)
                plan = second_opinion.pool_plan(pool, {'codex': 5, 'agy-gemini': 0}, snap, {}, False)
        self.assertFalse(state['burn'])
        self.assertEqual(state['id'], 'default')
        self.assertEqual(plan['live'][0], 'agy:gemini-4-neon-high')

    def test_a_broken_entry_does_not_drop_its_neighbours(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'harness-quota.json')
            good = _reading(reading_id='cursor', used=80, resets_in_ms=10 * DAY, window_minutes=43200, headroom=20)
            _write_raw_snapshot(path, meters={'cursor': [good, None, 'x']})
            snap = route_policy.load_snapshot(path)
        self.assertEqual(len(snap['meters']['cursor']), 1)
        self.assertTrue(second_opinion.held_back('cursor:composer-2.5', snap))

    def test_a_paid_login_about_to_reset_puts_codex_first_and_is_the_one_scored(self):
        with tempfile.TemporaryDirectory() as homes:
            (Path(homes) / 'account-abc123').mkdir()
            snap = _snapshot(meters={'codex': [
                _reading(reading_id='default', used=50, resets_in_ms=5 * DAY, headroom=50),
                _reading(reading_id='account-abc123', plan='Plus', used=40, resets_in_ms=10 * HOUR, headroom=60),
            ]})
            pool = [{'route': 'agy:gemini-4-neon-high', 'weight': 1}, {'route': 'codex:gpt-6.3-astra', 'weight': 1}]
            env, accounts = self._env(homes)
            with env, accounts:
                state = second_opinion.route_now('codex:gpt-6.3-astra', snap)
                plan = second_opinion.pool_plan(pool, {'codex': 5, 'agy-gemini': 0}, snap, {})
            self.assertTrue(state['burn'])
            self.assertEqual(state['id'], 'account-abc123')
            self.assertEqual(plan['live'][0], 'codex:gpt-6.3-astra')
            # the caller chose a login: no switching, and that login is the one scored
            env, accounts = self._env(homes, CODEX_HOME=str(Path(homes) / 'account-abc123'))
            with env, accounts:
                self.assertEqual(second_opinion.running_login(), 'account-abc123')
            env, accounts = self._env(homes, CODEX_HOME='/nonexistent/login')
            with env, accounts:
                self.assertTrue(second_opinion.route_now('codex:gpt-6.3-astra', snap)['unknown'])


class ShowUsageTests(unittest.TestCase):
    def _sample_balance(self):
        return {
            'window_days': 7,
            'weights': {},
            'pools': {
                'frontend': [
                    {'route': 'agy:gemini-4-neon-high', 'weight': 1},
                    {'route': 'codex:gpt-6.3-astra', 'weight': 1},
                    {'route': 'cursor:composer-2.5', 'weight': 1},
                ],
            },
        }

    def test_show_usage_with_snapshot_mentions_held_back_cursor(self):
        snap = _snapshot(meters={
            'cursor': [_reading(reading_id='cursor', used=62, resets_in_ms=10 * DAY, window_minutes=43200, headroom=38)],
            'codex': [_reading(used=40, resets_in_ms=3 * DAY, headroom=60)],
        })
        buf = io.StringIO()
        with (
            mock.patch.object(second_opinion, 'load_balance', return_value=self._sample_balance()),
            mock.patch.object(second_opinion, 'recent_use', side_effect=[{'codex': 2}, {'codex': 5, 'agy-gemini': 1}]),
            mock.patch.object(second_opinion, 'usage_snapshot', return_value=snap),
            contextlib.redirect_stdout(buf),
        ):
            rc = second_opinion.show_usage()
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn('Plans now (from MonoCode):', out)
        self.assertIn('held back: cursor:composer-2.5', out)
        self.assertIn('62% used', out)

    def test_show_usage_without_snapshot_runs_cleanly(self):
        buf = io.StringIO()
        with (
            mock.patch.object(second_opinion, 'load_balance', return_value=self._sample_balance()),
            mock.patch.object(second_opinion, 'recent_use', side_effect=[{}, {}]),
            mock.patch.object(second_opinion, 'usage_snapshot', return_value=None),
            contextlib.redirect_stdout(buf),
        ):
            rc = second_opinion.show_usage()
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn('no fresh reading from MonoCode', out)
        self.assertIn('pool:frontend now tries:', out)
        self.assertNotIn('held back:', out)


class SignInReminderTests(unittest.TestCase):
    def _snap(self, health):
        snap = _snapshot(meters={'codex': [_reading()]})
        snap['health'] = route_policy._health_rows(health)
        return snap

    def test_show_usage_lists_what_to_fix(self):
        snap = self._snap([
            {'kind': 'signedOut', 'harness': 'codex', 'title': 'Codex (Plus) is signed out'},
            {'kind': 'expiring', 'harness': 'claude', 'title': 'Claude sign-in ends in 2 days',
             'until': _now_ms() + DAY},
            {'kind': 'setup', 'title': 'Muted thing', 'muted': True},
        ])
        buf = io.StringIO()
        with (
            mock.patch.object(second_opinion, 'load_balance', return_value={'window_days': 7, 'pools': {}}),
            mock.patch.object(second_opinion, 'recent_use', side_effect=[{}, {}]),
            mock.patch.object(second_opinion, 'usage_snapshot', return_value=snap),
            contextlib.redirect_stdout(buf),
        ):
            second_opinion.show_usage()
        out = buf.getvalue()
        self.assertIn('To fix (MonoCode keeps reminding until these are done):', out)
        self.assertLess(out.index('fix: Codex (Plus) is signed out'), out.index('soon: Claude sign-in ends in 2 days'))
        self.assertNotIn('Muted thing', out)

    def test_show_usage_says_nothing_with_nothing_to_fix(self):
        buf = io.StringIO()
        with (
            mock.patch.object(second_opinion, 'load_balance', return_value={'window_days': 7, 'pools': {}}),
            mock.patch.object(second_opinion, 'recent_use', side_effect=[{}, {}]),
            mock.patch.object(second_opinion, 'usage_snapshot', return_value=self._snap([])),
            contextlib.redirect_stdout(buf),
        ):
            second_opinion.show_usage()
        self.assertNotIn('To fix', buf.getvalue())

    def test_run_notes_only_signed_out_logins_of_the_ladder(self):
        snap = self._snap([
            {'kind': 'signedOut', 'harness': 'codex', 'title': 'Codex (Plus) is signed out'},
            {'kind': 'signedOut', 'harness': 'grok', 'title': 'Grok is signed out'},
            {'kind': 'signedOut', 'harness': 'antigravity', 'title': 'Antigravity is signed out'},
            {'kind': 'expiring', 'harness': 'codex', 'title': 'Codex sign-in ends in 2 days',
             'until': _now_ms() + DAY},
        ])
        self.assertEqual(
            second_opinion.sign_in_notes(['codex:gpt-6.3-astra', 'codex:gpt-6.1-sol', 'agy:gemini-4-neon-high'], snap),
            ['Codex (Plus) is signed out', 'Antigravity is signed out'])
        self.assertEqual(second_opinion.sign_in_notes(['cursor:composer-2.5'], snap), [])

    def test_run_note_never_raises(self):
        self.assertEqual(second_opinion.sign_in_notes(['codex'], None), [])
        self.assertEqual(second_opinion.sign_in_notes(['codex'], {'health': 'broken'}), [])
        self.assertEqual(second_opinion.sign_in_notes(None, {'health': []}), [])


if __name__ == '__main__':
    unittest.main()
