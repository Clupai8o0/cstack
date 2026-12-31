#!/usr/bin/env python3
"""What DeepSeek (the dsh CLI on the paid API) costs: spend report, peak-hour clock, balance check.

Usage:
  dsh_cost.py report [--days 30] [--by day|week|month] [--json]
  dsh_cost.py balance [--json]
  dsh_cost.py peak [--json]
  dsh_cost.py check [--warn 5] [--stop 0.5] [--json]    exit 0 fine, 1 low, 2 very low, 3 unknown

Importable: is_peak, peak_change, call_cost, balance.
"""
import argparse
import calendar
import json
import os
import subprocess
import re
import sys
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

SESSIONS_DIR = Path.home() / ".dsh" / "sessions"
CACHE_PATH = Path.home() / ".cache" / "dsh-cost" / "balance.json"
BALANCE_URL = "https://api.deepseek.com/user/balance"
SECRETS_FILE = Path.home() / ".secrets.env"  # Linux home-lab machines keep keys here (see second_opinion.stored_key)
FETCH_DEADLINE = 15  # seconds for the whole balance request, DNS included
STALE_CAP = 3600     # a cached balance older than this is not used when a fetch fails

# USD per 1M tokens at PEAK rates; off-peak is exactly half. From api-docs.deepseek.com, 11 Nov 2026.
PRICES = {
    "deepseek-flash": {"hit": 0.006, "miss": 0.30, "out": 1.20},
    "deepseek-v4-pro": {"hit": 0.044, "miss": 1.32, "out": 3.96},
}
ALIASES = {
    "deepseek-v4-flash": "deepseek-flash",
    "deepseek-v4-flash-vision-exp": "deepseek-flash",
}
DEFAULT_MODEL = "deepseek-v4-pro"  # unknown models are priced as this

# Peak = Mon-Fri, UTC, [01:00,04:00) and [06:00,10:00). Chinese public holidays are off-peak too; ignored here.
PEAK_WINDOWS = ((1, 4), (6, 10))
UTC = timezone.utc


def _utc(dt=None):
    if dt is None:
        return datetime.now(UTC)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def is_peak(dt=None):
    """True when dt (aware UTC, default now) is in peak pricing hours."""
    dt = _utc(dt)
    if dt.weekday() >= 5:
        return False
    return any(a <= dt.hour < b for a, b in PEAK_WINDOWS)


def peak_change(dt=None):
    """The next moment the peak/off-peak state flips, UTC aware."""
    dt = _utc(dt)
    state = is_peak(dt)
    day = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    for i in range(10):
        for hour in (1, 4, 6, 10):
            t = day + timedelta(days=i, hours=hour)
            if t > dt and is_peak(t) != state:
                return t
    return dt + timedelta(days=7)


def _price_for(model):
    name = ALIASES.get(model, model)
    if name in PRICES:
        return PRICES[name], True
    return PRICES[DEFAULT_MODEL], False


def call_cost(model, miss, hit, out, dt=None):
    """USD cost of one call; half price off-peak."""
    p, _ = _price_for(model)
    cost = (miss * p["miss"] + hit * p["hit"] + out * p["out"]) / 1e6
    return cost if is_peak(dt) else cost / 2


# ---- balance ----

def _read_cache():
    try:
        d = json.loads(Path(CACHE_PATH).read_text())
        return float(d["t"]), float(d["usd"])
    except Exception:
        return None


def _api_key():
    key = os.environ.get("DEEPSEEK_API_KEY")
    if key:
        return key.strip()
    if sys.platform.startswith("linux"):
        # plain-text read of the DEEPSEEK_API_KEY line, never sourced (same rules as second_opinion.stored_key)
        try:
            lines = Path(SECRETS_FILE).read_text().splitlines()
        except OSError:
            return None
        for line in lines:
            m = re.match(r"\s*(?:export\s+)?DEEPSEEK_API_KEY=(.*)$", line)
            if not m:
                continue
            v = m.group(1).strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            return None if (not v or any(c in v for c in "$`\\ ")) else v
        return None
    try:
        r = subprocess.run(["security", "find-generic-password", "-s", "deepseek-api", "-w"],
                           capture_output=True, text=True, timeout=10)
        if r.returncode == 0:
            return r.stdout.strip() or None
    except Exception:
        pass
    return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib copies the Authorization header to any redirect target; the balance endpoint never redirects."""

    def redirect_request(self, *args, **kwargs):
        return None


def _fetch_balance():
    key = _api_key()
    if not key:
        return None
    req = urllib.request.Request(BALANCE_URL, headers={"Authorization": "Bearer " + key})
    box = {}

    def get():
        try:
            with urllib.request.build_opener(_NoRedirect).open(req, timeout=10) as resp:
                box["data"] = json.loads(resp.read().decode())
        except Exception as e:  # noqa: BLE001
            box["err"] = e

    th = threading.Thread(target=get, daemon=True)  # overall deadline: urllib's timeout is per socket op, not DNS
    th.start()
    th.join(FETCH_DEADLINE)
    if "data" not in box:
        raise box.get("err") or TimeoutError("balance request took over %ss" % FETCH_DEADLINE)
    data = box["data"]
    rows = data.get("balance_infos") or []
    row = next((r for r in rows if r.get("currency") == "USD"), rows[0] if rows else None)
    if row is None:
        return None
    return float(row["total_balance"])


def balance(max_age=600, fallback_age=STALE_CAP):
    """Account balance in USD, cached for max_age seconds. None when unknown. Never raises.
    When a fetch fails, a cached value is used only if younger than fallback_age (0 = never), so an old low
    figure cannot block runs after a top-up."""
    cached = _read_cache()
    age = time.time() - cached[0] if cached else None
    fallback = cached[1] if cached and age < fallback_age else None
    try:
        if cached and age < max_age:
            return cached[1]
        usd = _fetch_balance()
        if usd is None:
            return fallback
        try:
            path = Path(CACHE_PATH)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name("%s.%d.tmp" % (path.name, os.getpid()))
            tmp.write_text(json.dumps({"t": time.time(), "usd": usd}))
            os.replace(tmp, path)  # atomic: parallel runs never see a half-written file
        except Exception:
            pass
        return usd
    except Exception:
        return fallback


# ---- report ----

def _usage_of(data):
    msg = data.get("message") or {}
    return msg.get("usage") or data.get("usage") or {}


def _model_of(data):
    msg = data.get("message") or {}
    model = (msg.get("source") or {}).get("model") or msg.get("model") or data.get("model")
    if isinstance(model, dict):
        model = model.get("id")
    return model or DEFAULT_MODEL


# Log lines that each stand for one paid request. Shortening a long chat is a request too, logged as a summary.
BILLED_LINES = ("assistant/message", "compaction/summary")


def _read_calls(path):
    try:
        r = subprocess.run(["zstd", "-dc", str(path)], capture_output=True)
    except Exception:
        return []
    if r.returncode != 0:
        return []
    seen = set()
    calls = []
    # only "\n" ends a line: splitlines() would also cut a text holding a raw U+2028 in half
    for line in r.stdout.decode("utf-8", "replace").split("\n"):
        try:
            call = _call_of(json.loads(line), seen)
        except Exception:  # one odd line must not lose the whole report
            continue
        if call:
            calls.append(call)
    return calls


def _call_of(obj, seen):
    """The paid request one log line stands for, or None. Raises on a line with odd values."""
    if not isinstance(obj, dict) or obj.get("type") not in BILLED_LINES:
        return None
    data = obj.get("data") or {}
    # a summary has no turn or step, only its own id
    key = ((obj["type"], data.get("compactionId")) if obj["type"] == "compaction/summary"
           else (data.get("turn"), data.get("step")))
    if key in seen:
        return None
    seen.add(key)
    u = _usage_of(data)
    if not u:
        return None
    return {
        "id": (obj["time"], key), "t": datetime.fromtimestamp(obj["time"] / 1000, UTC), "model": str(_model_of(data)),
        "miss": int(u.get("inputTokens") or 0), "hit": int(u.get("cacheReadTokens") or 0),
        "out": int(u.get("outputTokens") or 0), "reason": int(u.get("reasoningTokens") or 0),
    }


def collect(days):
    """All calls in the last `days` days, from SESSIONS_DIR."""
    start = datetime.now(UTC) - timedelta(days=days)
    out = {}  # a forked chat's log starts with a copy of its parent's lines, which must count once
    for path in Path(SESSIONS_DIR).glob("*/*/session.v3.jsonl.zstd"):
        try:
            if path.stat().st_mtime < start.timestamp():
                continue
        except OSError:
            continue
        for c in _read_calls(path):
            if c["t"] >= start:
                out.setdefault((c["id"], c["miss"], c["hit"], c["out"]), c)
    return list(out.values())


def _period(t, by):
    if by == "day":
        return t.strftime("%Y-%m-%d")
    if by == "week":
        d = t.date() - timedelta(days=t.weekday())
        return d.strftime("%Y-%m-%d")
    return t.strftime("%Y-%m")


def aggregate(calls, by="month"):
    rows = {}
    unpriced = 0
    for c in calls:
        if not _price_for(c["model"])[1]:
            unpriced += 1
        cost = call_cost(c["model"], c["miss"], c["hit"], c["out"], c["t"])
        r = rows.setdefault(_period(c["t"], by), {
            "calls": 0, "miss": 0, "hit": 0, "out": 0, "reason": 0, "cost": 0.0, "peak_cost": 0.0})
        r["calls"] += 1
        for k in ("miss", "hit", "out", "reason"):
            r[k] += c[k]
        r["cost"] += cost
        if is_peak(c["t"]):
            r["peak_cost"] += cost
    return rows, unpriced


def _finish(r):
    r = dict(r)
    r["peak_share"] = r["peak_cost"] / r["cost"] if r["cost"] else 0.0
    r["reasoning_share"] = r["reason"] / r["out"] if r["out"] else 0.0
    return r


def monthly_pace(calls, now=None):
    now = now or datetime.now(UTC)
    so_far = sum(call_cost(c["model"], c["miss"], c["hit"], c["out"], c["t"])
                 for c in calls if c["t"].year == now.year and c["t"].month == now.month)
    elapsed = now.day - 1 + (now.hour * 60 + now.minute) / 1440 or 1 / 1440
    dim = calendar.monthrange(now.year, now.month)[1]
    return so_far, so_far / elapsed * dim


def cmd_report(args):
    calls = collect(args.days)
    rows, unpriced = aggregate(calls, args.by)
    total = _finish({k: sum(r[k] for r in rows.values()) for k in
                     ("calls", "miss", "hit", "out", "reason", "cost", "peak_cost")})
    now = datetime.now(UTC)
    month_calls = calls if args.days > now.day else collect(now.day + 1)  # pace needs the whole month so far
    so_far, pace = monthly_pace(month_calls, now)
    if args.json:
        print(json.dumps({"by": args.by, "days": args.days,
                          "periods": {k: _finish(v) for k, v in sorted(rows.items())},
                          "total": total, "unpriced_calls": unpriced,
                          "month_so_far": so_far, "month_pace": pace}))
        return 0
    m = lambda n: "%.1f" % (n / 1e6)
    print("%-11s %6s %7s %7s %7s %9s %6s %7s" % (args.by, "calls", "miss M", "hit M", "out M", "cost $", "peak%", "reason%"))
    for k, v in sorted(rows.items()):
        f = _finish(v)
        print("%-11s %6d %7s %7s %7s %9.2f %5.0f%% %6.0f%%" % (
            k, f["calls"], m(f["miss"]), m(f["hit"]), m(f["out"]), f["cost"],
            f["peak_share"] * 100, f["reasoning_share"] * 100))
    print("%-11s %6d %7s %7s %7s %9.2f %5.0f%% %6.0f%%" % (
        "total", total["calls"], m(total["miss"]), m(total["hit"]), m(total["out"]), total["cost"],
        total["peak_share"] * 100, total["reasoning_share"] * 100))
    print("This month: $%.2f so far, pace about $%.2f for the month." % (so_far, pace))
    if unpriced:
        print("Note: %d calls on unknown models were priced as %s." % (unpriced, DEFAULT_MODEL))
    return 0


# ---- peak / balance / check ----

def _local_label(dt):
    loc = dt.astimezone()
    label = loc.strftime("%H:%M")
    if loc.date() != datetime.now().astimezone().date():
        label = loc.strftime("%a ") + label
    return label


def peak_state():
    now = datetime.now(UTC)
    nxt = peak_change(now)
    return is_peak(now), nxt


def peak_text():
    peak, nxt = peak_state()
    if peak:
        return "peak (2x price) until %s local" % _local_label(nxt)
    return "off-peak until %s local" % _local_label(nxt)


def cmd_peak(args):
    peak, nxt = peak_state()
    if args.json:
        print(json.dumps({"peak": peak, "until": nxt.isoformat()}))
    else:
        print(peak_text())
    return 0


def cmd_balance(args):
    usd = balance(max_age=0, fallback_age=0)  # fresh or nothing: never print a cached figure as current
    if args.json:
        print(json.dumps({"usd": usd}))
    elif usd is not None:
        print("DeepSeek balance: $%.2f" % usd)
    return 0 if usd is not None else 1


def cmd_check(args):
    usd = balance()
    peak, nxt = peak_state()
    if usd is None:
        code, word, desc = 3, "unknown", "balance unknown"
    elif usd < args.stop:
        code, word, desc = 2, "stop", "balance $%.2f (very low, stop, top up now)" % usd
    elif usd < args.warn:
        code, word, desc = 1, "warn", "balance $%.2f (low, top up soon)" % usd
    else:
        code, word, desc = 0, "ok", "balance $%.2f" % usd
    price = ("peak price (2x) until %s" if peak else "off-peak until %s") % _local_label(nxt)
    if args.json:
        print(json.dumps({"status": word, "exit": code, "usd": usd, "peak": peak, "until": nxt.isoformat()}))
    else:
        print("DeepSeek: %s; %s" % (desc, price))
    return code


def main(argv=None):
    ap = argparse.ArgumentParser(description="DeepSeek cost, peak hours and balance")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("report")
    p.add_argument("--days", type=int, default=30)
    p.add_argument("--by", choices=["day", "week", "month"], default="month")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser("balance")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_balance)
    p = sub.add_parser("peak")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_peak)
    p = sub.add_parser("check")
    p.add_argument("--warn", type=float, default=5)
    p.add_argument("--stop", type=float, default=0.5)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_check)
    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
