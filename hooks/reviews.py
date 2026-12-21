#!/usr/bin/env python3
"""Record outside reviews by Git tree, shared across a repository's worktrees."""
import argparse, datetime, fcntl, json, os, shutil, subprocess, sys, tempfile, time

# Written after the review, as part of ending the work, so it is left out of the tree a review covers.
HANDOFF = '.claude/handoff.md'


def git(cwd, *args, env=None, optional=False, stdin=None):
    timeout = 20 if args[0] == 'add' else 5
    # A post-index-change hook on the temporary index must not modify the checkout.
    cmd = ['git', '-C', cwd, '-c', 'core.hooksPath=' + os.devnull, *args]
    try:
        r = subprocess.run(cmd, env=env, capture_output=True, timeout=timeout,
                           input=None if stdin is None else os.fsencode(stdin))
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'git {args[0]} timed out after {timeout}s') from None
    if optional and r.returncode == 1:
        return None
    if r.returncode:
        raise RuntimeError(os.fsdecode(r.stderr).strip() or f'git {args[0]} failed')
    out = os.fsdecode(r.stdout)
    return out if '-z' in args else out.removesuffix('\n')


def store(cwd):
    common = git(cwd, 'rev-parse', '--git-common-dir')
    return os.path.abspath(os.path.join(cwd, common, 'claude-reviews.jsonl'))


def tree(cwd):
    top = git(cwd, 'rev-parse', '--show-toplevel')
    total, unborn = 0, []
    for name in git(top, 'ls-files', '-o', '--exclude-standard', '-z').split('\0'):
        if name.endswith('/'):
            # A nested repository. `add` refuses one that has no commit yet, so leave that one out.
            if git(os.path.join(top, name), 'rev-parse', '--verify', '-q', 'HEAD', optional=True) is None:
                unborn.append(':(top,exclude)' + name.rstrip('/'))
        elif name:
            try:
                total += os.lstat(os.path.join(top, name)).st_size
            except OSError:
                pass                                   # gone since the listing
    if total > 100 * 1024 * 1024:
        raise RuntimeError(f'untracked files too large to stamp ({total / 1024**2:.0f} MB)')

    if os.path.exists(os.path.join(top, '.gitmodules')):
        # A tree records only a submodule's commit, so an edit inside one would keep an old stamp valid.
        for line in git(top, 'status', '--porcelain=v2', '--ignore-submodules=none', '-uno', '-z').split('\0'):
            parts = line.split(' ', 8)
            if parts[0] in ('1', '2') and len(parts) > 8 and parts[2][:1] == 'S' and parts[2][2:] != '..':
                raise RuntimeError(f'submodule {parts[8]} has uncommitted changes, which a tree id cannot record')

    index = os.path.join(top, git(top, 'rev-parse', '--git-path', 'index'))
    # The temporary index and its lock live in the system temp folder: outside the files `add -A` sees, and
    # cleaned up by the system if this process is killed half way.
    with tempfile.TemporaryDirectory() as tmp:
        copy = os.path.join(tmp, 'index')
        if os.path.exists(index):  # an empty repo may not have an index yet
            shutil.copy2(index, copy)
        env = dict(os.environ, GIT_INDEX_FILE=copy)
        # `add` skips a file marked assume-unchanged, or skip-worktree while it is on disk: clear the marks
        # on the copy so an edit to one still changes the tree.
        marked = [e[2:] for e in git(top, 'ls-files', '-v', '-z', env=env).split('\0')
                  if e[:1].islower() or e[:1] == 'S' and os.path.lexists(os.path.join(top, e[2:]))]
        if marked:
            git(top, 'update-index', '--no-assume-unchanged', '--no-skip-worktree', '-z', '--stdin',
                env=env, stdin='\0'.join(marked))
        git(top, 'add', '-A', '--', '.', *unborn, env=env)
        # Taken out after the add, not left out of it: `add` refuses a pathspec under a git-ignored folder,
        # even an exclude, and many repos ignore `.claude`.
        git(top, 'rm', '--cached', '-q', '--ignore-unmatch', '--', HANDOFF, env=env)
        return git(top, 'write-tree', env=env)


def record(cwd, route, base=None, secs=None, tree_id=None):
    tree_id = tree_id or tree(cwd)
    top = git(cwd, 'rev-parse', '--show-toplevel')
    branch = git(top, 'branch', '--show-current')
    head = git(top, 'rev-parse', '--verify', '-q', 'HEAD', optional=True)
    session = (os.getenv('CLAUDE_SESSION_ID') or os.getenv('CLAUDE_CODE_SESSION_ID')
               or os.getenv('CODEX_THREAD_ID') or None)
    path, deadline = store(top), time.monotonic() + 3
    while True:
        with open(path, 'a+', encoding='utf-8') as f:
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError('review lock busy after 3 seconds, skipped write')
                    time.sleep(0.05)
            try:
                if os.fstat(f.fileno()).st_ino != os.stat(path).st_ino:
                    continue                           # the store was replaced while we waited: lock the new file
            except FileNotFoundError:
                continue
            stamp = dict(time=datetime.datetime.now().astimezone().isoformat(timespec='seconds'),
                         top=top, branch=branch, head=head, tree=tree_id, base=base, route=route,
                         secs=secs, session=session)
            f.write(json.dumps(stamp) + '\n')
            f.seek(0)
            lines = f.readlines()
            if len(lines) > 2000:
                # Replace, never cut in place: a reader takes no lock and must see the old file or the new one whole.
                tmp = f'{path}.{os.getpid()}.tmp'
                with open(tmp, 'w', encoding='utf-8') as out:
                    out.writelines(lines[-1000:])
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(tmp, path)
            return


def records(cwd):
    path = store(cwd)
    rows = []
    try:
        with open(path, encoding='utf-8') as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue                       # one damaged line must not hide every other stamp
                if isinstance(row, dict) and all(isinstance(row.get(k), str) and row[k] for k in ('tree', 'route', 'time')):
                    rows.append(row)
    except FileNotFoundError:
        pass
    return rows


def status(cwd):
    current = tree(cwd)
    rows = records(cwd)
    data = dict(state='not_reviewed', tree=current, routes=[], time=None, changed=[], base=None)
    matches = [r for r in rows if r['tree'] == current]
    if matches:
        routes = list(dict.fromkeys(r['route'] for r in matches))
        when = matches[-1]['time']
        # A review without a base read only the uncommitted changes: say so, since the tree id also
        # covers commits made before it.
        bases = list(dict.fromkeys(r['base'] for r in matches if isinstance(r.get('base'), str) and r['base']))
        scope = f'changes since {bases[-1]}' if bases else 'uncommitted changes only'
        data.update(state='reviewed', time=when, routes=routes, base=bases[-1] if bases else None)
        return data, f'reviewed: {", ".join(routes)} ({when}, {scope})'
    if not rows:
        return data, 'not reviewed: no review recorded for this repo'
    top = git(cwd, 'rev-parse', '--show-toplevel')
    last = ([r for r in rows if r.get('top') == top] or rows)[-1]    # this worktree's last review, if it has one
    data['time'] = last['time']
    review = f'{last["route"]} review at {last["time"]}'
    # Unreachable review trees may have been pruned by git gc.
    previous = git(cwd, 'rev-parse', '--verify', '-q', '--end-of-options', last['tree'] + '^{tree}', optional=True)
    if not previous:
        data['changed'] = None
        return data, f'not reviewed: tree for the {review} is gone'
    diff = git(cwd, 'diff', '--name-only', '-z', previous, current, '--')
    changed = diff.rstrip('\0').split('\0') if diff else []
    data['changed'] = changed
    return data, f'not reviewed: {len(changed)} file(s) changed since the {review}'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('record', 'status', 'list', 'tree'):
        cmd = commands.add_parser(name)
        cmd.add_argument('--cwd', default=os.getcwd())
        if name == 'record':
            cmd.add_argument('--route', required=True)
            cmd.add_argument('--base')
            cmd.add_argument('--secs', type=float)
            cmd.add_argument('--tree')
        if name in ('status', 'list'):
            cmd.add_argument('--json', action='store_true')
        if name == 'list':
            cmd.add_argument('-n', type=int, default=10)
    a = parser.parse_args()
    try:
        if a.command == 'tree':
            print(tree(a.cwd))
        elif a.command == 'record':
            record(a.cwd, a.route, a.base, a.secs, a.tree)
        elif a.command == 'list':
            rows = records(a.cwd)[-a.n:] if a.n > 0 else []
            if a.json:
                print(json.dumps(rows))
            else:
                for r in rows:
                    print(r['time'], r['route'], r.get('branch') or '-', r['tree'])
        else:
            data, line = status(a.cwd)
            if a.json:
                print(json.dumps(data))
            else:
                print(line)
                for name in (data['changed'] or [])[:10]:
                    print(name)
            return int(data['state'] != 'reviewed')
    except Exception as exc:
        if a.command == 'status' and a.json:
            print(json.dumps(dict(state='unknown', tree=None, routes=[], time=None, changed=None, base=None)))
        else:
            print('unknown:', ' '.join(str(exc).splitlines()),
                  file=sys.stdout if a.command == 'status' else sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
