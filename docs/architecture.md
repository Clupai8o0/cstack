# Architecture

**One folder holds the rules, hooks, skills and mods. Every agent links to it. Hooks coordinate sessions through small JSON files, which a GUI can read too.**

## Layout at runtime

```mermaid
flowchart LR
  subgraph home["$CLUPAI_HOME (this repo)"]
    R[rules/CLAUDE.md]
    D[agents/*/DELTA.md]
    H[hooks/*.py]
    S[skills/_core/*]
    M[mods/*]
    P[model-policy.json<br/>guardrails.json<br/>route-balance.json]
  end
  SY[scripts/sync-agents.py]
  R --> SY
  D --> SY
  S --> SY
  M --> SY
  SY -->|AGENTS.md, skills, hooks| CX[Codex]
  SY --> OC[OpenCode plugin]
  SY --> DS[dsh]
  SY --> KM[kimi]
  SY -->|DELTA.md, config hooks| GK[grok]
  SY -->|plugin: split rules, hooks| AY[agy]
  R -->|symlink via install.sh| CC[Claude Code accounts]
  SY -->|"--ui: CLAUDE_CODE_PLUGIN_DIRS, statusline, reset and alert hooks"| CC
  H -.hooks.-> CC
  H -.agent_hook.py.-> CX & OC & DS & KM & GK & AY
  SO[scripts/second_opinion.py] -->|policy check, sandbox, pool or fallback| CX & DS & KM & OC & GK & AY & CU[Cursor Agent]
  P --> SO
  ST[(shared state JSON)]
  H --> ST
  MC[MonoCode fork] -->|"claims.py list --json, stacks.py list --json"| ST
  MC -->|location.json| AL[hooks/alerts.py]
```

## Shared state

| File | Written by | Holds |
|---|---|---|
| `<git common dir>/claude-claims.json` | `claims.py` | who is editing which file, status notes |
| `<git common dir>/claude-claims-history.jsonl` | `claims.py` | every note, release and session end, with times and files edited |
| `~/.local/state/claude-claims/` | `claims.py`, `queues.py`, `stacks.py` | queue lines, per-session index, guardrail acks, stack leases (`stacks.json`), reaper log |
| `<git common dir>/claude-reviews.jsonl` | `reviews.py record`, called by `second_opinion.py --review` | one stamp per route that answered: tree id, branch, base, route, time |
| `$CLUPAI_HOME/guardrails.json` | `guardrails.py learn` | warn/stop/queue/deny rules learned from failures, with their must-match examples |
| `$CLUPAI_HOME/model-policy.json` | you | which outside models may see which folders |
| `$CLUPAI_HOME/route-balance.json`, `paused-routes.json` | you | builder pools and weights; routes switched off by prefix |
| `~/.local/state/claude-multimodel/` | `second_opinion.py`, `multimodel.py` | builds per route (for least-used-first), the cached quota probe, exemptions |
| `$CLUPAI_HOME/stacks.json`, `alerts.json` | you (optional) | stack definitions; alert settings that override the defaults |
| `~/.claude*/projects/*/memory/` | Claude Code | memories; `memory_recall.py` reads all accounts |
| `<config dir>/sessions/` | Claude Code, `session_mirror.py` | live sessions; copied across accounts so `SendMessage` reaches them |
| `~/.local/state/claude-alerts/` | `alerts.py` | open alerts, the off switch, a log |
| `~/.local/state/claude-reset/` | `reset.py` | queued context resets and their log |
| `~/.local/state/monocode-fork/location.json` | the MonoCode fork, every minute while it runs | whether alerts may ring at the current place; `alerts.py` reads it |

## Hooks

| Hook | Event | What it does |
|---|---|---|
| `claims.py` | PreToolUse, SessionStart, UserPromptSubmit, SessionEnd, PostToolUseFailure | Claims files per session; blocks same-worktree edits; stops git commands that would wipe another session's claimed edits; runs guardrails and queues; nags for a status note; suggests a guardrail after a risky command fails. `guard-commit` is for a git pre-commit hook; `closeout` adds the review-stamp line |
| `queues.py` | called by guardrails, or by hand | One session at a time on a shared target such as a staging deploy |
| `guardrails.py` | called by `claims.py pretool` | Checks each command and edit against learned rules, unwrapping `bash -c`, `eval`, `xargs` and the like. Its own `pretool` entry (deny and stop rules only) ships unwired |
| `reviews.py` | called by `second_opinion.py --review` and `claims.py closeout` | Stamps each review with the working tree's git tree id (computed on a copy of the index, so nothing is touched); `status` compares it with the tree now |
| `agent_effort.py` | PreToolUse (Agent, Workflow) | Rewrites a subagent's effort to low unless it is a review or prose job; never blocks |
| `multimodel.py` | PostToolUse; launchd `audit` on Mondays | Counts code lines Claude writes on open and personal folders; warns when no outside builder took a piece; probes builder quota in the background |
| `worktree_cleanup.py` | launchd, nightly | Removes stale `mc/` worktrees with `git worktree remove` (never `--force`); any failed check keeps the worktree |
| `chrome_profile.py` | PreToolUse and PostToolUse on the Chrome tools | Opens this account's Chrome profile when Chrome is closed or says no browser is connected, at most once per cool-down; does nothing until a profile is set |
| `remote_control.py` | by hand, or MonoCode | Writes `remoteControlAtStartup` into each account by scope (all machines, or peers only); newest choice wins. Until a choice is saved, the sync leaves that setting alone |
| `memory_guard.py` | PreToolUse, SessionStart | Blocks new agents and heavy commands when RAM or swap is low |
| `memory_recall.py` | SessionStart, UserPromptSubmit | Adds only the memories that match this prompt |
| `effort_gate.py` | UserPromptSubmit | Makes the model state the effort a task needs; early on, asks you to change it |
| `reset.py` | Stop, SessionStart (clear, compact) | Types a `/clear` or `/compact` the agent asked for into its kitty window, then loads the handoff. `precompact` (refresh the handoff before an automatic compaction) ships unwired |
| `alerts.py` | Stop, Notification, UserPromptSubmit, PostToolUse, SessionEnd | Done and needs-you sounds and notifications; types `/remote-control` after 5 min on an unanswered question |
| `stacks.py` | by hand; launchd `reap` every 10 min | Leases shared Docker stacks and devices; the reaper stops what nobody leases |
| `session_mirror.py` | launchd every 15 s | Copies session entries between Claude accounts |
| `agent_hook.py` | every event, non-Claude agents | Adapter so Codex, OpenCode, dsh, kimi, Grok Build and Antigravity run the same hooks |
| `codex_hook.py` | Codex | Thin shim to `agent_hook.py` |

`install.sh --settings` merges the Claude hook rows from `examples/claude-settings.example.json`. `sync-agents.py --ui`
adds the `reset.py` and `alerts.py` rows too, and never removes or reorders existing ones.

## Mods

- A mod is a Claude Code plugin (pane, band, tool, slash command) in `mods/<name>/` with a `.claude-plugin/plugin.json`.
- `sync-agents.py --ui` lists every mod folder in `CLAUDE_CODE_PLUGIN_DIRS` in each Claude account's `settings.json`
  env, so it loads in every session. A folder holding an `OPT-IN` file is left out; with no mods left the key is removed.
- `side-checklist` is the one shipped: a pane the model fills through its `checklist` tool and you tick off. Steps can sit
  under headings, and the model can move a step without resending the list.

## Readers of the shared state

The [MonoCode fork](monocode.md) shows this state in a desktop GUI. Its only writes are `location.json` and a Stop you click.

| It reads | For |
|---|---|
| `claims.py list --json DIR` | a tag on each file another session is editing |
| `stacks.py list --json` | a stacks panel with who holds each stack; its Stop button runs `stacks.py stop NAME` |
| the `Close:` line at the end of a reply (on-the-go output style) | Safe, Handover or Not safe badges |

It writes `location.json`, and `alerts.py` goes silent when that file says `ring=false`.

## Design choices

- **Symlinks, not copies.** One edit reaches every agent. `sync-agents.py --check` shows drift.
- **Fail open.** A broken hook never blocks work, except a deliberate deny. `claims.py closeout` is the exception
  the other way: when it cannot check, it does not report clear.
- **Files, not a server.** State is JSON with file locks. Nothing to run or keep alive.
- **Read-only JSON for other tools.** `claims.py list --json` takes no lock and writes nothing back, so a GUI polling
  it cannot block an edit.
- **Missing signal means the old behaviour.** With MonoCode closed (no `location.json`, or one older than 10 min),
  alerts ring as usual.
- **Never type into a dialog.** `alerts.py` types `/remote-control` only at an empty input box; for a permission
  prompt or dialog it alerts again instead.
- **Policy by folder.** The script decides which outside models are allowed from `--cwd`, not the caller.
- **Reviews see the diff.** `second_opinion.py --review` puts the git diff in the prompt with a findings-only brief,
  so the reviewer does not explore the repo.
- **A review is a record, not a claim.** Each answering route is stamped against the git tree it saw. An edit after
  the review changes the tree, so `reviews.py status` shows the gap instead of trusting a reply that says "reviewed".
- **Secrets stay home.** Before a prompt or diff goes to any route other than Codex, it is scanned for keys, tokens
  and private key blocks; a hit skips the route and names file and line, never the secret.
- **Builders are balanced by use.** A `pool:NAME` ladder orders its routes by builds this week per plan quota, so
  no subscription sits idle while another runs out. Paused routes are dropped before the ladder runs. When a
  usage snapshot is on disk (`scripts/route_policy.py` reads the file named by `MONOCODE_QUOTA_FILE`, written by
  a GUI that meters each plan), a plan about to reset with room left goes first, the rest follow their pace
  through the window, and a protected plan is skipped once it has used its share. No snapshot, or one older
  than an hour, means counts and weights only, with one exception: a protected plan that was already past its
  share when last read stays held back until its reset, because usage only goes up inside a window.
- **New hook entry points ship unwired.** `guardrails.py pretool` and `reset.py precompact` exist as code; turning
  one on for every session is a separate, smaller step.
- **Tests run without real state.** `tests/` (standard-library `unittest`) runs every hook as a subprocess under a
  temporary `HOME`, and a guard test fails if anything under the real home changes. It covers syntax (Python 3.9
  for hooks), hook smoke tests on sample JSON, guardrails, claims, the secret scan and review stamps. Tests find
  their files whether they run here, in the private copy or in a scratch build repo; a missing target is skipped,
  and macOS-only cases are skipped on Linux. GitHub Actions runs them on every pull request and every push to `main`.
- **The public copy knows its lag.** `tools/export.py --drift` prints how many files this repo is behind the
  private layer and exits 1 if any are (3 when one of its patches no longer applies).
- **Grok Build reads Claude's files itself.** It loads `~/.claude/CLAUDE.md` and skills through its Claude compatibility, so
  it gets only `agents/grok/DELTA.md` (linked as `~/.grok/rules/`) and a hooks block in `~/.grok/config.toml`.
- **Opt out a folder with `.sync-agents-skip`.** `sync-agents.py --repos` links `AGENTS.md` to each repo's `CLAUDE.md`;
  a folder with this empty file is skipped. `rules/` carries one because its `CLAUDE.md` is a template, not a briefing.
- **Public-copy safety.** Claude settings changes (statusline, theme, env, reset and alert hooks) need `--ui`, repo
  links need `--repos`, and backups are timestamped.
- **Antigravity gets one plugin.** Rules, hooks and manifest are generated into `agents/agy/plugin/` and linked in
  as one folder; the rules are split because agy ignores a rule file over 24,000 bytes.
- **macOS first.** The sandbox for outside CLIs uses `sandbox-exec` (`bwrap` on Linux), `memory_guard.py` reads macOS memory stats, and
  `alerts.py` uses macOS sounds and kitty notifications (osascript outside kitty).
