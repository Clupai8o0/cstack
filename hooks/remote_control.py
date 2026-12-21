#!/usr/bin/env python3
"""Remote Control scope: which machines start Claude sessions with Remote Control on.

Scope "all" = every machine; "lab" = only the home-lab machines (Linux), which always have it on. The choice lives in
claude-shared/remote-control.json ({"scope", "updatedAt" ms, "by"}); newest updatedAt wins, so MonoCode's desktop,
its host and the phone can all set it. Applying writes only remoteControlAtStartup into each account's settings.json.

  remote_control.py status [--json]                       scope, who set it, this machine's wanted value, accounts
  remote_control.py set all|lab [--at MS] [--by NAME] [--over SCOPE@MS] [--json]   save (unless older than the stored one) and apply;
                                                          --over SCOPE@MS: an older stamp still replaces the stored choice while
                                                          it is still SCOPE at MS (MonoCode mirroring a host's choice exactly)
  remote_control.py apply [--json]                        write the wanted value into every account

REMOTE_CONTROL_CONFIG overrides the config path (tests). Added 28 Oct 2026 (MonoCode home-lab options, A).
"""
import fcntl
import json
import os
import sys
import tempfile
import time
from pathlib import Path

SHARED = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KEY = 'remoteControlAtStartup'
SCOPES = ('all', 'lab')
DEFAULT = {'scope': 'all', 'updatedAt': 0, 'by': 'default'}
MAX_AHEAD_MS = 24 * 3600 * 1000  # a choice stamped later than this would beat every real one


def config_path():
    return os.environ.get('REMOTE_CONTROL_CONFIG') or os.path.join(SHARED, 'remote-control.json')


def is_lab():
    return sys.platform.startswith('linux')


def accounts():
    """(name, home) for every existing account dir: main = ~/.claude, cx = ~/.claude-exec (+ ~/.claude-cx if there)."""
    home = Path.home()
    out = []
    for name, d in (('main', '.claude'), ('cx', '.claude-exec'), ('cx', '.claude-cx')):
        if (home / d).is_dir():
            out.append((name, home / d))
    return out


def load_config():
    try:
        with open(config_path()) as f:
            d = json.load(f)
    except (OSError, ValueError):
        return dict(DEFAULT)
    if not isinstance(d, dict) or d.get('scope') not in SCOPES:
        return dict(DEFAULT)
    try:
        at = int(d.get('updatedAt') or 0)
    except (TypeError, ValueError):
        at = 0
    return {'scope': d['scope'], 'updatedAt': at, 'by': str(d.get('by') or 'unknown')}


def wanted(cfg=None):
    cfg = cfg or load_config()
    return cfg['scope'] == 'all' or is_lab()


def lock():
    """Held while the config or a settings file changes, so two writers at once can't let an older choice win."""
    d = os.path.join(str(Path.home()), '.local', 'state')
    os.makedirs(d, exist_ok=True)
    f = open(os.path.join(d, 'remote-control.lock'), 'w')
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def write_atomic(path, text, mode=None):
    path = os.path.realpath(path)  # through symlinks to the real file
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.', dir=d)
    try:
        with os.fdopen(fd, 'w') as f:
            f.write(text)
        os.chmod(tmp, mode if mode is not None else 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def detect_indent(text):
    for line in text.splitlines()[1:]:
        stripped = line.lstrip(' \t')
        if stripped and stripped != line:
            ws = line[:len(line) - len(stripped)]
            return '\t' if ws.startswith('\t') else len(ws)
    return 2


def read_settings(home):
    try:
        with open(home / 'settings.json') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def apply_value(value):
    """Write KEY = value into each account's settings.json, touching nothing else. Returns accounts changed."""
    changed = []
    for name, home in accounts():
        path = home / 'settings.json'
        real = os.path.realpath(str(path))
        try:
            with open(real) as f:
                text = f.read()
            d = json.loads(text) if text.strip() else {}
            mode = os.stat(real).st_mode & 0o7777
        except FileNotFoundError:
            text, d, mode = '', {}, 0o644
        except ValueError:
            continue  # unreadable settings: leave it alone
        if not isinstance(d, dict) or d.get(KEY) is value:
            continue
        d[KEY] = value  # an existing key keeps its place; a new one goes last
        body = text.strip()
        indent = detect_indent(text) if '\n' in body else (None if body else 2)  # a one-line file stays one line
        out = json.dumps(d, indent=indent, ensure_ascii=False)
        if text.endswith('\n') or not text:
            out += '\n'
        write_atomic(real, out, mode)
        changed.append(name)
    return changed


def status(cfg=None):
    cfg = cfg or load_config()
    accts = []
    for name, home in accounts():
        d = read_settings(home) or {}
        accts.append({'account': name, 'dir': home.name, 'enabled': d.get(KEY) is True})
    return {'scope': cfg['scope'], 'updatedAt': cfg['updatedAt'], 'by': cfg['by'], 'lab': is_lab(),
            'wanted': wanted(cfg), 'accounts': accts}


def set_scope(scope, at=None, by=None, over=None):
    if scope not in SCOPES:
        raise ValueError('scope must be all or lab')
    now = int(time.time() * 1000)
    at = now if at is None else int(at)
    if at > now + MAX_AHEAD_MS:
        raise ValueError('that time is more than a day ahead')
    with lock():
        cur = load_config()
        # An older stamp only replaces the exact choice the caller read (over: scope, stamp), never one saved meanwhile.
        if at < cur['updatedAt'] and over != (cur['scope'], cur['updatedAt']):
            out = status(cur)
            out['changed'] = False
            return out
        cfg = {'scope': scope, 'updatedAt': at, 'by': (by or 'unknown')[:80]}
        changed = cfg != cur
        if changed:
            write_atomic(config_path(), json.dumps(cfg, indent=2) + '\n')
        apply_value(wanted(cfg))
    out = status(cfg)
    out['changed'] = changed
    return out


def main(argv):
    as_json = '--json' in argv
    args = [a for a in argv if a != '--json']
    cmd = args[0] if args else 'status'
    try:
        if cmd == 'status':
            out = status()
        elif cmd == 'apply':
            with lock():
                apply_value(wanted())
            out = status()
        elif cmd == 'set':
            if len(args) < 2:
                raise ValueError('usage: set all|lab [--at MS] [--by NAME] [--over SCOPE@MS]')
            at = by = over = None
            rest = args[2:]
            i = 0
            while i < len(rest):
                if rest[i] == '--at' and i + 1 < len(rest):
                    at = int(rest[i + 1])
                    i += 2
                elif rest[i] == '--by' and i + 1 < len(rest):
                    by = rest[i + 1]
                    i += 2
                elif rest[i] == '--over' and i + 1 < len(rest):
                    over_scope, sep, over_at = rest[i + 1].partition('@')
                    if not sep or over_scope not in SCOPES:
                        raise ValueError('--over takes SCOPE@MS, the choice the caller read')
                    over = (over_scope, int(over_at))
                    i += 2
                else:
                    raise ValueError('unknown argument: ' + rest[i])
            out = set_scope(args[1], at, by, over)
        else:
            raise SystemExit(__doc__)
    except (ValueError, OSError) as e:
        if as_json:
            print(json.dumps({'error': str(e)}))
        else:
            print('remote_control: ' + str(e), file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(out))
    else:
        print('scope %s (set by %s), this machine: %s' % (out['scope'], out['by'], 'on' if out['wanted'] else 'off'))
        for a in out['accounts']:
            print('  %s: %s' % (a['account'], 'on' if a['enabled'] else 'off'))
        if 'changed' in out:
            print('changed' if out['changed'] else 'not changed (an older choice)')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
