#!/usr/bin/env python3
"""Order AI builder routes from MonoCode's quota snapshot: burn expiring plans, pace active ones, hold reserves."""

import argparse
import json
import math
import os
import sys
import time

STALE_MS = 3_600_000
FUTURE_MS = 5 * 60 * 1000  # a reading stamped further ahead than this is broken, not fresh
MIN_BURN_WINDOW_MINUTES = 1440

DEFAULT_ROUTING = {
    'burn': {'enabled': True, 'hours': 36, 'minLeft': 10},
    'pace': True,
    'reserve': {'cursor': {'keep': 50}},
}

_DEFAULT_SNAPSHOT_FILE = os.path.expanduser(
    '~/Library/Application Support/com.monocode.next/harness-quota.json'
)
SNAPSHOT_FILE = os.path.expanduser(os.environ.get('MONOCODE_QUOTA_FILE') or '') or _DEFAULT_SNAPSHOT_FILE


def _is_num(val):
    """A finite number of sane size. A huge JSON integer (10**400) makes math.isfinite raise, so it is not one."""
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    try:
        return math.isfinite(val) and abs(val) < 1e18
    except OverflowError:
        return False


def _clamp(val, lo, hi):
    return lo if val < lo else hi if val > hi else val


def _round_pct(val):
    return int(math.floor(_clamp(val, 0, 100) + 0.5))


def _default_settings():
    return {
        'burn': dict(DEFAULT_ROUTING['burn']),
        'pace': DEFAULT_ROUTING['pace'],
        'reserve': {k: dict(v) for k, v in DEFAULT_ROUTING['reserve'].items()},
    }


def parse_settings(raw):
    """Normalize routing settings so broken or partial snapshots fall back safely to defaults."""
    out = _default_settings()
    if not isinstance(raw, dict):
        return out
    burn = raw.get('burn')
    if isinstance(burn, dict):
        if isinstance(burn.get('enabled'), bool):
            out['burn']['enabled'] = burn['enabled']
        if _is_num(burn.get('hours')):
            out['burn']['hours'] = _clamp(burn['hours'], 1, 336)
        if _is_num(burn.get('minLeft')):
            out['burn']['minLeft'] = _round_pct(burn['minLeft'])
    if isinstance(raw.get('pace'), bool):
        out['pace'] = raw['pace']
    reserve = raw.get('reserve')
    if isinstance(reserve, dict):
        kept = {}
        for k, v in reserve.items():
            default = DEFAULT_ROUTING['reserve'].get(k) if isinstance(k, str) else None
            if not isinstance(k, str) or not (isinstance(v, dict) or default):
                continue
            # A listed harness with a broken value stays protected (same as the app): losing the protection
            # because of a bad number is the costly mistake.
            keep = v.get('keep') if isinstance(v, dict) else None
            kept[k] = {'keep': _round_pct(keep) if _is_num(keep) else (default or {'keep': 50})['keep']}
        out['reserve'] = kept
    return out


def meter_state(reading, protected_keep=None, settings=None, now_ms=None):
    """Score one meter reading so expiring allowances get used first while protected plans stay capped."""
    cfg = DEFAULT_ROUTING if settings is None else parse_settings(settings)
    now = int(time.time() * 1000) if now_ms is None else now_ms
    unknown = {'burn': False, 'reserve': False, 'unknown': True, 'pace': 1, 'left': None}
    if (
        not isinstance(reading, dict)
        or not _is_num(now)
        or not _is_num(reading.get('usedPercent'))
        or not _is_num(reading.get('updatedAt'))
        or reading['updatedAt'] - now > FUTURE_MS
    ):
        return unknown
    if now - reading['updatedAt'] > STALE_MS:
        # Usage only goes up inside a window. So an old reading that was already past a protected plan's share
        # still holds until that window's reset: the reserve must not lapse because the app stopped writing.
        stale_reset = reading.get('resetsAt')
        if (
            _is_num(protected_keep)
            and _is_num(stale_reset)
            and stale_reset > now
            and reading['usedPercent'] >= 100 - protected_keep
        ):
            return {'burn': False, 'reserve': True, 'unknown': False, 'pace': 1,
                    'left': _clamp(100 - reading['usedPercent'], 0, 100)}
        return unknown

    used = reading['usedPercent']
    resets_at = reading.get('resetsAt')
    if not _is_num(resets_at):
        resets_at = None
    if resets_at is not None and resets_at <= now:
        # The plan renewed only if the reset came after the reading was taken. A reset that had already
        # passed then (or a junk value like 0) says nothing, so the usage stands and only the time is dropped.
        if resets_at > reading['updatedAt']:
            used = 0
        resets_at = None

    left = _clamp(100 - used, 0, 100)
    is_protected = _is_num(protected_keep)
    reserve = bool(is_protected and used >= 100 - protected_keep)

    window = reading.get('windowMinutes')
    long_window = _is_num(window) and window >= MIN_BURN_WINDOW_MINUTES
    headroom = reading.get('headroom')
    has_headroom = headroom is None or (_is_num(headroom) and headroom > 0)

    burn = bool(
        cfg['burn']['enabled']
        and not is_protected
        and not bool(reading.get('blocked'))
        and has_headroom
        and long_window
        and resets_at is not None
        and 0 < resets_at - now <= cfg['burn']['hours'] * 3_600_000
        and left >= cfg['burn']['minLeft']
    )

    if not cfg['pace'] or resets_at is None or not long_window:
        pace = 1
    else:
        time_left = _clamp((resets_at - now) / (window * 60_000), 0.02, 1)
        pace = _clamp((left / 100) / time_left, 0.5, 2)
        if is_protected:
            pace = min(pace, 1)

    state = {'burn': burn, 'reserve': reserve, 'unknown': False, 'pace': pace, 'left': left}
    if burn:
        state['burnUntil'] = int(resets_at)
    return state


def load_snapshot(path=None, now_ms=None):
    """Load MonoCode's v1 quota snapshot when present and less than an hour old; never raises. An older one
    comes back only as the protected readings still past their share (marked 'stale'), else None."""
    try:
        now = int(time.time() * 1000) if now_ms is None else now_ms
        if not _is_num(now):
            return None
        if path is None:
            target = (
                SNAPSHOT_FILE
                if SNAPSHOT_FILE != _DEFAULT_SNAPSHOT_FILE
                else os.path.expanduser(os.environ.get('MONOCODE_QUOTA_FILE') or '') or SNAPSHOT_FILE
            )
        else:
            target = os.path.expanduser(os.fspath(path))
        with open(target, encoding='utf-8') as f:
            raw = json.load(f)
    except Exception:  # noqa: BLE001 - broken or missing snapshot files must quietly degrade to None
        return None

    if not isinstance(raw, dict):
        return None
    v = raw.get('v')
    if isinstance(v, bool) or v != 1:
        return None
    saved_at = raw.get('savedAt')
    if not _is_num(saved_at) or saved_at - now > FUTURE_MS:
        return None
    stale = now - saved_at > STALE_MS
    settings = parse_settings(raw.get('routing'))

    raw_meters = raw.get('meters')
    meters = {}
    if isinstance(raw_meters, dict):
        for harness, readings in raw_meters.items():
            # One broken entry must not drop its neighbours: a lost Cursor reading is a lost reserve.
            if isinstance(harness, str) and isinstance(readings, list):
                meters[harness] = [r for r in readings if isinstance(r, dict)]

    if stale:
        # An old snapshot says nothing, except that a protected plan already past its share stays held back
        # until its reset (see meter_state). Keep only those readings; with none, there is no snapshot.
        held = {}
        for harness, readings in meters.items():
            cfg = settings['reserve'].get(harness)
            if not cfg:
                continue
            kept = [r for r in readings if meter_state(r, cfg['keep'], settings, now)['reserve']]
            if kept:
                held[harness] = kept
        if not held:
            return None
        return {'savedAt': int(saved_at), 'meters': held, 'settings': settings, 'stale': True}

    return {
        'savedAt': int(saved_at),
        'meters': meters,
        'settings': settings,
        'health': _health_rows(raw.get('health')),
    }


HEALTH_KINDS = ('signedOut', 'expiring', 'setup')


def _health_rows(raw):
    """MonoCode's list of logins and setup to fix, cleaned: unknown kinds and rows with no title are dropped."""
    rows = []
    if not isinstance(raw, list):
        return rows
    for row in raw:
        if not isinstance(row, dict) or row.get('kind') not in HEALTH_KINDS:
            continue
        title = row.get('title')
        if not isinstance(title, str) or not title.strip():
            continue
        clean = {'kind': row['kind'], 'title': ' '.join(title.split())[:160], 'muted': row.get('muted') is True}
        for key in ('id', 'harness', 'accountId'):
            if isinstance(row.get(key), str):
                clean[key] = row[key]
        if _is_num(row.get('until')):
            clean['until'] = int(row['until'])
        rows.append(clean)
    return rows


def health_rows(snapshot, harness=None, now_ms=None):
    """What the owner still has to fix, from a fresh snapshot only (an old one may already be fixed). Muted
    rows are left out. A sign-in whose end time has passed counts as signed out. `harness` narrows the list."""
    if not isinstance(snapshot, dict) or snapshot.get('stale'):
        return []
    now = int(time.time() * 1000) if now_ms is None else now_ms
    out = []
    # Cleaned again here: a caller can hand in a snapshot that did not come through `load_snapshot`.
    for row in _health_rows(snapshot.get('health')):
        if row.get('muted'):
            continue
        if harness is not None and row.get('harness') != harness:
            continue
        ended = row.get('kind') == 'expiring' and _is_num(row.get('until')) and row['until'] <= now
        if ended:
            # The title was written before the end time ("... sign-in ends in 5 min").
            head = row['title'].split(' sign-in ends in ')[0]
            row = dict(row, kind='signedOut', title=head + ' sign-in has ended')
        out.append(row)
    out.sort(key=lambda row: 1 if row.get('kind') == 'expiring' else 0)  # what blocks work now comes first
    return out


def health_lines(snapshot, now_ms=None):
    """One line per thing to fix, the ones blocking work first."""
    rows = health_rows(snapshot, None, now_ms)
    return [('soon: ' if row.get('kind') == 'expiring' else 'fix: ') + row['title'] for row in rows]


def route_harness(entry):
    """Map a ladder entry to its snapshot harness name and optional sub-quota group."""
    kind, _, model = str(entry).strip().partition(':')
    if kind == 'agy':
        group = 'Claude and GPT' if model.lower().startswith(('claude', 'gpt')) else 'Gemini'
        return 'antigravity', group
    return kind, None


def resets_in(ms):
    """Format a millisecond countdown into a compact label (45m, 14h, 3d 4h)."""
    if not _is_num(ms) or ms <= 0:
        return '0m'
    mins = max(1, int(math.floor(ms / 60_000 + 0.5)))
    if mins < 60:
        return f'{mins}m'
    hours = int(math.floor(ms / 3_600_000 + 0.5))
    if hours < 48:
        return f'{hours}h'
    days, rem = divmod(hours, 24)
    return f'{days}d {rem}h' if rem else f'{days}d'


def _snapshot_settings(snapshot):
    if not isinstance(snapshot, dict):
        return DEFAULT_ROUTING
    if snapshot.get('settings') is not None:
        return parse_settings(snapshot['settings'])
    if snapshot.get('routing') is not None:
        return parse_settings(snapshot['routing'])
    return DEFAULT_ROUTING


def _effective_reset(reading, now_ms):
    resets_at = reading.get('resetsAt')
    if _is_num(resets_at) and resets_at > now_ms:
        return int(resets_at)
    return None


def _state_note(burn, burn_until, reserve, left, keep, now_ms):
    if burn and burn_until is not None and left is not None:
        return f'{_round_pct(left)}% left, resets in {resets_in(burn_until - now_ms)}: using up first'
    if reserve and left is not None and keep is not None:
        used = _round_pct(100 - left)
        return f'kept in reserve ({used}% used, keeps {_round_pct(keep)}%)'
    return ''


def _meter_only(reading):
    rid = reading.get('id')
    # MonoCode builds before 28 Dec 2026 wrote the first name.
    flagged = reading.get('clientOnly') is True or reading.get('clientSeatOnly') is True
    return flagged or (isinstance(rid, str) and rid.startswith('meter-'))


def route_state(entry, snapshot, now_ms=None, account=None):
    """Merge usable account readings for a route's harness into one routing state. `account` narrows it to one
    login's reading (its id in the snapshot, 'default' for the usual login)."""
    now = int(time.time() * 1000) if now_ms is None else now_ms
    harness, group = route_harness(entry)
    settings = _snapshot_settings(snapshot)
    reserve_cfg = settings['reserve'].get(harness)
    protected_keep = reserve_cfg['keep'] if reserve_cfg else None
    is_protected = protected_keep is not None

    unknown_result = {
        'burn': False,
        'reserve': False,
        'unknown': True,
        'pace': 1,
        'left': None,
        'protected': is_protected,
        'harness': harness,
        'plan': None,
        'id': None,
        'resetsAt': None,
        'note': '',
    }
    if not isinstance(snapshot, dict) or not _is_num(now):
        return unknown_result

    meters = snapshot.get('meters')
    raw_readings = meters.get(harness, []) if isinstance(meters, dict) else []
    if not isinstance(raw_readings, list):
        return unknown_result
    # A meter-only row (the client's seat, 'meter-codex-3') is never a login work here runs on: the script picks
    # that seat itself inside the client's folder, so its usage must not reorder Codex anywhere.
    readings = [r for r in raw_readings if isinstance(r, dict) and (group is None or r.get('id') == group)
                and not _meter_only(r)]
    if account is not None:
        readings = [r for r in readings if r.get('id') == account]
    if not readings:
        return unknown_result

    usable = []
    headroom_zero = []
    over_share = []
    for idx, r in enumerate(readings):
        st = meter_state(r, protected_keep, settings, now)
        if not st['unknown'] and st['reserve']:
            over_share.append((idx, r, st))
        if st['unknown'] or bool(r.get('blocked')):
            continue
        headroom = r.get('headroom')
        if headroom is None or (_is_num(headroom) and headroom > 0):
            usable.append((idx, r, st))
        elif _is_num(headroom) and headroom <= 0:
            headroom_zero.append((idx, r, st))

    if over_share:
        # Protected plan: judged by its most-used reading, blocked or not. One bar over the share holds it back.
        _, worst_r, worst_st = min(over_share, key=lambda item: (item[2]['left'], item[0]))
        return {
            'burn': False,
            'reserve': True,
            'unknown': False,
            'pace': worst_st['pace'],
            'left': worst_st['left'],
            'protected': is_protected,
            'harness': harness,
            'plan': worst_r.get('plan'),
            'id': worst_r.get('id'),
            'resetsAt': _effective_reset(worst_r, now),
            'note': _state_note(False, None, True, worst_st['left'], protected_keep, now),
        }

    if not usable:
        if headroom_zero:
            _, best_r, best_st = max(headroom_zero, key=lambda item: (item[2]['pace'], item[2]['left'] or 0, -item[0]))
            reserve = all(st['reserve'] for _, _, st in headroom_zero)
            left = max(st['left'] for _, _, st in headroom_zero)
            return {
                'burn': False,
                'reserve': reserve,
                'unknown': False,
                'pace': 0.5,
                'left': left,
                'protected': is_protected,
                'harness': harness,
                'plan': best_r.get('plan'),
                'id': best_r.get('id'),
                'resetsAt': _effective_reset(best_r, now),
                'note': _state_note(False, None, reserve, best_st['left'], protected_keep, now),
            }
        return unknown_result

    burning = [item for item in usable if item[2]['burn']]
    burn = bool(burning)
    pace = max(st['pace'] for _, _, st in usable)
    left = max(st['left'] for _, _, st in usable)
    reserve = all(st['reserve'] for _, _, st in usable)

    if burning:
        _, chosen_r, chosen_st = min(burning, key=lambda item: (item[2]['burnUntil'], item[0]))
        burn_until = chosen_st['burnUntil']
    else:
        _, chosen_r, chosen_st = max(usable, key=lambda item: (item[2]['pace'], item[2]['left'] or 0, -item[0]))
        burn_until = None

    out = {
        'burn': burn,
        'reserve': reserve,
        'unknown': False,
        'pace': pace,
        'left': left,
        'protected': is_protected,
        'harness': harness,
        'plan': chosen_r.get('plan'),
        'id': chosen_r.get('id'),
        'resetsAt': _effective_reset(chosen_r, now),
        'note': _state_note(burn, burn_until, reserve, chosen_st['left'], protected_keep, now),
    }
    if burn:
        out['burnUntil'] = burn_until
    return out


def order_pool(pool, counts, snapshot, now_ms, meter_of, model_weights=None, state_of=None):
    """Order a builder pool so burning plans run first, reserves hold back, and active routes balance by pace.
    `state_of(route, snapshot, now)` replaces route_state when the caller knows which login a route runs on."""
    now = int(time.time() * 1000) if now_ms is None else now_ms
    tally = counts if isinstance(counts, dict) else {}
    overrides = model_weights if isinstance(model_weights, dict) else {}

    ranked = []
    spare = []
    held = []
    notes = {}

    for idx, item in enumerate(pool or []):
        if not isinstance(item, dict):
            continue
        route = str(item.get('route', '')).strip()
        if not route:
            continue
        if route in overrides and _is_num(overrides[route]):
            weight = float(overrides[route])
        elif _is_num(item.get('weight')):
            weight = float(item['weight'])
        else:
            weight = 1.0

        if weight <= 0:
            spare.append(route)
            continue

        st = (state_of or route_state)(route, snapshot, now)
        if st['note']:
            notes[route] = st['note']

        if st['reserve']:
            held.append((route, st['note']))
            continue

        used_count = tally.get(meter_of(route), 0)
        if not _is_num(used_count):
            used_count = 0

        if st['burn']:
            key = (0, st['burnUntil'], -weight, idx)
        else:
            tier = 2 if (st['protected'] and st['unknown']) else 1
            # Builds per weight, as before; pace stretches the weight. Equal scores (e.g. nothing built yet) go
            # to the plan furthest behind pace, then listed order, so with no readings this is the old order.
            score = used_count / (weight * st['pace'])
            key = (tier, score, -st['pace'], idx)
        ranked.append((key, route))

    ranked.sort(key=lambda pair: pair[0])
    return {
        'live': [route for _, route in ranked],
        'spare': spare,
        'held': held,
        'notes': notes,
    }


def _reading_head(harness, reading):
    parts = [harness]
    plan = reading.get('plan')
    if isinstance(plan, str) and plan.strip():
        parts.append(plan.strip())
    tag = reading.get('label') or reading.get('id')
    if isinstance(tag, str) and tag.strip() and tag.strip() != harness:
        parts.append(f'({tag.strip()})')
    return ' '.join(parts)


def _reading_line(harness, reading, st, keep, now_ms):
    head = _reading_head(harness, reading)
    if st['unknown']:
        return f'{head}: usage unknown'
    if st['burn']:
        note = _state_note(True, st['burnUntil'], False, st['left'], keep, now_ms)
        return f'{head}: {note}'
    if st['reserve']:
        used = _round_pct(100 - st['left'])
        return f'{head}: {used}% used, keeps {_round_pct(keep)}%: in reserve'
    resets_at = _effective_reset(reading, now_ms)
    left_pct = _round_pct(st['left'])
    detail = f'{left_pct}% left'
    if resets_at is not None:
        detail += f', resets in {resets_in(resets_at - now_ms)}'
    if bool(reading.get('blocked')):
        detail += ': blocked'
    elif _is_num(reading.get('headroom')) and reading['headroom'] <= 0:
        detail += ': headroom 0'
    return f'{head}: {detail}'


def summary(snapshot, now_ms=None):
    """Format one human-readable line per harness reading, sorted with burning quotas first."""
    if not isinstance(snapshot, dict):
        return []
    now = int(time.time() * 1000) if now_ms is None else now_ms
    settings = _snapshot_settings(snapshot)
    meters = snapshot.get('meters')
    if not isinstance(meters, dict):
        return []

    rows = []
    idx = 0
    for harness, readings in meters.items():
        if not isinstance(harness, str) or not isinstance(readings, list):
            continue
        reserve_cfg = settings['reserve'].get(harness)
        keep = reserve_cfg['keep'] if reserve_cfg else None
        for reading in readings:
            if not isinstance(reading, dict):
                continue
            st = meter_state(reading, keep, settings, now)
            line = _reading_line(harness, reading, st, keep, now)
            rows.append(((0 if st['burn'] else 1, st.get('burnUntil', 0), idx), line))
            idx += 1

    rows.sort(key=lambda pair: pair[0])
    return [line for _, line in rows]


def claude_burn(snapshot, now_ms=None, account=None):
    """Return Claude's burn notice when a Claude plan is near reset with room left, else ''. With `account`
    (the reading id of one login), only that login counts: a session must not be told to spend its own
    allowance because the other login is about to reset."""
    st = route_state('claude', snapshot, now_ms, account)
    return st['note'] if st['burn'] else ''


def _snapshot_states(snapshot, now_ms):
    if not isinstance(snapshot, dict):
        return {'fresh': False, 'savedAt': None, 'settings': _default_settings(), 'states': {}, 'summary': []}
    states = {}
    meters = snapshot.get('meters')
    if isinstance(meters, dict):
        for harness in meters:
            if harness == 'antigravity':
                states['agy:gemini'] = route_state('agy:gemini', snapshot, now_ms)
                states['agy:claude'] = route_state('agy:claude', snapshot, now_ms)
            else:
                states[harness] = route_state(harness, snapshot, now_ms)
    return {
        'fresh': True,
        'savedAt': snapshot.get('savedAt'),
        'settings': _snapshot_settings(snapshot),
        'states': states,
        'summary': summary(snapshot, now_ms),
    }


def main(argv=None):
    """Print usage summary lines or JSON states for the current MonoCode snapshot."""
    parser = argparse.ArgumentParser(description='Inspect MonoCode quota-aware route policy.')
    parser.add_argument('--json', action='store_true', help='print snapshot states as JSON')
    args = parser.parse_args(argv)

    now_ms = int(time.time() * 1000)
    snap = load_snapshot(now_ms=now_ms)
    if args.json:
        print(json.dumps(_snapshot_states(snap, now_ms), indent=2))
        return 0
    lines = summary(snap, now_ms)
    print('\n'.join(lines) if lines else 'no fresh usage snapshot')
    return 0


if __name__ == '__main__':
    sys.exit(main())
