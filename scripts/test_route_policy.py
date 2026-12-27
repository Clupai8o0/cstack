"""Unit tests for quota-aware route ordering and shared meter_state test vectors."""

import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import route_policy

NOW = 1_800_000_000_000
HOUR = 3_600_000
DAY = 24 * HOUR


def _meter(entry):
    kind, _, model = entry.partition(':')
    if kind == 'agy':
        return 'agy-claude' if model.startswith(('claude', 'gpt')) else 'agy-gemini'
    return kind


def _reading(
    reading_id='default',
    plan='Pro',
    used=50,
    resets_in_ms=3 * DAY,
    window_minutes=10080,
    headroom=50,
    blocked=False,
    updated_at=NOW,
    label=None,
):
    out = {
        'id': reading_id,
        'plan': plan,
        'usedPercent': used,
        'resetsAt': None if resets_in_ms is None else NOW + resets_in_ms,
        'windowMinutes': window_minutes,
        'headroom': headroom,
        'updatedAt': updated_at,
    }
    if blocked:
        out['blocked'] = True
    if label is not None:
        out['label'] = label
    return out


class RoutingVectorTests(unittest.TestCase):
    def test_shared_vectors(self):
        vectors_path = Path(__file__).with_name('routing-vectors.json')
        cases = json.loads(vectors_path.read_text(encoding='utf-8'))
        self.assertGreater(len(cases), 0)
        for case in cases:
            with self.subTest(case['name']):
                got = route_policy.meter_state(
                    case['reading'],
                    case['protectedKeep'],
                    case['settings'],
                    case['now'],
                )
                exp = case['expect']
                self.assertEqual(got['burn'], exp['burn'])
                self.assertEqual(got['reserve'], exp['reserve'])
                self.assertEqual(got['unknown'], exp['unknown'])
                self.assertAlmostEqual(got['pace'], exp['pace'], delta=0.001)
                if exp['left'] is None:
                    self.assertIsNone(got['left'])
                else:
                    self.assertAlmostEqual(got['left'], exp['left'], delta=0.001)
                if exp['burn']:
                    self.assertEqual(got['burnUntil'], exp['burnUntil'])
                else:
                    self.assertNotIn('burnUntil', got)


class SettingsTests(unittest.TestCase):
    def test_non_dict_inputs_return_fresh_defaults(self):
        for bad in (None, 'bad', 123, True, [1, 2]):
            got = route_policy.parse_settings(bad)
            self.assertEqual(got, route_policy.DEFAULT_ROUTING)
            got['burn']['hours'] = 99
            got['reserve']['other'] = {'keep': 10}
            self.assertEqual(route_policy.DEFAULT_ROUTING['burn']['hours'], 36)
            self.assertEqual(list(route_policy.DEFAULT_ROUTING['reserve']), ['cursor'])

    def test_clamps_rounds_and_ignores_bad_fields(self):
        got = route_policy.parse_settings({
            'burn': {'enabled': 1, 'hours': 0, 'minLeft': 12.6},
            'pace': 'yes',
            'reserve': None,
        })
        self.assertEqual(got['burn'], {'enabled': True, 'hours': 1, 'minLeft': 13})
        self.assertTrue(got['pace'])
        self.assertEqual(got['reserve'], {'cursor': {'keep': 50}})

        hi = route_policy.parse_settings({
            'burn': {'enabled': False, 'hours': 999, 'minLeft': 140},
            'pace': False,
            'reserve': {'cursor': {'keep': -10}, 'grok': {'keep': 24.5}},
        })
        self.assertEqual(hi['burn'], {'enabled': False, 'hours': 336, 'minLeft': 100})
        self.assertFalse(hi['pace'])
        self.assertEqual(hi['reserve'], {'cursor': {'keep': 0}, 'grok': {'keep': 25}})

    def test_reserve_filtering_and_empty_dict(self):
        self.assertEqual(route_policy.parse_settings({'reserve': {}})['reserve'], {})
        filtered = route_policy.parse_settings({
            'reserve': {
                'cursor': {'keep': 40},
                'bad_bool': {'keep': True},
                'bad_str': {'keep': '50'},
                'bad_nan': {'keep': float('nan')},
                'bad_val': 50,
                99: {'keep': 30},
            },
            'burn': {'hours': float('inf'), 'minLeft': float('nan')},
        })
        # A listed harness with a broken number stays protected at the default; a non-dict value for a harness
        # with no default, and a non-string name, are dropped.
        self.assertEqual(filtered['reserve'], {
            'cursor': {'keep': 40}, 'bad_bool': {'keep': 50}, 'bad_str': {'keep': 50}, 'bad_nan': {'keep': 50},
        })
        for broken in ({'keep': '50'}, None, 50, {}):
            self.assertEqual(route_policy.parse_settings({'reserve': {'cursor': broken}})['reserve'],
                             {'cursor': {'keep': 50}})
        huge = route_policy.parse_settings({'burn': {'hours': 10 ** 400, 'minLeft': 10 ** 400}})
        self.assertEqual(huge['burn'], {'enabled': True, 'hours': 36, 'minLeft': 10})
        self.assertEqual(filtered['burn']['hours'], 36)
        self.assertEqual(filtered['burn']['minLeft'], 10)


class LoadSnapshotTests(unittest.TestCase):
    def test_missing_broken_wrong_version_and_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertIsNone(route_policy.load_snapshot(base / 'missing.json', NOW))

            broken = base / 'broken.json'
            broken.write_text('{not json', encoding='utf-8')
            self.assertIsNone(route_policy.load_snapshot(broken, NOW))

            not_dict = base / 'list.json'
            not_dict.write_text('[1, 2]', encoding='utf-8')
            self.assertIsNone(route_policy.load_snapshot(not_dict, NOW))

            wrong_v = base / 'v2.json'
            wrong_v.write_text(json.dumps({'v': 2, 'savedAt': NOW}), encoding='utf-8')
            self.assertIsNone(route_policy.load_snapshot(wrong_v, NOW))

            bool_v = base / 'vbool.json'
            bool_v.write_text(json.dumps({'v': True, 'savedAt': NOW}), encoding='utf-8')
            self.assertIsNone(route_policy.load_snapshot(bool_v, NOW))

            stale = base / 'stale.json'
            stale.write_text(json.dumps({'v': 1, 'savedAt': NOW - HOUR - 1}), encoding='utf-8')
            self.assertIsNone(route_policy.load_snapshot(stale, NOW))

    def test_old_snapshot_keeps_only_a_protected_plan_past_its_share(self):
        def reading(rid, used, resets):
            return {'id': rid, 'usedPercent': used, 'resetsAt': resets, 'windowMinutes': 43200,
                    'headroom': 100 - used, 'updatedAt': NOW - 3 * HOUR}

        def snap(cursor_used, cursor_resets):
            return {'v': 1, 'savedAt': NOW - 2 * HOUR, 'meters': {
                'cursor': [reading('cursor', cursor_used, cursor_resets)],
                'claude': [reading('default', 100, NOW + 5 * HOUR)],
            }}

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'old.json'
            path.write_text(json.dumps(snap(80, NOW + 240 * HOUR)), encoding='utf-8')
            held = route_policy.load_snapshot(path, NOW)
            self.assertEqual(list(held['meters']), ['cursor'])
            self.assertTrue(held['stale'])
            self.assertTrue(route_policy.route_state('cursor:composer-2.5', held, NOW)['reserve'])
            self.assertTrue(route_policy.route_state('claude', held, NOW)['unknown'])
            self.assertEqual(route_policy.claude_burn(held, NOW), '')

            # Under its share, or with the reset already behind us, an old reading says nothing.
            path.write_text(json.dumps(snap(30, NOW + 240 * HOUR)), encoding='utf-8')
            self.assertIsNone(route_policy.load_snapshot(path, NOW))
            path.write_text(json.dumps(snap(80, NOW - 1)), encoding='utf-8')
            self.assertIsNone(route_policy.load_snapshot(path, NOW))

    def test_good_snapshot_and_meter_filtering(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'quota.json'
            raw = {
                'v': 1,
                'savedAt': NOW - HOUR,
                'meters': {
                    'codex': [_reading()],
                    'bad_str': 'nope',
                    'bad_list': [1, 'two'],
                    'empty': [],
                },
                'routing': {'pace': False, 'reserve': {}},
            }
            path.write_text(json.dumps(raw), encoding='utf-8')
            snap = route_policy.load_snapshot(path, NOW)
            self.assertIsNotNone(snap)
            self.assertEqual(snap['savedAt'], NOW - HOUR)
            # broken entries are dropped one by one; a list with none left is an empty list
            self.assertEqual(set(snap['meters']), {'codex', 'empty', 'bad_list'})
            self.assertEqual(snap['meters']['bad_list'], [])
            self.assertFalse(snap['settings']['pace'])
            self.assertEqual(snap['settings']['reserve'], {})

            no_meters = Path(tmp) / 'nometers.json'
            no_meters.write_text(json.dumps({'v': 1, 'savedAt': NOW}), encoding='utf-8')
            snap2 = route_policy.load_snapshot(no_meters, NOW)
            self.assertEqual(snap2['meters'], {})
            self.assertEqual(snap2['settings'], route_policy.DEFAULT_ROUTING)


class HealthTests(unittest.TestCase):
    def _snap(self, health, **extra):
        return dict({'savedAt': NOW, 'meters': {}, 'settings': route_policy.DEFAULT_ROUTING,
                     'health': route_policy._health_rows(health)}, **extra)

    def test_load_snapshot_keeps_clean_rows_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'quota.json'
            raw = {'v': 1, 'savedAt': NOW, 'health': [
                {'id': 'signedOut:claude:work', 'kind': 'signedOut', 'harness': 'claude', 'accountId': 'work',
                 'title': 'Claude (Work)  is\nsigned out', 'severity': 2},
                {'kind': 'expiring', 'harness': 'claude', 'title': 'Claude sign-in ends in 2 days', 'until': NOW + HOUR},
                {'kind': 'other', 'title': 'x'}, {'kind': 'setup'}, {'kind': 'setup', 'title': '  '}, 'nope', 7,
            ]}
            path.write_text(json.dumps(raw), encoding='utf-8')
            rows = route_policy.load_snapshot(path, NOW)['health']
            self.assertEqual([r['kind'] for r in rows], ['signedOut', 'expiring'])
            self.assertEqual(rows[0]['title'], 'Claude (Work) is signed out')
            self.assertEqual(rows[1]['until'], NOW + HOUR)
            path.write_text(json.dumps({'v': 1, 'savedAt': NOW, 'health': 'broken'}), encoding='utf-8')
            self.assertEqual(route_policy.load_snapshot(path, NOW)['health'], [])
            path.write_text(json.dumps({'v': 1, 'savedAt': NOW}), encoding='utf-8')
            self.assertEqual(route_policy.load_snapshot(path, NOW)['health'], [])

    def test_lines_put_blockers_first_and_skip_muted(self):
        snap = self._snap([
            {'kind': 'expiring', 'harness': 'claude', 'title': 'Claude sign-in ends in 2 days', 'until': NOW + HOUR},
            {'kind': 'signedOut', 'harness': 'codex', 'title': 'Codex (Plus) is signed out'},
            {'kind': 'setup', 'title': 'Muted thing', 'muted': True},
        ])
        self.assertEqual(route_policy.health_lines(snap, NOW),
                         ['fix: Codex (Plus) is signed out', 'soon: Claude sign-in ends in 2 days'])
        self.assertEqual([r['title'] for r in route_policy.health_rows(snap, 'codex', NOW)],
                         ['Codex (Plus) is signed out'])
        self.assertEqual(route_policy.health_rows(snap, 'grok', NOW), [])
        self.assertEqual([r['kind'] for r in route_policy.health_rows(snap, None, NOW)], ['signedOut', 'expiring'])

    def test_ended_sign_in_counts_as_signed_out(self):
        snap = self._snap([{'kind': 'expiring', 'harness': 'claude', 'title': 'Claude sign-in ends in 5 min',
                            'until': NOW - 1}])
        self.assertEqual(route_policy.health_rows(snap, None, NOW)[0]['kind'], 'signedOut')
        self.assertEqual(route_policy.health_lines(snap, NOW), ['fix: Claude sign-in has ended'])

    def test_old_or_missing_snapshot_says_nothing(self):
        snap = self._snap([{'kind': 'signedOut', 'harness': 'codex', 'title': 'Codex is signed out'}], stale=True)
        self.assertEqual(route_policy.health_lines(snap, NOW), [])
        self.assertEqual(route_policy.health_lines(None, NOW), [])
        self.assertEqual(route_policy.health_lines({'health': 'x'}, NOW), [])
        # A hand-made snapshot with rows that have no usable title must not raise.
        raw = {'health': [{'kind': 'signedOut'}, {'kind': 'expiring', 'title': 5, 'until': NOW - 1},
                          {'kind': 'signedOut', 'title': 'Grok is signed out', 'harness': 'grok'}, 'x']}
        self.assertEqual(route_policy.health_lines(raw, NOW), ['fix: Grok is signed out'])


class RouteHarnessAndStateTests(unittest.TestCase):
    def test_route_harness_mapping(self):
        self.assertEqual(route_policy.route_harness('codex:gpt-6.3-astra'), ('codex', None))
        self.assertEqual(route_policy.route_harness('codex'), ('codex', None))
        self.assertEqual(route_policy.route_harness('cursor:composer-2.5'), ('cursor', None))
        self.assertEqual(route_policy.route_harness('grok:grok-4.7'), ('grok', None))
        self.assertEqual(route_policy.route_harness('opencode:openrouter/z-ai/glm-5.4'), ('opencode', None))
        self.assertEqual(route_policy.route_harness('agy:gemini-4-neon-high'), ('antigravity', 'Gemini'))
        self.assertEqual(route_policy.route_harness('agy:claude-opus-5-5-high'), ('antigravity', 'Claude and GPT'))
        self.assertEqual(route_policy.route_harness('agy:gpt-oss-120b'), ('antigravity', 'Claude and GPT'))

    def test_merge_two_accounts_one_burning(self):
        snap = {
            'savedAt': NOW,
            'settings': route_policy.DEFAULT_ROUTING,
            'meters': {
                'codex': [
                    _reading(reading_id='main', plan='Pro', used=20, resets_in_ms=5 * DAY, headroom=80),
                    _reading(reading_id='plus', plan='Plus', used=57, resets_in_ms=14 * HOUR, headroom=43),
                ],
            },
        }
        st = route_policy.route_state('codex:gpt-6.3-astra', snap, NOW)
        self.assertTrue(st['burn'])
        self.assertEqual(st['burnUntil'], NOW + 14 * HOUR)
        self.assertEqual(st['left'], 80)
        self.assertEqual(st['pace'], 2)
        self.assertFalse(st['reserve'])
        self.assertFalse(st['unknown'])
        self.assertFalse(st['protected'])
        self.assertEqual(st['harness'], 'codex')
        self.assertEqual(st['plan'], 'Plus')
        self.assertEqual(st['resetsAt'], NOW + 14 * HOUR)
        self.assertEqual(st['note'], '43% left, resets in 14h: using up first')

    def test_all_accounts_at_headroom_zero_demote_without_unknown(self):
        snap = {
            'savedAt': NOW,
            'settings': route_policy.DEFAULT_ROUTING,
            'meters': {
                'codex': [
                    _reading(reading_id='a', plan='Pro', used=30, resets_in_ms=12 * HOUR, headroom=0),
                    _reading(reading_id='b', plan='Plus', used=40, resets_in_ms=10 * HOUR, headroom=0),
                ],
            },
        }
        st = route_policy.route_state('codex:gpt-6.3-astra', snap, NOW)
        self.assertFalse(st['unknown'])
        self.assertFalse(st['burn'])
        self.assertNotIn('burnUntil', st)
        self.assertEqual(st['pace'], 0.5)
        self.assertEqual(st['left'], 70)

    def test_group_filter_for_antigravity(self):
        snap = {
            'savedAt': NOW,
            'settings': route_policy.DEFAULT_ROUTING,
            'meters': {
                'antigravity': [
                    _reading(reading_id='Gemini', plan='Paid', used=60, resets_in_ms=12 * HOUR, headroom=40),
                    _reading(reading_id='Claude and GPT', plan='Paid', used=50, resets_in_ms=4 * DAY, headroom=50),
                ],
            },
        }
        gem = route_policy.route_state('agy:gemini-4-neon-high', snap, NOW)
        clu = route_policy.route_state('agy:claude-opus-5-5-high', snap, NOW)
        self.assertTrue(gem['burn'])
        self.assertEqual(gem['left'], 40)
        self.assertFalse(clu['burn'])
        self.assertEqual(clu['left'], 50)

    def test_protected_reserve_goes_by_the_most_used_reading(self):
        settings = route_policy.parse_settings({'reserve': {'cursor': {'keep': 50}}})
        one_free = {
            'savedAt': NOW,
            'settings': settings,
            'meters': {
                'cursor': [
                    _reading(reading_id='a', used=62, resets_in_ms=10 * DAY, window_minutes=43200, headroom=38),
                    _reading(reading_id='b', used=20, resets_in_ms=10 * DAY, window_minutes=43200, headroom=80),
                ],
            },
        }
        held = route_policy.route_state('cursor:composer-2.5', one_free, NOW)
        self.assertTrue(held['reserve'])
        self.assertEqual((held['id'], held['left']), ('a', 38))

        # Blocked or out of headroom, a reading over the share still holds the plan back.
        for extra in ({'blocked': True}, {'headroom': 0}):
            blocked = {'savedAt': NOW, 'settings': settings, 'meters': {'cursor': [dict(
                _reading(reading_id='a', used=70, resets_in_ms=10 * DAY, window_minutes=43200, headroom=30), **extra)]}}
            self.assertTrue(route_policy.route_state('cursor:composer-2.5', blocked, NOW)['reserve'])

        all_reserved = {
            'savedAt': NOW,
            'settings': settings,
            'meters': {
                'cursor': [
                    _reading(reading_id='a', used=62, resets_in_ms=10 * DAY, window_minutes=43200, headroom=38),
                ],
            },
        }
        st = route_policy.route_state('cursor:composer-2.5', all_reserved, NOW)
        self.assertTrue(st['reserve'])
        self.assertTrue(st['protected'])
        self.assertEqual(st['note'], 'kept in reserve (62% used, keeps 50%)')


class OrderPoolTests(unittest.TestCase):
    def test_burn_beats_weight_and_counts_and_orders_soonest_first(self):
        pool = [
            {'route': 'codex:gpt-6.3-astra', 'weight': 3},
            {'route': 'grok:grok-4.7', 'weight': 1},
            {'route': 'agy:gemini-4-neon-high', 'weight': 1},
        ]
        counts = {'codex': 0, 'grok': 15, 'agy-gemini': 10}
        snap = {
            'savedAt': NOW,
            'settings': route_policy.DEFAULT_ROUTING,
            'meters': {
                'codex': [_reading(used=50, resets_in_ms=3.5 * DAY, headroom=50)],
                'grok': [_reading(used=60, resets_in_ms=20 * HOUR, headroom=40)],
                'antigravity': [_reading(reading_id='Gemini', used=55, resets_in_ms=8 * HOUR, headroom=45)],
            },
        }
        res = route_policy.order_pool(pool, counts, snap, NOW, _meter)
        self.assertEqual(res['live'], ['agy:gemini-4-neon-high', 'grok:grok-4.7', 'codex:gpt-6.3-astra'])
        self.assertIn('agy:gemini-4-neon-high', res['notes'])
        self.assertIn('grok:grok-4.7', res['notes'])

    def test_burn_ties_break_by_higher_weight_then_listed_order(self):
        pool = [
            {'route': 'grok:grok-4.7', 'weight': 1},
            {'route': 'codex:gpt-6.3-astra', 'weight': 2},
            {'route': 'agy:gemini-4-neon-high', 'weight': 2},
        ]
        snap = {
            'savedAt': NOW,
            'settings': route_policy.DEFAULT_ROUTING,
            'meters': {
                'grok': [_reading(used=50, resets_in_ms=10 * HOUR, headroom=50)],
                'codex': [_reading(used=50, resets_in_ms=10 * HOUR, headroom=50)],
                'antigravity': [_reading(reading_id='Gemini', used=50, resets_in_ms=10 * HOUR, headroom=50)],
            },
        }
        res = route_policy.order_pool(pool, {}, snap, NOW, _meter)
        self.assertEqual(res['live'], ['codex:gpt-6.3-astra', 'agy:gemini-4-neon-high', 'grok:grok-4.7'])

    def test_pace_scales_order_and_known_protected_is_not_demoted_to_unknown_tail(self):
        pool = [
            {'route': 'codex:gpt-6.3-astra', 'weight': 1},
            {'route': 'cursor:composer-2.5', 'weight': 1},
            {'route': 'grok:grok-4.7', 'weight': 1},
        ]
        snap = {
            'savedAt': NOW,
            'settings': route_policy.DEFAULT_ROUTING,
            'meters': {
                'codex': [_reading(used=90, resets_in_ms=6 * DAY, headroom=10)],
                'cursor': [_reading(reading_id='cursor', used=20, resets_in_ms=15 * DAY, window_minutes=43200)],
                'grok': [_reading(used=20, resets_in_ms=2 * DAY, headroom=80)],
            },
        }
        res = route_policy.order_pool(pool, {'codex': 0, 'cursor': 0, 'grok': 0}, snap, NOW, _meter)
        self.assertEqual(res['live'], ['grok:grok-4.7', 'cursor:composer-2.5', 'codex:gpt-6.3-astra'])

    def test_weight_zero_stays_spare_even_when_burning(self):
        pool = [
            {'route': 'grok:grok-4.7', 'weight': 0},
            {'route': 'codex:gpt-6.3-astra', 'weight': 1},
        ]
        snap = {
            'savedAt': NOW,
            'settings': route_policy.DEFAULT_ROUTING,
            'meters': {
                'grok': [_reading(used=40, resets_in_ms=6 * HOUR, headroom=60)],
                'codex': [_reading(used=50, resets_in_ms=4 * DAY, headroom=50)],
            },
        }
        res = route_policy.order_pool(pool, {}, snap, NOW, _meter)
        self.assertEqual(res['live'], ['codex:gpt-6.3-astra'])
        self.assertEqual(res['spare'], ['grok:grok-4.7'])
        self.assertEqual(res['held'], [])

    def test_reserve_is_held_and_protected_unknown_goes_last(self):
        pool = [
            {'route': 'cursor:composer-2.5', 'weight': 1},
            {'route': 'codex:gpt-6.3-astra', 'weight': 1},
            {'route': 'agy:gemini-4-neon-high', 'weight': 1},
        ]
        snap_reserved = {
            'savedAt': NOW,
            'settings': route_policy.DEFAULT_ROUTING,
            'meters': {
                'cursor': [_reading(reading_id='cursor', used=62, resets_in_ms=10 * DAY, window_minutes=43200)],
                'codex': [_reading(used=50, resets_in_ms=3.5 * DAY)],
            },
        }
        res = route_policy.order_pool(pool, {'codex': 5, 'agy-gemini': 2}, snap_reserved, NOW, _meter)
        self.assertEqual(res['live'], ['agy:gemini-4-neon-high', 'codex:gpt-6.3-astra'])
        self.assertEqual(res['held'], [('cursor:composer-2.5', 'kept in reserve (62% used, keeps 50%)')])

        snap_unknown_cursor = {
            'savedAt': NOW,
            'settings': route_policy.DEFAULT_ROUTING,
            'meters': {
                'codex': [_reading(used=50, resets_in_ms=3.5 * DAY)],
            },
        }
        res_unknown = route_policy.order_pool(
            pool,
            {'cursor': 0, 'codex': 8, 'agy-gemini': 3},
            snap_unknown_cursor,
            NOW,
            _meter,
        )
        self.assertEqual(res_unknown['live'], ['agy:gemini-4-neon-high', 'codex:gpt-6.3-astra', 'cursor:composer-2.5'])

    def test_model_weights_override_and_no_snapshot_count_order(self):
        pool = [
            {'route': 'cursor:composer-2.5', 'weight': 1},
            {'route': 'codex:gpt-6.3-astra', 'weight': 1},
            {'route': 'agy:gemini-4-neon-high', 'weight': 1},
            {'route': 'grok:grok-4.7', 'weight': 0},
        ]
        counts = {'cursor': 0, 'codex': 4, 'agy-gemini': 1, 'grok': 0}
        no_snap = route_policy.order_pool(pool, counts, None, NOW, _meter)
        self.assertEqual(no_snap['live'], ['agy:gemini-4-neon-high', 'codex:gpt-6.3-astra', 'cursor:composer-2.5'])
        self.assertEqual(no_snap['spare'], ['grok:grok-4.7'])
        self.assertEqual(no_snap['held'], [])

        overridden = route_policy.order_pool(
            pool,
            counts,
            None,
            NOW,
            _meter,
            model_weights={'codex:gpt-6.3-astra': 10, 'agy:gemini-4-neon-high': 0, 'grok:grok-4.7': 1},
        )
        # builds per weight: grok 0/1, codex 4/10; Cursor has no reading and is protected, so it goes last
        self.assertEqual(overridden['live'], ['grok:grok-4.7', 'codex:gpt-6.3-astra', 'cursor:composer-2.5'])
        self.assertEqual(overridden['spare'], ['agy:gemini-4-neon-high'])

    def test_no_snapshot_keeps_the_old_least_used_order(self):
        pool = [
            {'route': 'agy:gemini-4-neon-high', 'weight': 1},
            {'route': 'opencode:openrouter/z-ai/glm-5.4', 'weight': 0.5},
            {'route': 'codex:gpt-6.3-astra', 'weight': 1},
        ]
        # nothing built yet: listed order, whatever the weights
        self.assertEqual(route_policy.order_pool(pool, {}, None, NOW, _meter)['live'],
                         [item['route'] for item in pool])
        # a route never used stays ahead of routes used once
        once = {'agy-gemini': 1, 'codex': 1}
        self.assertEqual(route_policy.order_pool(pool, once, None, NOW, _meter)['live'][0],
                         'opencode:openrouter/z-ai/glm-5.4')

    def test_meter_only_seat_never_reorders_codex(self):
        seat = _reading(reading_id='meter-codex-3', used=20, resets_in_ms=10 * HOUR, window_minutes=10080, headroom=80)
        usual = _reading(reading_id='default', used=20, resets_in_ms=5 * DAY, window_minutes=10080, headroom=80)
        snap = {'savedAt': NOW, 'settings': route_policy.parse_settings(None), 'meters': {'codex': [usual, seat]}}
        state = route_policy.route_state('codex:gpt-6.3-astra', snap, NOW)
        self.assertFalse(state['burn'])
        self.assertEqual(state['id'], 'default')
        for flag in ('clientOnly', 'clientSeatOnly'):
            snap['meters']['codex'] = [usual, dict(seat, id='account-x', **{flag: True})]
            self.assertFalse(route_policy.route_state('codex', snap, NOW)['burn'])

    def test_reading_from_the_future_is_unknown(self):
        ahead = _reading(reading_id='default', used=20, resets_in_ms=10 * HOUR, window_minutes=10080, headroom=80)
        ahead['updatedAt'] = NOW + 10 * 60 * 1000
        self.assertTrue(route_policy.meter_state(ahead, None, None, NOW)['unknown'])
        ahead['updatedAt'] = NOW + 60 * 1000
        self.assertFalse(route_policy.meter_state(ahead, None, None, NOW)['unknown'])

    def test_claude_burn_can_be_narrowed_to_one_login(self):
        other = _reading(reading_id='account-b', used=40, resets_in_ms=10 * HOUR, window_minutes=10080, headroom=60)
        mine = _reading(reading_id='default', used=40, resets_in_ms=5 * DAY, window_minutes=10080, headroom=60)
        snap = {'savedAt': NOW, 'settings': route_policy.parse_settings(None), 'meters': {'claude': [mine, other]}}
        self.assertTrue(route_policy.claude_burn(snap, NOW))
        self.assertEqual(route_policy.claude_burn(snap, NOW, 'default'), '')
        self.assertTrue(route_policy.claude_burn(snap, NOW, 'account-b'))


class TextAndCliTests(unittest.TestCase):
    def test_resets_in(self):
        self.assertEqual(route_policy.resets_in(0), '0m')
        self.assertEqual(route_policy.resets_in(45 * 60_000), '45m')
        self.assertEqual(route_policy.resets_in(14 * HOUR), '14h')
        self.assertEqual(route_policy.resets_in(47 * HOUR), '47h')
        self.assertEqual(route_policy.resets_in(48 * HOUR), '2d')
        self.assertEqual(route_policy.resets_in(3 * DAY), '3d')
        self.assertEqual(route_policy.resets_in(3 * DAY + 4 * HOUR), '3d 4h')

    def test_summary_and_claude_burn(self):
        self.assertEqual(route_policy.summary(None, NOW), [])
        self.assertEqual(route_policy.claude_burn(None, NOW), '')

        snap = {
            'savedAt': NOW,
            'settings': route_policy.DEFAULT_ROUTING,
            'meters': {
                'cursor': [
                    _reading(
                        reading_id='cursor',
                        plan=None,
                        used=62,
                        resets_in_ms=10 * DAY,
                        window_minutes=43200,
                        headroom=38,
                    ),
                ],
                'codex': [
                    _reading(
                        reading_id='default',
                        plan='Pro Lite',
                        used=49,
                        resets_in_ms=4 * DAY + 2 * HOUR,
                        headroom=51,
                    ),
                ],
                'claude': [
                    _reading(reading_id='default', plan='Ultra', used=57, resets_in_ms=14 * HOUR, headroom=43),
                ],
            },
        }
        self.assertEqual(
            route_policy.summary(snap, NOW),
            [
                'claude Ultra (default): 43% left, resets in 14h: using up first',
                'cursor: 62% used, keeps 50%: in reserve',
                'codex Pro Lite (default): 51% left, resets in 4d 2h',
            ],
        )
        self.assertEqual(route_policy.claude_burn(snap, NOW), '43% left, resets in 14h: using up first')

        snap['meters']['claude'][0]['resetsAt'] = NOW + 4 * DAY
        self.assertEqual(route_policy.claude_burn(snap, NOW), '')

    def test_cli_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / 'none.json'
            buf = io.StringIO()
            with mock.patch.object(route_policy, 'SNAPSHOT_FILE', str(missing)), contextlib.redirect_stdout(buf):
                self.assertEqual(route_policy.main([]), 0)
            self.assertEqual(buf.getvalue().strip(), 'no fresh usage snapshot')

            json_buf = io.StringIO()
            with mock.patch.object(route_policy, 'SNAPSHOT_FILE', str(missing)), contextlib.redirect_stdout(json_buf):
                self.assertEqual(route_policy.main(['--json']), 0)
            parsed = json.loads(json_buf.getvalue())
            self.assertFalse(parsed['fresh'])


if __name__ == '__main__':
    unittest.main()
