#!/usr/bin/env python3
"""Ask a non-Claude model, falling back down a ladder when one is out of quota or fails.

Usage:
  second_opinion.py PROMPT_FILE [--cwd DIR] [--network] [--confidential] [--write] [--ladder NAME,NAME,...] [--timeout SECS]
                    [--review [--base BASE]] [--codex-effort low|medium|high|xhigh]

  --review        code review of the git diff in --cwd: the uncommitted changes (plus BASE...HEAD with --base) go
                  into the prompt with a brief that keeps the reviewer on it, and PROMPT_FILE adds what to focus
                  on ('-' or an empty file for none). Much cheaper than letting a reviewer explore the repo.
  --codex-effort  reasoning effort for codex without --write (default medium). Read-only codex runs are lean: no
                  user config (plugins, MCP servers, hooks), only auth and the model from ~/.codex/config.toml.

Prints the model's final answer on stdout. Prints one JSON line on stderr per attempt:
{"provider":..., "model":..., "ok":..., "secs":..., "usage":..., "quota":..., "error":...}

Ladder entries (default order is LADDER below, from the 22 Sep 2026 app bake-off):
  codex                         Codex CLI, your ChatGPT plan
  codex:<model>                 same, with a set model (codex:gpt-6.1-sol = coding on the Codex plan)
  agy:<model>                   Google Antigravity CLI, e.g. agy:gemini-4-carbon-high or agy:claude-opus-5-5-high
                                (suffix = thinking level; `agy models` lists them). A route listed in paused-routes.json
                                is skipped; set SECOND_OPINION_UNPAUSE=1 for one run the owner asked for
  vertex:<model>                Gemini on Vertex AI, billed to Acme's GCP credits (project your-gcp-project,
                                gcloud login you@example.com), e.g. vertex:gemini-4-neon. Acme folders only.
                                One API call, no tools and no file access: use it with --review (the diff and new
                                files go in the prompt). Never --write.
  dsh:<model>                   DeepSeek's own CLI on the direct API (own key), e.g. dsh:deepseek-flash, dsh:deepseek-v4-pro
                                paid per token: balance checked first (skip below $0.50), --dsh-effort sets thinking
  kimi:<model>                  Kimi Code CLI on the Moonshot platform API (own key, keychain kimi-api), e.g. kimi:kimi-k3
  grok:<model>                  Grok Build CLI on your Grok plan (grok login), e.g. grok:grok-4.7, grok:grok-4.7-build-fast
  muse:<model>                  Meta's Muse Code CLI on the Muse plan (muse login), e.g. muse:muse-wonder-full-1.0; always
                                run with contributor mode off, so Meta does not train on the code (27 Oct 2026)
  cursor:<model>                Cursor Agent CLI on your Cursor plan (cursor-agent login), e.g. cursor:composer-2.5, cursor:auto;
                                Mac only, personal folders and the vault. Runs with a throwaway home, not ~/.cursor
  pool:<name>                   a builder pool from claude-shared/route-balance.json (frontend, backend, bulk): its
                                routes least-used first, reserves (Cursor) last. --usage shows the counts and order
  opencode:<provider/model>     OpenCode on OpenRouter, e.g. opencode:openrouter/z-ai/glm-5.4: any open model (GLM, Qwen,
                                MiniMax, DeepSeek, Kimi, Mistral ...) plus Grok, to build (--write) or review (owner, 4 Dec
                                2026). DeepSeek and Kimi go through dsh and kimi first; OpenCode Go was dropped 22 Sep 2026

Safety (agy, dsh, kimi, grok, cursor, opencode run inside a macOS sandbox-exec profile; codex and muse use their own sandbox):
  reads           the sandbox denies reading $HOME, /Users, /Volumes and the world temp dirs, then re-allows only
                  the repo under review (plus its git top and common dir), this run's private scratch dir, the CLI's
                  own state dir, and the shared agent layer read-only ($CLUPAI_HOME, the skills/commands dirs). So a
                  reviewer cannot read your keys, ssh, keychain files, auto-memory, other projects or the rest of the
                  vault. It also blocks the keychain/pasteboard/open/launchctl binaries, Apple events, and the unix
                  sockets for ssh-agent, the terminal and docker — the side channels a file-read wall alone leaves open.
  env             the child gets a PATH with no $HOME entries and ONLY its own route's API key; every other secret
                  (other routes' keys, the Claude messaging token, ssh/kitty/atuin vars) is stripped, and
                  GIT_CONFIG_GLOBAL=/dev/null so git never reads ~/.gitconfig.
  writes          --write lets the model edit files inside --cwd only (use a disposable worktree). Without it no route
                  may write to your files: writes are denied under $HOME and --cwd, leaving only the state dir and
                  scratch. dsh, kimi, grok and agy run their tools without asking (dsh is forced danger-full-access
                  because its own per-command sandbox-exec cannot nest in ours), so this sandbox is their sole guard.
  codex           runs read-only (or in an empty temp dir when --network is set, with /tmp excluded); it is NOT wrapped
                  in the read sandbox above, as it is the main route on confidential folders and must not break.
  muse            also NOT wrapped (it needs the keychain): its tools are rooted at --cwd, and without --write its edit
                  tools and shell are off; without --network its web tools are off and its shell network restricted.
  policy          read from model-policy.json by --cwd: confidential = codex + agy, open = + dsh, kimi, opencode,
                  vault = codex, grok, agy, cursor; personal = + grok (Grok Build on a consumer plan), cursor. Override with --policy or --confidential.
"""
import argparse, base64, functools, glob, json, os, platform, re, shutil, signal, socket, stat, struct, subprocess, sys, tempfile, threading, time
CLUPAI_HOME = os.path.expanduser(os.environ.get('CLUPAI_HOME') or (
    '~/clupai' if os.path.isdir(os.path.expanduser('~/clupai'))
    else os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))  # where this repo is installed

CODEX_EFFORT = 'medium'
DSH_EFFORT = ''          # '' = dsh's default (high); --dsh-effort off|low|high|max
DSH_WARN, DSH_STOP = 5.0, 0.5  # USD: warn below, skip the dsh route below (prepaid API balance)


def dsh_gate():
    """Balance and peak-hour check before a paid DeepSeek run. Returns an error string to skip the route, or ''.
    Never blocks a run when the check itself fails (no key, offline, dsh_cost.py missing)."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import dsh_cost
        usd = dsh_cost.balance(max_age=600)
        peak = dsh_cost.is_peak()
        flip = dsh_cost._local_label(dsh_cost.peak_change())  # adds the weekday when it is not today
    except Exception as e:  # noqa: BLE001 - a cost note must never break a run
        print(json.dumps({'dsh_cost': f'check skipped: {str(e)[:120]}'}), file=sys.stderr)
        return ''
    note = {'dsh_balance_usd': usd, 'dsh_peak': peak,
            'dsh_note': f'peak price (2x) until {flip}' if peak else f'off-peak until {flip}'}
    if usd is not None and usd < DSH_STOP:
        return f'DeepSeek balance ${usd:.2f} is below ${DSH_STOP:.2f}: top up at platform.deepseek.com'
    if usd is not None and usd < DSH_WARN:
        note['dsh_warning'] = f'DeepSeek balance ${usd:.2f} is low, top up soon'
    print(json.dumps(note), file=sys.stderr)
    return ''

REVIEW_BRIEF = '''You are reviewing a code change. The diff is below. Report only real defects: bugs, security holes,
data loss, race conditions, broken error handling, and behaviour that contradicts the stated intent. No style notes,
no praise, no summary of the change. Read other files only to confirm or rule out a suspected defect, and keep it
to the files the diff touches or calls. For each finding give: file:line, what goes wrong (concrete input or
state -> wrong result), severity (high/medium/low), and the fix in one line. If you find nothing, say "No defects found."
This run is headless: nobody can change your effort level or answer a question, so never stop to ask. Do the review now.
'''
EFFORT_ONLY = re.compile(r'\A\s*(?:Effort: [^\n]*\n?\s*)?\Z')   # an answer that is nothing but the effort-gate line
MAX_DIFF = 80000
SECRET_RX = re.compile(
    r'-----BEGIN (?:[A-Z0-9-]+ )*PRIVATE KEY(?: BLOCK)?-----|'
    r'\b(?:sk-(?:ant|live|proj|or|svcacct)-[\w-]{20,}|sk-[A-Za-z0-9]{20,}|sk-(?=[\w-]*\d)[\w-]{32,}|xai-[A-Za-z0-9_-]{20,}|'
    r'(?:AKIA|ASIA)[A-Z0-9]{16}\b|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|'
    r'AIza[\w-]{35}|(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{20,}|(?:glpat-|xox[baprs]-|xapp-)[\w-]{20,}|'
    r'npm_[A-Za-z0-9]{36}|hf_[A-Za-z0-9]{30,}|pypi-[\w-]{40,}|whsec_[A-Za-z0-9+/=]{24,}|'
    r'SG\.[\w-]{16,}\.[\w-]{16,}|ya29\.[\w-]{20,}|hooks\.slack\.com/services/[A-Za-z0-9/]{20,}|'
    r'eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,})|'
    # A name that ends in token, secret, password or key (csrf_token, GITHUB_TOKEN, client_secret), then a value.
    # No leading \w*: on a long run of letters that backtracks once per start position.
    r'(?i:\bBearer\s+|(?:api[_-]?key|access[_-]?key|secret(?:[_-]?key)?|token|passw(?:or)?d)\b["\x27]?\s*[:=]\s*["\x27]?)'
    # The value must look random: not an ALL_CAPS or snake_case name, 3+ digits, 3+ letters, 20+ characters,
    # and not followed by something that makes it a call, a property or a variable.
    r'(?![A-Z][A-Z0-9]*_[A-Z0-9_]*(?![A-Za-z0-9_+/=-]))'
    r'(?![a-z][a-z0-9]*(?:_[a-z0-9]+){2,}(?![A-Za-z0-9_+/=-]))'
    r'(?!/)(?=(?:[A-Za-z_+/=-]*[0-9]){3})(?=(?:[0-9_+/=-]*[A-Za-z]){3})'
    r'[A-Za-z0-9_+/=-]{20,}(?![A-Za-z0-9_+/=.{\$(-])')


def secret_scan(text, source='prompt'):
    """Return only file:line, using old line numbers for deletions in a unified diff."""
    hit = SECRET_RX.search(text or '')
    if not hit:
        return None
    old_path = new_path = old = new = None
    lines = text[:hit.start()].split('\n')
    for line in lines[:-1]:
        if line.startswith('diff --git '):
            old_path = new_path = old = new = None
        elif old is None and line.startswith(('--- a/', '--- "a/')):
            old_path = line[7:-1] if line[4] == '"' else line[6:].rstrip('\t')
        elif old is None and line.startswith(('+++ b/', '+++ "b/')):
            new_path = line[7:-1] if line[4] == '"' else line[6:].rstrip('\t')
        elif line.startswith('@@ '):
            hunk = re.match(r'@@ -(\d+)(?:,\d+)? \+(\d+)', line)
            if hunk:
                old, new = map(int, hunk.groups())
        elif old is not None:
            old += line.startswith((' ', '-'))
            new += line.startswith((' ', '+'))
    path, number = source, len(lines)
    if old is not None and (old_path or new_path):
        path, number = (old_path, old) if lines[-1].startswith('-') else (new_path, new)
    if not path or SECRET_RX.search(str(path)):
        path = 'prompt'
    return f'{path}:{number}'

LADDER = ['codex', 'dsh:deepseek-flash', 'kimi:kimi-k3']  # app bake-off, 22 Sep 2026; agy Gemini paused 14 Nov 2026
# Routes switched off by the owner, by prefix ("agy:gemini" pauses every agy:gemini-* model). One file, also read by
# hooks/multimodel.py, so lifting a pause is one edit. SECOND_OPINION_UNPAUSE=1 skips it for one run.
PAUSE_FILE = os.path.join(CLUPAI_HOME, 'paused-routes.json')
# Gemini on Vertex, paid from the client's GCP credits: Acme folders only (see client_folder).
VERTEX_PROJECT = os.environ.get('VERTEX_PROJECT', 'your-gcp-project')
VERTEX_ACCOUNT = os.environ.get('VERTEX_ACCOUNT', 'you@example.com')
VERTEX_LOCATION = os.environ.get('VERTEX_LOCATION', 'global')
VERTEX_PRICE = {'gemini-4-argon': (4.0, 20.0)}  # USD per M tokens in / out (list price, 14 Oct 2026 bake-off)
# gemini-4-neon has no known list price yet (8 Dec 2026): its runs print no cost rather than a guess.
MAX_INLINE = 60000  # characters of new untracked files a no-tools reviewer (vertex) gets inline
MAX_NEW = 50        # new untracked files a review names and checks for keys; past this the review is not stamped


# Builder pools (owner, 5 Dec 2026: use every model about equally; Cursor is kept for the Grok bot).
# `--ladder pool:frontend` expands to that pool's routes, least-used first. See route-balance.json.
BALANCE_FILE = os.path.join(CLUPAI_HOME, 'route-balance.json')
USAGE_LOG = os.path.expanduser('~/.local/state/claude-multimodel/route-usage.jsonl')
IN_FLIGHT = 3600  # seconds a started, unfinished build keeps counting
# Usage-aware order (owner, 22 Dec 2026): a plan about to reset with room left goes first until it is used up, a
# route's weight follows its plan's pace, and Cursor is held back once it has used its share (the owner's Grok
# access depends on Cursor usage). Readings come from the MonoCode app's snapshot; with no fresh snapshot (app
# closed, home lab) the pools fall back to counts and weights. Missing module: the old order, nothing else breaks.
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import route_policy
except Exception:  # noqa: BLE001
    route_policy = None


def meter(entry):
    """The quota an entry draws on: its CLI, except agy, whose Claude models have their own quota."""
    kind, _, model = entry.partition(':')
    if kind == 'agy':
        # Claude and GPT-OSS share one Antigravity quota, apart from Gemini's (same split as route_policy)
        return 'agy-claude' if model.lower().startswith(('claude', 'gpt')) else 'agy-gemini'
    return kind


def load_balance():
    try:
        cfg = json.load(open(BALANCE_FILE))
    except (OSError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def recent_use(days, builds_only=True):
    """Successful runs per meter over the last `days` days; by default only builds (--write runs), since the pools
    balance builders and Codex reviews every change anyway. A missing or broken log counts nothing."""
    now = time.time()
    cutoff, done, started, failed = now - days * 86400, {}, {}, set()
    try:
        with open(USAGE_LOG) as f:
            for line in f:
                try:
                    row = json.loads(line)
                    ts = float(row.get('ts', 0))
                    if ts < cutoff or not (row.get('write') or not builds_only):
                        continue
                    key = row.get('id') or line  # rows without an id are finished runs
                    if row.get('state') == 'start':
                        started[key] = (ts, str(row['route']))
                    elif row.get('state') == 'fail':
                        failed.add(key)
                    else:
                        done[key] = str(row['route'])
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    except OSError:
        pass
    # A build still running (started within the hour, not finished or failed) counts too, so parallel jobs spread
    # out. Two jobs starting in the same few milliseconds can still pick the same builder; that is accepted.
    routes = list(done.values()) + [r for k, (ts, r) in started.items() if k not in done and k not in failed and now - ts < IN_FLIGHT]
    counts = {}
    for r in routes:
        counts[meter(r)] = counts.get(meter(r), 0) + 1
    return counts


def sign_in_notes(ladder, snapshot):
    """Titles of the signed-out logins MonoCode reports for the harnesses this ladder uses; never raises."""
    try:
        if route_policy is None:
            return []
        notes = []
        for entry in ladder:
            harness = route_policy.route_harness(entry)[0]
            for row in route_policy.health_rows(snapshot, harness):
                if row.get('kind') == 'signedOut' and row['title'] not in notes:
                    notes.append(row['title'])
        return notes
    except Exception:  # noqa: BLE001 - a reminder must never stop a run
        return []


def usage_snapshot():
    """MonoCode's usage snapshot, or None when there is no fresh one. SECOND_OPINION_NO_USAGE=1 skips it."""
    if route_policy is None or os.environ.get('SECOND_OPINION_NO_USAGE') == '1':
        return None
    return route_policy.load_snapshot()


def held_back(entry, snapshot):
    """Why a protected route is held back now (it has used its share), or ''. SECOND_OPINION_USE_RESERVE=1 skips it."""
    if route_policy is None or snapshot is None or os.environ.get('SECOND_OPINION_USE_RESERVE') == '1':
        return ''
    state = route_policy.route_state(entry, snapshot)
    return (state['note'] or 'kept in reserve') if state['reserve'] else ''


ACCOUNT_HOMES = os.path.expanduser('~/Library/Application Support/com.monocode.next/provider-accounts/codex')
PERSONAL_CODEX_HOMES = (os.path.expanduser('~/.codex-plus'),)


def burn_account(entry, snapshot):
    """(reading id, Codex home) of the login to use up first, when it is not the default one and MonoCode knows
    its folder; else None. Not a Free plan: it refuses the coding models (22 Dec 2026: 'gpt-6.1-sol is not
    supported'), so each run would start with a failed attempt."""
    if route_policy is None or snapshot is None or entry.partition(':')[0] != 'codex':
        return None
    # Each login on its own: a Free login that resets sooner must not hide a paid one that is also about to reset.
    meters = snapshot.get('meters') if isinstance(snapshot, dict) else None
    readings = meters.get('codex') if isinstance(meters, dict) else None
    best = None
    for reading in readings if isinstance(readings, list) else []:
        rid = reading.get('id') if isinstance(reading, dict) else None
        if not isinstance(rid, str) or not re.fullmatch(r'account-[A-Za-z0-9-]+', rid):
            continue
        state = route_policy.route_state(entry, snapshot, None, rid)
        if not state['burn'] or 'free' in str(state.get('plan') or '').lower():
            continue
        home = _login_home(rid)
        if home and (best is None or state['burnUntil'] < best[0]):
            best = (state['burnUntil'], rid, home)
    return best[1:] if best else None


def burn_login(entry, snapshot):
    """The Codex home of the login to use up first (see burn_account), or None."""
    found = burn_account(entry, snapshot)
    return found[1] if found else None


def running_login():
    """The reading id of the Codex login a run starts on: 'default', the app's account folder that CODEX_HOME
    points at, or a name no reading has (so nothing is assumed about a login the app does not know)."""
    home = os.environ.get('CODEX_HOME') or ''
    if not home or os.path.realpath(os.path.expanduser(home)) == os.path.realpath(os.path.expanduser('~/.codex')):
        return 'default'
    try:
        for name in sorted(os.listdir(ACCOUNT_HOMES)):
            if os.path.realpath(os.path.join(ACCOUNT_HOMES, name)) == os.path.realpath(os.path.expanduser(home)):
                return name
    except OSError:
        pass
    return 'unknown-login'


def route_now(entry, snapshot, now_ms=None, spare_ok=True):
    """A route's state for the login this script would run it on. Codex has several logins: a route goes first
    only for a login burn_account would switch to, and is otherwise paced by the login the run starts on, not by
    the best of all of them (which would spend a nearly used-up login on the strength of another's room)."""
    if entry.partition(':')[0] != 'codex':
        return route_policy.route_state(entry, snapshot, now_ms)
    # spare_ok is False where the run loop never switches login (the client's folder: its seat goes first).
    spare = burn_account(entry, snapshot) if spare_ok and not os.environ.get('CODEX_HOME') else None
    return route_policy.route_state(entry, snapshot, now_ms, spare[0] if spare else running_login())


def _login_home(account):
    """The Codex home behind one of the app's account folders, or None when it is not a personal login to run on."""
    home = os.path.realpath(os.path.join(ACCOUNT_HOMES, account))
    if not os.path.isdir(home):
        return None

    def same(other):
        return os.path.isdir(other) and os.path.samefile(home, other)
    # The app's account folder is its own folder or a link to a personal Codex home. Anything else a link could
    # point at is not a login to run on; the client's seat never is, and the usual login gets its turn anyway.
    inside = os.path.dirname(home) == os.path.realpath(ACCOUNT_HOMES)
    if not (inside or any(same(h) for h in PERSONAL_CODEX_HOMES)):
        return None
    if same(CLIENT_CODEX_HOME) or same(os.path.expanduser('~/.codex')):
        return None
    return home


def pool_plan(pool, counts, snapshot=None, weights=None, spare_ok=True):
    """A pool's order now: {'live', 'spare', 'held', 'notes'} (see route_policy.order_pool)."""
    if route_policy is None:
        live, spare = pool_order(pool, counts)
        return {'live': live, 'spare': spare, 'held': [], 'notes': {}}
    return route_policy.order_pool(pool, counts, snapshot, None, meter, weights,
                                   lambda entry, snap, now: route_now(entry, snap, now, spare_ok))


def pool_order(pool, counts):
    """(routes with weight > 0, fewest uses per weight first, ties in listed order; reserves with weight 0).
    The order without usage readings; pool_plan is what runs."""
    live, reserve = [], []
    for i, item in enumerate(pool):
        route, weight = str(item.get('route', '')), float(item.get('weight', 1))
        if not route:
            continue
        if weight <= 0:
            reserve.append(route)
        else:
            live.append((counts.get(meter(route), 0) / weight, i, route))
    return [r for _, _, r in sorted(live)], reserve


def expand_pools(ladder, spare_ok=True):
    """Replace each pool:NAME entry with its routes in balanced order; drop repeats, keeping the first."""
    if not any(e.startswith('pool:') for e in ladder):
        return ladder
    cfg = load_balance()
    pools = cfg.get('pools') or {}
    counts = recent_use(float(cfg.get('window_days', 7)))
    snapshot, weights = usage_snapshot(), cfg.get('weights')
    out, reserves = [], []
    for entry in ladder:
        if entry.startswith('pool:'):
            pool = pools.get(entry[5:])
            if not pool:
                raise SystemExit(f'unknown pool {entry}; pools in {BALANCE_FILE}: {", ".join(sorted(pools)) or "none"}')
            plan = pool_plan(pool, counts, snapshot, weights, spare_ok)
            out.extend(plan['live'])
            reserves.extend(plan['spare'])
            if os.environ.get('SECOND_OPINION_USE_RESERVE') == '1':
                reserves.extend(route for route, _ in plan['held'])  # the override: still last, but reachable
            for route, why in plan['notes'].items():
                print(json.dumps(dict(provider=route, pool=entry, note=why)), file=sys.stderr)
        else:
            out.append(entry)
    # Reserves go after every other route, so `pool:frontend,pool:backend` never reaches Cursor before backend's builders.
    return list(dict.fromkeys(out + [r for r in reserves if r not in out]))


def tally(entry, write, review, run_id, state='done'):
    """Log a build starting, failing or finishing well (state start|fail|done); the pools balance on these. SECOND_OPINION_NO_TALLY=1 (probes) skips it."""
    if os.environ.get('SECOND_OPINION_NO_TALLY') == '1':
        return
    try:
        os.makedirs(os.path.dirname(USAGE_LOG), exist_ok=True)
        row = {'ts': time.time(), 'id': run_id, 'state': state, 'route': entry, 'write': write, 'review': review}
        with open(USAGE_LOG, 'a') as f:
            f.write(json.dumps(row) + '\n')
    except OSError as e:
        print(json.dumps(dict(provider=entry, warning=f'usage log not written: {e}')), file=sys.stderr)


# MonoCode (owner, 21 Dec 2026: "I can't tell when another model is running in parallel"). A session started in
# MonoCode has MONOCODE_APP_ENDPOINT and MONOCODE_APP_TOKEN in its environment; with those, each attempt tells the
# app it started and ended (app action runs.report), and the session's "Running in background" strip shows one row
# per model. Outside MonoCode, or on an app build without that action, it does nothing.
_APP_RUNS = set()
_APP_REPORT = False  # set in main()


def app_report(action, run_id, entry='', task='ask', ttl=1800):
    """Report a model run starting or ending to MonoCode. Best effort: never raises, 3 s at most."""
    endpoint, token = os.environ.get('MONOCODE_APP_ENDPOINT'), os.environ.get('MONOCODE_APP_TOKEN')
    if not _APP_REPORT or not endpoint or not token:
        return
    if action == 'start':
        _APP_RUNS.add(run_id)
    else:
        _APP_RUNS.discard(run_id)
    try:
        host, _, port = endpoint.rpartition(':')
        host = host.strip('[]')
        if host not in ('127.0.0.1', 'localhost', '::1'):
            return  # the token only ever goes to this machine
        body = {'action': action, 'id': run_id}
        if action == 'start':
            body.update(route=entry[:120], task=task, ttlSec=max(30, min(14400, int(ttl))))
        line = json.dumps({'token': token, 'action': 'runs.report', 'input': body,
                           'requestId': f'{run_id}-{action}', 'namespace': 'app'}) + '\n'
        with socket.create_connection((host, int(port)), timeout=1) as s:
            s.settimeout(2)
            s.sendall(line.encode())
            s.recv(4096)  # wait for the reply so the app has applied it before the next report
    except Exception:
        pass


def _app_runs_end(signum=None, frame=None):
    """End every run still reported as live: at exit, and on TERM or HUP before dying the default way."""
    for run_id in list(_APP_RUNS):
        app_report('end', run_id)
    if signum is not None:
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)


def show_usage():
    cfg = load_balance()
    days = float(cfg.get('window_days', 7))
    counts, every = recent_use(days), recent_use(days, builds_only=False)
    print(f'Successful runs per quota, last {days:g} days (builds / all runs):')
    for m, n in sorted(every.items(), key=lambda kv: (-counts.get(kv[0], 0), -kv[1])):
        print(f'  {m:12} {counts.get(m, 0)} / {n}')
    snapshot, weights = usage_snapshot(), cfg.get('weights')
    if route_policy is not None:
        lines = route_policy.summary(snapshot)
        print('Plans now (from MonoCode):' if lines else 'Plans now: no fresh reading from MonoCode, so pools go by counts and weights.')
        for line in lines:
            print('  ' + line)
        fixes = route_policy.health_lines(snapshot)
        if fixes:
            print('To fix (MonoCode keeps reminding until these are done):')
            for line in fixes:
                print('  ' + line)
    for name, pool in (cfg.get('pools') or {}).items():
        plan = pool_plan(pool, counts, snapshot, weights)
        print(f'pool:{name} now tries: ' + ', '.join(plan['live'] + plan['spare']))
        for route, why in plan['held']:
            print(f'  held back: {route} ({why})')
    return 0


def pause_rules():
    """{prefix: reason} from the pause file; {} when there is no file; None when it is there but broken."""
    for last in (False, True):
        try:
            with open(PAUSE_FILE) as f:
                rules = json.load(f).get('paused')
            # no "paused" key pauses nothing; any other shape (a list, a string) is a broken file
            return {} if rules is None else rules if isinstance(rules, dict) else None
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, AttributeError):
            if last:
                return None
            time.sleep(0.1)         # whoever is saving it may be halfway through: look once more


def review_off(entry):
    """The reason an entry may not review, or ''. DeepSeek builds but never reviews, on any route (owner, 31 Dec 2026)."""
    if entry.partition(':')[0] == 'dsh' or 'deepseek' in entry.lower():
        return 'DeepSeek is not used for reviews (owner, 31 Dec 2026); use codex, or an Opus review when Codex is out'
    return ''


def paused(entry):
    """The reason an entry is paused, or ''. No pause file pauses nothing. A broken one pauses every route: read as
    "nothing is paused", a stray comma would quietly switch the paid routes back on."""
    if os.environ.get('SECOND_OPINION_UNPAUSE') == '1':
        return ''
    rules = pause_rules()
    if rules is None:
        return (f'{os.path.basename(PAUSE_FILE)} is not valid JSON, so every route counts as paused until it is fixed '
                '(a comma left after the last line is the usual cause); SECOND_OPINION_UNPAUSE=1 skips it for one run')
    for prefix, why in rules.items():
        if entry == prefix or entry.startswith(prefix):
            return str(why or '') or 'paused'     # an empty reason still pauses
    return ''
# OpenCode's own privacy policy allows using prompts to improve its services, several upstream
# providers may train on inputs. Antigravity is on a paid plan since 8 Dec 2026 (owner), so it is allowed everywhere, like Codex.
POLICY_FILE = os.path.join(CLUPAI_HOME, 'model-policy.json')
# 'vault' is the notes vault only: Codex and Grok may read all of it (owner, 30 Nov 2026); Cursor too (owner, 14 Dec 2026).
RANK = {'confidential': 0, 'vault': 1, 'open': 2, 'personal': 3}
MAX_ROUTES = {'confidential': {'codex', 'agy'}, 'vault': {'codex', 'grok', 'agy', 'cursor'},
              'open': {'codex', 'dsh', 'kimi', 'opencode', 'agy'},
              'personal': {'codex', 'dsh', 'kimi', 'opencode', 'agy', 'grok', 'cursor'}}


def _ancestors(path):
    path = os.path.abspath(path)
    while True:
        yield path
        parent = os.path.dirname(path)
        if parent == path:
            return
        path = parent


def _policy_of_one(path, rules):
    """Most specific rule whose folder is the same directory (by file identity, so case and symlinks can't dodge it)."""
    best, best_len = 'confidential', -1
    for rule in rules:
        root = os.path.expanduser(str(rule.get('path', '')))
        if not root or not os.path.isdir(root):
            continue
        for anc in _ancestors(path):
            try:
                if os.path.exists(anc) and os.path.samefile(anc, root):
                    if len(os.path.abspath(root)) > best_len:
                        best, best_len = str(rule.get('policy')), len(os.path.abspath(root))
                    break
            except OSError:
                continue
    return best if best in RANK else 'confidential'


def policy_for(path):
    """Strictest policy of the path as given and as resolved. Unlisted, unknown or unreadable means confidential."""
    try:
        with open(POLICY_FILE) as f:
            cfg = json.load(f)
        rules = [r for r in cfg.get('rules', []) if isinstance(r, dict)]
    except (OSError, ValueError, AttributeError):
        return 'confidential', MAX_ROUTES['confidential']
    lexical = os.path.normpath(os.path.abspath(os.path.expanduser(path)))
    candidates = [_policy_of_one(lexical, rules), _policy_of_one(os.path.realpath(lexical), rules)]
    policy = min(candidates, key=lambda x: RANK[x])  # a label only: the tiers are not strictly ordered ('vault' has
    allowed = set(MAX_ROUTES['personal'])            # grok, 'open' has dsh), so the routes are the intersection
    routes = cfg.get('routes') if isinstance(cfg.get('routes'), dict) else {}
    for c in candidates:
        # A tier the file sets is used as set, also when that leaves nothing (an empty list, or only routes the
        # tier may never have). Only a tier the file does not set gets the confidential default.
        if isinstance(routes.get(c), list):
            allowed &= {r for r in routes[c] if isinstance(r, str)} & MAX_ROUTES[c]
        else:
            allowed &= MAX_ROUTES['confidential']
    return policy, allowed  # can be empty: a link whose two ends share no allowed route gets none, not a default


QUOTA = re.compile(r'usage.?limit|budget.?limit|rate.?limit|quota|429|exceeded|insufficient|out of credits|more credits|can only afford|resource.?exhausted|try again later', re.I)
HOME = os.path.realpath(os.path.expanduser('~'))
# Client Codex login (the client's ChatGPT Team seat, `codex-3`, 10 Nov 2026): Acme folders only. Every Codex
# run there uses it first until it is out (then the normal login; 14 Nov 2026); anywhere else a run on it is refused.
CLIENT_CODEX_HOME = os.path.join(HOME, '.codex-3')
CLIENT_PARENT = os.path.join(HOME, 'projects', 'client-work')


def client_folder(path):
    """True for ~/projects/client-work/acme* (the repo, acme-app and any acme worktrees)."""
    rel = os.path.relpath(os.path.realpath(path), os.path.realpath(CLIENT_PARENT))
    return not rel.startswith('..') and rel != '.' and rel.split(os.sep)[0].startswith('acme')


def on_client_login():
    home = os.path.expanduser(os.environ.get('CODEX_HOME') or '')
    try:   # samefile, not realpath ==: macOS paths are case-insensitive (~/.CODEX-3 is the same folder)
        return bool(home) and os.path.isdir(home) and os.path.samefile(home, CLIENT_CODEX_HOME)
    except OSError:
        return False
LOCALE_RE = re.compile(r'^[A-Za-z0-9_.@=-]+$')  # a plain locale token like en_US.UTF-8 or de_DE@euro, nothing else
# Roots whose contents an outside reviewer must never read. Both the plain and the /System/Volumes/Data firmlink
# form of each are listed, because a canonicalised path can arrive by either name. Re-allowing any of these, or any
# ANCESTOR of one, would reopen everything beneath it — an over-broad allow — so _safe() rejects exactly those.
DENY_SUBPATHS = [HOME, '/Users', '/System/Volumes/Data/Users', '/Volumes',
                 '/private/tmp', '/private/var/tmp', os.path.realpath(os.environ.get('TMPDIR', '/tmp'))]
_DENY_CANON = {os.path.realpath(p) for p in DENY_SUBPATHS} | {HOME, '/Users', '/Volumes'}
# Where each CLI keeps its own state. It must stay WRITABLE (the CLI saves sessions, caches, logs there) and
# READABLE (it reads them back) inside the sandbox. Keep these narrow: a read allow here is a hole in the read
# wall below, so never list a shared dir like bare ~/.cache or ~/.config — name the CLI's own subdir. If a CLI
# errors for want of a path, that is visible and fixable; a too-broad allow leaks silently, which is the worse failure.
STATE_DIRS = {
    'opencode': ['.local/share/opencode', '.local/state/opencode', '.cache/opencode', '.config/opencode'],
    'agy': ['.gemini'],
    'dsh': ['.dsh', '.cache/dsh', '.cache/deepseek'],
    'kimi': ['.kimi-code'],
    'grok': ['.grok'],
    'cursor': [],  # HOME is the run's scratch dir: ~/.cursor holds chats from every other project
}
# Read-only paths every route needs so the shared agent layer (agent_hook.py and the rules/skills it loads) still
# works inside the read wall. These are the operating layer — rules, hook scripts, skills, config — not client
# data; the confidential parts of the vault (notes, usage, other projects) stay denied because only these subpaths
# are re-allowed. Auto-memory under ~/.claude/projects is deliberately NOT here: a reviewer has no need of it, and
# memory_recall just fails open (no context) when it cannot read it.
READ_EXTRA = [
    CLUPAI_HOME,  # hooks, rules, model-policy/guardrails/queues json
    os.path.join(CLUPAI_HOME, 'skills', '_core'),     # core skills the CLIs symlink in
    '~/.agents/skills', '~/.claude/skills', '~/.claude/commands',   # more symlinked skills/commands
]  # NOT ~/.config/git: it can hold a credential helper or insteadOf tokens; child_env disables git global/system config
# Binaries that read secrets or reach the user's session, and the Apple-event channel to drive other apps. A read
# sandbox that still let the model shell out to the keychain or the pasteboard would not have closed the hole.
HARDEN_BINS = ['/usr/bin/security', '/usr/bin/osascript', '/usr/bin/open', '/bin/launchctl', '/usr/bin/crontab',
               '/usr/bin/at', '/usr/bin/pbpaste', '/usr/bin/pbcopy', '/usr/sbin/screencapture']
# Keys each route legitimately needs; every other secret in the environment is stripped (see child_env).
ROUTE_KEYS = {'dsh': ['DEEPSEEK_API_KEY'], 'kimi': ['MOONSHOT_API_KEY'], 'opencode': ['OPENROUTER_API_KEY'],
              'cursor': ['CURSOR_API_KEY'],
              'agy': [], 'grok': [], 'muse': []}  # grok/muse use files in their state dir; agy: agy_login_home
# Linux (the home-lab machines) has no sandbox-exec or keychain: the same walls are built with bubblewrap (bwrap_cmd)
# and keys come from ~/.secrets.env. Only these absolute bwrap paths are trusted, so a PATH entry cannot fake one.
IS_LINUX = sys.platform.startswith('linux')
BWRAP_PATHS = ['/usr/bin/bwrap', '/usr/local/bin/bwrap', '/bin/bwrap']
SECRETS_FILE = os.path.join(HOME, '.secrets.env')
# Roots bwrap hides behind an empty read-only tmpfs: every home folder, the temp dirs, the per-user runtime dir (the
# session dbus and keyring, ssh-agent, Claude's socks bridge, podman) and removable or mounted media.
LINUX_HIDE = ['/home', os.path.dirname(HOME), HOME, '/root', '/tmp', '/var/tmp', '/run/user', '/run/media',
              '/media', '/mnt', '/srv']
if IS_LINUX:
    _DENY_CANON |= {os.path.realpath(p) for p in LINUX_HIDE}
# For the seccomp filter that stops the CLI opening unix sockets or reading the kernel keyring: the audit arch, the
# socket and socketpair syscall numbers, and the keyring calls (add_key, request_key, keyctl).
SECCOMP_ARCH = {'x86_64': (0xc000003e, 41, 53, (248, 249, 250)), 'aarch64': (0xc00000b7, 198, 199, (217, 218, 219))}


def _esc(s):
    """Escape a path for an SBPL double-quoted string. Without this a path holding a `"` or `\\` makes the profile
    fail to compile (sandbox-exec then refuses to run the CLI at all — it fails closed, but still breaks the run)."""
    return s.replace('\\', '\\\\').replace('"', '\\"')


def _q(path):
    return '"' + _esc(os.path.realpath(os.path.expanduser(path))) + '"'


def _cf(path):
    """Canonical comparison key: realpath (resolve symlinks) then casefold. The Mac's default filesystem is
    case-insensitive, so /users/me and $HOME are the SAME directory; a plain string compare would miss
    that and let a differently-cased --cwd slip the home folder past the read wall (an over-broad allow).
    Linux disks are case-sensitive, so there /a/Review and /a/review are different folders and are not folded."""
    path = os.path.realpath(os.path.expanduser(path))
    return path if IS_LINUX else path.casefold()


def _within(child, parent):
    """True if child is parent or lives under it, comparing canonical case-folded paths."""
    c, p = _cf(child), _cf(parent)
    return c == p or (c + os.sep).startswith(p + os.sep)


def _safe(path):
    """A path is safe to re-allow only if it is NOT the filesystem root, NOT one of the deny roots ($HOME, /Users,
    /Volumes, the temp dirs), and NOT an ancestor of any of them. Allowing a deny root or an ancestor of one would
    reopen everything beneath it — including $HOME — that the read wall just closed. Comparison is case-folded (see
    _cf). Paths UNDER a deny root (the repo, the CLI's own state dir) are fine: they are the intended holes."""
    p = _cf(path)
    if p == '/':
        return False
    return not any((_cf(d) + os.sep).startswith(p + os.sep) for d in _DENY_CANON)  # p == d or p is an ancestor of d


def _git(project, arg, env):
    """One `git -C project rev-parse <arg>`, returned as an absolute realpath, or None if git fails."""
    r = subprocess.run(['git', '-C', project, 'rev-parse', arg], capture_output=True, text=True, timeout=30, env=env)
    if r.returncode == 0 and r.stdout.strip():
        return os.path.realpath(os.path.join(project, r.stdout.strip()))
    return None


def _git_allow(project, env):
    """Git dirs OUTSIDE the project that genuinely belong to it and must be readable so git works in a worktree.
    Returns [] for a plain repo (its .git is inside the project, already covered by the project read-allow) and for
    anything we cannot rigorously tie back to this project. Every path git reports ultimately derives from files in
    the project's own .git, so a crafted .git / gitdir / commondir could aim them at ~/.ssh or an unrelated repo. The
    worktree pair is accepted only when the per-worktree dir sits at <common>/worktrees/<name> (so `common` is its
    structural parent, not an attacker-named commondir) AND its backlink is EXACTLY <project>/.git (not merely a path
    beneath the project). An attacker can only plant files inside the project, so they cannot forge a backlink file
    under a dir they do not own; the worst they can reach is a dir they already control, never the user's secrets."""
    gitdir, common = _git(project, '--absolute-git-dir', env), _git(project, '--git-common-dir', env)
    if not gitdir or not common:
        return []
    if _within(gitdir, project) and _within(common, project):
        return []                                            # plain repo — nothing external to add
    if _cf(os.path.dirname(os.path.dirname(gitdir))) != _cf(common):
        return []                                            # `common` is not this per-worktree dir's real parent
    try:
        with open(os.path.join(gitdir, 'gitdir')) as f:      # the per-worktree dir names its working tree's .git
            backlink = os.path.realpath(f.read().strip())
    except OSError:
        return []
    if _cf(backlink) != _cf(os.path.join(project, '.git')):
        return []                                            # backlink is not EXACTLY this project's .git
    return [gitdir, common]


def read_rules(kind, project, scratch):
    """Deny reads of the home folder and the world temp dirs, then re-allow only the repo under review, this run's
    scratch, the CLI's own state, and the shared agent layer. Firmlink and /Volumes paths are denied too because a
    canonicalised path can arrive by either name. The allow must name the SAME operations as the deny (file-read-data
    and file-read-xattr): a bare `allow file-read*` does not re-open an operation a specific deny closed. The scratch
    allow is re-opened AFTER the temp-dir deny (last matching rule wins) so the CLI can read back its own temp files —
    scratch sits under $TMPDIR, which is denied, so without this a reopen-by-path would hit EPERM."""
    allow = read_allow(kind, project, scratch)
    rule = ('(deny file-read-data file-read-xattr ' + ' '.join(f'(subpath "{_esc(r)}")' for r in DENY_SUBPATHS) + ')'
            '(allow file-read-data file-read-xattr ' + ' '.join(f'(subpath "{_esc(a)}")' for a in allow) + ')')
    if kind == 'agy':  # agy's binary lives in ~/.local/bin, which is under the deny; let it be read and run
        rule += f'(allow file-read-data file-read-xattr process-exec (literal {_q("~/.local/bin/agy")}))'
    if kind == 'cursor':  # the CLI's own code and bundled node (read and run only, nothing there is writable)
        rule += f'(allow file-read-data file-read-xattr process-exec (subpath {_q("~/.local/share/cursor-agent")}))'
    return rule


def _git_env():
    """The environment for git calls that locate a project's git dirs: no GIT_DIR-style redirect, no config."""
    gitenv = {k: v for k, v in os.environ.items()
              if k not in ('GIT_DIR', 'GIT_COMMON_DIR', 'GIT_WORK_TREE', 'GIT_OBJECT_DIRECTORY')}  # no env redirect
    gitenv.update(GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null', GIT_CONFIG_NOSYSTEM='1')
    return gitenv


def read_allow(kind, project, scratch):
    """The paths the macOS profile lets a route read: the repo, scratch, the project's own external git dirs, the
    CLI's state and the shared agent layer, each realpathed and _safe."""
    allow = [project, scratch]
    # The project's own git dir and shared common dir, so git works in a worktree. git's reported paths are NOT
    # trusted blindly — a crafted .git gitfile/config could point them at ~/.ssh or an unrelated repo — so a git dir
    # is allowed only once _git_owns confirms it belongs to THIS project. Then its common dir is read wherever it
    # lives (fixes worktrees whose shared dir is elsewhere under $HOME). Everything still passes _safe below.
    allow += _git_allow(project, _git_env())
    allow += [os.path.join(HOME, d) for d in STATE_DIRS[kind]] + [os.path.expanduser(p) for p in READ_EXTRA]
    return sorted({os.path.realpath(p) for p in allow if _safe(p)})


def muse_bin():
    """The real Muse binary the ~/.local/bin/muse wrapper would exec, named by its .muse-version file. Called directly
    so a review never triggers the wrapper's self-update."""
    d = os.path.join(HOME, '.local', 'bin')
    try:
        version = open(os.path.join(d, '.muse-version')).read().strip()
    except OSError:
        version = ''
    path = os.path.join(d, f'muse-bin-{version}')
    if version and re.fullmatch(r'[\w.-]+', version) and os.access(path, os.X_OK):
        return path
    found = sorted((f for f in glob.glob(os.path.join(d, 'muse-bin-*')) if os.access(f, os.X_OK)),
                   key=os.path.getmtime)
    return found[-1] if found else path


def harden_rules():
    """Block the side channels a read wall alone leaves open: the keychain and pasteboard binaries, Apple events to
    other apps, and the user's own unix sockets (ssh-agent, the kitty control socket, docker). Each socket filter is
    a separate term — several path-regex filters inside one `remote unix-socket` apply only the first."""
    lits = ' '.join(f'(literal "{b}")' for b in HARDEN_BINS)
    rule = (f'(deny process-exec file-read-data {lits} (regex #"/git-credential-osxkeychain$"))'
            '(deny appleevent-send)'
            f'(deny network-outbound (remote unix-socket (path-regex #"^{re.escape(HOME)}/"))'
            ' (remote unix-socket (path-regex #"^/private/tmp/"))'
            ' (remote unix-socket (path-regex #"^/private/var/tmp/"))'
            ' (remote unix-socket (path-regex #"^/private/var/run/com\\.apple\\.launchd\\.")))')
    return rule


def sandbox_profile(kind, project_dir, write, scratch):
    """Block writes everywhere, and reads outside the repo. Re-allow writes only to the CLI's own state, this run's
    scratch, /dev, and the project itself with --write; re-allow reads to the repo, scratch and the shared agent
    layer. `scratch` is required: it is the one writable temp dir, kept per run so a route can never reach another
    run's worktree under /tmp. Every sandboxed CLI (dsh always danger-full-access; kimi/grok/agy skip permission
    prompts; opencode too) runs tools without asking, so OUR sandbox is the sole write guard — a narrow deny that
    left /tmp or /Volumes writable would let a --write run escape --cwd, so the deny is whole-root for every kind."""
    project = os.path.realpath(project_dir)
    scratch = os.path.realpath(scratch)
    if not _safe(project):  # never re-allow writes/reads for the root or a protected root (e.g. --write --cwd /)
        raise SystemExit(f'refusing to sandbox an unsafe --cwd (root or a protected location): {project}')
    writes = [f'(subpath "{_esc(os.path.join(HOME, d))}")' for d in STATE_DIRS[kind]]
    writes += [f'(subpath "{_esc(scratch)}")', '(subpath "/dev")']
    if write:
        writes.append(f'(subpath "{_esc(project)}")')
    reads = read_rules(kind, project, scratch) + harden_rules()
    return (f'(version 1)(allow default)(deny file-write* (subpath "/"))'
            f'(allow file-write* {" ".join(writes)})' + reads)


def _node_root():
    """The node install a CLI script runs on, when nvm keeps it under $HOME (the read wall hides it otherwise). Only
    an nvm version dir, ~/.nvm/versions/node/<version>, which holds node alone: a node elsewhere (say ~/.local/bin)
    would mean binding a folder full of other apps' data, so it is left out and the CLI fails visibly."""
    node = shutil.which('node')
    root = os.path.dirname(os.path.dirname(os.path.realpath(node))) if node else ''
    nvm = os.path.join(HOME, '.nvm', 'versions', 'node')
    return root if root and os.path.dirname(root) == nvm and _safe(root) else ''


def no_unix_sockets_bpf():
    """A seccomp program that makes socket(AF_UNIX, ...), a non-stream socketpair() (a datagram pair can sendto() any
    abstract address), the kernel keyring calls (the session keyring is inherited and can hold credentials) and
    io_uring_setup (which can open sockets out of seccomp's sight) fail with EACCES, and refuses any other syscall
    ABI (x32, 32-bit compat). Hiding /run/user and /tmp closes the path sockets, but the network namespace is shared,
    so abstract sockets (the X11 and ICE session, root daemons) would stay reachable; the macOS profile likewise
    denies the user's unix sockets and the keychain. Stream socketpairs still work, so runtimes keep their
    in-process pipes. None for an unknown machine type."""
    arch = SECCOMP_ARCH.get(platform.machine())
    if not arch:
        return None
    audit, sock, pair, keyring = arch
    ld, jeq, jge, and_, ret = 0x20, 0x15, 0x35, 0x54, 0x06
    # (label, code, jump if true, jump if false, k); jumps name a label and are resolved to offsets below
    prog = [(None, ld, None, None, 4),                 # arch
            (None, jeq, None, 'deny', audit),          # other ABI -> deny
            (None, ld, None, None, 0),                 # syscall number
            (None, jge, 'deny', None, 0x40000000),     # x32 -> deny
            (None, jeq, 'deny', None, 425)]            # io_uring_setup -> deny
    prog += [(None, jeq, 'deny', None, n) for n in keyring]
    prog += [(None, jeq, 'pair', None, pair),
             (None, jeq, None, 'allow', sock),         # not socket -> allow
             (None, ld, None, None, 16),               # args[0], the domain
             (None, jeq, 'deny', 'allow', 1),          # AF_UNIX -> deny
             ('pair', ld, None, None, 24),             # args[1], the type
             (None, and_, None, None, 0xf),            # without SOCK_NONBLOCK / SOCK_CLOEXEC
             (None, jeq, 'allow', 'deny', 1),          # SOCK_STREAM -> allow
             ('allow', ret, None, None, 0x7fff0000),
             ('deny', ret, None, None, 0x00050000 | 13)]
    at = {label: i for i, (label, *_) in enumerate(prog) if label}
    rel = lambda i, label: at[label] - i - 1 if label else 0
    return b''.join(struct.pack('HBBI', code, rel(i, jt), rel(i, jf), k)
                    for i, (_, code, jt, jf, k) in enumerate(prog))


_PINNED_FDS = []  # fds bwrap_cmd opened for the next run(): run() hands them to bwrap and closes its own copies


def _pin(path):
    """An O_PATH fd on `path`, checked to still resolve to exactly `path` (no component swapped for a symlink since
    it was validated), or None when the path does not exist. bwrap mounts the fd itself and closes it before the CLI
    starts, so a swap after this check cannot redirect the bind (bwrap would resolve a path again)."""
    try:
        fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    _PINNED_FDS.append(fd)
    if os.readlink(f'/proc/self/fd/{fd}') != path:
        raise OSError(f'{path} changed while the sandbox was being built: refusing to run')
    return fd


def _close_pinned():
    while _PINNED_FDS:
        os.close(_PINNED_FDS.pop())


def _mkdirs_nofollow(path):
    """os.makedirs(path, 0o700) that never follows a symlink: each component is created and opened relative to its
    parent's fd with O_NOFOLLOW, so a parent swapped for a link (say ~/.cache -> ~/.ssh) fails instead of creating
    dirs through it. `path` must be a real path (no symlinks), as the state dirs are by the time this runs."""
    fd = os.open('/', os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in path.strip('/').split('/'):
            try:
                os.mkdir(part, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            nfd = os.open(part, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = nfd
    finally:
        os.close(fd)


def _under(child, parent):
    """Case-sensitive containment, for Linux paths (_within casefolds for the Mac's case-insensitive disk)."""
    return child == parent or child.startswith(parent.rstrip('/') + '/')


def bwrap_cmd(kind, project_dir, write, scratch):
    """Linux stand-in for sandbox_profile, with the same walls, built with bubblewrap. The whole filesystem is mounted
    read-only; every home folder, the temp dirs and /run/user are replaced by an empty read-only tmpfs; then only
    read_allow's paths are bound back read-only, and the CLI's state, this run's scratch and (with --write) the project
    bound back writable. New pid/ipc/uts namespaces hide other processes (their /proc environ holds keys), all
    capabilities are dropped and no_new_privs blocks setuid helpers (crontab, at). The network namespace is shared,
    as on macOS. Fails closed: with no trusted bwrap the route refuses to run, and a bwrap that cannot set up the
    sandbox exits non-zero without starting the CLI. Every bind source is pinned as an fd (see _pin)."""
    bwrap = next((p for p in BWRAP_PATHS if os.path.isfile(p) and os.access(p, os.X_OK)), None)
    if not bwrap:
        shutil.rmtree(scratch, ignore_errors=True)  # the caller's cleanup sits after this call
        raise OSError(f'bwrap not found in {", ".join(BWRAP_PATHS)}: refusing to run {kind} unsandboxed')
    project, scratch = os.path.realpath(project_dir), os.path.realpath(scratch)
    if not _safe(project):  # never re-allow writes/reads for the root or a protected root (e.g. --write --cwd /)
        raise SystemExit(f'refusing to sandbox an unsafe --cwd (root or a protected location): {project}')
    # A state dir that is (or sits under) a symlink could aim the writable bind at $HOME or ~/.ssh, so it is checked
    # BEFORE it is created (makedirs would follow the link) and then left out, so the CLI fails visibly. The kept
    # ones are bound by their own name, never re-resolved, so _pin refuses one swapped for a link after this check.
    state = [os.path.normpath(os.path.join(HOME, d)) for d in STATE_DIRS[kind]]
    state = [d for d in state if os.path.realpath(d) == d and _safe(d)]
    for d in state:
        _mkdirs_nofollow(d)  # a bind needs its source; the CLI would create these anyway
    # The same reads as read_allow, but each path is resolved exactly ONCE (git and cli_bin already return real
    # paths, _node_root builds on one) and bound by that name: resolving again could pick up a symlink swapped in
    # since the check, which _pin would then accept as the expected path. State dirs are bound writable below.
    reads = [project, scratch] + _git_allow(project, _git_env())
    reads += [os.path.realpath(os.path.expanduser(p)) for p in READ_EXTRA]
    reads += [p for p in (cli_bin(kind), _node_root()) if p and os.path.isabs(p)]  # the CLI and its node runtime
    mounts = {p: '--ro-bind' for p in reads if _safe(p)}
    for p in state + [scratch] + ([project] if write else []):
        mounts[p] = '--bind'  # writable binds are readable too
    hide = []
    tmp = os.path.realpath(tempfile.gettempdir())  # where every run's scratch lives, wherever TMPDIR points
    roots = LINUX_HIDE + ([tmp] if tmp != '/' else [])  # a temp root that is a system dir breaks the CLI: closed
    for h in sorted({os.path.realpath(h) for h in roots if os.path.isdir(h)}):
        if not any(_under(h, o) for o in hide):  # a root nested in one already hidden is hidden with it
            hide.append(h)
    cmd = [bwrap, '--ro-bind', '/', '/', '--dev', '/dev', '--proc', '/proc', '--unshare-pid', '--unshare-ipc',
           '--unshare-uts', '--unshare-cgroup-try', '--die-with-parent', '--new-session', '--cap-drop', 'ALL']
    for h in hide:
        cmd += ['--tmpfs', h]
    bpf = no_unix_sockets_bpf()
    if bpf is None:
        shutil.rmtree(scratch, ignore_errors=True)
        raise OSError(f'no seccomp filter for machine type {platform.machine()}: refusing to run {kind}')
    _close_pinned()  # nothing from an earlier, abandoned build may reach this sandbox
    try:
        for p in sorted(mounts, key=lambda p: (p.count('/'), p)):  # parents first, so a child bind is not covered
            fd = _pin(p)
            if fd is not None:  # a missing optional path is skipped, as --ro-bind-try would
                cmd += [mounts[p] + '-fd', str(fd), p]
            elif mounts[p] == '--bind':
                raise OSError(f'{p} is missing: refusing to run {kind}')
        seccomp = os.memfd_create('seccomp', os.MFD_CLOEXEC)
        _PINNED_FDS.append(seccomp)
        os.write(seccomp, bpf)
        os.lseek(seccomp, 0, os.SEEK_SET)
    except BaseException:
        _close_pinned()
        raise
    for h in hide:
        cmd += ['--remount-ro', h]  # after the binds, which need their mount points created in it
    return cmd + ['--seccomp', str(seccomp), '--chdir', project, '--']


def sandbox_cmd(kind, project_dir, write, scratch):
    """The prefix that runs a CLI inside the read and write walls: sandbox-exec on macOS, bubblewrap on Linux."""
    if IS_LINUX:
        return bwrap_cmd(kind, project_dir, write, scratch)
    return ['sandbox-exec', '-p', sandbox_profile(kind, project_dir, write, scratch)]


def stored_key(service, var):
    """A route's API key when the caller's shell did not export it: the macOS keychain item `service`, or on Linux
    the `var` line of ~/.secrets.env, read as plain text and never sourced (a value that needs the shell is
    skipped). Returns '' when there is none. The key only ever goes into the child's environment."""
    if not IS_LINUX:
        return subprocess.run(['security', 'find-generic-password', '-s', service, '-w'],
                              capture_output=True, text=True).stdout.strip()
    try:
        lines = open(SECRETS_FILE).read().splitlines()
    except OSError:
        return ''
    for line in lines:
        m = re.match(r'\s*(?:export\s+)?' + re.escape(var) + r'=(.*)$', line)
        if not m:
            continue
        v = m.group(1).strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in '"\'':
            v = v[1:-1]
        return '' if any(c in v for c in '$`\\ ') else v
    return ''


def login_shell_var(var):
    """`var` as the owner's login shell exports it (macOS only; ~/.zprofile), for keys kept there rather than in
    the keychain. Runs outside the sandbox; the value only ever goes into the child's environment. '' if unset."""
    if IS_LINUX or not re.fullmatch(r'[A-Z_][A-Z0-9_]*', var):
        return ''
    try:
        return subprocess.run(['/bin/zsh', '-lc', f'printf %s "${{{var}}}"'], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=15).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ''


def agy_login_home(scratch):
    """A throwaway HOME for the sandboxed agy holding its own login, so it never needs the keychain. Since agy 1.5.10
    (18 Nov 2026) the login lives only in the keychain item gemini/antigravity, which it reads by running
    /usr/bin/security; the sandbox denies that binary (HARDEN_BINS), so agy falls back to its token file,
    ~/.gemini/antigravity-cli/antigravity-oauth-token, which is empty, and the run dies at sign-in. This runs OUTSIDE
    the sandbox, reads that one item, and writes it as the token file under scratch/home (deleted with scratch), so
    the sandbox stays shut to the keychain. agy's settings, config and skills are linked in from the real ~/.gemini.
    Returns (env extras, secret strings to redact); ({}, []) on Linux or with no stored login, which keeps the
    old behaviour and fails visibly at sign-in."""
    if IS_LINUX:
        return {}, []
    raw = subprocess.run(['/usr/bin/security', 'find-generic-password', '-s', 'gemini', '-a', 'antigravity', '-w'],
                         capture_output=True, text=True).stdout.strip()
    if raw.startswith('go-keyring-base64:'):
        try:
            raw = base64.b64decode(raw[len('go-keyring-base64:'):]).decode()
        except (ValueError, UnicodeDecodeError):
            raw = ''
    try:
        tok = json.loads(raw).get('token') or {} if raw else {}
    except (ValueError, AttributeError):
        tok = {}
    if not tok.get('refresh_token'):
        return {}, []
    home = os.path.join(scratch, 'home')
    state = os.path.join(home, '.gemini', 'antigravity-cli')
    os.makedirs(state, mode=0o700)
    fd = os.open(os.path.join(state, 'antigravity-oauth-token'), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(raw)
    real = os.path.join(HOME, '.gemini')
    for rel in ('config', 'skills', 'settings.json', os.path.join('antigravity-cli', 'settings.json')):
        if os.path.exists(os.path.join(real, rel)):
            os.symlink(os.path.join(real, rel), os.path.join(home, '.gemini', rel))
    return {'HOME': home}, [tok.get('access_token', ''), tok.get('refresh_token', '')]


def child_env(kind, scratch, extra=None):
    """A clean environment for the sandboxed CLI: a PATH with no $HOME entries (so a read-denied ~/.local/bin cannot
    shadow a system tool), only this route's own API key, and no inherited session tokens (Claude messaging, ssh,
    kitty, atuin, other routes' keys). The CLI authenticates from its own key or its state-dir files; the shared
    hooks re-derive what they need from the registry, not from these vars."""
    keep = ('HOME', 'USER', 'LOGNAME', 'SHELL', 'TERM', 'LANG', 'TZ',
            'SSL_CERT_FILE', 'SSL_CERT_DIR', 'CURL_CA_BUNDLE', 'NODE_EXTRA_CA_CERTS')
    env = {k: os.environ[k] for k in keep if k in os.environ}
    for k in ('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'http_proxy', 'https_proxy', 'no_proxy'):
        v = os.environ.get(k)
        if v and '@' not in v:  # drop a proxy URL carrying user:pass@host — the model could just print it
            env[k] = v
    for k in ('LC_ALL', 'LC_CTYPE', 'LC_MESSAGES'):  # a fixed locale set, and only plain locale tokens, not arbitrary LC_*
        v = os.environ.get(k)
        if v and LOCALE_RE.match(v):
            env[k] = v
    env['PATH'] = '/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    if IS_LINUX:
        node = _node_root()
        env['PATH'] = (os.path.join(node, 'bin') + ':' if node else '') + '/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    env['TMPDIR'] = os.path.realpath(scratch)
    env['GIT_CONFIG_GLOBAL'] = '/dev/null'  # never read ~/.gitconfig (it may carry credential helpers or tokens)
    env['GIT_CONFIG_SYSTEM'] = '/dev/null'  # nor the system gitconfig (/opt/homebrew/etc, /usr/local/etc)
    env['GIT_CONFIG_NOSYSTEM'] = '1'        # belt and suspenders: ignore system git config entirely
    env['AGENT_SANDBOXED'] = '1'  # the shared hooks cannot see other sessions' registries here, so claims.py must not
                                  # prune their claims as dead (claims.PARTIAL_VIEW)
    for key in ROUTE_KEYS.get(kind, []):
        if os.environ.get(key):
            env[key] = os.environ[key]
    env.update(extra or {})
    return env


def cli_bin(name):
    """Absolute path to a CLI, resolved against the caller's PATH. The sandboxed child runs with a PATH that has no
    $HOME entries (child_env), so a CLI living in ~/.local/bin or its own state dir must be invoked by full path.
    On Linux the real file, since a ~/.local/bin symlink is hidden inside bwrap while its target can be bound."""
    path = shutil.which(name)
    if IS_LINUX and path:
        return os.path.realpath(path)
    return path or name


def run(cmd, cwd=None, stdin_text=None, timeout=1200, env=None):
    """Run a command in its own process group so a timeout kills everything it spawned. The fds bwrap_cmd pinned
    (none on macOS) are passed to it and then closed here."""
    fds = list(_PINNED_FDS)
    try:
        p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True,
                             env=env, pass_fds=fds)
    finally:
        _close_pinned()
    try:
        out, err = p.communicate(stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        p.communicate()
        raise
    return p.returncode, out, err


def run_until_result(cmd, cwd=None, timeout=1200, env=None):
    """run() for a CLI that prints stream-json and can then sit for minutes without exiting (cursor-agent did, with its
    work already done, until the timeout threw the answer away). Stops at the `result` line and kills the group.
    Returns the parsed result event or None, the stdout so far, and stderr."""
    with tempfile.TemporaryFile('w+', errors='replace') as errfile:
        p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errfile, text=True,
                             errors='replace', start_new_session=True, env=env)
        lines, found, finished = [], [], threading.Event()

        def pump():
            for line in p.stdout:
                lines.append(line)
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and d.get('type') == 'result':
                    found.append(d)
                    break
            finished.set()

        threading.Thread(target=pump, daemon=True).start()
        try:
            in_time = finished.wait(timeout)
            p.wait(timeout=2 if in_time else 0)
        except subprocess.TimeoutExpired:
            pass
        finally:  # also on Ctrl-C: a --write run left behind would keep editing the repo
            try:
                os.killpg(p.pid, signal.SIGKILL)  # its own group (start_new_session), so nothing else can be in it
            except OSError:
                pass
            p.wait()
        if not in_time:
            raise subprocess.TimeoutExpired(cmd, timeout)
        errfile.seek(0)
        return (found[0] if found else None), ''.join(lines), errfile.read()


def kimi_usage(session):
    """Token totals for a kimi session, summed from the per-turn usage records in its wire logs."""
    tot = {'input': 0, 'output': 0, 'cache_read': 0}
    if not session:
        return tot
    for path in glob.glob(os.path.join(HOME, '.kimi-code', 'sessions', '*', session, 'agents', '*', 'wire.jsonl')):
        try:
            for line in open(path):
                if '"usage.record"' not in line:
                    continue
                d = json.loads(line)
                if d.get('usageScope', 'turn') != 'turn':
                    continue
                u = d.get('usage') or {}
                tot['input'] += u.get('inputOther', 0) + u.get('inputCacheCreation', 0)
                tot['output'] += u.get('output', 0)
                tot['cache_read'] += u.get('inputCacheRead', 0)
        except (OSError, ValueError):
            continue
    return tot


@functools.lru_cache(maxsize=1)
def codex_hook_flag():
    flag = '--dangerously-bypass-hook-trust'
    try:
        help_text = subprocess.run(['codex', 'exec', '--help'], capture_output=True, text=True,
                                   stdin=subprocess.DEVNULL, timeout=5, check=True).stdout
        return [flag] if re.search(r'(?<![\w-])' + re.escape(flag) + r'(?![\w-])', help_text) else []
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return []


def codex_model():
    try:
        import tomllib                             # Python 3.11+
        with open(os.path.join(HOME, '.codex', 'config.toml'), 'rb') as f:
            return tomllib.load(f).get('model')
    except (ImportError, OSError, ValueError):
        return None


def review_prompt(cwd, base, focus):
    def git(*args, check=True):
        r = subprocess.run(['git', '-C', cwd, *args], capture_output=True, text=True, errors='replace', timeout=60)
        if check and r.returncode != 0:
            raise SystemExit(f'git {" ".join(args)} failed: {r.stderr.strip()}')
        return r.stdout if r.returncode == 0 else None
    def diff_of(*args):
        # --no-relative: with diff.relative set, a review started in a subfolder would leave out the rest of the repo
        return git('diff', '--no-relative', *args)

    def new_files():
        return [f for f in git('ls-files', '-z', '--others', '--exclude-standard').split('\0') if f]
    has_head = git('rev-parse', '--verify', '-q', 'HEAD', check=False) is not None
    before = new_files()
    # no commits yet: what is staged, then the edits made on top of it
    local = diff_of('HEAD') if has_head else diff_of('--cached') + diff_of()
    branch = diff_of(f'{base}...HEAD') if base else ''
    names = sorted(set((diff_of('--name-only', 'HEAD') if has_head
                        else diff_of('--cached', '--name-only') + diff_of('--name-only'))
                       .splitlines() + (diff_of('--name-only', f'{base}...HEAD').splitlines() if base else [])))
    # listed on both sides of the diff: a file staged or unstaged while it was read is still in one of them
    untracked = sorted(set(before) | set(new_files()))
    diff = local + branch  # uncommitted work first: it is what a cut would otherwise lose
    if not diff.strip() and not untracked:
        raise SystemExit('--review: no changes to review')
    global UNTRACKED, UNLISTED, DIFF_SECRET
    DIFF_SECRET = secret_scan(diff, 'diff') if len(diff) > MAX_DIFF else None  # a cut can split a token
    # The prompt tells a reviewer with tools to read the new files, so their text counts as sent.
    DIFF_SECRET = DIFF_SECRET or next(filter(None, (untracked_secret(cwd, rel) for rel in untracked[:MAX_NEW])), None)
    global DIFF_CUT, UNNAMED
    DIFF_CUT = len(diff) > MAX_DIFF
    UNNAMED = max(0, len(names) - MAX_NAMES) if DIFF_CUT else 0
    if DIFF_CUT:
        diff = (diff[:MAX_DIFF] + f'\n[diff cut at {MAX_DIFF} characters. Changed files, read any the diff above does '
                f'not cover: {", ".join(names[:MAX_NAMES])}]\n')
    UNTRACKED, UNLISTED = untracked[:MAX_NEW], max(0, len(untracked) - MAX_NEW)
    extra = (f'\nNew untracked files (read them): {", ".join(UNTRACKED)}'
             + (f' (and {UNLISTED} more, not listed)' if UNLISTED else '') + '\n') if untracked else ''
    return (REVIEW_BRIEF + (f'\nFocus: {focus.strip()}\n' if focus.strip() else '') + extra +
            f'\nRepository: {cwd}\n\n```diff\n{diff}```\n')


GEMINI_REVIEW = 'vertex:gemini-4-neon'  # automatic extra review pass on Acme folders (owner, 19 Nov 2026;
# Neon replaced Argon 8 Dec 2026: "stop using argon and start using neon for code review and code execution")
UNTRACKED = []  # set by review_prompt; vertex cannot open files, so it gets their text inline
UNLISTED = 0    # new files past MAX_NEW: the reviewer is never told about them
MAX_NAMES = 200  # changed files named after a cut diff
UNNAMED = 0     # changed files past MAX_NAMES when the diff was cut: neither their diff nor their name was sent
STAMP_MOVED = None      # set by main(): says whether the tree differs from the one recorded for the stamp
INLINE_MOVED = False    # the tree had moved by the time the new files were read for a reviewer without tools
DIFF_SECRET = None
DIFF_CUT = False    # the diff was cut: a reviewer with tools reads the rest itself, one without never sees it
INLINE_CUT = False  # the inline copy of the new files was cut, or left a file out


def untracked_text(cwd, names):
    """(name, text) for each new file that is a plain text file inside cwd. At most 2 MB of each is read."""
    for rel in names:
        path = os.path.join(cwd, rel)
        try:
            if os.path.islink(path) or not os.path.isfile(path) or not os.path.realpath(path).startswith(cwd + os.sep):
                continue
            with open(path, errors='replace') as f:
                body = f.read(2_000_000)
        except OSError:
            continue
        if '\0' not in body:
            yield rel, body


def untracked_secret(cwd, rel):
    """Where a possible secret sits in one new text file, read to its end in 2 MB pieces that overlap."""
    path = os.path.join(cwd, rel)
    try:
        if os.path.islink(path) or not os.path.isfile(path) or not os.path.realpath(path).startswith(cwd + os.sep):
            return None
        with open(path, errors='replace') as f:
            body = f.read(2_000_000)
            if '\0' in body:
                return None                        # not text: untracked_text leaves it out too
            first = True
            while body:
                hit = secret_scan(body, rel)
                if hit:
                    return hit if first else rel   # line numbers only hold in the first piece
                more = f.read(2_000_000)
                if not more:
                    return None
                body, first = body[-4096:] + more, False   # a token can straddle two pieces
    except OSError:
        return None
    return None


def inline_untracked(cwd):
    global INLINE_CUT, INLINE_MOVED
    out, used = [], 0
    shown = dict(untracked_text(cwd, UNTRACKED))
    # The new files are read off the disk here, after the tree for the stamp was recorded: an edit in between
    # would be reviewed but not stamped, or stamped but not reviewed.
    INLINE_MOVED = bool(shown) and STAMP_MOVED is not None and bool(STAMP_MOVED())
    INLINE_CUT = len(shown) < len(UNTRACKED)       # a link, a binary or an unreadable file is not inlined
    for rel, body in shown.items():
        secret = untracked_secret(cwd, rel)
        if secret:
            return '', secret
        INLINE_CUT = INLINE_CUT or len(body) >= 2_000_000 or len(body) > MAX_INLINE - used
        body = body[:max(0, MAX_INLINE - used)]
        used += len(body)
        out.append(f'\n--- new file {rel} ---\n{body}\n')
        if used >= MAX_INLINE:
            INLINE_CUT = INLINE_CUT or len(out) < len(shown)
            out.append(f'\n[new files cut at {MAX_INLINE} characters]\n')
            break
    return ''.join(out), None


def unseen_by_vertex():
    """Why a reviewer without tools did not get the whole change, or ''. Its stamp would cover the whole tree."""
    return ('the diff was cut' if DIFF_CUT else 'not every new file fitted inline' if INLINE_CUT
            else f'{UNLISTED} new file(s) were not listed' if UNLISTED
            else 'a file changed while the new files were being read' if INLINE_MOVED else '')


def hidden_edits(cwd):
    """Tracked files marked assume-unchanged or skip-worktree that differ from the index. `git diff` leaves them out,
    while the stamp's tree has them, so a stamp would cover edits the reviewer never saw."""
    def git(*args):
        return subprocess.run(['git', '-C', cwd, *args], capture_output=True, text=True, errors='replace', timeout=60).stdout
    top = git('rev-parse', '--show-toplevel').strip() or cwd
    filemode = git('config', '--type=bool', '--get', 'core.fileMode').strip() != 'false'
    out = []
    for entry in subprocess.run(['git', '-C', top, 'ls-files', '-v', '-z'], capture_output=True, text=True,
                                errors='replace', timeout=60).stdout.split('\0'):
        if not (entry[:1].islower() or entry[:1] == 'S'):
            continue
        name = entry[2:]
        if not os.path.lexists(os.path.join(top, name)):
            if entry[:1] != 'S':
                out.append(name)                   # deleted on disk, and git was told not to look
            continue
        staged = subprocess.run(['git', '-C', top, 'ls-files', '-s', '--', name], capture_output=True, text=True,
                                errors='replace', timeout=60).stdout.split()
        on_disk = subprocess.run(['git', '-C', top, 'hash-object', '--', name], capture_output=True, text=True,
                                 errors='replace', timeout=60).stdout.strip()
        if len(staged) < 2 or staged[1] != on_disk:
            out.append(name)
        elif filemode and staged[0] in ('100644', '100755'):
            st = os.lstat(os.path.join(top, name))     # an executable bit flipped is a change too
            if not stat.S_ISLNK(st.st_mode) and staged[0] != ('100755' if st.st_mode & 0o100 else '100644'):
                out.append(name)
    return out


def vertex_call(model, prompt, timeout):
    """One generateContent call on Vertex. Returns (ok, text, usage, err)."""
    import urllib.request, urllib.error
    tok = subprocess.run(['gcloud', 'auth', 'print-access-token', '--account', VERTEX_ACCOUNT],
                         capture_output=True, text=True, timeout=60)
    token = tok.stdout.strip()
    if tok.returncode != 0 or not token:
        return False, '', {}, f'gcloud token for {VERTEX_ACCOUNT} failed: {tok.stderr.strip()[-300:]}'
    host = 'aiplatform.googleapis.com' if VERTEX_LOCATION == 'global' else f'{VERTEX_LOCATION}-aiplatform.googleapis.com'
    url = (f'https://{host}/v1/projects/{VERTEX_PROJECT}/locations/{VERTEX_LOCATION}'
           f'/publishers/google/models/{model}:generateContent')
    body = {'contents': [{'role': 'user', 'parts': [{'text': prompt}]}],
            'generationConfig': {'maxOutputTokens': 65536, 'thinkingConfig': {'thinkingLevel': 'high'}}}
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method='POST',
                                 headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.load(r)
    except urllib.error.HTTPError as e:
        return False, '', {}, f'HTTP {e.code}: {e.read().decode(errors="replace")[:1500]}'
    except (urllib.error.URLError, ValueError, TimeoutError) as e:
        return False, '', {}, str(e)[:500]
    cands = d.get('candidates') or [{}]
    parts = ((cands[0].get('content') or {}).get('parts')) or []
    text = ''.join(p.get('text', '') for p in parts if isinstance(p, dict) and not p.get('thought')).strip()
    u = d.get('usageMetadata') or {}
    usage = {'input': u.get('promptTokenCount', 0), 'output': u.get('candidatesTokenCount', 0),
             'thinking': u.get('thoughtsTokenCount', 0), 'billed_to': f'GCP credits ({VERTEX_PROJECT})'}
    price = VERTEX_PRICE.get(model)
    if price:
        usage['cost'] = round((usage['input'] * price[0] + (usage['output'] + usage['thinking']) * price[1]) / 1e6, 4)
    reason = cands[0].get('finishReason')
    ok = bool(text) and reason in (None, 'STOP', 'MAX_TOKENS')
    return ok, text, usage, '' if ok else f'finishReason={reason} {json.dumps(d)[:800]}'


def attempt(entry, prompt, cwd, network, timeout, write):
    t0 = time.time()
    kind, _, model = entry.partition(':')
    usage, text, err, ok = {}, '', '', False
    if kind == 'codex':
        fd, last_path = tempfile.mkstemp(suffix='.txt')
        os.close(fd)
        scratch = None
        try:
            if write:
                sandbox, run_dir = 'workspace-write', cwd
            elif network:
                # Codex needs workspace-write for network access; point it at an empty temp dir so it
                # cannot modify the project. It can still read the project by absolute path.
                scratch = tempfile.mkdtemp(prefix='second-opinion-')
                sandbox, run_dir = 'workspace-write', scratch
                prompt = f'The project to look at is {cwd} (read it by absolute path; do not modify it).\n\n' + prompt
            else:
                sandbox, run_dir = 'read-only', cwd
            cmd = ['codex', 'exec', '--skip-git-repo-check', *codex_hook_flag(),
                   '-C', run_dir, '-o', last_path, '-s', sandbox]
            if not write:
                # lean: skip plugins, MCP servers and hooks (~7k tokens on every call); keep auth and the model
                cmd += ['--ignore-user-config', '-c', 'project_doc_max_bytes=131072',
                        '-c', f'model_reasoning_effort={CODEX_EFFORT}']
            # codex:<model> picks the model (e.g. codex:gpt-6.1-sol for coding); plain codex keeps the config's model
            if model or (not write and codex_model()):
                cmd += ['-m', model or codex_model()]
            if network:
                cmd += ['-c', 'sandbox_workspace_write.network_access=true']
            if not write:
                # without --write, only the empty scratch dir may be written: no /tmp, no $TMPDIR
                cmd += ['-c', 'sandbox_workspace_write.exclude_slash_tmp=true', '-c', 'sandbox_workspace_write.exclude_tmpdir_env_var=true']
            cmd.append('-')  # prompt on stdin, so it can never be parsed as a flag
            code, out, stderr = run(cmd, stdin_text=prompt, timeout=timeout)
            with open(last_path) as f:
                text = f.read().strip()
        finally:
            os.remove(last_path)
            if scratch:
                subprocess.run(['rm', '-rf', scratch])
        ok = code == 0 and bool(text)
        m = re.search(r'tokens used\s+([\d,]+)', stderr)
        usage = {'total': int(m.group(1).replace(',', ''))} if m else {}
        err = '' if ok else (stderr + out)[-2000:]
    elif kind == 'vertex':
        # Acme's GCP credits, so only on Acme folders (main() also keeps it off every other ladder).
        if not client_folder(cwd):
            return False, '', dict(provider=kind, model=model, ok=False, secs=0, usage={}, quota=False,
                                   error='skipped: vertex bills Acme\'s GCP credits, Acme folders only')
        if write:
            return False, '', dict(provider=kind, model=model, ok=False, secs=0, usage={}, quota=False,
                                   error='skipped: vertex has no tools, so it cannot --write')
        note = ('\nYou have no tools and cannot open files: judge from the diff and file text below. '
                'Say "cannot confirm" rather than guess when a finding depends on code you cannot see.\n')
        extra, secret = inline_untracked(cwd)
        if secret:
            return False, '', dict(provider=kind, model=model, ok=False, secs=0, usage={}, quota=False,
                                   error=f'skipped: possible secret at {secret}')
        ok, text, usage, err = vertex_call(model or 'gemini-4-neon', note + prompt + extra, timeout)
    elif kind == 'agy':
        if network:
            return False, '', dict(provider=kind, model=model, ok=False, secs=0, usage={}, quota=False,
                                   error='skipped: agy cannot combine --network with its sandbox')
        # -p takes the prompt as a flag value, so a prompt starting with '--' stays a prompt.
        # No --sandbox: agy's own sandbox wraps each command in sandbox-exec, which cannot nest inside ours
        # (sandbox_apply: Operation not permitted), so its tools would all fail. Our sandbox is the sole guard.
        scratch = tempfile.mkdtemp(prefix='agy-')
        secrets = []
        try:
            extra, secrets = agy_login_home(scratch)
            cmd = sandbox_cmd('agy', cwd, write, scratch) + [
                   cli_bin('agy'), '-p', prompt, '--model', model, '--output-format', 'json', '--add-dir', cwd,
                   '--dangerously-skip-permissions']
            code, out, stderr = run(cmd, cwd=cwd, timeout=timeout, env=child_env('agy', scratch, extra))
        finally:
            subprocess.run(['rm', '-rf', scratch])
        try:
            d = json.loads(out)
            text, usage = (d.get('response') or '').strip(), d.get('usage', {})
            ok = d.get('status') == 'SUCCESS' and bool(text)
        except ValueError:
            text, ok = '', False
        err = '' if ok else (stderr + out)
        for secret in filter(None, secrets):  # a tool or the CLI could echo its login, and errors get printed
            text = text.replace(secret, '[token]')
            err = err.replace(secret, '[token]')
        err = err[-2000:]
    elif kind == 'dsh':
        # dsh reads the key from DEEPSEEK_API_KEY; fall back to the keychain when the caller's shell
        # did not load ~/.zprofile. The model comes from DSH_MODEL, read by ~/.dsh/profiles/headless/cordis.patch.yml.
        # dsh enforces read-only AND workspace-write by wrapping each shell command in its own sandbox-exec, which
        # cannot nest inside ours (sandbox_apply: Operation not permitted) — so in read-only mode its shell/read
        # tools all fail and it cannot open a file to confirm a finding. Run it danger-full-access in both modes and
        # let OUR sandbox be the sole guard: it denies writes to the project and $HOME (re-allowing them only with
        # --write) and reads outside the repo, which holds whatever dsh's own mode would have.
        extra = dict(DSH_MODEL=model or 'deepseek-v4-pro', DSH_TELEMETRY_DISABLED='1',
                     DSH_PERMISSION_MODE='danger-full-access')
        if DSH_EFFORT:  # thinking level, read by the headless profile patch (default high); ~88% of output is thinking
            extra['DSH_EFFORT'] = DSH_EFFORT
        if not os.environ.get('DEEPSEEK_API_KEY'):
            k = stored_key('deepseek-api', 'DEEPSEEK_API_KEY')
            if k:
                extra['DEEPSEEK_API_KEY'] = k
        task = prompt if not prompt.lstrip().startswith('-') else 'Task:\n' + prompt  # never parsed as a flag
        scratch = tempfile.mkdtemp(prefix='dsh-')  # one private temp dir, never all of /tmp or another run's worktree
        cmd = sandbox_cmd('dsh', cwd, write, scratch) + [
               cli_bin('dsh'), '--profile', 'headless', task]
        try:
            code, out, stderr = run(cmd, cwd=cwd, timeout=timeout, env=child_env('dsh', scratch, extra))
        finally:
            subprocess.run(['rm', '-rf', scratch])
        text = out.strip()
        ok = code == 0 and bool(text)
        err = '' if ok else (stderr + out)[-2000:]
    elif kind == 'kimi':
        # The config (~/.kimi-code/config.toml) reads the key from MOONSHOT_API_KEY; fall back to the
        # keychain when the caller's shell did not load ~/.zprofile. Prompt mode runs every tool without
        # asking (and refuses --auto), so the sandbox profile is the only write guard.
        # a private temp dir even with --write, so it cannot touch other runs' worktrees under /tmp
        scratch = tempfile.mkdtemp(prefix='kimi-')
        extra = {}
        if not os.environ.get('MOONSHOT_API_KEY'):
            k = stored_key('kimi-api', 'MOONSHOT_API_KEY')
            if k:
                extra['MOONSHOT_API_KEY'] = k
        task = prompt if not prompt.lstrip().startswith('-') else 'Task:\n' + prompt  # never parsed as a flag
        # --skills-dir: only the core and shared skills sync-agents.py links in, not the ~100 in ~/.agents/skills
        cmd = sandbox_cmd('kimi', cwd, write, scratch) + [cli_bin('kimi'), '-p', task,
               '-m', model or 'kimi-k3', '--output-format', 'stream-json',
               '--skills-dir', os.path.join(HOME, '.kimi-code', 'skills')]
        try:
            code, out, stderr = run(cmd, cwd=cwd, timeout=timeout, env=child_env('kimi', scratch, extra))
        finally:
            subprocess.run(['rm', '-rf', scratch])
        session = None
        for line in out.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get('role') == 'assistant' and isinstance(d.get('content'), str) and d['content'].strip():
                text = d['content'].strip()  # the last assistant message with text is the answer
            if d.get('type') == 'session.resume_hint':
                session = d.get('session_id')
        usage = kimi_usage(session)
        ok = code == 0 and bool(text)
        err = '' if ok else (stderr + out)[-2000:]
    elif kind == 'grok':
        # Headless grok needs --always-approve to use tools at all, so like kimi the sandbox is the only write
        # guard: everywhere is denied but ~/.grok, the project (only with --write) and a private scratch dir.
        # a private temp dir even with --write, so it cannot touch other runs' worktrees under /tmp
        scratch = tempfile.mkdtemp(prefix='grok-')
        task = prompt if not prompt.lstrip().startswith('-') else 'Task:\n' + prompt  # never parsed as a flag
        cmd = sandbox_cmd('grok', cwd, write, scratch) + [cli_bin('grok'), '-p', task,
               '-m', model or 'grok-4.7', '--always-approve', '--output-format', 'json', '--cwd', cwd]
        try:
            code, out, stderr = run(cmd, cwd=cwd, timeout=timeout, env=child_env('grok', scratch))
        finally:
            subprocess.run(['rm', '-rf', scratch])
        try:
            d = json.loads(out)
            text = (d.get('text') or '').strip()
            u = d.get('usage') or {}
            usage = {'input': u.get('input_tokens', 0), 'output': u.get('output_tokens', 0),
                     'cache_read': u.get('cache_read_input_tokens', 0), 'turns': d.get('num_turns'),
                     'cost': d.get('total_cost_usd')}  # notional on the plan; it counts against the weekly pool
            ok = code == 0 and bool(text) and d.get('stopReason') != 'error'
        except ValueError:
            ok = False
        err = '' if ok else (stderr + out)[-2000:]
    elif kind == 'cursor':
        # The sandbox denies the keychain, so the login goes in by env (the same token `cursor-agent login` stored).
        # Its own sandbox is off because sandbox-exec cannot nest in ours, so ours is the sole guard, and --force
        # only skips prompts inside it. HOME is a throwaway under scratch: ~/.cursor holds chats from every project
        # and stays denied, and with a denied home its edit tool writes the file and then never returns (3 Nov 2026).
        if IS_LINUX:
            return False, '', dict(provider=kind, model=model, ok=False, secs=0, usage={}, quota=False,
                                   error='skipped: the cursor route is Mac only')
        scratch = tempfile.mkdtemp(prefix='cursor-')
        secrets = [os.environ.get('CURSOR_API_KEY', '')]
        try:
            os.mkdir(os.path.join(scratch, 'home'))
            extra = {'HOME': os.path.join(scratch, 'home'),
                     'AGENT_CLI_CREDENTIAL_STORE': 'memory'}  # otherwise it dies saving its login to the denied keychain
            if not secrets[0]:
                k = os.environ.get('CURSOR_AUTH_TOKEN') or stored_key('cursor-access-token', 'CURSOR_AUTH_TOKEN')
                if k:
                    extra['CURSOR_AUTH_TOKEN'] = k
                    secrets.append(k)
            task = prompt if not prompt.lstrip().startswith('-') else 'Task:\n' + prompt  # never parsed as a flag
            cmd = sandbox_cmd('cursor', cwd, write, scratch) + [
                   os.path.realpath(cli_bin('cursor-agent')), '-p', task, '--output-format', 'stream-json',
                   '--model', model or 'composer-2.5', '--workspace', cwd, '--trust', '--force', '--sandbox', 'disabled']
            cmd += [] if write else ['--mode', 'ask']
            d, out, stderr = run_until_result(cmd, cwd=cwd, timeout=timeout, env=child_env('cursor', scratch, extra))
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        if d:
            text = (d.get('result') or '').strip()
            u = d.get('usage') or {}
            usage = {'input': u.get('inputTokens', 0), 'output': u.get('outputTokens', 0),
                     'cache_read': u.get('cacheReadTokens', 0)}
        ok = bool(d) and bool(text) and not d.get('is_error')
        err = '' if ok else (stderr + out)
        for secret in filter(None, secrets):  # a tool or the CLI could echo its login, and errors get printed
            text = text.replace(secret, '[token]')
            err = err.replace(secret, '[token]')
        err = err[-2000:]
    elif kind == 'muse':
        # Like codex, NOT wrapped in our sandbox-exec: Muse reads its login from the macOS keychain and refuses to start
        # unless every folder above ~/.local/share/muse is readable, which our read wall denies. Muse's own guards
        # stand in: its file tools are rooted at --workspace (paths outside it, and credential paths, are refused),
        # its shell runs in its own sandbox, and without --write both its edit tools and its shell are switched off,
        # so a review can read the project and nothing else. Contributor mode is forced off on every run, so Meta
        # does not train on the code. Meta's transport drops ("network connection could not be opened", 27 Oct) fail
        # the attempt and the ladder moves on rather than waiting minutes for Meta to recover.
        scratch = tempfile.mkdtemp(prefix='muse-')
        try:
            prompt_path = os.path.join(scratch, 'prompt.md')  # a file, so the prompt can never be parsed as a flag
            with open(prompt_path, 'w') as f:
                f.write(prompt)
            cmd = [muse_bin(), 'exec', '--json', '--approval-mode', 'never', '--model', model or 'muse-wonder-full-1.0',
                   '--reasoning-effort', 'high', '--contributor-mode', 'off', '--workspace', cwd,
                   '--prompt-file', prompt_path, '--no-foreign-personal-context', '--disable-request-user-input']
            # Muse's shell may reach the network through its proxy by default; restrict it unless --network
            cmd += [] if network else ['--disable-web-tools', '--sandbox-network', 'restricted']
            cmd += [] if write else ['--disable-write', '--disable-shell']
            code, out, stderr = run(cmd, cwd=cwd, timeout=timeout, env=child_env('muse', scratch))
        finally:
            subprocess.run(['rm', '-rf', scratch])
        terminal = None
        for line in out.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            p = d.get('payload') if isinstance(d.get('payload'), dict) else {}
            if d.get('payload_type') == 'run.terminal.completed' or p.get('kind') == 'run_terminal':
                text, terminal = (p.get('text') or '').strip(), p.get('terminal')
                if terminal != 'completed':
                    err += f'terminal={terminal} {p.get("reason")} {p.get("text") or ""}'
            if d.get('payload_type') == 'run.usage':
                models = p.get('models')
                m = models[0] if isinstance(models, list) and models and isinstance(models[0], dict) else {}
                usage = {'input': m.get('input_tokens', 0), 'output': m.get('output_tokens', 0),
                         'cache_read': m.get('cached_tokens', 0), 'turns': m.get('calls'),
                         'allowance': p.get('allowance')}  # the plan's 5-hour and weekly used_percent
        ok = code == 0 and terminal == 'completed' and bool(text)
        windows = (usage.get('allowance') or {}) if isinstance(usage.get('allowance'), dict) else {}
        if not ok and any(isinstance(w, dict) and (w.get('used_percent') or 0) >= 100 for w in windows.values()):
            err += ' allowance quota exhausted'
        if not ok and terminal is None:
            err += ' no terminal event: ' + out[-500:]  # only when Muse sent no answer, so model text can't fake a quota hit
        err = '' if ok else (err + ' ' + stderr)[-2000:]
    elif kind == 'opencode':
        scratch = tempfile.mkdtemp(prefix='opencode-')
        extra = {}
        if model.startswith('openrouter/') and not os.environ.get('OPENROUTER_API_KEY'):
            # Claude's Bash and launchd hooks don't run ~/.zprofile, where the key is exported; without it OpenCode
            # fails at once with "UnknownError: Unexpected server error" (4 Dec 2026)
            k = stored_key('openrouter-api', 'OPENROUTER_API_KEY') or login_shell_var('OPENROUTER_API_KEY')
            if k:
                extra['OPENROUTER_API_KEY'] = k
        cmd = sandbox_cmd('opencode', cwd, write, scratch) + [
               cli_bin('opencode'), 'run', '--dir', cwd, '--format', 'json', '-m', model] + (['--auto'] if write else [])
        try:
            # cwd=cwd so the sandboxed process starts in a readable dir (a denied cwd crashes it at startup)
            code, out, stderr = run(cmd, cwd=cwd, stdin_text=prompt, timeout=timeout,
                                    env=child_env('opencode', scratch, extra))
        finally:
            subprocess.run(['rm', '-rf', scratch])
        texts, last_msg, tot = {}, None, {'input': 0, 'output': 0, 'cache_read': 0, 'cost': 0.0}
        for line in out.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            part = d.get('part') or {}
            if d.get('type') == 'text':
                texts.setdefault(part.get('messageID'), []).append(part.get('text', ''))
                last_msg = part.get('messageID')
            if d.get('type') == 'step_finish':
                tk = part.get('tokens') or {}
                tot['input'] += tk.get('input', 0)
                tot['output'] += tk.get('output', 0)
                tot['cache_read'] += (tk.get('cache') or {}).get('read', 0)
                tot['cost'] += part.get('cost') or 0
            if d.get('type') == 'error':
                e = d.get('error') if isinstance(d.get('error'), dict) else {}
                msg = (e.get('data') or {}).get('message') if isinstance(e.get('data'), dict) else None
                err += (f"{e.get('name', 'error')}: {msg}" if msg else json.dumps(d))[:500] + ' '
        text, usage = ''.join(texts.get(last_msg, [])).strip(), tot
        ok = code == 0 and bool(text)
        # the provider's error goes last, so the 300-char tail in the usage line keeps it over sandbox noise
        err = '' if ok else (stderr + ' ' + err)[-2000:]
    else:
        raise SystemExit(f'unknown ladder entry: {entry}')
    return ok, text, dict(provider=kind, model=model or 'default', ok=ok, secs=round(time.time() - t0),
                          usage=usage, quota=bool(QUOTA.search(err)), error=err[-300:])


def review_stamp(cwd, base):
    """Capture one snapshot before dispatch, including the parallel review."""
    def warn(exc):
        print('review stamp: ' + ' '.join(str(exc).splitlines()), file=sys.stderr)

    try:
        import importlib.util
        root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
        if not os.path.isdir(os.path.join(root, 'hooks')):
            root = os.path.dirname(POLICY_FILE)
        spec = importlib.util.spec_from_file_location('reviews', os.path.join(root, 'hooks', 'reviews.py'))
        reviews = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(reviews)
        tree = reviews.tree(cwd)
        top = os.path.realpath(reviews.git(cwd, 'rev-parse', '--show-toplevel'))
        if top != os.path.realpath(cwd):
            # The tree id covers the whole repository, the list of new files only --cwd.
            inside = os.path.relpath(os.path.realpath(cwd), top) + os.sep
            missed = [n for n in reviews.git(top, 'ls-files', '-o', '--exclude-standard', '-z').split('\0')
                      if n and not n.startswith(inside)]
            if missed:
                raise RuntimeError(f'{len(missed)} new file(s) outside --cwd are not in this review, so it is '
                                   'not stamped; run it from the repository root')
    except Exception as exc:
        warn(exc)
        return None

    def stamp(entry, info):
        try:
            reviews.record(cwd, entry, base or None, info.get('secs'), tree)
        except Exception as exc:
            warn(exc)

    def moved():
        try:
            return reviews.tree(cwd) != tree
        except Exception:
            return True
    stamp.moved = moved
    return stamp


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('prompt_file', nargs='?')
    ap.add_argument('--usage', action='store_true', help='show runs per quota and each pool\'s current order, then exit')
    ap.add_argument('--cwd', default=os.getcwd())
    ap.add_argument('--network', action='store_true', help='allow network, e.g. for gh')
    ap.add_argument('--ladder', default=','.join(LADDER))
    ap.add_argument('--timeout', type=int, default=1200)
    ap.add_argument('--policy', choices=['auto', 'confidential', 'vault', 'open', 'personal'], default='auto',
                    help='auto reads model-policy.json for --cwd (default); unmatched folders are confidential')
    ap.add_argument('--confidential', action='store_true', help='same as --policy confidential')
    ap.add_argument('--write', action='store_true', help='allow edits inside --cwd only (use a disposable worktree)')
    ap.add_argument('--review', action='store_true', help='review the git diff in --cwd (uncommitted changes)')
    ap.add_argument('--base', default='', help='with --review: also review BASE...HEAD (the branch so far)')
    ap.add_argument('--codex-effort', choices=['low', 'medium', 'high', 'xhigh'], default='medium')
    ap.add_argument('--dsh-effort', choices=['off', 'low', 'high', 'max'], default='',
                    help='DeepSeek thinking level (default: dsh\'s own, high); thinking is most of what dsh costs')
    ap.add_argument('--no-gemini', action='store_true',
                    help='Acme --review only: skip the automatic Gemini 4 Neon (Vertex) pass')
    a = ap.parse_args()
    if a.usage:
        return show_usage()
    if a.prompt_file is None:
        ap.error('PROMPT_FILE is required (use - for none)')
    global CODEX_EFFORT, DSH_EFFORT
    CODEX_EFFORT, DSH_EFFORT = a.codex_effort, a.dsh_effort
    prompt = ''
    if a.prompt_file != '-':
        with open(a.prompt_file) as f:
            prompt = f.read()
    secret = secret_scan(prompt, a.prompt_file)
    if a.base and not a.review:
        raise SystemExit('--base needs --review')
    stamp = None
    if a.review:
        # The tree is captured before the diff is read: an edit made in between is then in neither, or only in
        # the diff, and the stamp never covers text the reviewer did not get.
        stamp = review_stamp(os.path.realpath(a.cwd), a.base)
        prompt = review_prompt(os.path.realpath(a.cwd), a.base, prompt)
        if UNLISTED and stamp:
            # The stamp vouches for the whole tree, and the reviewer never hears of these files.
            print(f'review stamp: {UNLISTED} new file(s) past the first {MAX_NEW} are not in this review, so it is not '
                  'stamped; git add them (staged files are in the diff) or review in parts', file=sys.stderr)
            stamp = None
        if UNNAMED and stamp:
            print(f'review stamp: the diff was cut and {UNNAMED} changed file(s) past the first {MAX_NAMES} were not '
                  'even named, so the review is not stamped; review in parts (commit some, or use --base)',
                  file=sys.stderr)
            stamp = None
        hidden = hidden_edits(os.path.realpath(a.cwd)) if stamp else []
        if hidden:
            # git was told not to look at these, so the diff leaves their edits out while the stamp's tree has them.
            print(f'review stamp: {len(hidden)} edited file(s) are marked assume-unchanged or skip-worktree '
                  f'({", ".join(hidden[:3])}), so the diff leaves them out and the review is not stamped; clear the '
                  'mark with git update-index --no-assume-unchanged FILE', file=sys.stderr)
            stamp = None
        if stamp and stamp.moved():
            # An edit landed between the snapshot and the diff: the reviewer gets a tree the stamp does not name.
            print('review stamp: files changed while the review was put together, so it is not stamped; '
                  'run it again once the edits stop', file=sys.stderr)
            stamp = None
        global STAMP_MOVED
        STAMP_MOVED = stamp.moved if stamp else None
        secret = secret or DIFF_SECRET or secret_scan(prompt, 'review')
    given_cwd = a.cwd
    cwd = os.path.realpath(given_cwd)
    if '"' in cwd or '\\' in cwd:  # would break out of the quoted paths in the sandbox profile
        raise SystemExit('--cwd must not contain a double quote or a backslash')
    if not _safe(cwd):  # the root, $HOME (any case, case-insensitive FS), /Users, /Volumes or a temp root — not a project
        raise SystemExit(f'--cwd must be a real project directory, not the root or a protected location: {cwd}')
    ladder = expand_pools([e.strip() for e in a.ladder.split(',') if e.strip()], not client_folder(given_cwd))
    policy, allowed = policy_for(given_cwd)            # folder policy is the ceiling
    requested = 'confidential' if a.confidential else a.policy
    if requested != 'auto':  # overrides may only restrict: intersect, since the tiers are not strictly ordered
        allowed = set(allowed) & MAX_ROUTES[requested]  # nothing in common stays nothing: never widen to a default
        if RANK[requested] < RANK[policy]:
            policy = requested
    if client_folder(given_cwd) and requested == 'auto' and allowed:   # a policy that allows nothing stays empty
        allowed = set(allowed) | {'vertex'}  # Acme: Gemini on the client's own Vertex credits (owner, 14 Nov 2026)
    ladder = [e for e in ladder if e.partition(':')[0] in allowed]
    if on_client_login() and not client_folder(given_cwd):
        raise SystemExit('CODEX_HOME=~/.codex-3 is the client\'s Codex seat: Acme folders only. '
                         'Use ~/.codex or ~/.codex-plus for anything else.')
    # Owner, 14 Nov 2026: use up the client seat first on every Codex run in Acme (reviews, builds, second
    # opinions), then fall back to the normal login. Was reviews only (10 Nov). The seat goes first even when the
    # caller set CODEX_HOME; the fallback is the caller's own login, or ~/.codex when the caller was on the seat.
    client_first = client_folder(given_cwd) and os.path.isdir(CLIENT_CODEX_HOME)
    fallback_home = None if on_client_login() else os.environ.get('CODEX_HOME')
    print(json.dumps({'policy': policy, 'allowed_routes': sorted(allowed), 'ladder': ladder}), file=sys.stderr)
    if not allowed:
        print('no outside route is allowed here: the policy for this folder and the one asked for share none',
              file=sys.stderr)
    app_task = 'build' if a.write else 'review' if a.review else 'ask'
    global _APP_REPORT
    _APP_REPORT = (bool(os.environ.get('MONOCODE_APP_ENDPOINT') and os.environ.get('MONOCODE_APP_TOKEN'))
                   and os.environ.get('SECOND_OPINION_NO_TALLY') != '1')  # probes show no row
    if _APP_REPORT:
        import atexit
        atexit.register(_app_runs_end)  # also runs after Ctrl-C (KeyboardInterrupt), which keeps its usual cleanup
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, _app_runs_end)
    # Owner, 19 Nov 2026: every Acme review also gets a Gemini pass (Neon since 8 Dec, was Argon) on the client's
    # Vertex credits, so no session has to remember it. It runs beside the ladder (one API call, no tools) and
    # prints as its own section.
    gemini = {}
    gemini_thread = None
    if (a.review and not a.write and not a.no_gemini and requested == 'auto' and client_folder(given_cwd)
            and 'vertex' in allowed
            and not (ladder and all(e.partition(':')[0] == 'vertex' for e in ladder)) and not paused(GEMINI_REVIEW)):
        # a vertex entry inside a longer ladder is only a fallback that a Codex success would skip: the parallel
        # pass replaces it. A vertex-only ladder (`--ladder vertex:...`) is left to run as asked.
        ladder = [e for e in ladder if e.partition(':')[0] != 'vertex']
        def _gemini():
            gemini_id = f'{os.getpid()}-{time.time_ns()}-g'
            app_report('start', gemini_id, GEMINI_REVIEW, app_task, a.timeout + 300)
            try:
                gemini['ok'], gemini['text'], gemini['info'] = attempt(GEMINI_REVIEW, prompt, cwd, False, a.timeout, False)
                if gemini['ok'] and EFFORT_ONLY.match(gemini['text'] or ''):
                    gemini['ok'] = False
                    gemini['info'] = dict(gemini['info'], ok=False, error='empty answer: only an effort line, or nothing')
            except Exception as e:  # never let the extra pass break the main review
                gemini['ok'], gemini['text'], gemini['info'] = False, '', dict(provider=GEMINI_REVIEW, ok=False, error=str(e)[:300])
            finally:
                app_report('end', gemini_id)
        if secret:
            print(json.dumps(dict(provider=GEMINI_REVIEW, ok=False, error=f'skipped: possible secret at {secret}')),
                  file=sys.stderr)
        else:
            gemini_thread = threading.Thread(target=_gemini, daemon=True)
            gemini_thread.start()

    def finish(code):
        if gemini_thread:
            gemini_thread.join(a.timeout + 120)
            info = gemini.get('info') or dict(provider=GEMINI_REVIEW, ok=False, error='timed out')
            print(json.dumps(info), file=sys.stderr)
            if gemini.get('ok'):
                cut = unseen_by_vertex()
                if stamp and code == 0 and not cut:                  # the extra pass alone does not make a failed
                    stamp(GEMINI_REVIEW, info)                       # run a review, nor does a cut one
                elif stamp and code == 0:
                    print(f'review stamp: {GEMINI_REVIEW} is not stamped, {cut}', file=sys.stderr)
                print('\n\n## Gemini 4 Neon review (Vertex, automatic Acme pass; it cannot open files, '
                      'so treat "cannot confirm" as a lead to check)\n')
                print(gemini['text'])
            else:
                print(f'\n\n## Gemini 4 Neon review: failed ({str(info.get("error", ""))[:200]})')
        return code

    runs = []
    snapshot = usage_snapshot()
    caller_home = os.environ.get('CODEX_HOME') or None  # an empty value is "not set"
    fix_first = sign_in_notes(ladder, snapshot)
    if fix_first:  # a route that fails below may only need its sign-in back: say so once, up front
        print(json.dumps({'fix_first': fix_first}), file=sys.stderr)
    for entry in ladder:
        if client_first and entry.partition(':')[0] == 'codex':
            runs.append((entry, CLIENT_CODEX_HOME, None))  # Acme: the client seat first ...
        # A second login about to reset with room left goes before the usual one (never in a client folder, and
        # never over a login the caller chose).
        spare_home = None if client_folder(given_cwd) or caller_home else burn_login(entry, snapshot)
        if spare_home:
            runs.append((entry, None, spare_home))
        runs.append((entry, None, None))                   # ... then the login the caller would get anyway
    for entry, codex_home, spare_home in runs:
        if codex_home:
            os.environ['CODEX_HOME'] = codex_home
        elif spare_home:
            os.environ['CODEX_HOME'] = spare_home
        elif client_first and fallback_home:
            os.environ['CODEX_HOME'] = fallback_home
        elif client_first or (caller_home is None and 'CODEX_HOME' in os.environ):
            os.environ.pop('CODEX_HOME', None)
        gate = f'skipped: possible secret at {secret}' if secret and entry.partition(':')[0] != 'codex' else ''
        gate = (gate or (review_off(entry) if a.review else '') or paused(entry)
                or (dsh_gate() if entry.partition(':')[0] == 'dsh' else '')
                or held_back(entry, snapshot))
        if gate:
            print(json.dumps(dict(provider=entry, ok=False, error=gate)), file=sys.stderr)
            continue
        run_id = f'{os.getpid()}-{time.time_ns()}'
        if a.write:
            tally('codex-3' if codex_home else entry, a.write, a.review, run_id, 'start')
        app_report('start', run_id, entry, app_task, a.timeout + 300)
        try:
            ok, text, info = attempt(entry, prompt, cwd, a.network, a.timeout, a.write)
        except (subprocess.TimeoutExpired, OSError) as e:
            ok, text, info = False, '', dict(provider=entry, ok=False, error=str(e)[:300])
        finally:
            app_report('end', run_id)
        if ok and EFFORT_ONLY.match(text or ''):
            # Seen 22 Dec 2026: a reviewer read the shared rules' effort gate, wrote only its "Effort: ..." line and
            # stopped. That is no answer: it must not stamp a review, and the next route gets its turn.
            ok, info = False, dict(info, ok=False, error='empty answer: only an effort line, or nothing')
        if codex_home:
            # 'codex-3', not 'codex': the seat running out must not mark the normal logins out in multimodel.py
            info['provider'], info['codex_home'] = 'codex-3', '~/.codex-3'
        elif spare_home:
            # its own name, so this login failing never reads as the usual login being out
            info['provider'], info['codex_home'] = 'codex-spare', spare_home.replace(HOME, '~', 1)
            info['note'] = 'login about to reset, used up first'
        print(json.dumps(info), file=sys.stderr)
        if ok:
            cut = unseen_by_vertex() if entry.partition(':')[0] == 'vertex' else ''
            if stamp and cut:
                print(f'review stamp: {entry} cannot open files and {cut}, so it is not stamped', file=sys.stderr)
            elif stamp:
                stamp(entry, info)
            tally('codex-3' if codex_home else entry, a.write, a.review, run_id)
            print(text)
            return finish(0)
        if a.write:
            tally('codex-3' if codex_home else entry, a.write, a.review, run_id, 'fail')
    return finish(1)


if __name__ == '__main__':
    sys.exit(main())
