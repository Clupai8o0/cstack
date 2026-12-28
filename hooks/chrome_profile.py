#!/usr/bin/env python3
"""Open each Claude account's own Chrome profile when one of its sessions needs the browser.

The Claude in Chrome extension pairs with Claude Code by claude.ai account, so main (~/.claude) and cx
(~/.claude-exec) each have a Chrome profile whose extension is signed in to that account. A session can only drive
the browser while that profile is open. This hook opens it, so nobody has to do it by hand.

  chrome_profile.py pretool       PreToolUse on mcp__claude-in-chrome__*: Chrome not running at all -> open this
                                  account's profile and give it a few seconds to connect before the call goes out
  chrome_profile.py posttool      PostToolUse / PostToolUseFailure on the same tools: the reply says no browser is
                                  connected -> open the profile, wait, and tell Claude to retry the call once
  chrome_profile.py open [ACCT]   open an account's profile by hand (default: this session's account)
  chrome_profile.py set ACCT PROFILE
                                  PROFILE is the profile folder ("Default", "Profile 2"; chrome://version shows it
                                  as the last part of Profile Path), the Google email it is signed in to, or its
                                  name in Chrome's profile menu (a name only works where Chrome's folder is readable)
  chrome_profile.py status        accounts, their profiles and the last opens
  chrome_profile.py selftest      checks detection and the cool-down without opening anything

Opening goes through LaunchServices (`open -na "Google Chrome" --args --profile-directory=...`): a running Chrome
gets a new window in that profile, a closed one starts with it. A profile is opened at most once per `cooldown`
seconds per account, so parallel failing calls open one window, not five.

Config: $CLUPAI_HOME/chrome-profiles.json, {"main": "Profile 1", "cx": "you@example.com", "cooldown": 30,
"wait": 5}. State and log: ~/.local/state/claude-chrome (per machine).
"""
import fcntl, json, os, re, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(os.path.dirname(HERE), 'chrome-profiles.json')
STATE = os.path.expanduser('~/.local/state/claude-chrome')
LOCAL_STATE = os.path.expanduser('~/Library/Application Support/Google/Chrome/Local State')
ACCOUNTS = {'main': '~/.claude', 'cx': '~/.claude-exec'}
DEFAULTS = {'cooldown': 30, 'wait': 5}
TOOL_PREFIX = 'mcp__claude-in-chrome__'
# What the Chrome tools say when no extension for this account is connected (Claude Code 2.1.3xx)
NOT_CONNECTED = re.compile(r"No browser responded|Chrome can't be reached|isn't connected right now"
                           r"|extension is not connected|No Chrome extension connected|Bridge not connected"
                           r"|Make sure Chrome is open", re.I)

MAX_REPLY = 1000   # the message was about 500 characters in Claude Code 2.1.358, up from under 400


def load_config():
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG) as f:
            cfg.update(json.load(f))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg):
    keep = {k: v for k, v in cfg.items() if k not in DEFAULTS or v != DEFAULTS[k]}
    tmp = CONFIG + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(keep, f, indent=2)
        f.write('\n')
    os.replace(tmp, CONFIG)


def account():
    """This session's account: main or cx, from CLAUDE_CONFIG_DIR (MonoCode's account folders are links to these)."""
    here = os.path.realpath(os.environ.get('CLAUDE_CONFIG_DIR') or os.path.expanduser('~/.claude'))
    for name, path in ACCOUNTS.items():
        if os.path.realpath(os.path.expanduser(path)) == here:
            return name
    return os.path.basename(here)


def log(msg):
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, 'log'), 'a') as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")


def profile_args(profile):
    """Chrome flags that pick PROFILE, or None when a name cannot be resolved here."""
    if '@' in profile:
        return [f'--profile-email={profile}']
    if re.fullmatch(r'Default|Profile \d+|Guest Profile', profile):
        return [f'--profile-directory={profile}']
    try:
        with open(LOCAL_STATE) as f:
            cache = json.load(f)['profile']['info_cache']
    except (OSError, ValueError, KeyError):
        return None   # macOS keeps Chrome's folder from most apps; use the folder or email instead
    for folder, info in cache.items():
        if profile.lower() in (folder.lower(), str(info.get('name', '')).lower()):
            return [f'--profile-directory={folder}']
    return None


def real_chrome(commands):
    """True when a listed Chrome is one the user can see. A test run's headless Chrome has no extension, and one left
    behind (28 Dec 2026: two, for two days) made Chrome look open while the user's own was closed."""
    return any(re.search(r'/Google Chrome( |$)', c) and '--headless' not in c for c in commands)


def chrome_running():
    try:
        pids = subprocess.run(['pgrep', '-x', 'Google Chrome'], capture_output=True, text=True).stdout.split()
        if not pids:
            return False
        ps = subprocess.run(['ps', '-ww', '-o', 'command=', '-p', ','.join(pids)], capture_output=True, text=True)
        return real_chrome(ps.stdout.splitlines())
    except OSError:
        return True   # cannot tell: leave it to the reply check


def launch(args):
    subprocess.Popen(['open', '-na', 'Google Chrome', '--args', *args], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


def open_profile(acct, why, opener=launch, now=time.time, force=False):
    """Open ACCT's profile unless it was opened in the last `cooldown` s. Returns (state, profile, ready_at): state
    is 'opened', 'recent', 'unset' or 'unknown' (a name this process cannot resolve); ready_at is when the extension
    should have connected after the last open, so a parallel call that saw 'recent' waits for it too."""
    cfg = load_config()
    profile = cfg.get(acct)
    if not profile:
        return 'unset', None, 0
    args = profile_args(str(profile))
    if args is None:
        return 'unknown', profile, 0
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, f'{acct}.lock'), 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)   # parallel hooks: one opens, the rest see 'recent'
        stamp = os.path.join(STATE, f'{acct}.opened')
        try:
            last = float(open(stamp).read().strip() or 0)
        except (OSError, ValueError):
            last = 0
        if not force and now() - last < float(cfg['cooldown']):
            return 'recent', profile, last + float(cfg['wait'])
        opener(args)
        last = now()
        with open(stamp, 'w') as f:
            f.write(str(last))
    log(f'{acct}: opened {profile} ({why})')
    return 'opened', profile, last + float(cfg['wait'])


def hook_input():
    try:
        return json.load(sys.stdin)
    except ValueError:
        return {}


def reply_texts(value):
    """The text parts of a tool reply or error, whatever shape the event gives it."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [t for v in value for t in reply_texts(v)]
    if isinstance(value, dict):
        return [t for k in ('text', 'error', 'content') for t in reply_texts(value.get(k))]
    return []


def not_connected(data):
    """True when the reply is the extension's own short "no browser" message. A page read that merely quotes it is
    long or has it further in, so it never counts."""
    for part in (data.get('error'), data.get('tool_response'), data.get('tool_result')):
        t = '\n'.join(reply_texts(part)).strip()   # the whole reply, so a long page with a short quoting block fails
        if len(t) <= MAX_REPLY and NOT_CONNECTED.search(t[:200]):
            return True
    return False


def wait_until(ready_at):
    time.sleep(max(0.0, min(ready_at - time.time(), 12.0)))   # stay inside the 15 s hook timeout


def emit(event, text):
    print(json.dumps({'hookSpecificOutput': {'hookEventName': event, 'additionalContext': text}}))


def setup_hint(acct):
    return (f'No Chrome profile is set for the {acct} account, so it could not be opened. Tell the user to run: '
            f'python3 {os.path.abspath(__file__)} set {acct} "Profile N" (the folder chrome://version shows in that '
            f'profile, or its Google email).')


def cmd_pretool():
    data = hook_input()
    if not str(data.get('tool_name', '')).startswith(TOOL_PREFIX) or chrome_running():
        return
    acct = account()
    state, profile, ready_at = open_profile(acct, 'Chrome was closed')
    if state in ('opened', 'recent'):
        wait_until(ready_at)   # let the extension connect before the call goes out


def cmd_posttool():
    data = hook_input()
    if not str(data.get('tool_name', '')).startswith(TOOL_PREFIX) or not not_connected(data):
        return
    event = data.get('hook_event_name') or 'PostToolUse'
    acct = account()
    state, profile, ready_at = open_profile(acct, 'no browser connected')
    if state == 'unset':
        emit(event, setup_hint(acct))
    elif state == 'unknown':
        emit(event, f'Chrome profile "{profile}" for the {acct} account is a name this process cannot look up. '
                    f'Tell the user to set the folder or email instead: python3 {os.path.abspath(__file__)} set '
                    f'{acct} "Profile N".')
    else:
        wait_until(ready_at)
        emit(event, f'The {acct} account\'s Chrome profile ("{profile}") has just been opened for you. Retry the '
                    f'Chrome tool call once now. Only if it still reports no browser, tell the user the extension in '
                    f'that profile may be signed out or signed in to a different claude.ai account.')


def cmd_status():
    cfg = load_config()
    print(f'this session: {account()}')
    for acct, path in ACCOUNTS.items():
        profile = cfg.get(acct)
        print(f'  {acct:5} {path:15} {profile or "(not set)"}'
              + ('' if not profile or profile_args(str(profile)) else '  <- name not resolvable here'))
    print(f"cooldown {cfg['cooldown']} s, wait {cfg['wait']} s; Chrome {'running' if chrome_running() else 'closed'}")
    try:
        print(''.join(open(os.path.join(STATE, 'log')).readlines()[-5:]).rstrip())
    except OSError:
        pass


def cmd_selftest():
    global STATE, CONFIG
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        STATE, CONFIG = os.path.join(tmp, 'state'), os.path.join(tmp, 'cfg.json')
        save_config({'main': 'Profile 1', 'cx': 'cx@example.com', 'odd': 'Work', 'cooldown': 30})
        opened, clock = [], [1000.0]
        opener, now = opened.append, (lambda: clock[0])
        assert profile_args('Default') == ['--profile-directory=Default']
        assert profile_args('a@b.co') == ['--profile-email=a@b.co']
        assert open_profile('main', 't', opener, now) == ('opened', 'Profile 1', 1005.0)
        clock[0] += 2
        assert open_profile('main', 't', opener, now) == ('recent', 'Profile 1', 1005.0)   # cool-down, same ready
        assert open_profile('cx', 't', opener, now)[:2] == ('opened', 'cx@example.com')   # per account
        clock[0] += 31
        assert open_profile('main', 't', opener, now)[0] == 'opened'
        assert open_profile('nobody', 't', opener, now)[:2] == ('unset', None)
        assert opened == [['--profile-directory=Profile 1'], ['--profile-email=cx@example.com'],
                          ['--profile-directory=Profile 1']]
        msg = 'No browser responded within the timeout. Make sure Chrome is open with the Claude extension installed.'
        assert not_connected({'error': msg})
        assert not_connected({'tool_response': {'content': [{'type': 'text', 'text': msg}], 'isError': True}})
        assert not_connected({'tool_response': [{'type': 'text', 'text': 'Browser extension is not connected.'}]})
        long = ('Browser extension is not connected. Please ensure the Claude browser extension is installed and running '
                '(https://claude.ai/chrome), and that you are logged into claude.ai with the same account as Claude Code. '
                'If this is your first time connecting to Chrome, you may need to restart Chrome for the installation to '
                'take effect. If you continue to experience issues, please report a bug: '
                'https://github.com/anthropics/claude-code/issues/new?labels=bug,claude-in-chrome')   # 2.1.358
        assert len(long) > 400 and not_connected({'tool_response': [{'type': 'text', 'text': long}]})
        app = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
        assert real_chrome([app]) and real_chrome([app + ' --headless=new', app + ' --profile-directory=Default'])
        assert not real_chrome([app + ' --headless=new --no-first-run']) and not real_chrome([])
        assert not not_connected({'tool_response': [{'type': 'text', 'text': 'Navigated to https://example.com'}]})
        page = 'Troubleshooting guide. ' * 12 + msg   # a page that quotes the message is not a failure
        assert not not_connected({'tool_response': [{'type': 'text', 'text': page}]})
        assert not not_connected({'tool_response': [{'type': 'text', 'text': page}, {'type': 'text', 'text': msg}]})
    print('selftest ok')


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'status'
    try:
        if cmd == 'pretool':
            cmd_pretool()
        elif cmd == 'posttool':
            cmd_posttool()
        elif cmd == 'open':
            acct = sys.argv[2] if len(sys.argv) > 2 else account()
            state, profile, _ = open_profile(acct, 'by hand', force=True)
            print(f'{acct}: {state}' + (f' ({profile})' if profile else ''))
        elif cmd == 'set' and len(sys.argv) == 4:
            cfg = load_config()
            cfg[sys.argv[2]] = sys.argv[3]
            save_config(cfg)
            ok = profile_args(sys.argv[3]) is not None
            print(f'{sys.argv[2]} -> {sys.argv[3]}' + ('' if ok else '  (a name: only resolvable where Chrome\'s '
                                                                     'folder is readable; prefer folder or email)'))
        elif cmd == 'status':
            cmd_status()
        elif cmd == 'selftest':
            cmd_selftest()
        else:
            print(__doc__)
            sys.exit(2)
    except Exception as e:   # a hook must never break the tool call
        if cmd in ('pretool', 'posttool'):
            log(f'error in {cmd}: {e!r}')
        else:
            raise


if __name__ == '__main__':
    main()
