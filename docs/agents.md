# Agents

**Eight agent CLIs work in this layer. Seven share the same rules, core skills and coordination hooks; Cursor Agent runs only as a sandboxed route. Claude Code plans and joins the work, the others build pieces, review, or stand in when a quota runs out.**

`scripts/sync-agents.py` wires every agent except Claude Code (which `install.sh` links) and Cursor Agent (which gets nothing synced). Run it with `--check` first.
Outside agents are called through `scripts/second_opinion.py`, which applies `model-policy.json`, the sandbox, the paused-route list and the fallback ladder or builder pool.

| Agent | Rules | Skills | Hooks | Used for | Quirks |
|---|---|---|---|---|---|
| **Claude Code** (`claude`, a second account `cx`) | `~/.claude/CLAUDE.md` symlinks to `rules/CLAUDE.md` | `~/.claude/skills/` links to `skills/_core/`; the library loads on demand | Native, in `settings.json` (`examples/claude-settings.example.json`) | Main worker (Opus 5.5 low); text people read, reviews and final judging (Opus 5.5 high); coding a test decides (Sonnet 5.5 low, or Haiku 5.5 low for short jobs); hardest coding (Fable 5.1) | Accounts share memory, not skills or settings. Mods in `mods/` load through `CLAUDE_CODE_PLUGIN_DIRS`, which `sync-agents.py --only ui` writes. Cross-account messaging needs `session_mirror.py` running. Self-reset (`reset.py`) works only in kitty. Every account auto-compacts at 250k. `agent_effort.py` moves subagents that ask for high effort on routine work to low, and `multimodel.py` warns when Claude writes code an outside builder could have |
| **Codex** (`codex`, a second home via `CODEX_HOME`) | Generated `~/.codex/AGENTS.md` = `agents/codex/DELTA.md` + rules | `~/.codex/skills/`, commands in `~/.codex/prompts/` | `~/.codex/hooks.json` -> `codex_hook.py` -> `agent_hook.py` | Reviews every code change, on the diff (`second_opinion.py --review`; medium effort, high for client work and risky changes); GPT-6.3 Astra as an extra reviewer and a builder in every pool; GPT-6.1 Sol builds backend, GPT-6.1 Terra when speed matters | **Won't run a changed `hooks.json` until you launch `codex` once interactively in that home and approve it; until then `codex exec` hangs.** No `/effort`: use `model_reasoning_effort`. Writes no session registry, so `agent_hook.py` writes one for it. Out of quota: try the other login first, then Grok 4.7 on personal folders or an Opus 5.5 high subagent on confidential ones |
| **OpenCode** (`opencode`) | Generated `AGENTS.md` = `agents/opencode/DELTA.md` + rules | `~/.config/opencode/skills/`, `commands/` | Plugin `shared-agent-layer.js` | Builds and reviews with open models on OpenRouter (GLM, Qwen, MiniMax ...) plus Grok, or a local Qwen in LM Studio; open and personal folders. **Paused** with the other pay-per-token routes since 17 Dec 2026 | DeepSeek and Kimi only when `dsh` or `kimi` is out. A tool call the plugin blocks is a deny |
| **dsh** (DeepSeek's CLI) | Generated `AGENTS.md` = `agents/dsh/DELTA.md` + rules | `~/.dsh/skills/` | `agents/dsh/hooks.json`, inserted into each dsh profile | Bulk worker and China worker (DeepSeek V4 Flash), always followed by a review; extra review pass on open and personal folders; cheap image input. Never for factual prose. **Paused** (pay-per-token) since 17 Dec 2026 | **Hooks only fire when it may write (`second_opinion.py --write`).** In the read-only sandbox they are skipped, which is harmless since nothing is edited |
| **kimi** (Kimi Code CLI) | Generated `AGENTS.md` = `agents/kimi/DELTA.md` + rules | `~/.kimi-code/skills/` | Managed `[[hooks]]` block in `~/.kimi-code/config.toml` | Backup when DeepSeek is down (Kimi K3). **Paused** (pay-per-token) since 17 Dec 2026 | **`kimi -p` runs every tool without asking, so only call it through `second_opinion.py`.** Paid per call. It drops SessionStart output, so `agent_hook.py` resends that context later |
| **Grok Build** (`grok`) | Reads `~/.claude/CLAUDE.md` itself (Claude compatibility), plus `agents/grok/DELTA.md` linked as `~/.grok/rules/shared-agent-layer.md` | Reads `~/.claude/skills/` itself | Managed block in `~/.grok/config.toml` calling `agent_hook.py --agent grok` | Extra review pass on personal folders; stands in for Codex there when Codex is out of quota; plan quota | **Claude-compat hooks are off** (`[compat.claude] hooks = false`), or grok would run the Claude hooks as if it were Claude. It drops session and prompt hook output, so that context arrives with its first tool call. Personal and notes folders only |
| **Antigravity** (`agy`) | Plugin `~/.gemini/config/plugins/shared-agent-layer` links to the generated `agents/agy/plugin/`: `agents/agy/DELTA.md` + rules, split into files | `~/.gemini/config/skills/` | The plugin's `hooks.json` calls `agent_hook.py --agent agy` on SessionStart, PreInvocation, PreToolUse and Stop | Builder in every pool: Gemini 4 Neon and Carbon, and Claude models on a separate quota; every folder, paid plan. MonoCode also runs it as a chat harness (`agy acp`). `agy -p /quota` shows what is left | **Skips a rule file over 24,000 bytes**, so the rules are split; only `rules/AGENTS.md` loads without an `always_on` header. No prompt event: the prompt context rides on a turn's first model call. Its PreToolUse matcher is a regex on agy's own tool names |
| **Cursor Agent** (`cursor-agent`) | None synced; it runs with a throwaway home, so only what the project folder holds | None | None | Builder in every pool (`cursor:composer-2.5`; `cursor:auto` lets Cursor pick); personal and notes folders only, Mac only | Route only, through `second_opinion.py`, inside `sandbox-exec`. The login goes in by env because the sandbox denies the keychain. Third-party models it offers may draw on a separate paid pool, so run GPT models through Codex instead |

## Common to all

- **Claims, queues and guardrails are shared.** A session of any agent can block, or be blocked by, any other on the same file. `claims.py list` labels each one.
- **Memory is recalled, not written.** Outside agents get matching memories per prompt but keep none; durable findings go in the project's `CLAUDE.md`.
- **When an outside agent reviews, it reviews.** Findings only, no re-planning.
- **Policy by folder.** Confidential: Claude, Codex and Antigravity. Open: DeepSeek, Kimi and OpenCode too. Personal: Grok Build and Cursor Agent too. A notes folder (policy `vault`): Codex, Grok Build, Antigravity and Cursor Agent.
- **Paused routes are skipped.** `paused-routes.json` switches routes off by prefix; `second_opinion.py` skips them and `multimodel.py` neither probes nor lists them. Keep the file valid JSON: one that is there but cannot be read pauses every route until it is fixed.
- **After changing rules, a core skill, a command or any hook config**, run `python3 scripts/sync-agents.py` (then approve Codex's hooks once per Codex home).

## Routes with a set model

`codex:<model>` is Codex with the model set, so Codex's rules and hooks apply. `agy:<model>` and `cursor:<model>` pick the model the same way.

| Route | Used for |
|---|---|
| `codex:gpt-6.3-astra` | Extra reviewer on every folder Codex may see; builder in every pool |
| `codex:gpt-6.1-sol` | Backend builder, in a worktree with `--write`, then a review pass. Not a reviewer (3 of 17 bugs) |
| `codex:gpt-6.1-terra` | Fast coder beside Sol (10/10 in 12 min vs Sol's 46). Not a reviewer |
| `pool:frontend`, `pool:backend`, `pool:bulk` | The pool's builders, least-used plan this week first; with a usage snapshot, a plan that resets within 36 h with room left goes ahead of them (`route-balance.json`, `scripts/route_policy.py`; `second_opinion.py --usage` shows the order) |

The Gemini CLI is deprecated and not used (14 Oct 2026); Gemini runs through Antigravity.
