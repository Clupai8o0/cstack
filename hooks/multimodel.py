#!/usr/bin/env python3
"""Keep coding multi-model on personal and open folders, and never wait on a stale quota date (owner, 9 Nov 2026).

An audit of the week to 9 Nov found Opus writing nearly all code (215 Opus subagents vs 21 DeepSeek and 3 Muse coding
runs) although the shared CLAUDE.md told sessions to hand pieces to outside models. Rules alone didn't change that, so:

  multimodel.py posttool        PostToolUse hook (Edit|Write|MultiEdit|NotebookEdit|Bash). Counts the code lines Claude
                                writes on a personal/open folder (model-policy.json) and the outside-model --write runs.
                                Warns the session (additionalContext) at 150 lines with no handoff, and again every 400
                                more lines since the last handoff or warning. When a second_opinion.py run reports a
                                quota error, it refreshes the quota probe and tells the session which routes answer.
  multimodel.py exempt "why"    From a session: stop the warnings for this session, with a reason the weekly audit shows.
  multimodel.py probe [--force] One-line probe of every builder route (both Codex logins included); cached 45 min.
                                The hook starts it in the background when the cache is old, so it never blocks.
  multimodel.py status          Print the cached quota state.
  multimodel.py audit [--days 7] [--write]
                                Weekly audit of Claude transcripts: per session on a personal/open folder, code lines
                                Claude wrote vs outside --write runs; flags sessions that skipped outside models.
                                --write prepends the report to the vault note and sends a notification (launchd, Mon).

Client and other confidential folders are skipped: there only Claude and Codex may work. Any failure in the hook exits 0
silently. MULTIMODEL_GUARD=off turns the hook off for one session.
"""
import concurrent.futures, contextlib, fcntl, glob, json, os, re, subprocess, sys, time

HOME = os.path.expanduser('~')
HERE = os.path.dirname(os.path.abspath(__file__))
SHARED = os.path.dirname(HERE)
POLICY = os.path.join(SHARED, 'model-policy.json')
REPORT = os.path.join(HOME, '.local', 'state', 'claude-multimodel', 'multimodel-audit.md')
SECOND_OPINION = os.path.join(SHARED, 'scripts', 'second_opinion.py')
PY = '/opt/homebrew/bin/python3' if os.path.exists('/opt/homebrew/bin/python3') else sys.executable  # 3.11+ (g35)
STATE = os.path.join(HOME, '.local', 'state', 'claude-multimodel')
QUOTA = os.path.join(STATE, 'quota.json')
EXEMPT_LOG = os.path.join(STATE, 'exempt.jsonl')
PROBE_DIR = os.path.expanduser(os.environ.get('CLUPAI_PROBE_DIR', '~/projects'))  # a folder whose policy lets every route run

# Owner, 9 Nov 2026: keep 150 / 400; lower both if the 16 Nov audit still shows many sessions skipping outside models.
FIRST_WARN = 150      # code lines with no outside handoff before the first warning
REPEAT_WARN = 400     # lines since the last handoff or warning before the next one
PROBE_TTL = 45 * 60   # seconds a probe result counts as fresh
ACTIVE = ('personal', 'open')
CODE_EXT = {'.py', '.js', '.jsx', '.ts', '.tsx', '.mjs', '.cjs', '.rs', '.go', '.swift', '.kt', '.java', '.c', '.h',
            '.cc', '.cpp', '.hpp', '.m', '.mm', '.rb', '.php', '.cs', '.dart', '.vue', '.svelte', '.astro', '.css',
            '.scss', '.sass', '.less', '.html', '.sql', '.sh', '.zsh', '.bash', '.lua', '.ex', '.exs', '.scala',
            '.gradle', '.toml', '.prisma', '.graphql', '.ipynb'}
# Builder routes in the order the shared CLAUDE.md tries them. 'codex-plus' is the second Codex login.
# codex-3 (the client's Team seat) is left out on purpose: Acme only, and this hook only acts on personal and open folders.
ROUTES = [('codex', 'codex', None), ('codex-plus', 'codex', os.path.join(HOME, '.codex-plus')),
          ('dsh', 'dsh:deepseek-flash', None), ('agy-gemini', 'agy:gemini-4-neon-high', None),
          ('agy', 'agy:claude-opus-5-5-high', None),
          ('opencode', 'opencode:openrouter/z-ai/glm-5.3', None), ('cursor', 'cursor:composer-2.5', None)]
# Cursor is last: it is kept for the owner's Grok bot (5 Dec 2026). Builders are picked by pool (route-balance.json).
# 'opencode' is OpenRouter for open models (owner, 4 Dec 2026); the probe uses cheap GLM-5.3 to check the key and credit.
# The probe uses agy's Claude model, which draws on a separate Antigravity quota from its Gemini models;
# routes listed in claude-shared/paused-routes.json are skipped by second_opinion.py.


def live_routes():
    """ROUTES without the ones paused-routes.json switches off (same prefix rule as second_opinion.py), so a paused
    builder is neither probed nor listed as out. No pause file pauses nothing. A broken one pauses every route, as
    in second_opinion.py: read as "nothing paused", it would quietly bring paid routes back."""
    try:
        with open(os.path.join(SHARED, 'paused-routes.json')) as f:
            rules = json.load(f).get('paused')
        if rules is None:
            rules = {}
    except FileNotFoundError:
        return list(ROUTES)
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(rules, dict):
        return []
    prefixes = tuple(rules)
    return [r for r in ROUTES if not r[1].startswith(prefixes)] if prefixes else list(ROUTES)


BUILDERS = {'codex': 'Codex', 'codex-plus': 'Codex', 'dsh': 'DeepSeek', 'agy-gemini': 'Gemini',
            'agy': 'Claude on Antigravity', 'opencode': 'OpenRouter'}


def builder_names():
    """'Codex, Gemini, Claude on Antigravity' for the routes that are switched on, Cursor left out (it goes last)."""
    names = []
    for name, _, _ in live_routes():
        if BUILDERS.get(name) and BUILDERS[name] not in names:
            names.append(BUILDERS[name])
    return ', '.join(names) or 'none switched on'


def probe_dir():
    """Where probes run: a personal folder, so every route is allowed to answer. PROBE_DIR when the policy calls it
    personal, else the first personal folder in the policy that exists. With neither, PROBE_DIR: then only the
    routes its policy allows can answer."""
    if policy_for(PROBE_DIR) == 'personal' and os.path.isdir(PROBE_DIR):
        return PROBE_DIR
    for rule in (_POLICY[0].get('rules', []) if _POLICY and isinstance(_POLICY[0], dict) else []):
        path = os.path.expanduser(str(rule.get('path', ''))) if isinstance(rule, dict) else ''
        if path and rule.get('policy') == 'personal' and os.path.isdir(path):
            return path
    return PROBE_DIR


# ---------- shared helpers ----------

_POLICY = []


def policy_for(path):
    """Policy of the longest model-policy.json rule that contains path; unlisted paths are confidential."""
    if not _POLICY:
        try:
            with open(POLICY) as f:
                _POLICY.append(json.load(f))
        except Exception:
            return 'confidential'
    pol = _POLICY[0]
    path = os.path.realpath(os.path.expanduser(path or ''))
    best, best_len = pol.get('default', 'confidential'), -1
    for rule in pol.get('rules', []):
        root = os.path.realpath(os.path.expanduser(rule.get('path', '')))
        if (path == root or path.startswith(root.rstrip('/') + '/')) and len(root) > best_len:
            best, best_len = rule.get('policy', best), len(root)
    return best


def project_name(path):
    p = os.path.realpath(path or '')
    m = re.search(r'/Documents/(?:projects/)?([^/]+)', p)
    return re.sub(r'-worktrees$', '', m.group(1)) if m else os.path.basename(p) or '?'


def is_code(path):
    return os.path.splitext(path or '')[1].lower() in CODE_EXT


def code_lines(tool, ti):
    """Lines of code a tool call writes; 0 for prose, config-free text and anything unknown."""
    if not isinstance(ti, dict):
        return 0
    path = ti.get('file_path') or ti.get('notebook_path') or ''
    if not is_code(path):
        return 0
    if tool == 'Write':
        text = ti.get('content') or ''
    elif tool == 'Edit':
        text = ti.get('new_string') or ''
    elif tool == 'MultiEdit':
        text = '\n'.join(e.get('new_string') or '' for e in ti.get('edits') or [] if isinstance(e, dict))
    elif tool == 'NotebookEdit':
        text = ti.get('new_source') or ''
    else:
        return 0
    return sum(1 for line in str(text).splitlines() if line.strip())


# second_opinion.py as the program a command runs (optionally after env assignments and a python), not as an
# argument of grep, sed, cat and the like.
RUNS_SO = re.compile(r'(?:^|[;&|(]\s*|\n\s*)(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*(?:\S*python3?(?:\.\d+)?\s+(?:-\S+\s+)*)?'
                     r'\S*second_opinion\.py\s')


def outside_write(command):
    """The builder routes of a second_opinion.py --write run in a Bash command, else []."""
    if not RUNS_SO.search(command) or not re.search(r'(?:^|\s)--write(?:\s|$)', command):
        return []
    routes = re.findall(r'--ladder[ =]+["\']?([^\s"\']+)', command)
    return [r.split(':')[0].strip('\\') for chunk in routes for r in chunk.split(',')] or ['default']


def safe(s):
    return re.sub(r'[^A-Za-z0-9_.-]', '_', s or 'none')[:80]


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w') as f:
        json.dump(data, f)
    os.replace(tmp, path)


def session_file(sid):
    return os.path.join(STATE, f'session-{safe(sid)}.json')


@contextlib.contextmanager
def locked(path):
    """Exclusive lock beside path, so parallel subagents of one session don't lose each other's counts."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.lock', 'w') as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# ---------- quota probe ----------

def probe_one(name, route, codex_home):
    prompt = os.path.join(STATE, 'probe-prompt.txt')
    # probes don't count as use for the pools, and test the named login itself (no usage-aware reorder or reserve)
    env = dict(os.environ, SECOND_OPINION_NO_TALLY='1', SECOND_OPINION_NO_USAGE='1')
    if codex_home:
        env['CODEX_HOME'] = codex_home
    else:
        env.pop('CODEX_HOME', None)   # the main login, also when this session itself runs on another one
    try:
        p = subprocess.run([PY, SECOND_OPINION, prompt, '--cwd', probe_dir(), '--ladder', route, '--timeout', '150'],
                           capture_output=True, text=True, timeout=180, env=env)
        last, allowed = {}, None
        for line in ((p.stdout or '') + '\n' + (p.stderr or '')).splitlines():
            if line.startswith('{') and '"provider"' in line:
                last = json.loads(line)
            elif line.startswith('{') and '"allowed_routes"' in line:
                allowed = json.loads(line).get('allowed_routes')
        err = str(last.get('error') or '')
        if not last and allowed is not None and route.partition(':')[0] not in allowed:
            err = 'not allowed in the probe folder (its policy leaves this route out), so it was not tried'
        until = re.search(r'try again at ([^.\n]+?)(?:\.|\n|$)', err)
        return name, {'ok': bool(last.get('ok')), 'quota': bool(last.get('quota')), 'checked': time.time(),
                      'until': until.group(1).strip() if until else '',
                      'error': '' if last.get('ok') else (err or (p.stderr or '').strip()[-160:] or f'exit {p.returncode}')[:160]}
    except Exception as e:
        return name, {'ok': False, 'quota': False, 'checked': time.time(), 'until': '', 'error': str(e)[:160]}


def probe(force=False, only=None):
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, 'probe-prompt.txt'), 'w') as f:
        f.write('Reply with the single word OK. Do not read or change any files.\n')
    cache = load(QUOTA, {})
    todo = [r for r in live_routes() if (only is None or r[0] in only)
            and (force or time.time() - cache.get(r[0], {}).get('checked', 0) > PROBE_TTL)]
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(todo) or 1) as ex:
        for name, res in ex.map(lambda r: probe_one(*r), todo):
            cache = load(QUOTA, {})   # another probe may have written meanwhile
            cache[name] = res
            save(QUOTA, cache)
    return load(QUOTA, {})


def probe_in_background(only=None, force=False):
    """Start a probe without waiting; one at a time (a lock file younger than 5 min means one is running)."""
    lock = os.path.join(STATE, 'probe.lock')
    try:
        os.makedirs(STATE, exist_ok=True)
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if time.time() - os.path.getmtime(lock) < 300:
                return
            os.remove(lock)   # a killed probe left it behind
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        args = [PY, os.path.abspath(__file__), 'probe', '--release-lock'] + (['--only', ','.join(only)] if only else []) \
            + (['--force'] if force else [])
        subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except Exception:
        pass


def quota_line(cache):
    """'answering: dsh, cursor; out: codex (until Nov 11th 1:01 PM)' from the cache, plus how old it is."""
    up, out, unknown = [], [], []
    for name, _, _ in live_routes():
        r = cache.get(name)
        if not r or time.time() - r.get('checked', 0) > 3 * PROBE_TTL:
            unknown.append(name)
        elif r.get('ok'):
            up.append(name)
        else:
            out.append(name + (f" (until {r['until']})" if r.get('until') else ' (quota)' if r.get('quota') else ' (failed)'))
    parts = []
    if up:
        parts.append('answering: ' + ', '.join(up))
    if out:
        parts.append('out: ' + ', '.join(out))
    if unknown:
        parts.append('not checked yet: ' + ', '.join(unknown))
    return '; '.join(parts) or 'no probe yet'


CLAUDE_ACCOUNTS = os.path.join(HOME, 'Library/Application Support/com.monocode.next/provider-accounts/claude')


def claude_account():
    """This session's login as MonoCode names it: 'default' for ~/.claude, else the account folder that points at
    CLAUDE_CONFIG_DIR. A login the app does not know gets a name no reading has, so nothing is assumed about it."""
    home = os.environ.get('CLAUDE_CONFIG_DIR') or ''
    if not home or os.path.realpath(os.path.expanduser(home)) == os.path.realpath(os.path.join(HOME, '.claude')):
        return 'default'
    try:
        for name in sorted(os.listdir(CLAUDE_ACCOUNTS)):
            if os.path.realpath(os.path.join(CLAUDE_ACCOUNTS, name)) == os.path.realpath(os.path.expanduser(home)):
                return name
    except OSError:
        pass
    return 'unknown-login'


def claude_burn():
    """'43% left, resets in 14h: using up first' when a Claude plan is about to reset with room left, else ''.
    From the MonoCode app's usage snapshot (owner, 22 Dec 2026: use up a plan that resets soon before the others)."""
    try:
        scripts = os.path.join(SHARED, 'scripts')
        if scripts not in sys.path:
            sys.path.insert(0, scripts)
        import route_policy
        return route_policy.claude_burn(route_policy.load_snapshot(), None, claude_account())
    except Exception:  # noqa: BLE001
        return ''


# ---------- hook ----------

def emit(text):
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': text}}))


QUOTA_HIT = re.compile(r'\\?"provider\\?":\s*\\?"(\w+)\\?"(?:(?!provider\\?":).){0,600}?\\?"quota\\?":\s*true')


def quota_routes(resp, command):
    """Probe names for every provider a second_opinion.py run reported out of quota."""
    names = set()
    for prov in QUOTA_HIT.findall(resp):
        if prov == 'codex':
            names.add('codex-plus' if '.codex-plus' in command else 'codex')
            names.update(('codex', 'codex-plus'))   # check both logins either way (never the client seat)
        elif prov == 'agy':
            names.update(('agy', 'agy-gemini'))      # Gemini and Claude have separate quotas; recheck both
        elif prov in {r[0] for r in ROUTES}:
            names.add(prov)
    return sorted(names)


def posttool():
    if os.environ.get('MULTIMODEL_GUARD', '').lower() == 'off':
        return 0
    data = json.load(sys.stdin)
    if not isinstance(data, dict):
        return 0
    sid, tool = data.get('session_id'), data.get('tool_name')
    ti = data.get('tool_input') if isinstance(data.get('tool_input'), dict) else {}
    cwd = data.get('cwd') if isinstance(data.get('cwd'), str) else os.getcwd()
    if not isinstance(sid, str) or not sid:
        return 0
    is_sub = bool(data.get('agent_id'))   # subagent calls count toward the session; warnings go to the main loop
    path = ti.get('file_path') or ti.get('notebook_path') or cwd
    path = path if isinstance(path, str) else cwd
    msg = None
    with locked(session_file(sid)):
        st = load(session_file(sid), {'lines': 0, 'outside': 0, 'mark': 0, 'warned': 0, 'exempt': ''})
        changed = False
        if tool == 'Bash':
            cmd = str(ti.get('command') or '')
            if not RUNS_SO.search(cmd):
                return 0
            resp = json.dumps(data.get('tool_response') or '')
            routes = outside_write(cmd)
            # A handoff counts from any folder (a vault session may hand monocode work out), but only if it ran.
            if routes and re.search(r'\\?"ok\\?":\s*true', resp):
                st['outside'] += 1
                st['mark'] = st['lines']
                st['routes'] = sorted(set(st.get('routes', [])) | set(routes))
                changed = True
            hit = quota_routes(resp, cmd)
            if hit:
                probe_in_background(only=hit, force=True)
                msg = (f"Out of quota in that run: {', '.join(hit)}. Do not wait for the reset date and do not fall "
                       'back to Claude writing the code: try the next builder that answers (shared CLAUDE.md order; '
                       f'for Codex try both logins). Last probe: {quota_line(load(QUOTA, {}))}. Those routes are being '
                       f're-checked now; `python3 {os.path.abspath(__file__)} status` shows the result in about a minute.')
        elif tool in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit'):
            if policy_for(path) not in ACTIVE:
                return 0
            n = code_lines(tool, ti)
            if not n:
                return 0
            st['lines'] += n
            st['project'] = project_name(path)
            st['policy'] = policy_for(path)
            changed = True
        elif tool not in ('Agent', 'Task'):
            return 0
        # First warning at FIRST_WARN lines with no handoff at all; after that, every REPEAT_WARN lines since the
        # last handoff or warning, whichever is later. Agent/Task returns check too, so a lead that only delegates
        # to Claude subagents (whose own calls never get warnings) still hears it.
        due = (st['outside'] == 0 and st['warned'] == 0 and st['lines'] >= FIRST_WARN) or \
              (st['lines'] - max(st['mark'], st['warned']) >= REPEAT_WARN)
        if due and not st.get('exempt') and not is_sub and msg is None:
            cache = load(QUOTA, {})
            if any(time.time() - cache.get(r[0], {}).get('checked', 0) > PROBE_TTL for r in live_routes()):
                probe_in_background()
            st['warned'] = st['lines']
            changed = True
            handed = f"{st['outside']} piece(s) to outside coders" if st['outside'] else 'nothing to outside coders'
            burning = claude_burn()
            if burning:
                msg = (f"Claude's plan: {burning}. Until it runs out or resets, build test-checked pieces with Claude "
                       'subagents (Sonnet or Haiku at low effort, Opus for the hard ones) instead of outside builders '
                       '(owner, 22 Dec 2026). Reviews stay as they are. `second_opinion.py --usage` shows every plan.')
            else:
                msg = (f"Multi-model rule (shared CLAUDE.md, 9 Nov 2026): Claude has written {st['lines']} lines of code on "
                   f"{st.get('project', 'this project')} ({st.get('policy', 'personal')} folder) this session and handed "
                   f"{handed}{'' if not st['outside'] else ' (none for the last ' + str(st['lines'] - st['mark']) + ' lines)'}. "
                   'Hand the next piece a test or spec can check to an outside builder with second_opinion.py --write in '
                   'a worktree, with --ladder pool:frontend, pool:backend or pool:bulk: each tries the least-used builder first '
                   f'({builder_names()}) and Cursor only last, since it is kept for the Grok bot. Builders now: {quota_line(cache)}. If Claude really must write it all (glue, '
                   f'design-heavy UI, prose-in-code), run `python3 {os.path.abspath(__file__)} exempt "<one-line reason>"` '
                   'once and say why in your reply; the weekly audit lists the reason.')
        if changed:
            save(session_file(sid), st)
    if msg:
        emit(msg)
    return 0


def exempt(reason):
    sid = os.environ.get('CLAUDE_CODE_SESSION_ID') or os.environ.get('CLAUDE_SESSION_ID')
    if not sid:
        print('No session id in the environment (CLAUDE_CODE_SESSION_ID); run this from inside a Claude session.')
        return 1
    if not reason.strip():
        print('Give a one-line reason.')
        return 1
    with locked(session_file(sid)):
        st = load(session_file(sid), {'lines': 0, 'outside': 0, 'mark': 0, 'warned': 0})
        st['exempt'] = reason.strip()
        save(session_file(sid), st)
    os.makedirs(STATE, exist_ok=True)
    with open(EXEMPT_LOG, 'a') as f:
        f.write(json.dumps({'session': sid, 'reason': reason.strip(), 'cwd': os.getcwd(), 'at': time.time()}) + '\n')
    print(f'Exempt for session {sid[:8]}: {reason.strip()}')
    return 0


# ---------- weekly audit ----------

def transcript_files(days):
    cut = time.time() - days * 86400
    seen, out = set(), {}
    for root in (os.path.join(HOME, '.claude', 'projects'), os.path.join(HOME, '.claude-exec', 'projects')):
        for f in glob.glob(os.path.join(root, '*', '*.jsonl')) + glob.glob(os.path.join(root, '*', '*', 'subagents', '*.jsonl')):
            rf = os.path.realpath(f)
            if rf in seen or os.path.getmtime(rf) < cut:
                continue
            seen.add(rf)
            sid = os.path.basename(os.path.dirname(os.path.dirname(rf))) if '/subagents/' in rf else os.path.basename(rf)[:-6]
            out.setdefault(sid, []).append(rf)
    return out


def audit(days, write):
    for f in glob.glob(os.path.join(STATE, 'session-*')):   # per-session state older than two weeks
        try:
            if time.time() - os.path.getmtime(f) > 14 * 86400:
                os.remove(f)
        except OSError:
            pass
    exempts = {}
    if os.path.exists(EXEMPT_LOG):
        for line in open(EXEMPT_LOG):
            try:
                d = json.loads(line)
                exempts[d['session']] = d['reason']
            except Exception:
                pass
    rows, seen_ids = [], set()
    cut_iso = time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(time.time() - days * 86400))
    for sid, files in transcript_files(days).items():
        lines = outside = 0
        cwd, routes = '', set()
        for f in files:
            try:
                fh = open(f, errors='replace')
            except OSError:
                continue
            for raw in fh:
                if '"tool_use"' not in raw:
                    continue
                try:
                    d = json.loads(raw)
                except Exception:
                    continue
                if str(d.get('timestamp') or '9')[:19] < cut_iso:
                    continue   # older turns of a long session were counted in earlier weeks
                cwd = cwd or d.get('cwd') or ''
                for b in (d.get('message') or {}).get('content') or []:
                    if not isinstance(b, dict) or b.get('type') != 'tool_use':
                        continue
                    if b.get('id') in seen_ids:
                        continue   # a resumed session can copy earlier turns into a new file
                    seen_ids.add(b.get('id'))
                    name, ti = b.get('name'), b.get('input') or {}
                    if name == 'Bash':
                        r = outside_write(str(ti.get('command') or ''))
                        if r:
                            outside += 1
                            routes.update(r)
                    else:
                        p = ti.get('file_path') or ti.get('notebook_path') or ''
                        if p and policy_for(p) in ACTIVE:
                            lines += code_lines(name, ti)
                            cwd = cwd if policy_for(cwd) in ACTIVE else os.path.dirname(p)
        if not cwd or policy_for(cwd) not in ACTIVE or (lines == 0 and outside == 0):
            continue
        rows.append({'sid': sid, 'project': project_name(cwd), 'lines': lines, 'outside': outside,
                     'routes': sorted(routes), 'exempt': exempts.get(sid, '')})
    total_lines = sum(r['lines'] for r in rows)
    total_out = sum(r['outside'] for r in rows)
    flagged = [r for r in rows if r['lines'] >= FIRST_WARN and r['outside'] == 0 and not r['exempt']]
    exempted = [r for r in rows if r['exempt']]
    by_proj = {}
    for r in flagged:
        p = by_proj.setdefault(r['project'], [0, 0])
        p[0] += 1
        p[1] += r['lines']
    route_count = {}
    for r in rows:
        for x in r['routes']:
            route_count[x] = route_count.get(x, 0) + 1
    day = time.strftime('%Y-%m-%d')
    out = [f'## Week to {day}', '',
           f"**{len(flagged)} of {len(rows)} coding sessions on personal/open folders skipped outside models.**", '',
           f'- Claude wrote {total_lines} code lines (whole-file rewrites count again); outside builders got '
           f'{total_out} --write runs. Sessions using each builder: '
           f"{', '.join(f'{k} {v}' for k, v in sorted(route_count.items(), key=lambda x: -x[1])) or 'none'}.",
           f'- Sessions with an exemption: {len(exempted)}.',
           f'- Warning thresholds: {FIRST_WARN} lines, then every {REPEAT_WARN}. Owner (9 Nov): lower them if many '
           'sessions still skip outside models.']
    if by_proj:
        out += ['', '| Project | Sessions that skipped | Claude code lines |', '|---|---|---|']
        out += [f'| {p} | {n} | {l} |' for p, (n, l) in sorted(by_proj.items(), key=lambda x: -x[1][1])]
    if exempted:
        out += ['', 'Exemptions:'] + [f"- {r['project']} ({r['sid'][:8]}): {r['exempt']}" for r in exempted[:10]]
    text = '\n'.join(out) + '\n'
    print(text)
    if write:
        head = ('# Multi-model audit\n\nWeekly check that personal and open folders hand coding to outside models '
                '(rule: shared CLAUDE.md, "Multi-model is mandatory", 9 Nov 2026). Made by '
                '`claude-shared/hooks/multimodel.py audit --write` every Monday. Newest first.\n\n')
        old = ''
        if os.path.exists(REPORT):
            old = open(REPORT).read()
            if old.startswith(head):
                old = old[len(head):]
            elif '\n## ' in old:
                old = '## ' + old.split('\n## ', 1)[1]
            else:
                old = ''
            if old.startswith(f'## Week to {day}\n'):   # a rerun the same day replaces that week's section
                old = ('## ' + old.split('\n## ', 1)[1]) if '\n## ' in old else ''
        os.makedirs(os.path.dirname(REPORT), exist_ok=True)   # a first run may come before anything made the folder
        with open(REPORT, 'w') as f:
            f.write(head + text + ('\n' + old if old else ''))
        summary = f'{len(flagged)} of {len(rows)} coding sessions skipped outside models. Note: {REPORT}'
        if sys.platform == 'darwin':
            subprocess.run(['osascript', '-e', 'on run argv', '-e',
                            'display notification (item 2 of argv) with title (item 1 of argv)', '-e', 'end run',
                            'Multi-model audit', summary], capture_output=True)
        else:
            print(summary)
    return 0


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ''
    try:
        if cmd == 'posttool':
            return posttool()
        if cmd == 'exempt':
            return exempt(' '.join(argv[2:]))
        if cmd == 'probe':
            only = argv[argv.index('--only') + 1].split(',') if '--only' in argv else None
            try:
                cache = probe(force='--force' in argv, only=only)
            finally:
                if '--release-lock' in argv:
                    try:
                        os.remove(os.path.join(STATE, 'probe.lock'))
                    except OSError:
                        pass
            print(quota_line(cache))
            return 0
        if cmd == 'status':
            cache = load(QUOTA, {})
            print(quota_line(cache))
            live = {r[0] for r in live_routes()}
            for name, r in cache.items():
                if name not in live:
                    continue                          # paused since it was last probed: not a builder right now
                age = int((time.time() - r.get('checked', 0)) / 60)
                print(f"  {name:11} {'ok ' if r.get('ok') else 'OUT'} {age:4d} min ago  {r.get('until') or r.get('error', '')[:80]}")
            return 0
        if cmd == 'audit':
            days = float(argv[argv.index('--days') + 1]) if '--days' in argv else 7
            return audit(days, '--write' in argv)
    except Exception:
        if cmd == 'posttool':
            return 0
        raise
    print(__doc__)
    return 0 if cmd in ('', '-h', '--help') else 2


if __name__ == '__main__':
    sys.exit(main(sys.argv))
