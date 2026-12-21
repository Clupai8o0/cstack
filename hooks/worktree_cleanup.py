#!/usr/bin/env python3
"""Remove stale mc/ worktrees of one repo. Dry run unless --apply.

Only `git worktree remove` (never --force) is used and branches are never touched,
so every commit stays on its branch. Any check that errors or times out keeps the worktree.

  worktree_cleanup.py                    dry run: prints REMOVE/KEEP and a reason for each
  worktree_cleanup.py --apply [--limit N]
Undo one removal: git -C <repo> worktree add <path> <branch>, both from the restore list.
Runs every night from launchd (../launchd/com.example.worktree-cleanup.plist, log ~/Library/Logs/worktree-cleanup.log).
"""
import argparse, collections, fnmatch, glob, json, os, pathlib, re, sqlite3, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

HOME = os.path.expanduser("~")
REPO = f"{HOME}/projects/monocode"
RESTORE_LIST = f"{REPO}/.claude/worktree-cleanup.tsv"
APP_DATA = f"{HOME}/Library/Application Support/com.monocode*/monocode.db"
CLAIMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "claims.py")
BRANCH_PREFIX = "refs/heads/mc/"
MIN_AGE_HOURS = 24
# Ignored files that a build or install recreates. Anything ignored and not listed here keeps the worktree.
REGENERABLE = ["node_modules", "dist", ".vite", ".turbo", ".cache", "coverage",
               "__pycache__", "*.pyc", "*.tsbuildinfo", ".DS_Store"]
BUILD_OUTPUT = {"host", "host-packages", "host-runtime-cache", ".npm", ".DS_Store"}   # what `npm run host:build` puts in build/
IN_PROGRESS = ["MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "rebase-merge", "rebase-apply", "sequencer"]
ENV = dict(os.environ, GIT_OPTIONAL_LOCKS="0")   # our reads never take the index lock


def run(cmd, timeout=60, cwd=None, ok=(0,)):
    r = subprocess.run(cmd, capture_output=True, text=True, env=ENV, timeout=timeout, cwd=cwd, stdin=subprocess.DEVNULL)
    if r.returncode not in ok:
        raise RuntimeError(f"{cmd[0]} exited {r.returncode}: {r.stderr.strip()[:200]}")
    return r.stdout


def git(d, *a, **k):
    return run(["git", "-C", d, *a], **k)


def inside(path, root):
    return path == root or path.startswith(root + "/")


def worktrees():
    out = []
    for block in git(REPO, "worktree", "list", "--porcelain").strip().split("\n\n"):
        t = {"branch": None, "locked": False}
        for line in block.splitlines():
            key, _, val = line.partition(" ")
            if key == "worktree": t["path"] = val
            elif key == "HEAD": t["head"] = val
            elif key == "branch": t["branch"] = val
            elif key == "locked": t["locked"] = True
        out.append(t)
    return out


# ---- facts shared by all worktrees (a failure here stops the whole run) ----

def chats():
    """{path: 'live' | 'archived'} and the raw text of every orchestration run, from every MonoCode build."""
    paths, runs = {}, []
    files = glob.glob(APP_DATA)
    if not files:
        raise RuntimeError("no MonoCode database found")
    for f in files:
        db = sqlite3.connect(pathlib.Path(f).as_uri() + "?mode=ro", uri=True, timeout=5)
        try:
            flying = {r[0] for r in db.execute("select session_id from in_flight_sessions")}
            rows = [(i, p, a) for i, c, w, a in db.execute("select id, cwd, worktree_cwd, archived from sessions") for p in (c, w)]
            rows += [(i, c, 0) for i, c in db.execute("select session_id, cwd from in_flight_sessions")]
            for sid, p, archived in rows:
                if p:
                    live = not archived or sid in flying
                    if live or p not in paths:
                        paths[p] = "live" if live else "archived"
            runs += [r[0] for r in db.execute("select state from orchestration_runs")]
        finally:
            db.close()
    return paths, "\n".join(runs)


def my_processes():
    """{pid: start time} of this user's processes; a pid whose start time changed went to another process.

    Left out: the `/usr/bin/login` above each terminal shell. It runs as root, so lsof may not read it, and no
    session works inside it (its shell is listed on its own). Anything else lsof cannot read still stops the run.
    """
    me = str(os.getuid())
    rows = [l.split(None, 3) for l in run(["ps", "-U", me, "-o", "pid=,uid=,stat=,lstart="]).splitlines()]
    if any(len(r) != 4 for r in rows):
        raise RuntimeError("ps gave a process with no start time")
    if str(os.getpid()) not in {r[0] for r in rows}:
        raise RuntimeError("ps did not list this process, so its list cannot be trusted")
    other, logins = [r[0] for r in rows if r[1] != me], set()
    if other:      # runs as someone else: only a terminal's login is known to be harmless
        for l in run(["ps", "-o", "pid=,comm=", "-p", ",".join(other)], ok=(0, 1)).splitlines():
            pid, _, comm = l.strip().partition(" ")
            if comm.strip() == "/usr/bin/login":
                logins.add(pid)
    return {pid: start for pid, uid, stat, start in rows
            if pid not in logins and "Z" not in stat and "E" not in stat}     # not zombies or exiting ones


def lsof_cwds(pids=()):
    """(the processes lsof gave a working folder for, those folders); `pids` asks about those alone."""
    only = ["-a", "-p", ",".join(sorted(pids))] if pids else []
    pid, seen, dirs = None, set(), set()
    for l in run(["lsof", "-w", "-n", "-P", *only, "-d", "cwd", "-F", "pn"], ok=(0, 1)).splitlines():
        if l[:1] == "p":
            pid = l[1:]
        elif l.startswith("n/") and pid:      # a process listed with no folder was not seen
            seen.add(pid)
            dirs.add(l[1:])
    return seen, dirs


def process_dirs(looks=4):
    """Every folder one of this user's processes is working in. Each look reads all of them afresh."""
    dirs, unseen = set(), set()
    for look in range(looks):
        if look:
            time.sleep(1)
        before = my_processes()
        seen, found = lsof_cwds()
        missed = sorted(set(before) - seen)
        if missed:      # one listing now and then misses a process that is there (21 Dec 2026), so ask about those alone
            again, more = lsof_cwds(missed)
            seen, found = seen | again, found | more
        after = my_processes()
        dirs |= found
        unseen = {p for p, start in before.items() if after.get(p) == start} - seen      # there before and after, never seen
        if not unseen:
            return dirs
    pids = sorted(unseen)[:5]      # lsof skips what it may not read, and one of those could be a session
    names = run(["ps", "-o", "pid=,command=", "-p", ",".join(pids)], ok=(0, 1)).splitlines()
    raise RuntimeError(f"lsof could not see processes {pids} in {looks} looks: "
                       + "; ".join(" ".join(n.split())[:80] for n in names))


def claims():
    """What live sessions claim. claims.py exits 0 even when it fails, but then says so on stderr."""
    r = subprocess.run([sys.executable, CLAIMS, "list"], capture_output=True, text=True, cwd=REPO, timeout=60, stdin=subprocess.DEVNULL)
    if r.returncode or r.stderr.strip():
        raise RuntimeError(f"claims.py failed: {r.stderr.strip()[:200]}")
    return r.stdout


def handoffs(trees):
    """Text of every handoff or status file in the main repo and all worktrees."""
    text = []
    for t in trees:
        for f in glob.glob(glob.escape(t["path"]) + "/.claude/*.md"):
            if re.search("handoff|status", os.path.basename(f), re.I):
                text.append(open(f, errors="replace").read())
    return "\n".join(text)


def link_targets(trees):
    """Worktrees that another worktree's node_modules or target symlinks into."""
    out = []
    for t in trees:
        for n in ("node_modules", "target", "src-tauri/target"):
            p = f"{t['path']}/{n}"
            if os.path.islink(p):
                out.append((t["path"], os.path.realpath(p)))
    return out


def facts_live():
    paths, runs = chats()
    return {"chats": paths, "runs": runs, "cwds": process_dirs(), "claims": claims()}


# ---- rules: each returns a reason to keep, or None ----

def rule_branch(t):
    if not t["branch"]: return "detached HEAD"
    if not t["branch"].startswith(BRANCH_PREFIX): return "branch is not mc/"
    if git(REPO, "rev-parse", "--verify", t["branch"]).strip() != git(t["path"], "rev-parse", "HEAD").strip():
        return "branch does not point at HEAD"


def rule_locked(t):
    return "locked" if t["locked"] else None


def rule_age(t):
    st = os.stat(t["path"])
    newest = max(st.st_birthtime, st.st_mtime, os.path.getmtime(t["gitdir"] + "/logs/HEAD"))
    if time.time() - newest < MIN_AGE_HOURS * 3600: return f"less than {MIN_AGE_HOURS}h old"


def rule_in_progress(t):
    for n in IN_PROGRESS:
        if os.path.exists(f"{t['gitdir']}/{n}"): return f"git operation in progress: {n}"


def regenerable(path):
    name = os.path.basename(path)
    if os.path.islink(path): return True
    if name == "target": return os.path.exists(f"{path}/CACHEDIR.TAG")      # Cargo marks its own
    if name == "build": return os.path.isdir(path) and set(os.listdir(path)) <= BUILD_OUTPUT
    return any(fnmatch.fnmatch(name, g) for g in REGENERABLE)


def rule_files(t):
    """Nothing uncommitted, and ignored files are only things a build recreates."""
    p, dirty, precious = t["path"], [], []
    items = iter(git(p, "status", "--porcelain", "-z", "--untracked-files=normal", "--ignored", "--ignore-submodules=none").split("\0"))
    for e in items:
        if not e: continue
        code, name = e[:2], e[3:]
        if code[0] in "RC": next(items)      # rename: skip the old name
        if code != "!!":
            dirty.append(name)
        elif not regenerable(f"{p}/{name.rstrip('/')}"):
            precious.append(name)
    t["dirty"], t["precious"] = dirty, precious
    if dirty: return "uncommitted changes"
    if precious: return "ignored files worth keeping"


def rule_hidden_edits(t):
    """Files marked assume-unchanged or skip-worktree hide their edits from git status."""
    if any(l[0].islower() or l[0] == "S" for l in git(t["path"], "ls-files", "-v").splitlines()): return "files hidden from git status"


def rule_reflog(t):
    """Commits only this worktree's own reflog or refs know (reset or detached work) would lose their last pointer."""
    if git(t["path"], "for-each-ref", "refs/worktree", "refs/bisect", "refs/rewritten").strip(): return "refs of its own"
    def shas(f): return {s for l in pathlib.Path(f).read_text(errors="replace").splitlines() for s in l.split()[:2]} if os.path.exists(f) else set()
    only = shas(t["gitdir"] + "/logs/HEAD") - shas(f"{t['common']}/logs/{t['branch']}") - {t["head"], "0" * 40}   # zeros = branch renamed
    for s in only:
        r = subprocess.run(["git", "-C", REPO, "for-each-ref", "--count=1", "--contains", s], capture_output=True, text=True, timeout=60)
        if r.returncode or not r.stdout.strip(): return "commits only in this worktree's reflog"


def rule_chat(t, f):
    hits = {s for p, s in f["chats"].items() if inside(p, t["path"])}
    if "live" in hits: return "open or running chat"
    if t["path"] in f["runs"] or os.path.basename(t["path"]) in f["runs"]: return "orchestration run"
    if hits: return "archived chat"


def rule_in_use(t, f):
    if any(inside(d, t["path"]) for d in f["cwds"]): return "a process is running in it"
    if os.path.basename(t["path"]) in f["claims"]: return "claimed by a session"


def rule_mentioned(t, f):
    names = [os.path.basename(t["path"]), t["branch"].removeprefix("refs/heads/")]
    if any(re.search(r"(?<![\w-])" + re.escape(n) + r"(?![\w-])", f["handoffs"]) for n in names): return "named in a handoff"
    if any(src != t["path"] and inside(dst, t["path"]) for src, dst in f["links"]): return "another worktree links into it"
    if any(o != t["path"] and inside(o, t["path"]) for o in f["paths"]): return "contains another worktree"


def reasons(t, f):
    """Every reason to keep this worktree; empty means remove."""
    if t["path"] == REPO: return ["main checkout"]
    if not os.path.isdir(t["path"]): return ["folder missing"]
    try:
        t["gitdir"] = git(t["path"], "rev-parse", "--absolute-git-dir").strip()
        t["common"] = os.path.realpath(f"{REPO}/.git")
    except Exception as e:
        return [f"check failed: {e}"]
    out = []
    for rule, args in ((rule_branch, ()), (rule_locked, ()), (rule_age, ()), (rule_in_progress, ()), (rule_files, ()),
                       (rule_hidden_edits, ()), (rule_reflog, ()), (rule_chat, (f,)), (rule_in_use, (f,)), (rule_mentioned, (f,))):
        if not t["branch"] and rule in (rule_reflog, rule_mentioned): continue
        try:
            why = rule(t, *args)
        except Exception as e:
            why = f"check failed: {rule.__name__}: {str(e)[:200]}"
        if why: out.append(why)
    return out


def recheck(t):
    """The checks that can change while we run, again, right before removing."""
    f = facts_live()
    for _ in range(3):      # the app's own `git status` scan passes through in under a second
        if rule_in_use(t, f) != "a process is running in it": break
        time.sleep(3)
        f["cwds"] = process_dirs()
    return (rule_branch(t) or rule_in_progress(t) or rule_hidden_edits(t) or rule_reflog(t) or rule_files(t)
            or rule_chat(t, f) or rule_in_use(t, f))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--restore-list", default=RESTORE_LIST, help="TSV written (appended) before anything is removed")
    ap.add_argument("--limit", type=int, default=0, help="remove at most N")
    ap.add_argument("--max-load", type=float, default=30, help="wait while the 1-minute load is above this")
    ap.add_argument("--json", help="write the full result here")
    a = ap.parse_args()
    print(f"\n== {time.strftime('%F %T')}")
    trees = worktrees()
    facts = facts_live()
    facts.update(handoffs=handoffs(trees), links=link_targets(trees), paths=[t["path"] for t in trees])
    with ThreadPoolExecutor(4) as ex:
        for t, why in zip(trees, ex.map(lambda t: reasons(t, facts), trees)): t["keep"] = why
    remove = [t for t in trees if not t["keep"]]
    for t in trees:
        if t["keep"]:
            print("KEEP  ", os.path.basename(t["path"]), "|", "; ".join(t["keep"]), "|", (t.get("dirty", []) + t.get("precious", []))[:6])
    for t in remove: print("REMOVE", os.path.basename(t["path"]), t["branch"], t["head"])
    print(f"\n{len(trees)} worktrees: {len(remove)} to remove, {len(trees) - len(remove)} kept")
    for k, n in collections.Counter(t["keep"][0] for t in trees if t["keep"]).most_common(): print(f"  {n:4} {k}")
    if a.json: pathlib.Path(a.json).write_text(json.dumps(trees, indent=1))
    if not a.apply:
        print("dry run: nothing removed"); return

    todo = remove[:a.limit] if a.limit else remove
    if todo:  # with nothing to remove, neither the list nor its folder is made
        os.makedirs(os.path.dirname(os.path.abspath(a.restore_list)), exist_ok=True)  # a repo may have no .claude yet
        new = not os.path.exists(a.restore_list)
        with open(a.restore_list, "a") as f:
            if new: f.write("path\tbranch\thead\n")
            for t in todo: f.write(f"{t['path']}\t{t['branch'].removeprefix('refs/heads/')}\t{t['head']}\n")
    done, failed = 0, 0
    for t in todo:
        try:
            while os.getloadavg()[0] > a.max_load: time.sleep(20)
            why = recheck(t)
            if not why: git(REPO, "worktree", "remove", t["path"], timeout=300)
        except Exception as e:
            why, failed = f"failed: {e}", failed + 1
        done += not why
        print("SKIPPED" if why else "REMOVED", t["path"], why or "", flush=True)
    print(f"removed {done} of {len(todo)}")
    if failed: raise RuntimeError(f"{failed} of {len(todo)} removals failed")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        if "--apply" in sys.argv:      # nobody reads the log of a job that quietly stopped working
            subprocess.run(["osascript", "-e", 'display notification "See ~/Library/Logs/worktree-cleanup.log" with title "Worktree cleanup failed"'])
        raise
