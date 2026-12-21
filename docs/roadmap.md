# Roadmap

**Next: wire the fail-closed guardrail hook, stop a push that has no review stamp, and measure the 1-hour subagent cache before turning it on.**

Status, 21 Dec 2026: rows 1, 3, 9, 11, 14, 15, 18, 19, 20, 23, 24, 25, 26 and 28 are done. Rows 16 and 22 exist as code but are not wired. Row 27 changed shape (see below). Open: 2, 4 to 8, 10, 12, 13, 17, 21, and rows 29 on.

Ranked by value for effort (S = an hour or two, M = a day, L = several days). Suggested 27 Oct 2026.

| # | Change | Why | Size |
|---|---|---|---|
| 1 | `docs/interfaces.md`: a versioned contract for `claims.py list --json`, `stacks.py list --json`, the `Close:` line, `.claude/handoff.md` and the MonoCode location file | MonoCode parses these, and nothing says what shape they must keep | M |
| 2 | MonoCode finds `claims.py` and `stacks.py` through `$CLUPAI_HOME` | Today the fork uses a fixed path, so its claims tags and Stacks panel only work on one machine | S |
| 3 | CI: GitHub Actions on macOS and Ubuntu, Python 3.9 and 3.13, feeding sample hook JSON to every hook | Hooks run on every prompt and tool call; one bad edit can stall every session, and nothing checks them | M |
| 4 | `doctor` command: CLIs on PATH, platform, hooks wired, policy file valid | A missing piece now shows up later as a hook that silently does nothing | M |
| 5 | `export.py` warns when an exported file changed but the docs that describe it did not | Code refreshes on every export; the hand-written docs drift | S |
| 6 | Say "macOS first" up front, and give `memory_guard.py` a Linux memory signal | On Linux the memory guard does nothing and the sandboxed routes fail, without a word | M |
| 7 | Add a review case set made only of security-rules bugs to `bakeoff/` | Every model missed most of them, and reviews still go to those models | M |
| 8 | Publish a generic `peer` tool for handing jobs to other machines over Tailscale, with hosts in a config file | It saves Claude quota on long jobs, but the private version has its hosts built in | M |
| 9 | Fail-open timeouts on every hook lock (`memory_recall.py`, `alerts.py`, `session_mirror.py`) | A plain blocking lock can hold up a prompt until the hook is killed; `claims.py` already gives up after 3 s | S |
| 10 | `sync-agents.py --ui` honours `CLAUDE_DIRS` like `install.sh` | It writes only the two default account folders | S |
| 11 | Rules ask for a `Close:` prefix on the close line | MonoCode's close badges only read `Close:` lines, which only the on-the-go style writes | S |
| 12 | Ship `bakeoff/opencode-vertex.example.json` and pass its env through `second_opinion.py` | The Vertex lane in the bake-off cannot run from this repo | S |
| 13 | Offer MonoCode's file previews (PDF, tables, SVG, notebooks, LaTeX, Office, HTML) upstream; keep layer features as an optional integration | Less to merge on every upstream update | L |

## From the 27 Oct web sweep

**The most urgent: port the OpenCode plugin to v2, close guardrail gaps around wrapped commands, and deny reads of secret files.**

Six web researchers, then one pass that checked sources and the repo. Not yet tried hands-on.

| # | Change | Why | Size |
|---|---|---|---|
| 14 | Add a v2 entry to `agents/opencode/shared-agent-layer.js` and have `sync-agents.py --check` warn on OpenCode 2.x without it | OpenCode 2 ignores v1 plugins, so upgrading from 1.19.4 drops claims and guardrails ([docs](https://opencode.ai/v2/docs/build/plugins/migrate-v1/)) | M |
| 15 | `guardrails.py` looks inside `bash -c`, `sh -c`, `eval`, `timeout`, `nice`, `xargs`, `find -exec`, with a test table | A wrapped `git push` slips past a rule written for `git push` ([safety-net](https://github.com/kenryu42/claude-code-safety-net)) | M |
| 16 | Deny and STOP rules run in their own PreToolUse hook with `onFailure: "block"`; claims stay fail-open | A hook that crashes or times out lets the call through by default ([hooks](https://code.claude.com/docs/en/hooks)) | S |
| 17 | Settings example and sync add `permissions.deny` for reading `~/.ssh`, `~/.aws`, `**/.env*`, CLI key files; `enableAllProjectMcpServers: false` | The Read tool never reaches the hooks ([trailofbits](https://github.com/trailofbits/claude-code-config)) | S |
| 18 | `second_opinion.py` passes `--dangerously-bypass-hook-trust` to headless `codex exec` | A changed `hooks.json` can no longer hang a review run ([Codex hooks](https://learn.chatgpt.com/docs/hooks)) | S |
| 19 | Limit the "effort change drops the cache" rule to Opus 5 and older | 5.5 models and Fable 5.1 keep the cache on effort change ([caching](https://code.claude.com/docs/en/prompt-caching)) | S |
| 20 | Add `claude-sonnet-5-5` and `claude-haiku-5-5` to `PRICES` in `usage_report.py` | Spend on the default cheap workers is counted at Opus 5 rates | S |
| 21 | Clear `~/.agents/skills` (106 old folders) and link the core skills there | Codex, OpenCode and Kimi load it at every start, outside the vault library | S |
| 22 | Set `idleCompaction: false`, or a PreCompact(auto) hook that refreshes `.claude/handoff.md` first | Since v2.1.299 a session over 200k idle ~54 min compacts on its own | S |
| 23 | STOP `git checkout`, `switch`, `stash`, `reset --hard`, `clean` when another live session holds claims in the worktree | They rewrite other sessions' files without a claim check | M |
| 24 | Scan diffs for keys and PEM blocks before `second_opinion.py` sends them to a non-Codex route | A committed key would still reach DeepSeek, Kimi or OpenRouter | S |
| 25 | `claims.py guard-commit` as a git pre-commit hook | Stops `git add -A` committing another session's half-done work, for every CLI | S |
| 26 | `guardrails.py learn` needs one command that must match and one look-alike that must not; `check` re-runs them | Learned rules can over- or under-match unnoticed | S |
| 27 | `sync-agents.py --check` warns past ~28 KiB of Codex `AGENTS.md`; raise `project_doc_max_bytes` | It is 28.5 KB against Codex's 32 KiB cap, so project instructions may be cut | S |
| 28 | Show statusline `prompt_cache` fields; add cache hit ratio to `usage_report.py` | Makes the compact and reset rules measurable | S |

Skipped after checking: `--max-budget-usd` (already in the bake-off), rebuilding `reset.py` as a mod (unclear that mods can run `/clear`), the built-in Seatbelt sandbox (breaks docker for `stacks.py`), ccusage (borrow the idea instead).

Done in the 27 Oct refresh: alerts and reset hooks in the settings example, a devices example for simulators, private folder names scrubbed from exported docstrings, and the sandbox now re-allows `$CLUPAI_HOME` itself.

## From the 21 Dec web sweep

**The most useful next steps: make deny and stop rules fail closed, stop a push that has no review stamp, and measure before changing any cache setting.**

Four web researchers, then every Claude Code claim was checked against the official [changelog](https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md). Rows marked (unverified) were not.

| # | Change | Why | Size |
|---|---|---|---|
| 29 | Wire `guardrails.py pretool` as its own PreToolUse hook with `"onFailure": "block"`, and run the same check on `PreSkillShellCommand` | The code shipped on 21 Dec but nothing calls it. A hook that crashes lets the call through, and a skill's inline shell commands never reach the Bash hook | S |
| 30 | A STOP rule on `git push` and merge commands when `reviews.py status` says the tree is not reviewed | The stamp is shown at closeout; nothing yet stops a push without one ([gstack](https://www.producthunt.com/posts/gstack) ties its ship step to the reviewed diff) | S |
| 31 | Measure `subagentPromptCacheTtl: "1h"` on a week of real work before turning it on | Subagents get a 5-minute cache by default. A 1-hour write costs 2x input, so it pays only when agents pause between calls ([caching](https://code.claude.com/docs/en/prompt-caching)) | S |
| 32 | `permissions.denyInsteadOfPrompting` for unattended runs (`cx_run.py`, jobs on other machines) | A headless run that reaches a permission prompt waits for nobody; with this the call is denied and the turn goes on | S |
| 33 | Hooks read `model` and `context_window.context_window_size` from their input | `reset.py context` and the effort gate work both out from the transcript today (hook input has them since 2.1.345) | S |
| 34 | Statusline: show the share of the full window beside `used_percentage` | Since 2.1.336 the percentage counts against the auto-compact window, so 80% no longer means 80% of the model's window | S |
| 35 | An `Interrupt` hook that writes who stopped a turn into the claims log | A stopped session leaves claims and half-done edits with no note saying why | S |
| 36 | `doctor` (row 4) also checks a version floor for each CLI | The layer relies on flags and hook events that arrived in specific versions; below them a hook silently does nothing | S |
| 37 | Move `second_opinion.py` off Codex's `-c` overrides | Codex 0.175 deprecates `-c/--config`, and the lean review run uses it for effort, the sandbox and the instruction budget ([releases](https://github.com/openai/codex/releases)) | M |
| 38 | Ship the Codex side as a Codex plugin that declares its own hooks | Plugins can declare hooks now, which may end the approve-once step after every `hooks.json` change | M |
| 39 | Re-test the `grok:` and `cursor:` routes on Grok Build 2.0 | 2.0 merges the Cursor agent CLI into Grok Build; flags and model names may change ([changelog](https://grok.com/product/build/changelog)) | S |
| 40 | Antigravity: move the prompt context from `PreInvocation` to a prompt hook (unverified) | 1.6.1 is reported to add a prompt event, which would end the "rides on the first model call" workaround | S |
| 41 | Run the OpenCode 2 entry on a real OpenCode 2 | Row 14's entry was written from the migration guide and tried only against a stand-in host | S |
| 42 | Golden tasks for the rules file: about 10 short prompts with a pass/fail check, run before and after a rules change | A rules change is judged by feel today ([testing CLAUDE.md, skills and hooks](https://openclawdc.com/blog/test-claude-md-skills-hooks/)) | M |
| 43 | A/B evals for skills: the same task with and without the skill, judged blind | Nothing shows whether a skill earns its place in the context ([skill A/B eval](https://cskwork.github.io/skill-ab-eval/)) | M |
| 44 | Remove one harness part for a week and measure (effort gate, memory recall, multi-model nudges) | Parts added for an older model can be dead weight on a newer one ([Anthropic on harness design](https://anthropic.com/engineering/harness-design-long-running-apps)) | M |
| 45 | `queues.py` merge mode: batch the waiting branches, test once, bisect on failure | One turn at a time gets slow with many sessions ([gastown](https://raw.githubusercontent.com/gastownhall/gastown/main/docs/design/architecture.md)) | L |
| 46 | A small machine-readable block at the top of `.claude/handoff.md` (done, left, branch, commands, risks) | Tools and other models parse a free-text handoff badly | S |
| 47 | `build_index.py` flags a library skill whose source repo no longer resolves, and records the commit each came from | "Rotsquatting": a deleted skill repo's name can be registered again with different code (Cloud Security Alliance research note, 2026) | S |
| 48 | Warn at session start when a repo ships its own agent config (hooks, MCP servers, settings) that the session would load | A cloned repo can bring hooks that run on open ([Black Hat 2026 write-up](https://www.esecurityplanet.com/threats/black-hat-2026-critical-flaws-found-in-anthropic-google-and-openai-coding-agents/)) | M |
| 49 | Make every mod's SessionStart handler safe to run twice | Since 2.1.334 a plugin that loads late can hear the event twice | S |
| 50 | Rows 17 and 22, tried hands-on: `permissions.deny` for secret files, `idleCompaction: false` or the PreCompact hook | Both were written into the example on 3 Nov without being run; they are out of the example until someone has lived with them for a week | S |

Skipped after checking: a STOP on installs without a pinned version (fires on most installs), a STOP on every edit to a rules file (fires all day), `--max-budget-usd` (already in the bake-off), raising the subagent cache to 1 hour unmeasured (row 31 instead).

Done on 21 Dec, from this sweep and the backlog above:

- Review stamps (`hooks/reviews.py`), shown by `claims.py closeout`, and the `ship` skill that puts the end of a change in one order.
- Four STOP rules, each with a test pair, for deletes on hosted infrastructure and local data stores (`examples/guardrails.example.json`), after a public incident where an agent deleted a production database and its backups.
- `sync-agents.py --ui` sets `CLAUDE_CODE_SUBAGENT_EFFORT=low` and keeps the subagent limit at 20 (Claude Code's default rose to 64).
- Row 27, changed: Codex applies its 32 KiB budget to project instruction files only, not to the global `AGENTS.md`, so sync raises `project_doc_max_bytes` to 131072 in each Codex home, the lean review run passes the same value, and the warning moved to project files. Editing the config needs Python 3.11 or newer; on an older Python that one step is skipped.
- Tests under `tests/` and a GitHub Actions run on macOS and Ubuntu, Python 3.9 and 3.13 (row 3).
- `tools/export.py --drift` (exit 1 when files are behind, 3 when an export patch no longer applies). The private layer's sync runs it and warns; the public `sync-agents.py` has no such step.
- The rules now say that memory notes are hints: since Claude Code 2.1.348 `MEMORY.md` is no longer shown to Claude as instructions it must follow.

## Known limits, found in review on 22 Dec

Left open on purpose; each is small and none loses data.

| Where | What happens | Fix when |
|---|---|---|
| `hooks/memory_guard.py` on Linux, through `agent_hook.py` | A heavy command waits up to 40 s for a free turn, but the adapter gives the script 20 s, so for agents other than Claude Code the wait ends early and the command runs | Linux adapters are in daily use |
| `hooks/agent_effort.py` | A workflow whose agent options hold a schema with an example `effort: "high"` gets that example rewritten to low | A workflow needs such a schema |
| `scripts/dsh_cost.py` | A balance reply with no USD line is read as USD | The route is switched back on |
| `second_opinion.py --usage` | Pool order still lists routes the pause file skips | Next pass on the usage output |
| `hooks/multimodel.py` | A quota failure reported under the spare-login name does not trigger a fresh probe | Next pass on the probe |
| Example rule g9 | `kubectl auth can-i delete pods` only asks a question but is stopped; ack and retry | The pattern has room (it is at the 200-character limit) |
| `hooks/guardrails.py` | Rules do not see the body of a heredoc, so `psql <<EOF ... DROP TABLE ... EOF` gets past the database rule | Heredoc bodies are passed to rules for database clients |
| `scripts/second_opinion.py` | A reviewer with tools reads files from disk, so a file edited while the review runs can be read newer than the tree the stamp names | Stamps record whether the tree moved during the review |
| `scripts/second_opinion.py` | In a review started from a subfolder, a file outside it that is unstaged in the seconds while the prompt is built is in neither the diff nor the list of new files. Run reviews from the repository root | Next pass on the stamp rules |
| `hooks/claims.py` | The discard guard stops too much in three rare forms: a second, unrelated discard in the same line as `xargs git restore`, a stash message that starts with `-` and holds an `a`, and `git clean -fxne PATTERN` (a dry run) | Never, unless it gets in the way: it fails safe |
| `hooks/claims.py` | A discard behind a wrapper (`timeout 5 git checkout -f 2>/dev/null`) in a line that also holds a heredoc is not stopped: the redirection is read as a path | Heredoc bodies are parsed apart from the command |
| `hooks/claims.py` | Three rare shell forms get past the discard guard: a heredoc attached to the discard itself (`git checkout -f HEAD <<EOF`), a redirect to a backtick command written before `--hard`, and a quoted `<<` in a line that starts its discard with a redirect. Accepted on 22 Dec: ten review rounds showed each pattern fix opens another gap | The guard is rebuilt on a real shell parser |
| `hooks/claims.py` | A quoted path with a literal brace (`"{name}.txt"`) is treated as a pattern, so the discard is stopped when any claimed file is dirty | Never: it fails safe |
| `scripts/second_opinion.py` | A tracked file marked `-diff` in `.gitattributes` shows only as "binary files differ", and a reviewer without tools is still stamped | Next pass on the stamp rules |
