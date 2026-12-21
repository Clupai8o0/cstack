# Shared interfaces (v1)

Version **1** of the contract between this layer and [MonoCode](monocode.md). Bump the version when a field
shape changes; MonoCode should ignore unknown keys.

## Environment

| Variable | Meaning |
|---|---|
| `$CLUPAI_HOME` | This repo on disk (default `~/clupai`). Hooks, rules, skills and scripts live here. |

MonoCode should resolve `hooks/claims.py` and `hooks/stacks.py` through `$CLUPAI_HOME`, not a fixed home path.

## `claims.py list --json DIR`

Read-only. Returns live claims and notes for the git repo containing `DIR`.

```json
{
  "top": "/abs/path/to/worktree",
  "here": "relative/path/from/top/to/cwd",
  "claims": [
    {"file": "src/a.ts", "worktree": "/abs/top", "session": "uuid", "branch": "main", "at": 1730000000.0, "name": "proj-cx04"}
  ],
  "notes": [
    {"text": "doing X", "worktree": "/abs/top", "session": "uuid", "branch": "main", "at": 1730000000.0, "noted_at": 1730000000.0, "name": "proj-cx04"}
  ]
}
```

- `top`: git worktree root, or `null` when `DIR` is not in a repo.
- `here`: where `DIR` sits inside `top` (for symlink mapping).
- `claims[]`: files a live session is editing. Stale sessions are omitted.
- `notes[]`: status notes from live sessions.

## `stacks.py list --json`

Read-only. Returns shared Docker stacks, simulators and leases. See `hooks/stacks.py snapshot()`.

## Close line

The last reply of a finished turn may end with a line MonoCode parses for session badges:

```
Close: Safe to close: nothing left to do.
Close: Safe to close, handover ready: .claude/handoff.md
Close: Not safe to close: <reason>
```

The `Close:` prefix is required. The on-the-go output style writes these lines.

## `reviews.py status --json [--cwd DIR]`

Read-only. Says whether the working tree as it is now was seen by an outside review. Exit code 0 reviewed,
1 not reviewed, 2 cannot tell. `.claude/handoff.md` is left out of the tree.

```json
{"state": "reviewed", "tree": "<git tree id>", "routes": ["codex", "agy:gemini-4-neon-high"],
 "time": "2026-12-22T00:40:00+00:00", "changed": [], "base": "main"}
```

- `state`: `reviewed`, `not_reviewed`, or `unknown` (exit 2: not a git repo, git timed out, a submodule has
  uncommitted changes); every other field is then empty or `null`.
- `routes`: every route that reviewed exactly this tree. Empty when not reviewed.
- `time`: the matching review. When not reviewed: the last review of this worktree, or of the repo when this
  worktree has none (that is the one `changed` compares against). `null` when the repo has none.
- `changed`: files that differ from the last reviewed tree. `null` when git has pruned that tree.
- `base`: the branch or commit the review compared against. `null` means it read uncommitted changes only.

## `.claude/handoff.md`

Free-form markdown handoff between sessions on one project. Written by the agent, read at session start and before
auto-compact. Not validated by a hook beyond freshness checks in `hooks/reset.py`.

## MonoCode location file

Path: `~/.local/state/monocode-fork/location.json`

Written by the MonoCode fork about every 60 s while it runs. Read by `hooks/alerts.py` for "ring at my places".

```json
{"ring": true, "place": "Home", "reason": "saved", "at": 1730000000}
```

- Missing, unreadable, or older than `places_fresh` (default 600 s) in `alerts.json`: alerts may ring as usual.
- `ring: false`: notification shows, no sound.
