# Changelog

What changed in this public copy, newest first. The private layer it is exported from may have had a change earlier.

## 1 Jan 2027

**DeepSeek is off unless the owner asks for it by name.**

| What | Where | Why |
|---|---|---|
| `dsh` is on the paused list, so builds, reviews and pools skip it | `examples/paused-routes.example.json` | The owner wants to choose when DeepSeek runs. `SECOND_OPINION_UNPAUSE=1` allows one run |
| The builder tables name Codex, Antigravity, Cursor and Grok only | `skills/_core/token-economy/SKILL.md`, `docs/bake-off.md`, `README.md` | |

## 31 Dec 2026

**DeepSeek builds but no longer reviews.**

| What | Where | Why |
|---|---|---|
| `--review` skips every DeepSeek route, through its own CLI or OpenRouter, and tries the next one | `scripts/second_opinion.py` | The owner does not want DeepSeek reviewing code. Builds (`--write`) are unchanged |
| A test for it | `scripts/test_second_opinion_usage.py` | |
| The reviewer lists name Opus 5.5 and Astra, plus Grok on risky changes | `rules/CLAUDE.md`, `skills/_core/token-economy/SKILL.md`, `agents/dsh/DELTA.md`, `docs/` | |

**The DeepSeek cost report counts every paid call.**

| What | Where | Why |
|---|---|---|
| Shortening a long chat counts as a paid call | `scripts/dsh_cost.py` | DeepSeek charges for it, but it is logged on its own kind of line, so the report came out too low |
| Calls copied into a forked chat's log count once | `scripts/dsh_cost.py` | A fork starts with a copy of its parent's log |
| One odd log line is skipped instead of ending the report, and only a real line break ends a line | `scripts/dsh_cost.py` | One bad value lost the whole report |

## 30 Dec 2026

**A turn nobody sends on does its work, whatever the effort gate says.**

| What | Where | Why |
|---|---|---|
| With `MONOCODE_EFFORT_AUTO=1`, a prompt that carries a `<monocode_effort>` note is told to write the effort line and do the task now, not to stop and wait for a raise | `hooks/effort_gate.py` | The app marks automations, plan builds and phone chats this way. Nobody sends those on, so they stopped after one line and counted as done |
| A test for it, with Claude and Codex | `tests/test_codex_effort_gate.py` | |

**The DeepSeek pause has ended.**

| What | Where | Why |
|---|---|---|
| `dsh` is no longer in the example pause list; OpenRouter and Kimi still are | `examples/paused-routes.example.json` | The owner wants DeepSeek building and reviewing again |

## 29 Dec 2026

**Codex chats can change their own effort, and nested Codex runs no longer stop on the effort line.**

| What | Where | Why |
|---|---|---|
| With `MONOCODE_EFFORT_AUTO=1`, only a Codex thread the app itself drives is told to stop and wait for a raise. `codex exec` runs and subagents started from a chat carry on | `hooks/agent_hook.py` | They inherit the switch, but nobody raises them or sends them on, so a review could come back as one effort line and nothing else |
| Codex's `ultra` level counts as the top of the effort ladder | `hooks/agent_hook.py` | It was unknown, so the gate reported an older level |
| A test for both | `tests/test_codex_effort_gate.py` | |

## 28 Dec 2026

**The Cursor and Grok pause has ended.**

| What | Where | Why |
|---|---|---|
| The `cursor` and `grok` lines are gone from the example | `examples/paused-routes.example.json` | Their plans reset on 28 Dec at 8:16 pm, the time the pause was set to end |

**The model picker reads the client seat's new name.**

| What | Where | Why |
|---|---|---|
| A login marked `clientSeatOnly` counts as a client's own seat, like the older `clientOnly` | `scripts/route_policy.py` | The app that writes the usage file renamed the mark. Without this, a client's seat could pull other work onto itself |

**The Chrome hook opens the right profile again.**

| What | Where | Why |
|---|---|---|
| A headless Chrome no longer counts as "Chrome is open" | `hooks/chrome_profile.py` | One left behind by a test run hid that the person's own Chrome was closed, so the hook never opened it |
| The "not connected" reply is recognised up to 1,000 characters | `hooks/chrome_profile.py` | Claude Code 2.1.358 sends a longer message, past the old limit of 400, so the hook ignored it |

## 26 Dec 2026

**Every decision in a reply gets its own boxes to click.**

| What | Where | Why |
|---|---|---|
| A decision is a question with one box per choice under it, the recommended one first; never two choices in one box | `output-styles/on-the-go.md`, `rules/CLAUDE.md` | Agents joined choices in one box or left them in plain text, so there was nothing to click for the answer |

## 25 Dec 2026

**The checklist mod can move steps and file them under headings.**

| What | Where | Why |
|---|---|---|
| `move` and `group` actions, `group` on an item | `mods/side-checklist/hooks/register.tsx` | A long list read as one block. The model can now break it into parts under short headings, and put a step at another number without resending the list |
| Steps the model does itself take `who: "agent"` | the mod's guide text | A GUI can show the person's steps apart from the agent's |
| A long heading is cut before an emoji, never through it | `mods/side-checklist/hooks/register.tsx` | Half an emoji cannot be saved as JSON, so one long heading could fail a save |
| A heading loses stray half characters and a trailing space left by the cut; a `group` that is not text is an error | `mods/side-checklist/hooks/register.tsx` | The heading is then the same in the terminal pane and in a GUI that rebuilds the list, and a bad call is not read as "take the heading off" |
| A stray half character in a step's text, owner, date or the title shows as a � mark | `mods/side-checklist/hooks/register.tsx` | Half a character cannot be saved; swapping it keeps the step, so step numbers stay the same everywhere |

**Grok reviews risky changes only.**

| What | Where | Why |
|---|---|---|
| Grok is an extra pass on risky changes only; an Opus 5.5 high review stands in when Codex is out | `rules/CLAUDE.md`, `skills/_core/token-economy`, docs | It ran 182 times in a week, mostly as an extra reviewer, and used up a small plan |

**Cursor and Grok are paused for coding until 28 Dec 2026.**

| What | Where | Why |
|---|---|---|
| `cursor` and `grok` lines, each with the time to lift it | `examples/paused-routes.example.json`, note in `skills/_core/token-economy` | Both plans were nearly used up and the rest is kept for the owner's bots. It also shows how to write a pause that ends: put the end time in the reason, and the first session after it deletes the line |

## 22 Dec 2026

**Caught up with eight weeks of the live layer (about 50 files behind), and upgraded it from a web sweep.**

### New

| What | Where | Why |
|---|---|---|
| Review stamps | `hooks/reviews.py`, called by `second_opinion.py --review` and `claims.py closeout` | "An outside model reviewed this" was only a sentence in a reply. Now each review is recorded against the exact git tree, and an edit after it shows as a gap |
| `ship` skill | `skills/_core/ship` | One order for ending a change: checks, acceptance lines, review, fixes, stamp, commit, queue, merge, closeout |
| `workflow-upgrade` skill | `skills/workflow-upgrade` | The order this upgrade followed: drift first, own evidence, web sweep, verify, build off to the side, apply, publish |
| Tests and CI | `tests/`, `scripts/test_*.py`, `.github/workflows/tests.yml` | Hooks run on every prompt and tool call, and nothing checked them. Standard-library tests under a temporary home, on macOS and Ubuntu, Python 3.9 and 3.13 |
| Drift check | `tools/export.py --drift` (exit 1 when files are behind, 3 when an export patch no longer applies) | This copy fell about 50 files behind without anyone noticing. The private layer's sync now runs it and warns |
| Effort guard | `hooks/agent_effort.py` | Subagents asked for high effort on plain work; the hook rewrites the call to low unless it is a review or prose |
| Multi-model nudge and audit | `hooks/multimodel.py` | Claude was writing nearly all the code although the rules said to hand pieces out |
| Worktree cleanup, Remote Control scope | `hooks/worktree_cleanup.py`, `hooks/remote_control.py` | Stale worktrees from a GUI; which machines start sessions that can message each other |
| Antigravity and Cursor Agent | `agents/agy/`, routes `agy:` and `cursor:` | Two more subscription plans to build and review on |
| Chrome profile per account | `hooks/chrome_profile.py` | The Chrome extension pairs by account, so each account's own profile is opened when its session needs the browser |
| Builder pools, paused routes | `examples/route-balance.example.json`, `examples/paused-routes.example.json` | Spread builds across plans; switch pay-per-token routes off in one file |
| Pools follow live plan usage | `scripts/route_policy.py`, read by `second_opinion.py` | A weekly or monthly plan that resets within 36 h with room left goes first until it is used up. The rest are ordered by builds per weight, scaled by how far each plan is ahead of or behind an even pace. A protected plan is tried last and skipped once it has used its share, even when named. Needs a usage snapshot file (`MONOCODE_QUOTA_FILE`); without one, pools fall back to counts and weights. `SECOND_OPINION_NO_USAGE=1` turns it off, `SECOND_OPINION_USE_RESERVE=1` overrides the reserve for one run |
| Interface contract | `docs/interfaces.md` | A GUI parses `claims.py list --json`, `stacks.py list --json` and the close line; now their shape is written down |

### Changed

| What | Where |
|---|---|
| Rules match commands wrapped in `bash -c` (also with shell options before it), `eval`, `timeout`, `nice`, `env`, `sudo` with flags, `xargs` and `find -exec`, or put after a quoted `VAR="a b"` | `hooks/guardrails.py` |
| A learned rule can carry a command it must match and one it must not; `check` re-runs them | `hooks/guardrails.py` |
| `git stash`, `reset --hard`, `clean`, `switch`, `restore`, `checkout -f` and path checkouts are stopped while another live session has uncommitted edits in files it claims in the same worktree. Git options before the verb (`git --no-pager stash`), glob and `$(...)` paths, and shell options before `-c` are seen too | `hooks/claims.py` |
| `guard-commit`: a git pre-commit hook that refuses to commit a file another live session claims | `hooks/claims.py` |
| A prompt or diff is scanned for keys, tokens, passwords and private key blocks before it goes to any route but Codex. A review also scans the new untracked files it lists for the reviewer (the first 50, 2 MB of each), and a route that is skipped leaves no review stamp | `scripts/second_opinion.py` |
| A review that comes back empty, or with only an effort line, counts as failed: no stamp, and the next route is tried. A review with more than 50 new untracked files is not stamped either, since the files past 50 were never shown | `scripts/second_opinion.py` |
| A folder whose policy shares no route with the policy asked for gets no outside route (it used to fall back to Codex and Antigravity) | `scripts/second_opinion.py` |
| A pause file that is there but is not valid JSON pauses every route until it is fixed (it used to pause nothing, so a stray comma switched paid routes back on) | `scripts/second_opinion.py`, `hooks/multimodel.py` |
| Headless Codex runs skip the hook trust prompt when the installed Codex supports it, so a changed `hooks.json` cannot hang a review | `scripts/second_opinion.py` |
| Hook locks give up after 3 seconds instead of waiting forever | `hooks/alerts.py`, `memory_recall.py`, `session_mirror.py` |
| Prices for Sonnet 5.5, Haiku 5.5 (5x past a 100k-token prompt) and Fable 5.2; cache hit ratio per model; cache share in the statusline | `scripts/usage_report.py`, `ui/statusline.py` |
| Subagents that name no effort start at low; the subagent limit stays at 20 | `scripts/sync-agents.py --ui` |
| Codex's instruction budget is raised to 131072 bytes (it applies to project files, not the global one). The config is backed up first and replaced in one step, through a private temporary copy that is removed if the write fails; the edit needs Python 3.11 or newer and is skipped on older ones | `scripts/sync-agents.py`, `scripts/second_opinion.py` |
| Paused routes are neither probed nor listed as builders, in the warning and in `status`. Probes run in a folder whose policy allows the builders, and say so when a route is not allowed there. The audit creates its report folder on first run | `hooks/multimodel.py` |
| The sync sets Remote Control at startup only after a choice is saved with `remote_control.py set all\|lab`; with none saved it leaves each account's setting alone (it used to turn it on) | `scripts/sync-agents.py` |
| `route_policy.health_rows` no longer raises on a usage snapshot row with no title | `scripts/route_policy.py` |
| The cleanup creates the folder for its restore list, and writes the list (before it removes anything) only when there is something to remove. One process list that misses a live process no longer stops the nightly run: it looks again, up to four times, and asks about the missed ones alone | `hooks/worktree_cleanup.py` |
| The cleanup no longer stops on the `/usr/bin/login` that sits above each terminal shell. It runs as root, so `lsof` cannot read it, and the nightly run failed whenever a terminal was open. Any other process it cannot read still stops the run | `hooks/worktree_cleanup.py` |
| The public sync links the four core skills this repo ships, not two it does not | `scripts/sync-agents.py` |
| The installer copies the pool and paused-route examples, and links the `ship` skill | `install.sh` |
| An OpenCode 2 entry beside the v1 plugin (not yet run on a real OpenCode 2) | `agents/opencode/shared-agent-layer.js` |
| Four STOP rules, each with a test pair, for deletes on hosted infrastructure and local data stores. They see Docker's own options before the verb, `compose rm -v` and `-vf`, multi-line SQL and a MongoDB collection drop, and leave `terraform plan -destroy` alone | `examples/guardrails.example.json` |
| A hook that cannot see every session list, read an entry or signal a process (a sandboxed agent) keeps another session's claim instead of calling it dead. `git checkout -f` from a subfolder, `-qf`, `--pathspec-from-file`, paths that come partly from `$(...)`, from `xargs` or from `{a,b}` braces are stopped like the other discards; a redirection (`2>/dev/null`, `file>out`, also behind `timeout` or `nice`) is no longer read as a path (a line with a heredoc is read whole, as before), while a quoted `">name"` still is; `git clean -x` and `git stash -a` also count claimed files git ignores, including a whole ignored folder. `closeout` prints `review: unknown` with the reason when the tree cannot be stamped | `hooks/claims.py` |
| A policy tier set to an empty route list allows nothing (it used to fall back to the default list), and no client-folder extra is added on top of nothing. A pause entry with an empty reason still pauses, and a `paused` value that is not a map counts as a broken file | `scripts/second_opinion.py`, `hooks/multimodel.py` |
| No stamp when the tree holds an edit git was told to ignore (assume-unchanged, skip-worktree; content or the executable bit), when files changed while the review was put together, when a cut diff could not even name every changed file, or when a reviewer without tools got a cut diff or not every new file. The diff always covers the whole repository, also with `diff.relative` set, and new files are listed before and after the diff is read | `scripts/second_opinion.py` |
| New files are checked for keys through their whole length, not only the first 2 MB | `scripts/second_opinion.py` |
| A Remote Control choice file that is cut off, or names an unknown scope, counts as no choice. The file is read once | `scripts/sync-agents.py` |
| On Linux, a session registered by an adapter (start time written as text) is no longer taken for dead | `hooks/memory_guard.py` |
| Probes use the default Codex login unless one is named, skip a probe folder that is gone, and the weekly audit prints its summary where there is no desktop notification | `hooks/multimodel.py` |
| `guardrails.py check` says so when there is no rules file yet | `hooks/guardrails.py` |
| `--usage` lists the logins the usage snapshot says need fixing (signed out, ending soon), and a run prints one `fix_first` note when a route on its ladder is signed out. It never skips or reorders a route for that | `scripts/second_opinion.py`, `scripts/route_policy.py` |
| The memory guard's pre-tool hook gets 90 s in the example settings: on Linux a heavy command can wait 40 s for its turn | `examples/claude-settings.example.json` |
| Rules: eight agents, client seats, memory notes are hints, workflow changes are published, pools, review stamps | `rules/CLAUDE.md`, `README.md`, `docs/` |

### Names in this copy

"Acme" stands for a client whose seat and cloud credits may only be used in that client's folders (`~/projects/client-work/acme*`). The export swaps it in; change the folder check in `hooks/agent_hook.py` and `scripts/second_opinion.py` to your own, or leave it: it does nothing unless such a folder exists or Codex runs from `~/.codex-3`.

### Shipped but not wired

`guardrails.py pretool` (deny and stop rules only, for a hook with `"onFailure": "block"`) and `reset.py precompact` exist as code. Neither is in the example settings, because neither has run in daily use yet. See rows 29 and 50 in [docs/roadmap.md](docs/roadmap.md).

### Export tool

- A source file that has moved, or an optional source left unset, no longer deletes the copy already published.
- The leak scan also reads what is staged and every commit the public remote (`origin`) does not have yet (author, message, added lines), the text of symlinks, and fails when a private input file is tracked. A commit pushed only to another remote still counts as unpublished, and file names with non-ASCII letters are read as written.
- `--drift` counts a pending delete, and messages name a source by its key instead of its full path.
- The leak scan no longer treats a GitHub Action pinned to a commit as a secret.
- The leak scan also reads merge commits against each parent, and the paths of renamed and empty new files. A binary file that is staged or in a commit not pushed yet counts as a hit, because it cannot be read. A git command that fails counts as a failed scan, not a clean one. A match in a file path is hidden in the output.
- `tools/test_export_scan.py` (14 tests) builds throwaway repos to check each of those; CI runs it.

## 27 Oct 2026

First public version, with the alerts and reset hooks, a devices example for simulators, and the first web sweep written into the roadmap.
