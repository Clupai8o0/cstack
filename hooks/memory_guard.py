#!/usr/bin/env python3
"""Memory guard for Claude Code sessions on this Mac (both accounts).

  memory_guard.py pretool        PreToolUse hook for Agent|Workflow|Bash: blocks new heavy work when memory is low
  memory_guard.py session-start  SessionStart hook: tells Claude about low memory and idle sessions
  memory_guard.py list           table of every Claude session: status, idle hours, memory
  memory_guard.py close-idle H   ask idle sessions untouched for H+ hours to exit (SIGTERM). Run by a person, never by a hook.
"""
import glob, json, os, re, signal, subprocess, sys, time
import pwd
try:  # the account's real home: a sandboxed run may set a throwaway $HOME (second_opinion.py gives agy one that holds
    ACCOUNT_HOME = pwd.getpwuid(os.getuid()).pw_dir  # only its login), and registries must stay where every session looks
except (KeyError, OSError):
    ACCOUNT_HOME = os.path.expanduser('~')

REGISTRIES = [os.path.join(ACCOUNT_HOME, '.claude/sessions'), os.path.join(ACCOUNT_HOME, '.claude-exec/sessions'),  # main, cx
              os.path.join(ACCOUNT_HOME, '.codex/agent-sessions'),  # codex
              os.path.join(ACCOUNT_HOME, '.codex-plus/agent-sessions'),  # codex-plus (second ChatGPT login)
              os.path.join(ACCOUNT_HOME, '.codex-3/agent-sessions'),  # codex-3 (third ChatGPT login)
              os.path.join(ACCOUNT_HOME, '.local/state/opencode/agent-sessions'),  # opencode } none of these write a
              os.path.join(ACCOUNT_HOME, '.dsh/agent-sessions'),  # dsh     } registry themselves, so agent_hook.py
              os.path.join(ACCOUNT_HOME, '.kimi-code/agent-sessions'),  # kimi    } writes one for them
              os.path.join(ACCOUNT_HOME, '.grok/agent-sessions'),  # grok    }
              os.path.join(ACCOUNT_HOME, '.gemini/agent-sessions')]  # agy (Antigravity CLI) }
# Only match a heavy program where a command starts (line start, or after ; & | ( $( ), optionally behind
# env assignments or a timeout wrapper, so text inside heredocs, echo strings or notes does not trip it.
HEAVY_BASH = re.compile(r"(?m)(?:^|[;&|(]|\$\()\s*(?:(?:[A-Za-z_][A-Za-z0-9_]*=\S*|env|nohup|time|command|exec|timeout\s+\S+|perl\s+-e\s+'[^']*'|(?:ba|z)?sh\s+-c\s+['\"]?)\s*)*"
                        r"(?:\S*/)?(opencode\s+run|agy\s+(?:-p|--print)|kimi\s+(?:-p|--prompt)|grok\s+(?:-p|--print)|codex\s+exec|claude\s+(?:-p|--print)|xcodebuild|gradlew|pod\s+install|"
                        r"xcrun\s+simctl\s+boot|emulator\s+-avd|docker\s+(?:compose\s+up|run|build)|npm\s+run\s+(?:ios|android|build)|repowise\s+init)\b")
SYSCTL, PS = '/usr/sbin/sysctl', '/bin/ps'
AGENT_PROC = re.compile(r'(?:^|[/\s])(?:claude|codex|opencode|dsh|kimi|grok(?:-macos-[A-Za-z0-9_]+)?|(?<!--agent\s)agy)(?:\s|$)',
                        re.I)  # every agent with a registry; grok's binary is grok-macos-aarch64 behind a symlink;
                              # agy's hooks run as `sh -c ... --agent agy <event>`, which must not pass for agy itself

# Linux (home-lab machines, 27 Oct 2026): memory from /proc, and at most HEAVY_MAX heavy builds/tests at once across
# sessions. Everything Linux-only is behind LINUX, so the Mac paths above and below run exactly as before.
LINUX = sys.platform.startswith('linux')
if LINUX:
    if os.path.isdir(os.path.expanduser('~/.claude-cx')):  # cx is ~/.claude-exec; an old ~/.claude-cx only if there
        REGISTRIES.append(os.path.expanduser('~/.claude-cx/sessions'))
    HEAVY_BASH_LINUX = re.compile(HEAVY_BASH.pattern[:HEAVY_BASH.pattern.rindex(')\\b')] +
                                  r"|(?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:build|test|e2e)|npx\s+(?:playwright|jest|vitest|cypress|next\s+build|tsc)|"
                                  r"playwright\s+test|jest|vitest|pytest|python3?\s+-m\s+pytest|tox|cargo\s+(?:build|test)|go\s+(?:build|test)|"
                                  r"make|cmake\s+--build|gradle|mvn|next\s+build|vite\s+build|webpack|tsc|firebase\s+emulators:exec)\b")
    # Quoted text and heredoc bodies are data (commit messages, notes), not commands: blank them before matching.
    # The body of `sh -c '...'` is a command, so it is matched on its own.
    QUOTED = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")
    HEREDOC = re.compile(r"(<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2[^\n]*\n).*?^[ \t]*\3[ \t]*$", re.S | re.M)
    SH_C = re.compile(r"(?:ba|z)?sh\s+-c\s+('[^']*'|\"(?:[^\"\\]|\\.)*\")")
    GATE_CONF = os.path.expanduser(os.environ.get('AGENT_GATE_CONF', '~/.config/agent-gate.conf'))
    HEAVY_DIR = os.path.expanduser('~/.cache/agent-gate/heavy')
    HEAVY_WAIT = 40     # seconds a heavy command waits for a free turn before it is refused (hook timeout is 90)
    HEAVY_GRACE = 15    # a new ticket counts before its command shows up in the process list


def sysctl(name):
    return subprocess.run([SYSCTL, '-n', name], capture_output=True, text=True, timeout=3).stdout.strip()


def linux_memory_state():
    """The Mac's levels from Linux numbers: critical when under 10% of RAM is available, when tasks stall on memory
    (PSI full avg10 >= 10%) or when agents.slice is at 95% of its MemoryHigh; warn at 20% / some >= 10% / 85%."""
    mi = {}
    for line in open('/proc/meminfo'):
        k, _, v = line.partition(':')
        mi[k] = int(v.split()[0])   # kB
    avail = mi['MemAvailable']
    if os.environ.get('MEMORY_GUARD_FAKE_AVAIL_MB'):   # tests only: pretend memory is this low
        avail = int(os.environ['MEMORY_GUARD_FAKE_AVAIL_MB']) * 1024
    swap_pct = (1 - mi.get('SwapFree', 0) / mi['SwapTotal']) * 100 if mi.get('SwapTotal') else 0.0
    psi = {}
    try:
        for line in open('/proc/pressure/memory'):
            kind, *fields = line.split()
            psi[kind] = float(dict(f.split('=') for f in fields)['avg10'])
    except (OSError, ValueError, KeyError):
        pass
    slice_pct = 0.0
    try:   # the hook runs inside the agent's scope, so its parent cgroup is agents.slice
        cg = open('/proc/self/cgroup').read().strip().split('::', 1)[1]
        if '/agents.slice/' in cg:
            base = '/sys/fs/cgroup' + cg[:cg.index('/agents.slice/')] + '/agents.slice'
            high = open(base + '/memory.high').read().strip()
            if high != 'max':
                # Without file cache (files agents read or wrote, dropped whenever room is needed); tmpfs counts.
                st = dict(line.split() for line in open(base + '/memory.stat'))
                used = int(open(base + '/memory.current').read()) - int(st.get('file', 0)) + int(st.get('shmem', 0))
                slice_pct = max(used, 0) / int(high) * 100
    except (OSError, ValueError, IndexError):
        pass
    avail_pct = avail / mi['MemTotal'] * 100
    level = (4 if avail_pct < 10 or psi.get('full', 0) >= 10 or slice_pct >= 95 else
             2 if avail_pct < 20 or psi.get('some', 0) >= 10 or slice_pct >= 85 else 1)
    low = level >= 4 or swap_pct >= 90
    return dict(level=level, swap_pct=round(swap_pct), low=low, tight=low or level >= 2, avail_gb=round(avail / 1048576, 1),
                psi_full=psi.get('full', 0), slice_pct=round(slice_pct))


def memory_state():
    if LINUX:
        return linux_memory_state()
    level = int(sysctl('kern.memorystatus_vm_pressure_level') or 1)   # 1 normal, 2 warn, 4 critical
    m = re.search(r'total = ([\d.]+)M\s+used = ([\d.]+)M', sysctl('vm.swapusage'))
    swap_pct = (float(m.group(2)) / float(m.group(1)) * 100) if m and float(m.group(1)) else 0.0
    low = level >= 4 or swap_pct >= 95          # block new heavy work
    tight = low or (level >= 2 and swap_pct >= 80)  # warn at session start
    return dict(level=level, swap_pct=round(swap_pct), low=low, tight=tight)


def bsd_info(pid):
    """(ppid, start epoch, name) from macOS libproc, or None. Used when /bin/ps cannot run: sandbox-exec refuses
    to exec it (setuid), which is how second_opinion.py runs kimi and dsh."""
    try:
        import ctypes
        u32 = ctypes.c_uint32

        class BSDInfo(ctypes.Structure):   # struct proc_bsdinfo, <sys/proc_info.h>
            _fields_ = [(n, u32) for n in ('flags', 'status', 'xstatus', 'pid', 'ppid', 'uid', 'gid', 'ruid', 'rgid',
                                           'svuid', 'svgid', 'rfu')] + \
                       [('comm', ctypes.c_char * 16), ('name', ctypes.c_char * 32)] + \
                       [(n, u32) for n in ('nfiles', 'pgid', 'pjobc', 'tdev', 'tpgid')] + \
                       [('nice', ctypes.c_int32), ('start_sec', ctypes.c_uint64), ('start_usec', ctypes.c_uint64)]
        lib = ctypes.CDLL('/usr/lib/libproc.dylib')
        info = BSDInfo()
        if lib.proc_pidinfo(int(pid), 3, 0, ctypes.byref(info), ctypes.sizeof(info)) != ctypes.sizeof(info):
            return None                     # 3 = PROC_PIDTBSDINFO
        path = ctypes.create_string_buffer(4096)
        lib.proc_pidpath(int(pid), path, 4096)
        name = os.path.basename(path.value.decode(errors='replace')) or info.comm.decode(errors='replace')
        return info.ppid, int(info.start_sec), name
    except Exception:
        return None


def proc_start_epoch(pid):
    """Process start time as a Unix timestamp, from ps etime ([[dd-]hh:]mm:ss), independent of locale and time zone."""
    try:
        r = subprocess.run([PS, '-ww', '-p', str(pid), '-o', 'etime=,args='], capture_output=True, text=True, timeout=3).stdout.split()
    except (OSError, subprocess.SubprocessError):
        r = []
    if not r:
        # sandbox-exec (kimi, dsh under second_opinion.py) refuses to run the setuid ps, or ps printed nothing.
        # libproc gives the exact start time (None for a dead pid); without a command line the name check is
        # skipped, and the caller's 5s start match still catches a reused pid.
        info = bsd_info(pid)
        return float(info[1]) if info and info[1] else None
    # the whole command line, not the name: dsh runs as `node .../bin/dsh`
    if len(r) < 2 or not AGENT_PROC.search(' '.join(r[1:])):
        return None
    days, _, clock = r[0].rpartition('-')
    parts = [int(x) for x in clock.split(':')]
    while len(parts) < 3:
        parts.insert(0, 0)
    secs = (int(days) if days else 0) * 86400 + parts[0] * 3600 + parts[1] * 60 + parts[2]
    return time.time() - secs


def is_same_claude(record):
    """True only if the registry's pid still belongs to the Claude process that wrote the record."""
    pid, started = record.get('pid'), record.get('procStart')
    if not isinstance(pid, int) or not isinstance(started, str):
        return False
    # On Linux Claude writes field 22 of /proc/<pid>/stat (start time in clock ticks since boot). agent_hook.py
    # writes the UTC text form on every platform, so only a number is compared as ticks.
    if LINUX and started.isdigit():
        try:
            return open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()[19] == started
        except (OSError, IndexError):
            return False
    try:
        import calendar
        registry_epoch = calendar.timegm(time.strptime(started, '%a %b %d %H:%M:%S %Y'))  # procStart is written in UTC
    except ValueError:
        return False
    actual = proc_start_epoch(pid)
    return actual is not None and abs(actual - registry_epoch) <= 5


def is_relay(s):
    """MonoCode relay proxies stand for sessions on another machine: never listed, counted or signalled."""
    return 'monocodeRelay' in s or str(s.get('pidDomain') or '').startswith('relay:')


def mirror_copies():
    """Copy paths created by session_mirror.py ({copy: original}); skip them so mirrored sessions are not doubled."""
    try:
        data = json.load(open(os.path.join(ACCOUNT_HOME, '.local/state/session-mirror.json')))
        return {os.path.abspath(k) for k in data} if isinstance(data, dict) else set()
    except (OSError, ValueError):
        return set()


def sessions(verify=False):
    ps = {}
    for line in subprocess.run([PS, '-Ao', 'pid=,ppid=,rss='], capture_output=True, text=True, timeout=5).stdout.splitlines():
        try:
            pid, ppid, rss = map(int, line.split())
        except ValueError:
            continue
        ps[pid] = (ppid, rss)
    kids = {}
    for pid, (ppid, _) in ps.items():
        kids.setdefault(ppid, []).append(pid)

    def tree_rss(pid, seen):
        if pid in seen:
            return 0
        seen.add(pid)
        return ps.get(pid, (0, 0))[1] + sum(tree_rss(k, seen) for k in kids.get(pid, []))

    mirrors = mirror_copies()
    seen_records = set()
    out, now = [], time.time()
    for reg in REGISTRIES:
        acct = ('codex-plus' if '.codex-plus' in reg else 'codex-3' if '.codex-3' in reg
                else 'codex' if '.codex' in reg else 'opencode' if 'opencode' in reg else 'dsh' if '.dsh' in reg
                else 'kimi' if '.kimi-code' in reg else 'grok' if '.grok' in reg else 'agy' if '.gemini' in reg
                else 'cx' if 'claude-exec' in reg or '.claude-cx' in reg else 'main')
        for f in glob.glob(reg + '/*.json'):
            if os.path.abspath(f) in mirrors:
                continue
            try:
                s = json.load(open(f))
                pid = s.get('pid')
                if not isinstance(s, dict) or is_relay(s) or pid not in ps or (verify and not is_same_claude(s)):
                    continue
                dedup_key = (pid, str(s.get('sessionId') or os.path.basename(f)))
                if dedup_key in seen_records:
                    continue
                seen_records.add(dedup_key)
                stamp = float(s.get('statusUpdatedAt') or s.get('updatedAt') or 0)
                if stamp >= 1e12:
                    idle_exact_h = max(0.0, (now - stamp / 1000) / 3600)
                    idle_h = round(idle_exact_h, 1)
                else:
                    idle_exact_h = None
                    idle_h = None
                out.append(dict(account=acct, pid=pid, name=str(s.get('name', '')), status=str(s.get('status', '?')),
                                cwd=str(s.get('cwd', '')), file=f, idle_h=idle_h,
                                idle_exact_h=idle_exact_h,  # for decisions; idle_h is for display
                                gb=round(tree_rss(pid, set()) / 1048576, 2)))
            except (ValueError, OSError, TypeError, AttributeError):
                continue
    return sorted(out, key=lambda r: -(r['idle_h'] if r['idle_h'] is not None else -1))


def pretool():
    data = json.load(sys.stdin)
    if not isinstance(data, dict):
        return 0
    tool = data.get('tool_name', '')
    tool_input = data.get('tool_input') if isinstance(data.get('tool_input'), dict) else {}
    command = tool_input.get('command') if isinstance(tool_input.get('command'), str) else ''
    if LINUX:
        return linux_pretool(data, tool, command)
    if tool == 'Bash' and not HEAVY_BASH.search(command):
        return 0
    mem = memory_state()
    if not mem['low']:
        return 0
    ss = sessions()
    idle = [s for s in ss if s['status'] == 'idle' and s['idle_h'] is not None and s['idle_h'] >= 6]
    reason = (f"Memory is low (pressure level {mem['level']}, swap {mem['swap_pct']}% used, {len(ss)} Claude sessions open, "
              f"{len(idle)} idle 6h+ holding {sum(s['gb'] for s in idle):.1f} GB). Do not start new agents, workflows or heavy commands now. "
              "Finish the current step inline, save progress to the project handoff file, and put this line in your end recap: "
              "'Memory low: close idle sessions with `memory_guard.py close-idle 6`'.")
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': reason}}))
    return 0


def deny(reason):
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': reason}}))
    return 0


def linux_heavy(command):
    """The heavy program a command runs, ignoring quoted text and heredoc bodies; None when there is none."""
    texts = [command] + [m.group(1)[1:-1] for m in SH_C.finditer(command)]
    for text in texts:
        m = HEAVY_BASH_LINUX.search(QUOTED.sub("''", HEREDOC.sub(r'\1', text)))
        if m:
            return m
    return None


def linux_pretool(data, tool, command):
    heavy = linux_heavy(command) if tool == 'Bash' else None
    if tool == 'Bash' and not heavy:
        return 0
    mem = memory_state()
    if mem['low']:
        return deny(f"Memory is low on this lab machine ({mem['avail_gb']} GB available, swap {mem['swap_pct']}% used, "
                    f"tasks stalled on memory {mem['psi_full']}% of the time, agents at {mem['slice_pct']}% of their memory cap). "
                    "Do not start new agents, workflows or heavy commands now. Finish the current step inline, save progress to the "
                    "project handoff file, and tell the user: 'Memory low on the lab machine: `agent-gate status` shows what is using it'.")
    return heavy_turn(data, command, heavy) if heavy else 0


def gate_conf(key, default):
    """An int from ~/.config/agent-gate.conf (KEY=value), env AGENT_GATE_<KEY> first."""
    v = os.environ.get('AGENT_GATE_' + key)
    if v is None:
        try:
            for line in open(GATE_CONF):
                k, _, val = line.partition('=')
                if k.strip() == key:
                    v = val.split('#')[0].strip().strip('"\'')
        except OSError:
            pass
    try:
        return int(v) if v not in (None, '') else default
    except ValueError:
        return default


def linux_procs():
    """{pid: ppid} for every process, from /proc."""
    procs = {}
    for d in os.listdir('/proc'):
        if d.isdigit():
            try:
                procs[int(d)] = int(open(f'/proc/{d}/stat').read().rsplit(')', 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
    return procs


def claude_pid():
    """The Claude Code process this hook runs for (the hook's parent, or a shell between them)."""
    pid = os.getppid()
    for _ in range(6):
        try:
            if open(f'/proc/{pid}/comm').read().strip() == 'claude':
                return pid
            pid = int(open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            break
    return os.getppid()


def heavy_running(ticket, procs, now):
    """A heavy-command ticket is live while a process under its Claude session still runs that command."""
    if now - ticket.get('start', 0) < HEAVY_GRACE:
        return True
    root = ticket.get('pid')
    if root not in procs:
        return False
    kids = {}
    for p, pp in procs.items():
        kids.setdefault(pp, []).append(p)
    todo, seen = list(kids.get(root, [])), set()
    while todo:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        todo.extend(kids.get(p, []))
        try:
            if ticket['match'] in ' '.join(open(f'/proc/{p}/cmdline').read().replace('\0', ' ').split()):
                return True
        except (OSError, KeyError):
            continue
    return False


def heavy_turn(data, command, heavy):
    """Let at most HEAVY_MAX heavy builds/tests run at once across sessions: wait up to HEAVY_WAIT s, then refuse."""
    import fcntl
    limit = gate_conf('HEAVY_MAX', 2)
    if limit <= 0:
        return 0
    os.makedirs(HEAVY_DIR, exist_ok=True)
    match = ' '.join(heavy.group(1).split())
    deadline = time.time() + HEAVY_WAIT
    while True:
        with open(os.path.join(HEAVY_DIR, '.lock'), 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            procs, now, live = linux_procs(), time.time(), []
            for f in glob.glob(os.path.join(HEAVY_DIR, '*.json')):
                try:
                    t = json.load(open(f))
                except (OSError, ValueError):
                    t = {}
                if isinstance(t, dict) and heavy_running(t, procs, now):
                    live.append(t)
                else:
                    os.remove(f)
            if len(live) < limit:
                me = dict(pid=claude_pid(), session=str(data.get('session_id', ''))[:8], match=match,
                          command=command[:100], start=now, cwd=str(data.get('cwd', '')))
                with open(os.path.join(HEAVY_DIR, f'{time.time_ns()}-{os.getpid()}.json'), 'w') as f:
                    json.dump(me, f)
                return 0
        if time.time() >= deadline:
            running = '; '.join(f"`{t.get('command', '')[:60]}` in {os.path.basename(t.get('cwd', ''))}" for t in live)
            return deny(f"{len(live)} heavy builds/tests are already running on this lab machine (the limit is {limit} at once, "
                        f"set by HEAVY_MAX in ~/.config/agent-gate.conf): {running}. Wait about a minute, then run this command again. "
                        "Do lighter work (reading, editing) meanwhile; do not work around this limit.")
        time.sleep(3)


def session_start():
    mem = memory_state()
    if LINUX:
        if not mem['tight']:
            return 0
        msg = (f"Lab machine memory is tight ({mem['avail_gb']} GB available, swap {mem['swap_pct']}% used, agents at "
               f"{mem['slice_pct']}% of their memory cap). Keep agent fan-out small and avoid parallel builds; "
               "`agent-gate status` shows what is using it.")
        print(json.dumps({'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': msg}}))
        return 0
    idle = [s for s in sessions() if s['status'] == 'idle' and s['idle_h'] is not None and s['idle_h'] >= 6]
    if not mem['tight'] and len(idle) < 3:
        return 0
    msg = (f"Machine memory: pressure level {mem['level']}, swap {mem['swap_pct']}% used. {len(idle)} other Claude sessions have been idle 6h+ "
           f"({sum(s['gb'] for s in idle):.1f} GB). Keep agent fan-out small. If this is an interactive session with the user, mention `memory_guard.py close-idle 6` in the end recap; in a headless run, ignore this.")
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': msg}}))
    return 0


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'list'
    if cmd in ('pretool', 'session-start'):
        try:  # a hook must never block work because the guard itself failed
            return pretool() if cmd == 'pretool' else session_start()
        except Exception as e:
            print(f'memory_guard: {type(e).__name__}: {e}', file=sys.stderr)
            return 0
    if cmd == 'list':
        mem = memory_state()
        print(f"pressure level {mem['level']} (1 ok, 2 warn, 4 critical), swap {mem['swap_pct']}% used, low={mem['low']}")
        for s in sessions():
            idle_txt = f"{s['idle_h']:5.1f}h" if s['idle_h'] is not None else "    --"
            print(f"{s['account']:4} {s['pid']:>6} {s['status']:8} idle {idle_txt} {s['gb']:5.2f} GB  {s['name']:16} {s['cwd']}")
        return 0
    if cmd == 'close-idle':
        try:
            hours = float(sys.argv[2]) if len(sys.argv) > 2 else 6.0
        except ValueError:
            hours = -1
        if not (0 < hours < 10000):
            print('usage: memory_guard.py close-idle HOURS   (HOURS must be a positive number)')
            return 2
        closed, every = 0, sessions(verify=True)
        # An OpenCode or Codex process can host several sessions, each with its own record. Signalling the pid
        # ends all of them, so a pid is closed only when every session it hosts is idle long enough.
        busy_pids = {s['pid'] for s in every if s['status'] != 'idle' or s['idle_exact_h'] is None or s['idle_exact_h'] < hours}
        done = set()
        for s in every:
            if s['status'] != 'idle' or s['idle_exact_h'] is None or s['idle_exact_h'] < hours or s['pid'] in busy_pids or s['pid'] in done:
                continue
            done.add(s['pid'])
            try:  # re-read the record and re-check identity immediately before signalling
                rec = json.load(open(s['file']))
                fresh_stamp = float(rec.get('statusUpdatedAt') or rec.get('updatedAt') or 0)
                if fresh_stamp < 1e12:
                    continue
                fresh_idle_h = (time.time() - fresh_stamp / 1000) / 3600
                if rec.get('status') != 'idle' or fresh_idle_h < hours or not is_same_claude(rec):
                    continue
                # re-check every session sharing this pid right before signalling, not the snapshot above
                if any(o['pid'] == s['pid'] and (o['status'] != 'idle' or o['idle_exact_h'] is None or o['idle_exact_h'] < hours) for o in sessions()):
                    continue
                print(f"closing {s['account']} {s['pid']} {s['name']} (idle {s['idle_h']}h, {s['gb']} GB)")
                os.kill(s['pid'], signal.SIGTERM)
                closed += 1
            except (OSError, ValueError, TypeError) as e:
                print('  skipped:', e)
        print(f"{closed} idle sessions asked to exit")
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main())
