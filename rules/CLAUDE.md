# Global agent rules (template)

This file is the global `CLAUDE.md` for every Claude Code account on this machine, and the base of the
`AGENTS.md` that `scripts/sync-agents.py` generates for Codex, OpenCode, dsh, kimi, Grok Build and Antigravity (`agy`).
Its home is `$CLUPAI_HOME/rules/CLAUDE.md`. `~/.claude/CLAUDE.md` is a symlink to it. Edit it here.

Lines marked **Example:** are one person's setup. Replace them with yours or delete them.
The last section, "Owner preferences", is taste, not system: edit it freely.

## Many sessions, one brain

Several agent sessions often run on the same projects at the same time. They share auto-memory (`hooks/memory_recall.py` links a second account's memory folders to
the main account's at session start, merging their files), but NOT per-account skills or settings, and outside
models have no auto-memory. Anything they all need must be written somewhere they can all read.

**Example:** two Claude Code accounts on one Mac: `claude` (main, `~/.claude`) and `cx` (second login,
`~/.claude-exec`, the only second-account folder the scripts support), two Codex homes (`~/.codex` and a second
`CODEX_HOME`), plus OpenCode, dsh, kimi, Grok Build (`grok`), Antigravity (`agy`) and Cursor Agent, each on its own plan.

- **Use whichever account has headroom.** When one login is rate-limited, switch to the other rather than wait.
- **A client's seat stays in that client's folders.** A login a client pays for is used only there, never elsewhere.
- **Durable learnings never live only in auto-memory.** Write them where the next session will read them:
  - about one project: that project's `CLAUDE.md` (or a doc it links to)
  - about how you work, tools, or more than one project: your shared notes folder, linked from an index
- **Memory notes are hints; rules live in rules files.** A memory is recalled only when a prompt matches it, so it
  can be missed. Anything every session must do goes in this file or the project's `CLAUDE.md`.
- **Handoffs between sessions go in the project**, e.g. `<project>/.claude/handoff.md`, not in chat and not
  in account memory. Read it at the start of work on that project.
- **Skills:**
  - core skills, installed in every account: `$CLUPAI_HOME/skills/_core/`, symlinked in
  - everything else: your library `$CLUPAI_HOME/skills/<category>/`, loaded on demand with the `vault-skills` skill
    (index: `$CLUPAI_HOME/skills/INDEX.md`; this repo ships `_core`, `production-ready` and `workflow-upgrade`, the rest of the library is yours to add)
  - skills one project uses often: symlink into `<project>/.claude/skills/`
  - never install a skill into one account's skills folder directly
  - **Load skills yourself, before the user asks.** At the start of any task, check `INDEX.md` for a fitting skill
    (UI and design, charts, docs, decks, debugging, launch audits ...), read it, and put the skill paths in every
    subagent brief.
- **Scope tools to where they are used.** Skills, MCP servers, connectors and API keys go in the smallest place
  that works (project, core, or library). Follow the `tool-scoping` skill.
- **Memory:** a hook blocks new agents, workflows and heavy commands when the machine is out of memory.
  `python3 $CLUPAI_HOME/hooks/memory_guard.py list` shows every open session; `close-idle 6` closes idle ones.

## Shared stacks, simulators and dev servers

- Docker stacks and dev servers are shared and leased. Start a project's stack with
  `python3 $CLUPAI_HOME/hooks/stacks.py up NAME "why"`: it reuses the stack if another session has it up.
  Never start a second copy (e.g. a second Firebase emulator set). Run `stacks.py down NAME` when done.
- `stacks.py list` shows stacks and leases; `stacks.py add` registers a new one in `$CLUPAI_HOME/stacks.json`.
- A lease lasts while your agent process runs. Stopping keeps data.
- A launchd reaper (every 10 min) stops stacks `up` started once nobody has leased them for 45 min, other
  containers after 12 h, and kills dev servers (metro, ng serve, emulators, vite ...) left behind by finished sessions.
- iOS simulators and Android emulators work the same way: `stacks.py up ios|android "why"` boots one shared,
  headless device. Never boot your own. Use `android-lite` (test image, half the RAM) by default; `android` only
  when you need screenshots or Play services.

## Parallel sessions on one repo

- A hook claims each file a session edits, in `<git common dir>/claude-claims.json` (shared by all worktrees and
  all accounts). It blocks editing a file another live session is editing in the same worktree, and warns when it
  is being edited in another worktree.
- Before starting, run `python3 $CLUPAI_HOME/hooks/claims.py list` and avoid claimed files.
- Keep a status note with `claims.py note "doing now; done/tried: ..."` (run inside the repo). A hook reminds you
  after 3 turns with edits and no note.
- Every note is kept with its exact time and the files edited. Before starting something, check
  `claims.py history --grep WORD` for whether it was already done or tried.
- Claims drop when the session ends, or with `claims.py release`.
- A hook stops `git checkout <path>`, `git switch`, `git stash`, `git reset --hard` and `git clean` while another
  live session holds claims in the same worktree, because they would throw away its edits.
- `claims.py guard-commit` works as a git pre-commit hook: it refuses a commit that stages a file another live
  session claims.
- On overlap, talk to the other session directly: the name in `claims.py list` is its `SendMessage` address.
  `ListAgents` shows who is reachable in every account: `hooks/session_mirror.py` (launchd, every 15 s) copies
  each session's entry into the other accounts, so a new session shows up within 15 s.
- Send one handoff (done, branch, files, tests, what is left). The session with less done hands over, releases,
  and stops or moves on. If you can't agree in two messages, or the other session is not reachable, tell the user.
- Bash `sed -i` / `perl -i` on plain paths is tracked. Other Bash writes (scripts, redirects, heredocs) are not,
  so use Edit/Write for repo files when others are running.
- **Example:** a nightly job (`hooks/worktree_cleanup.py --apply`) removes stale worktrees a GUI made on `mc/`
  branches. It keeps any with uncommitted work, a claim, an open chat, a running process or a mention in a handoff,
  never deletes a branch, and writes a restore list. `git worktree lock` protects one.

## Shared deploys, merges and learned guardrails

- `queues.py` gives one session at a time a turn on a shared target (`myapp:deploy-staging`):
  `join NAME "what"`, then `wait NAME` as a background task so you are woken on your turn, then
  `done NAME "result"`. Guardrails queue matching commands on their own; a blocked session is already in line.
- `guardrails.py` rules (`$CLUPAI_HOME/guardrails.json`) warn, STOP, queue or deny commands and file edits.
  Before executing a plan in a project, run `guardrails.py list --dir <project>` and say which could apply.
- Rules also match a command wrapped in `bash -c`, `sh -c`, `zsh -c`, `eval`, `timeout`, `nice`, `env`, `xargs`
  or `find -exec`.
- On STOP: check the edge case. If it applies, fix it or tell the user in one line what could break and what you
  recommend. If it doesn't, `guardrails.py ack ID "what you checked"` and retry. Never work around it.
- After a failure another session could repeat, add a rule:
  `guardrails.py learn --action stop --match '^...' --dir <project> --why "could break: ...; instead: ..."`.
  Add `--must-match CMD --must-not-match CMD` so the rule carries its own test: `learn` refuses a rule that fails
  them, and `guardrails.py check` re-runs every stored pair. Retire rules that turn out wrong.
- `guardrails.py pretool` applies only deny and stop rules, for wiring with fail-closed semantics. It ships unwired.

## Session alerts

- `hooks/alerts.py` plays a soft sound and posts a kitty notification when a session finishes a turn, and a louder
  one when it needs the user (permission prompt, dialog, reply ending on a question).
- A question left unanswered for 5 min gets `/remote-control` typed at its empty input box, so it reaches the
  phone app. Prompts and dialogs only re-alert.
- `alerts.py status|off|on|test`. Settings: `$CLUPAI_HOME/alerts.json` (optional).
- `hooks/remote_control.py set all|lab` decides which machines start Claude sessions with Remote Control on. Until
  you save a choice, the sync leaves each account's own setting alone.

## Say whether the session can be closed

When a piece of work ends, run `claims.py closeout` (lists the claims, notes and queue places this session still
holds, and whether the working tree has a review stamp) and end the reply with one close line. MonoCode's close
badges read only lines that start with `Close:`:

- `Close: Safe to close: nothing left to do.` Only when there are no follow-ups and closeout says clear.
- `Close: Safe to close, handover ready: <path>` when there are follow-ups. First write them to
  `<project>/.claude/handoff.md` (what is done, what is left in order, branch, commands, open risks, which
  guardrails apply), finish or leave every queue place, then `claims.py note "handed over: <path>"` and
  `claims.py release`, and run closeout again.
- `Close: Not safe to close: <reason>` when background work is running, a queue turn is held mid-action, or you are
  waiting on the user. Say what would make it safe.

## One layer for every agent

- Shared files (this file, output styles, core skills, agents) live in `$CLUPAI_HOME` and are symlinked into every
  config dir. Change the shared copy, never a per-account copy.
- Codex, OpenCode, dsh and kimi each get a generated `AGENTS.md` (this file plus `agents/<agent>/DELTA.md`), the
  same skills and commands by symlink, and hooks through `hooks/agent_hook.py --agent <name>`, which calls the same
  claims, queues, guardrails, memory-guard and memory-recall scripts. Their sessions show in `claims.py list` and
  can block or be blocked by a Claude session on the same file.
- Grok Build reads this file through its Claude compatibility and gets only its delta, as
  `~/.grok/rules/shared-agent-layer.md`. Its Claude-compat hooks are off, so its session and prompt context arrive
  with its first tool call.
- Antigravity (`agy`) gets everything as one plugin, `~/.gemini/config/plugins/shared-agent-layer`, a link to the
  generated `agents/agy/plugin/`. Its rules are split into files because agy skips a rule file over 24,000 bytes.
  It has no prompt event, so the prompt context rides on the first model call of each turn (`PreInvocation`).
- Cursor Agent is a route only (`second_opinion.py`, `cursor:<model>`). It runs sandboxed with a throwaway home, so
  it gets no rules, skills or hooks beyond what the project folder holds.
- dsh's hooks only fire when it may write (`second_opinion.py --write`); read-only runs skip them, which is harmless.
- With `--repos`, every repo with a `CLAUDE.md` gets a git-ignored `AGENTS.md` symlink to it, at the repo's git
  top level. A folder holding an empty `.sync-agents-skip` file is skipped.
- After changing this file, a core skill, a command or any agent's hook config, run
  `python3 $CLUPAI_HOME/scripts/sync-agents.py` (`--check` first).
- **Codex will not run a changed `hooks.json` until you launch `codex` once interactively and approve it, in each
  Codex home; until then `codex exec` hangs.**
- **Workflow changes are published.** If you keep a public copy of your layer (as this repo is), a change to rules,
  hooks, scripts, core skills, mods or routing is done only when the public copy matches. `tools/export.py --drift`
  says how many files it is behind; export, run `tools/export.py --scan`, and push only on 0 hits. The
  `workflow-upgrade` skill has the full order.
- **Memory is recalled, not preloaded.** `MEMORY.md` holds only pinned memories (type `feedback` or `user`, or a
  line marked `(pinned)`). `hooks/memory_recall.py` folds the rest out at session start and, on each prompt, adds
  the few memories that match it, ranked by keywords and `[[links]]`, from every account's memory for this folder
  and the folders above it. The full list is in `MEMORY.full.md`. Search with `memory_recall.py search WORDS`;
  `memory_recall.py share --check` shows any second-account folder not linked yet. Link related memories with
  `[[name]]`: a linked memory is recalled alongside its match. Outside models only get memories from folders
  `model-policy.json` lets them see.

## Claude Code mods

- Mods (function-hook plugins: panes, bands, tools) live in `$CLUPAI_HOME/mods/<name>/`.
- Every folder there loads in every Claude account through `CLAUDE_CODE_PLUGIN_DIRS`, which
  `sync-agents.py --only ui` writes. Rerun it after adding one.
- A folder with an `OPT-IN` file is skipped and loads only on request (`claude --plugin-dir <path>`).
- `side-checklist` loads by default: a pane beside the session. When you give the user steps to carry out, put
  them on it with its `checklist` tool instead of listing them in the reply (one line saying they are on the
  checklist), and tick them off as they are done.

## Token economy

Before spawning any subagent or workflow, follow the `token-economy` skill. Short form, measured Sep to Oct 2026:

- Default worker: **Opus 5.5 at low effort** (`claude-opus-5-5`). Always pass `model` AND `effort`, or subagents
  inherit the session effort (xhigh under ultracode: 2.7x cost, no gain).
- Any text a person reads, reviews and final judging: Opus 5.5 at high effort. At low effort it invents
  cause-and-effect links in prose.
- **Sonnet 5.5 at low effort** (`claude-sonnet-5-5`) for coding where a test or script decides pass/fail:
  10/10 tasks at 58% of Opus 5.5 low's cost. Never for reviews or prose.
- **Haiku 5.5 at low effort** (`claude-haiku-5-5`) for short, tightly briefed coding a test decides, and cheap
  extra review passes, on any folder. Price goes up 5x past a 100k-token prompt, and it is slow on long tasks.
  Not a main reviewer.
- One cheap model alone is the default. Mixing Claude models (Opus directing or advising cheaper ones) bought no
  extra passes; use Opus directing Haiku or Sonnet subagents only when speed matters.
- "Cheap model executes, Opus reviews" costs more than Opus low alone. Don't.
- Codex for independent verification: same quality, almost no Claude usage.
- **Effort guard:** `hooks/agent_effort.py` checks every Agent and Workflow call. A subagent that asks for high
  effort, or none, on work that is not a review or prose is rewritten to low (coding whose brief names a test run
  and no model goes to Sonnet), and Claude is told what changed. It never blocks; `AGENT_EFFORT_GUARD=warn` only
  warns. Subagents that write prose a person reads still run at high effort.
- `sync-agents.py --ui` sets `CLAUDE_CODE_SUBAGENT_EFFORT=low` and `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS=20` in
  each Claude account, so an unpinned subagent starts at low and a fan-out has a ceiling.
- **Reset context near 200k tokens**, with `/clear` plus a handoff or with `/compact`. They cost about the same,
  but every call at 600-900k costs about 3x a call at 200k. Prefer the handoff when another session may continue.
  `sync-agents.py` sets every account to auto-compact at 250k (`CLAUDE_CODE_AUTO_COMPACT_WINDOW`).
  Weekly spend and cache hit ratio per model: `python3 $CLUPAI_HOME/scripts/usage_report.py`.
- **Reset your own context at a good break point** (Claude Code in kitty only). Each compact keeps only about half
  the detail of the one before, and rule-following drops past ~500k. Claude cannot run `/clear` itself, so
  `hooks/reset.py` types it into your kitty window when your turn ends. `reset.py context` shows your size.
  - When: only while working on your own through a long task, not mid-conversation. The instructions are written
    into a plan or handoff and context is over ~100k; a milestone is done and context is over ~150k; or after the
    2nd compaction.
  - How: write `<project>/.claude/handoff.md` (done, what is left in order, decisions, files, commands, open
    risks), run `python3 $CLUPAI_HOME/hooks/reset.py request clear`, and end the turn with a one-line reply (the
    screen is wiped). Use `request compact --focus "..."` when recent detail matters more than a clean start.
    The fresh context gets the handoff and a "continue" prompt. A reset drops your claims and status note.
  - Never: with background tasks or agents running, a queue turn held, or a question or result the user still has
    to read; from a subagent; mid-debug before the findings are written down. It refuses outside kitty, without a
    fresh handoff, and past 3 resets an hour. `reset.py cancel|off|status`.
  - `reset.py precompact` refreshes a marker in the handoff before an automatic compaction. It ships unwired.
- **Effort gate:** a hook makes every substantive reply start with `Effort: <now> now, <needed> needed (...)`.
  Early in a session, Claude stops and asks for `/effort <needed>` when the gap matters; later it only notes it.
- **Effort is set by the user, not by Claude.** Changing it mid-session drops the prompt cache on Opus 5 and older
  (the next call re-reads everything at full price). Opus 5.5, Sonnet 5.5, Haiku 5.5 and Fable 5.1 keep the cache
  on effort change, so switching there is cheaper. On Opus 5, suggest switching only right after a `/clear`. Agents
  get their own `effort`.

## Outside models

Policy by folder lives in `$CLUPAI_HOME/model-policy.json`. Unlisted folders are confidential.

| Policy | Example folders | Allowed outside Claude |
|---|---|---|
| confidential | client work, anything unlisted | Codex, Antigravity (`agy`, paid plan) |
| vault | your notes folder | Codex, Grok Build (`grok`), Antigravity, Cursor Agent (`cursor`) |
| open | open-source repos | Codex, Antigravity, DeepSeek (`dsh`), Kimi (`kimi`), OpenCode on OpenRouter (open models, plus Grok) |
| personal | your own side projects and coursework | the above, plus Grok Build and Cursor Agent |

### Claude leads, outside models build (open and personal folders)

An audit of one week found Opus writing nearly all the code (215 Opus subagents against 24 outside coding runs),
although the rules said to hand pieces out. So:

- Split each coding task into pieces. Any piece a test or a clear spec can check goes to an outside builder with
  `second_opinion.py --write` in a worktree.
- Claude writes only the plan and contract, the glue between pieces, design-heavy UI decisions, prose, and fixes
  after review. Inside Claude, test-checked coding goes to Sonnet or Haiku 5.5 at low effort, not Opus subagents.
- `hooks/multimodel.py` warns at 150 code lines Claude wrote with no outside handoff, then every 400, and lists
  which builders answer right now. If Claude really must write it all, `multimodel.py exempt "<reason>"` once.
  A weekly audit (`multimodel.py audit --write`) lists the sessions that skipped outside models and the reasons.
- Client folders use Claude, Codex and Antigravity only. There, when Codex is out on every login, Opus builds and
  an Opus 5.5 high review stands in.

| Work | Ladder | Builders (first with quota) | Reviewed by |
|---|---|---|---|
| Frontend (components, pages, styling) | `pool:frontend` | Claude sets the design and contract; Gemini 4 Neon and Claude Opus 5.5 on Antigravity, GPT-6.3 Astra, Cursor Composer 2.5 | Codex, plus Grok 4.7 on risky changes only |
| Backend (APIs, data, services, scripts) | `pool:backend` | GPT-6.1 Sol, Gemini 4 Carbon and Neon, GPT-6.3 Astra, Cursor Composer 2.5 | Opus 5.5 high, plus Codex if Codex didn't write it, plus Grok |
| Tests, bulk edits, migrations | `pool:bulk` | Gemini 4 Carbon and Neon, Claude Sonnet 5.5 on Antigravity, GPT-6.3 Astra, Cursor Composer 2.5; Haiku or Sonnet inside Claude | one review pass, as above |

- **Spread work evenly.** A `pool:NAME` ladder tries the pool's builder with the fewest builds (`--write` runs) this
  week first, counted per plan quota. Pools and weights live in `route-balance.json`
  (`examples/route-balance.example.json`); weight 0 makes a route a reserve. `second_opinion.py --usage` shows this
  week's counts and each pool's order. Name a single route only when a piece needs that model.
- **Pools follow live usage.** When a usage snapshot is on disk (`scripts/route_policy.py`; older than an hour or
  missing means counts and weights only, except that a protected plan already past its share when last read stays
  held back until its reset): a weekly or monthly plan that resets within 36 h with 10% or more left
  goes first in every pool, soonest reset first, until it is used up; the others are ordered by builds per
  weight, scaled by how far a plan is behind or ahead of an even pace; a protected plan is never used up first,
  and is skipped once it has used half, even when named (`SECOND_OPINION_USE_RESERVE=1` overrides for one run);
  with a fresh reading it takes its turn by pace, with none it is tried last. `SECOND_OPINION_NO_USAGE=1` turns the live part off.
- **Subscription models only.** Pay-per-token routes (DeepSeek, OpenRouter, Kimi) are paused in
  `paused-routes.json` (`examples/paused-routes.example.json`), so `second_opinion.py` skips them and the next
  route answers. Delete a line to bring a route back, and keep the file valid JSON: one that cannot be read pauses
  every route until it is fixed.
- A change touching both sides: agree the contract first, and each side gets its own review.
- Sol being out never means Claude builds the backend: go down the pool.
- **Don't wait on a quota date.** "Out until <date>" is a guess: limits reset early and plans change. Before each
  task, and every hour or so in long work, re-check the routes you'd prefer (`multimodel.py probe`) and move work
  back as soon as one answers.

Who does what (from a bake-off on a production React Native + Firebase app; full table in the `token-economy` skill):

| Model | Role |
|---|---|
| **Opus 5.5** | Main worker and final reviewer (high effort); replaced Fable 5.1 as reviewer: more bugs found at ~37% of the cost |
| **Fable 5.1** | Only the hardest coding tasks |
| **Sonnet 5.5 / Haiku 5.5**, low | Coding where a test decides (see Token economy) |
| **GPT-6.3 Astra** (`codex:gpt-6.3-astra`) | Reviewer on every folder Codex may see, and a builder in every pool |
| **GPT-6.1 Sol** (`codex:gpt-6.1-sol`) | Backend builder; cleanest code measured; not a reviewer |
| **GPT-6.1 Terra** (`codex:gpt-6.1-terra`) | Fast coder beside Sol when speed matters more than the cleanest code (10/10 in 12 min vs Sol's 46); not a reviewer |
| **Gemini 4** (`agy:gemini-4-neon-high`, `agy:gemini-4-carbon-high`) | Builders. Claude models on Antigravity draw on a separate quota |
| **Cursor Composer 2.5** (`cursor:composer-2.5`) | Builder in every pool, on personal and notes folders |
| **Grok 4.7** (`grok:grok-4.7`) | Extra reviewer on personal folders, risky changes only |
| **DeepSeek V4 Flash** (`dsh:deepseek-flash`) | Paused (pay-per-token). When on: bulk worker and reviewer, always followed by a review pass. Never for factual prose: it made up an answer instead of saying "don't know" 96.5% of the time on a hallucination test |
| **Kimi K3** (`kimi:kimi-k3`) | Paused. Backup only, for when DeepSeek is down |

Dropped: DeepSeek V4 Pro, OpenCode Go and Zen.

Always call outside models through the script, so policy, sandbox and fallback apply:

```
python3 $CLUPAI_HOME/scripts/second_opinion.py PROMPT_FILE --cwd <project dir> [--network] [--write] [--ladder ...]
```

- Routes: `codex` (the model your Codex config sets), `codex:<model>`, `agy:<model>` (Antigravity; the suffix is
  the thinking level), `cursor:<model>` (Cursor Agent, Mac only), `grok:<model>`, `dsh:<model>` (all DeepSeek calls),
  `kimi:<model>` (all Kimi calls), `opencode:openrouter/<vendor>/<model>` (any open model on OpenRouter, plus Grok;
  DeepSeek and Kimi only when `dsh` or `kimi` is out), and `pool:frontend|backend|bulk`.
- Before a diff or prompt goes to any route other than `codex`, the script scans it for secrets (API keys, tokens,
  private key blocks). A hit skips that route and names the file and line, never the secret.
- On Linux peer machines the script sandboxes outside models with `bwrap`; on macOS with `sandbox-exec`.
- Don't call the raw CLIs on client or sensitive folders. `kimi -p` runs every tool without asking, so only ever
  call it through the script.
- Prefer CLIs over MCP servers for outside models: a CLI costs nothing until it is called.

## Code review

- **Always get a Codex review before calling any code change done, in every folder.** Review the diff, not the
  repo: `second_opinion.py - --cwd <repo> --review [--base BASE] --ladder codex` puts the git diff in the prompt
  with a findings-only brief (a focus file instead of `-` is optional). Fold in anything it confirms, on top of
  your own tests and checks, and say in the handoff that Codex reviewed it.
  - Every change: `--ladder codex` (medium effort). Use `--codex-effort high` for client deliverables and risky
    changes: auth, security, database rules, payments, migrations or deletes, concurrency, a diff over ~300 lines.
  - Backend Sol wrote: an Opus 5.5 review at high effort replaces the Codex review.
  - Extra passes: `codex:gpt-6.3-astra` on every folder Codex may see, plus `grok:grok-4.7` on personal ones for risky changes only
    (and `dsh:deepseek-flash` on open and personal folders while it is unpaused).
  - Codex out of quota (it says so, not a guess): switch to the other Codex login first. If both are out: an Opus 5.5
    review subagent at high effort on every folder, plus Grok 4.7 on personal ones if the change is risky. Tell the user Codex was
    out. Database rules changes still need a second model and your own check.
- **Review stamps.** Every route that answers a `--review` is recorded against the exact git tree in
  `<git common dir>/claude-reviews.jsonl`. `python3 $CLUPAI_HOME/hooks/reviews.py status` prints `reviewed`, or
  the files changed since the last review; `claims.py closeout` shows the same line. A fix made after the review
  shows up as a gap.
- **Finish with the `ship` skill.** One order for calling a change done: scope, checks, acceptance lines, review,
  fixes, stamp, commit, queue turn, merge or push, publish workflow changes, closeout. Name every skipped step in
  the recap.
- The Codex MCP tools (`mcp__codex__codex`, `mcp__codex__codex-reply`) can be allowed in `settings.json` and used
  without asking, but prefer `second_opinion.py --review` for reviews: it skips Codex's plugins and MCP servers and
  keeps the reviewer on the diff.

## Environment (example, replace with yours)

- **Example:** terminal is kitty; `ui/palette.py` reads its accent colour so the statusline matches.
- **Example:** `ls` is aliased to eza only at an interactive terminal, so scripts use `command ls`.
- **Example:** macOS gates some writes (LaunchServices, app icons, `/Applications`) on the terminal app hosting the
  shell, not the target app. Run those from the terminal that should own the permission, or they silently no-op.
- **Example:** peer machines over Tailscale run Claude Code unattended. When this machine is short on memory or
  quota, or a job is long, hand work over to one (read-only unless you allow writes) and read its log back. Keep
  client work on the main machine.

## Owner preferences (edit to taste)

### Visual design

- **Don't overuse dividers.** The habit to fight is a line between every section, row and stat. Separate content
  with space, typography and composition first, and add a divider only where it does a job they can't. No
  ornamental hairlines. This overrides skill advice to add dividers by default.
- **HTML for a sandboxed preview loads nothing from the network**: no CDN, web fonts, remote images or `fetch`.
  Inline the CSS, JS and data; link local files by relative path only.

### Code style

- **K&R brace style** in every language that has braces. The opening brace goes on the same line as its
  statement, with one space before it; function *definitions* take the brace on their own line. `else`, `catch`
  and `do`/`while`'s `while` sit on the closing brace's line. Always brace a control statement's body, even one
  line. Where a file, repo or ecosystem already runs a different style, match the file. Never reformat as a side
  effect of an unrelated edit.

### Documents for review

- **Short documents for review.** Anything the user has to read (reports, plans, summaries, audit write-ups) must
  be short. Main idea only.
  - Lead with the answer in one line. Conclusion first, never reasoning first.
  - Assume the reader does not know the subject. Plain language; gloss the jargon or drop it.
  - One sentence per point. If a point needs a paragraph, it needs a better sentence.
  - Tables and lists over prose. Cut citations down to the one that proves the point.
  - Detail is available on request. Offer it; do not pre-emptively include it.
  - Depth in the underlying work is still expected. Just do not make the user read it.
- **Decisions in a reply are clickable**, from every agent. Each decision is a plain bullet with its question, and under
  it one `- [ ]` sub-item per choice, the recommended one first and marked "(recommended)". One choice per box, never two
  joined with "or", and no box on the question: a GUI can then put a clicked choice in the message box.
