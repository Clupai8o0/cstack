---
name: token-economy
description: Pick the model, effort and route for any subagent, workflow agent, reviewer or second opinion so work stays high quality at the lowest usage. Use before every Agent or Workflow call, before choosing effort or ultracode, and whenever Codex, Gemini, OpenCode, DeepSeek, GLM, Kimi, Qwen, Grok, Cursor or MiniMax could take work or a review, or one of them is out of quota.
---

# Token economy

Measured 17 Sep 2026 on the owner's real work: 23 model setups, 5 task types (fact-check,
bug fix, claim audit, PR review with 4 planted defects, mentor update), 2 runs each, blind
judged by Opus 5 and Codex. Full results: `docs/routing.md`.

> **Cursor and Grok are paused for coding until 28 Dec 2026, 8:16 pm Melbourne time** (owner, 25 Dec 2026): the last ~10% is for the
> owner's bots. Wherever this skill names `cursor:` or `grok:`, use Codex, Antigravity or Claude instead. Details: the shared
> `CLAUDE.md`, "Outside models". Delete this note when the pause is lifted.

## 1. Claude subagents: pick model and effort

| Work | Model, effort | Measured |
|---|---|---|
| Default for real work: audits, fixes, research, internal notes | `claude-opus-5-5`, **low** | 29 Sep: 10/10 app coding tasks, $8.22 (half of Opus 5.5 high), same code quality |
| Any text a person reads (drafts, updates, reports), reviews, final judge | `claude-opus-5-5`, **high** | writing 8-9/10 with no invented facts; 9-10 of 17 review bugs. **At low effort Opus 5.5 invented cause-and-effect links in a mentor update (29 Sep)** |
| Coding where a test or script decides pass/fail (**the default for this; see rule 1b**) | `claude-sonnet-5-5`, **low** | 29 Sep: 10/10 tasks, **$4.78** (58% of Opus 5.5 low), a bit faster, code quality as good. Not for reviews (6/17 bugs) or prose (invents links at low effort) |
| Short, well-specified coding a test decides, and cheap extra review passes, on any folder (the Claude-only option) | `claude-haiku-5-5`, **low** (reviews: high) | 10 Oct: 10/10 tasks for **$1.44** (30% of Sonnet 5.5 low); reviews 5-9/17, about Sonnet's level, for ~$0.20 per 5. **Price goes up 5x once a prompt passes 100k tokens**, and it is slow on long tasks (30 min where Sonnet took 8), so keep its jobs short and tightly briefed. Not a main reviewer |
| One-line lookups | do it inline, no agent | every agent pays ~30-50k start-up tokens (~$0.15-0.30 on Opus) |

Do not use for subagents: Opus 5/5.5 at xhigh/max (2.7x cost, no meaningful gain), Opus 4.8 (worse, 2.3x
cost), Fable 5.1 as a worker or reviewer (no meaningful gain, 2-3x cost; keep it only for the hardest coding tasks), Haiku 4.5 (missed 62% of review defects),
Sonnet 5.5 at high effort (costs as much as Opus 5.5 low, slower, no better code; 29 Sep), Sonnet 5 (replaced by 5.5).
Sonnet 5.5 low and Haiku 5.5 sometimes echo the effort-gate hook line into headless answers; strip it from outputs you parse.
A Haiku subagent only runs on Haiku if the `model` you pass says `haiku`: a lead that picks the model itself overrides the
agent definition (10 Oct: an agent defined as Haiku ran on Sonnet).

**Mixing Claude models** (10-11 Oct, 10 app coding tasks + 5 review cases; every setup passed 10/10, so mixing
bought no extra passes; full data in `docs/bake-off.md`):

| Setup | Use? | Measured |
|---|---|---|
| One cheap model alone (Sonnet 5.5 low; Haiku 5.5 low for short jobs) | **Default** | Sonnet $4.78, 32 min, quality 27; Haiku $1.44, 58 min, quality 36 |
| Opus lead directing Haiku or Sonnet subagents | Only when speed matters | 26-30 min, $4.89-7.65; quality no better. Pass `model` per agent, or the lead picks Sonnet every time |
| Opus plans, a cheaper model codes | **Don't** | +$8-12 for no meaningful gain: 92% of "Opus plans, Haiku codes" ($12.44) was Opus |
| Cheaper model with an Opus advisor (`advisorModel`) | Only without a reminder to consult it | No reminder $3.10 (but quality 42, worst); with the reminder Haiku consults Opus on most turns and cost goes up 4x to $12.84 |
| Opus lead with Haiku or Sonnet sub-reviewers | **Don't** | 7-8 of 17 bugs for $5.39-8.79; Opus 5.5 high alone finds 9-10 for $4.35 |

## 2. Rules

1. **Always pass `model` and `effort`** on every workflow `agent()` call. Agents inherit
   the session effort, and ultracode sets xhigh. **Work stages (build, fix, research, recheck) run at low; only
   review, verify, judge and prose stages run at high.** In the week to 1 Nov 2026, 158 of 233 workflow agent setups
   asked for high and subagents at high cost $1,321 against $123 at low. A hook (`hooks/agent_effort.py`) now warns
   on any Agent or workflow stage set to high whose label is not a review or prose job; take it as the cue to use low.
   In every session (since 1 Nov 2026; `AGENT_EFFORT_GUARD=warn` turns it back to warnings) it fixes the call before it runs: no effort -> low (high for
   review or prose), high on work -> low unless the model is fable, coding whose brief names a test run -> Sonnet, and
   workflow stages set to high on work -> low. Name a stage with review/verify/judge or a prose word to keep it high.
1b. **Coding that a test or script decides goes to Sonnet 5.5 low, not Opus.** It passed the same 10/10 at 58% of
   Opus low's cost, yet it ran once in the week to 1 Nov. Opus low stays the default only for work no test checks.
1c. **Main sessions: high at most for normal work, xhigh for hard debugging or planning, never max.** Max wrote about
   2x the output of high per call and cost $725 in the week to 1 Nov, with the effort gate saying "high needed" on
   468 of those replies. When the gate says the session is above what the task needs, say so in the recap.
   MonoCode enforces this: a new session starts on high at most, and the model's effort line switches it up to xhigh
   at most; max is only ever a manual pick (`src/fork/effortAsk/effortCap.ts`). Plain `claude` sessions default to
   `effortLevel: high` (set in both accounts by `sync-agents.py`).
2. **Don't do "cheap model executes, Opus reviews" to save money.** Sonnet then an Opus
   review cost $0.78 versus $0.33 for Opus low alone, at the same quality. A review redoes the work.
3. **Fewer, bigger agents.** Never spawn an agent for something one tool call answers.
4. **Keep agents short.** Split any job past ~100 steps. Long agents re-read their whole
   context every step, and 10 long agents were 71% of past Opus 5 usage. In the week to 23 Sep, 59% of all
   Claude spend was on calls past 200k context, so every account now auto-compacts at 250k (`sync-agents.py`
   sets `CLAUDE_CODE_AUTO_COMPACT_WINDOW`). Weekly check: `scripts/usage_report.py`.
5. **Ultracode only for audits where a miss is costly, or wide fan-out.** Otherwise use
   normal effort and ask for a workflow. Even under ultracode, pin effort per stage.
6. **Independent review goes outside Claude** (section 3). It costs almost no Claude usage.
7. **Run on main by default; cx only when the owner says it is upgraded** (owner, 10 Oct 2026: cx is only
   upgraded when needed, so it hits its limit fast). When it is, execution can run on cx (same models, any
   folder, since it is still Claude). From main, as a background Bash task:
   `python3 $CLUPAI_HOME/skills/_core/token-economy/scripts/cx_run.py PROMPT_FILE --cwd DIR [--effort low] [--read-only]`.
   Prefer it over an Agent call for a self-contained job when main's usage is the tighter one. It starts cold
   (no context from main), so brief it like a subagent. Don't edit the same files from main while it runs.
   For a headless main-account worker, use the same launcher with `--account main`.
   **Never set `CLAUDE_CONFIG_DIR=~/.claude` for main:** an explicit default path selects a different
   credential context; it can report expired OAuth while the normal CLI is logged in.
   Diagnose with `claude auth status` using the intended environment before asking the owner to log in.

## 3. Outside models: second opinions, reviews, fallbacks

**Multi-model is mandatory outside client folders** (owner, 9 Nov 2026; replaces the 3 Nov frontend/backend split; full text and
table in the shared CLAUDE.md). On personal and open folders and for bots, Claude plans, integrates and reviews; outside models build
every piece a test or spec can check (`--write` in a worktree). Pick builders by pool so every quota gets used (owner, 5 Dec 2026):
`--ladder pool:frontend|backend|bulk` tries the least-used builder this week first and Cursor last (kept for the Grok bot); pools in
`claude-shared/route-balance.json`, counts with `second_opinion.py --usage`. Since 22 Dec 2026 the order also follows
live usage from MonoCode (`route_policy.py`): a plan that resets within 36 h with room left goes first until used up,
plans behind pace get more work, and Cursor is skipped once it has used half its plan (finishing it costs the owner
Grok). MonoCode also reports logins that are signed out or about to end, and broken setup: `--usage` lists them
under "To fix", and a run prints a `fix_first` note when a route on its ladder is signed out. Tell the owner; a
failed route may only need its sign-in back. DeepSeek is paused
for everything unless the owner asks for it by name (1 Jan 2027). Frontend is reviewed by Codex (Grok on risky changes only); backend by Opus 5.5 high (plus Codex if it didn't write it). Sol being out
never sends backend to Opus there. Client folders (Acme): Claude and Codex only; if both Codex logins are out (in Acme every Codex run uses up the client seat `codex-3` first), Opus builds and an Opus
high review stands in. **Don't wait on a quota date:** re-probe preferred routes (both Codex logins; `codex-3` is the client's seat, Acme only, tried first there) before each task and each fallback,
and hourly in long work; move work and owed reviews back as soon as one answers.

**Who does what** (owner's call 22 Sep 2026, from a bake-off on a production React Native + Firebase app: 10 coding tasks, a blind review test with 17
real bugs, and a blind code-quality review; results in `docs/bake-off.md`):

| Model | Route | Role | Evidence |
|---|---|---|---|
| Opus 5.5 | Claude Code | **Main worker** (since 23 Sep) | 10/10 tasks for $16.12 (Opus 5 $20.60); best Claude reviewer, 8-10/17 bugs; ~30% more wall time; code quality 31 (Fable 28, Opus 5 32; 29 Sep) |
| Opus 5 | Claude Code | Fallback if 5.5 is unavailable | 10/10 tasks, $20.60; second-cleanest code |
| Fable 5.1 | Claude Code | Hardest coding tasks only (**not review**, since 23 Sep) | 10/10; cleanest code in the blind quality review; as reviewer 4-6/17 bugs vs Opus 5.5 high 8-10/17 over 2 runs, at ~2.7x the cost and 0 bugs Opus missed; research writing (6 Oct): last of 3 in a blind test vs Opus 5.5, at 1.75x the cost |
| GPT-6 Astra | `codex` (read-only runs are lean: no plugins or MCP, medium effort; `--codex-effort high` for client work) | **Reviews every code change, on the diff** (since 21 Oct; tiered 24 Sep-21 Oct), fast long runs | 10/10; 3-5x faster on long tasks; caught the only bug no one else found |
| GPT-6.1 Sol | `codex:gpt-6.1-sol` (`--write` in a worktree) | **Backend coder** (owner, 3 Nov 2026; before that only when Claude quota was tight; GPT-6 Sol 29 Sep, switched to 6.1 on 11 Oct, owner's call), then an Opus 5.5 review at high effort | 10/10 in 46 min; cleanest code measured (19, vs Sonnet 5.5 low 27, Opus 5.5 31, DeepSeek Flash 43); only 3/17 in review, so not a reviewer; uses the Codex quota that already runs out mid-week |
| GPT-6.1 Terra | `codex:gpt-6.1-terra` (`--write` in a worktree) | **Fast coder beside Sol** (personal/open folders; owner, 31 Oct 2026): pick it over Sol when speed matters more than the cleanest code, then a review pass. **Never a reviewer** | 10/10 in 12 min, the fastest full run; code quality 26 (Sol 19); 3-4/17 in review; 27% fewer input tokens than Sol; draws on the same Codex plan |
| DeepSeek V4 Flash | `dsh:deepseek-flash` | **Paused since 1 Jan 2027: only when the owner asks for it by name**, with `SECOND_OPINION_UNPAUSE=1` for that run. Never for building or reviews otherwise. **Never for factual prose** (notes, summaries, research answers) | 10/10 for ~$1.50 total; best reviewer (9/17 bugs); code needs a review pass (more defects than Claude); answered wrong instead of "don't know" 96.5% of the time on AA-Omniscience (Opus 5.5 59%, Grok 4.7 29%; 28 Sep) |
| Gemini 3.8 Flash (High) | `agy:gemini-3.8-flash-high` (pause lifted 18 Nov 2026) | Free fast drafts and short reads | 8/9 coding, 3-6 min each; 5/17 in review, some confident wrong claims |
| Grok 4.7 | `grok:grok-4.7` (Grok Build, Grok plan quota; personal folders only) | **Extra reviewer on risky changes only** (owner, 25 Dec 2026) | 7/17 in review (Astra 5); 6/6 short coding via OpenRouter; slower than Astra, found no rules bugs |
| Cursor Composer 2.5 | `cursor:composer-2.5` (Cursor Agent CLI on the Cursor plan; personal folders and the vault, Mac only) | **Last-resort coder** (owner, 5 Dec 2026: kept for the Grok bot; every pool lists it last at weight 0), then a review pass. GPT-6.3 Astra on Cursor needs bought credits (14 Dec 2026) | Not bake-off tested. One small fix took 52 s, and the sandbox held; not a reviewer until measured |
| Kimi K3 | `kimi:kimi-k3` | **Backup only**, if DeepSeek is down (China) | 10/10 but slowest, ~10x Flash's cost, most defects in the quality review, 4/17 in review, nothing unique |

Reviewers: **Opus 5.5 + Astra**, never DeepSeek (owner, 31 Dec 2026; it was in the trio until then). Bake-off scores: (Flash 9/17, Opus 5.5 8, Grok 4.7 7, Fable 6, Astra 5; together they cover every bug any reviewer found)
Old trio, before Opus 5.5 and Grok 4.7 were tested: **Astra + Fable + DeepSeek Flash**; together they found every bug any reviewer found.
Dropped: DeepSeek V4 Pro (7/10; its tool stopped partway twice), OpenCode Go (funds ran out in a day; use direct
keys), OpenCode Zen, Haiku 4.5, MiniMax direct. **OpenRouter calls open models** (owner, 4 Dec 2026): GLM, Qwen, MiniMax,
DeepSeek, Kimi, Mistral ... (plus Grok), to build with `--write` or to review, on open and personal folders
(`opencode:openrouter/<vendor>/<model>`, pay-per-token on `OPENROUTER_API_KEY`). It comes after the plan routes;
DeepSeek and Kimi go through `dsh` and `kimi` first.

Call them from Bash, not through a Claude subagent. Only the answer enters the context.

```bash
python3 $CLUPAI_HOME/scripts/second_opinion.py PROMPT_FILE \
  --cwd <dir> [--network] [--confidential] [--ladder codex,dsh:deepseek-flash]
```

It tries each route in order and moves on when one fails or is out of quota. It prints the
answer on stdout and one JSON usage line per attempt on stderr.

Second-opinion benchmark, 17 Sep 2026, on that day's routes. OpenCode Go and Zen are gone: read `opencode-go` as
`opencode:openrouter/<vendor>/<model>` for any open model, plus Grok. DeepSeek runs on `dsh:` first, Kimi on `kimi:`.

| Route | Review (4 planted) | Audit | Writing /10 | $/task* | Time | Best for |
|---|---|---|---|---|---|---|
| Codex (`codex`, ChatGPT plan) | 100% | 100% | judge only | own quota | 100-240s | default second opinion |
| DeepSeek V4 Pro (`opencode-go`) | 100% | 100% | 5.0 | **$0.06** | 180s | dropped 22 Sep: its tool quit mid-task twice |
| GLM 5.3 (`opencode-go`) | 100% | 100% | **7.5** | $0.27 | 330s | review and writing |
| Kimi K3 (ran on `opencode-go`; now `kimi`) | 100% | 100% | 6.0 | $0.28 | 160s | review, fewest tokens |
| Gemini 3.8 Flash (`agy`) | 100% | 100% | 5.5 | Google quota | 175s | review when others are out |
| Grok 4.6 (`opencode-go`) | 88% | 100% | 7.2 | $0.26 | 195s | writing drafts |
| Qwen 3.8 Max (`opencode-go`) | 88% | 96% | 7.2 | $0.26 | 400s | writing, slow |
| Gemini 3.1 Pro (`agy`) | 88% | 100% | 3.5 | Google quota | 110s | not recommended |
| DeepSeek V4 Flash (ran on `opencode-go`; now `dsh`) | 88% | 100% | 4.0 | $0.02 | 195s | bulk lookups |
| Grok Build 0.1 (`opencode` Zen, dropped) | 75% | 100% | 5.5 | $0.32 | 220s | not recommended |
| MiniMax M3 (`opencode-go`) | 62% | 100% | 4.0 | $0.05 | 105s | not for review |

*List-price equivalent. OpenCode Go was a $10/month plan with caps. Claude Opus 5 low on
the same tasks: review 100%, writing 6.8 in the same judging batch, $0.33, 20-40s.

**DeepSeek goes through `dsh`, not OpenCode** (user's call, 19 Sep 2026). `dsh` is DeepSeek's own CLI
(`npm i -g @deepseek-ai/dsh`) on the direct API with the user's own key. Route `dsh:<model>` (`deepseek-flash`,
`deepseek-v4-pro`; the API's `/models` lists exactly these two, and the old name `deepseek-v4-flash` is an alias). `deepseek-flash` is now DeepSeek-V4.1-Flash (seen 31 Oct 2026): 10/10 coding, quality 38, 8-9 then 5 of 17 in review, so "V4 Flash" scores in this file are from the older model. The key is in the keychain (service `deepseek-api`), exported as `DEEPSEEK_API_KEY` by `~/.zprofile`;
the script falls back to the keychain itself. Model is set by `DSH_MODEL`, read by `~/.dsh/profiles/headless/cordis.patch.yml`.
By hand: `DSH_MODEL=deepseek-v4-pro dsh --profile headless "task"`. The benchmark rows above ran DeepSeek on OpenCode Go.
**DeepSeek is paid in cash, by the token** (prepaid API, not a plan; 11 Nov 2026: ~$18-35 in Oct, Nov on pace for
$60-115). Three levers, in order of size:
- **Thinking level:** ~88% of its output tokens are thinking. `second_opinion.py --dsh-effort off|low|high|max`
  (default high, unchanged) sets `DSH_EFFORT`, which the headless profile passes to the adapter. Use `low` for
  mechanical pieces (renames, bulk edits, test scaffolds); keep the default for reviews and real coding until a
  bake-off says otherwise.
- **Peak hours cost 2x:** 01-04 and 06-10 UTC on weekdays.
  Queue bulk DeepSeek work outside them when nothing waits on it. `dsh_cost.py peak` says which it is now.
- **Balance:** `second_opinion.py` checks the prepaid balance before each `dsh` run (cached 10 min). Below $5 it
  warns; below $0.50 it skips the route and moves down the ladder. `dsh_cost.py balance`, `dsh_cost.py report
  [--days N] [--by day|week|month]` (spend from `~/.dsh/sessions`, priced per call at peak or off-peak).
**Kimi goes through `kimi`** (21 Sep 2026): Kimi Code CLI (`~/.kimi-code/bin/kimi`, linked into `~/.local/bin`) on the
Moonshot platform API (`api.moonshot.ai`, not `api.kimi.ai`), key in the keychain as `kimi-api`, exported as
`MOONSHOT_API_KEY` by `~/.zprofile`; the script falls back to the keychain. Provider and models live in
`~/.kimi-code/config.toml` (`api_key_env`, default effort high). By hand:
`kimi -p "task" -m kimi-k3 --output-format stream-json`. Its prompt mode runs every tool without asking (and refuses
`--auto`), so the script always runs it in a whole-disk write sandbox; only `--write` opens `--cwd`.
**OpenCode Go was dropped 22 Sep 2026** (funds ran out within a day of bake-off use). Open models (GLM, Qwen, MiniMax,
DeepSeek, Kimi, Mistral ...) and Grok go through OpenRouter instead, to build or review (owner, 4 Dec 2026): `opencode:openrouter/<vendor>/<model>`, key `OPENROUTER_API_KEY`. The benchmark rows above ran on Go.

**Default ladders** (built into the script):
- review: pass `--ladder codex`. When it is out, start an Opus 5.5 high-effort review subagent yourself; the script does not. Without `--ladder`, a review falls to Kimi when Kimi is unpaused. `--review` skips DeepSeek (owner, 31 Dec 2026)
- other read-only questions: `codex`, then `grok:grok-4.7` or `agy:` where the folder allows it (DeepSeek and Kimi are paused)
- Acme reviews: Codex (`codex-3` first) plus `vertex:gemini-4-argon` (Gemini 4 Argon on Acme's GCP credits, Acme folders only, `--review` only)
- **Every code change gets a Codex review (21 Oct 2026, owner's call; replaced the 24 Sep tiering)**, always on the diff:
  `second_opinion.py - --cwd REPO --review [--base BASE] --ladder codex` at medium effort; `--codex-effort high` for client
  deliverables and risky changes (auth, security, rules, payments, migrations or deletes, concurrency, >~300 lines).
  Personal folders also get `grok:grok-4.7` on risky changes only (owner, 25 Dec 2026). Never DeepSeek (owner, 31 Dec 2026).
  Muse was dropped (owner, 26 Nov 2026; removed everywhere 4 Dec 2026).
  Codex out of quota (it says so): an Opus 5.5 high review subagent on every folder, plus Grok 4.7 on personal ones if the change is risky.
  Why the diff: in Sep 2026 Codex spent 352M input tokens in 14 interactive coding sessions and 267M in 302 MCP reviews
  (median 553k input, ~19k of it fixed overhead on every call); `--review` cuts exploration and the lean flags cut the overhead.
- bulk or mechanical work (personal/open code): `--ladder pool:bulk`, then a review pass (code or checks a test decides only; never factual prose); hard or long tasks: Opus 5.5, or Fable for the hardest; when Claude quota is tight and Codex has room, `codex:gpt-6.1-sol`, or `codex:gpt-6.1-terra` when speed matters more than the cleanest code (Kimi, DeepSeek and OpenRouter are paused; when unpaused, open models on OpenRouter, e.g. `opencode:openrouter/z-ai/glm-5.4` or `qwen/qwen4-max`, after the plan routes)
- writing second draft (open/personal folders, pass with `--ladder`): `opencode:openrouter/z-ai/glm-5.3 →
  opencode:openrouter/x-ai/grok-4.6 → opencode:openrouter/qwen/qwen3.8-max-0902`, and Claude Opus 5.5 still writes the final text
- Policy filters the ladder: confidential keeps Codex only, open adds dsh, kimi and OpenCode, personal adds Antigravity (Gemini), Grok Build (`grok`) and Cursor (`cursor`); the vault allows Codex, Grok, Antigravity and Cursor.
  OpenCode's policy allows using prompts to improve its service, and some upstream providers may train on inputs.

## 3b. Project model policy and delegated coding

The policy comes from the folder: `$CLUPAI_HOME/model-policy.json`.
`second_opinion.py` applies it automatically from `--cwd`. Unlisted folders are confidential.

| Policy | Folders | Coding by | Review by |
|---|---|---|---|
| confidential | client work, private notes, anything unlisted | Claude, Opus 5.5 low workers | Own tests + Codex on every change (Opus 5.5 high while Codex is out) |
| open | open-source and study repos | Claude (or GPT-6.1 Sol via `codex:gpt-6.1-sol` or Terra via `codex:gpt-6.1-terra` when Claude quota is tight) in a disposable worktree (`--write`) | Codex on every change |
| personal | your own side projects and coursework | Cursor via `cursor:composer-2.5` from the Mac (owner, 3 Nov 2026), or Antigravity from the Mac: `agy:claude-opus-5-5-high` or its Gemini models such as `agy:gemini-4-carbon-high` (owner, 31 Oct 2026; Gemini unpaused 18 Nov 2026; or GPT-6.1 Sol via `codex:gpt-6.1-sol` or Terra via `codex:gpt-6.1-terra` when Claude quota is tight) in a worktree; Claude runs the tests and reads the diff | Codex on every change, plus Grok 4.7 on risky changes (Grok stands in while Codex is out) |

Coding benchmark (17 Sep 2026): a feature with 31 hidden tests plus 4 planted bugs with 29 tests, 2 runs each.

| Coder | Feature | Bugs | $/task* | Time |
|---|---|---|---|---|
| Claude Opus 5 low | 100% | 100% | 0.39-0.45 | 30-35s |
| Claude Sonnet 5 low | 100% | 100% | 0.18-0.23 | 50s |
| Codex (gpt-5.6-sol) | 100% | 100% | Codex quota | 115-130s |
| DeepSeek V4 Flash | 100% | 100% | **0.01-0.02** | 95-240s |
| DeepSeek V4 Pro | 100% | 100% | 0.05-0.07 | 100-200s |
| MiniMax M3 | 98% | 100% | 0.06-0.12 | 70-210s |
| GLM 5.3 | 100% | 100% | 0.16-0.29 | 100-310s |
| Grok 4.6 | 100% | 100% | 0.27-0.50 | 105-220s |
| Kimi K3 | 100% | 100% | 0.29-0.54 | 85-300s |
| Qwen 3.8 Max | 100% | 100% | 0.28-0.29 | 290-440s |
| Grok Build 0.1 (Zen) | 98% | 100% | 0.35-0.36 | 140-290s |
| Gemini 3.8 Flash | 100% | 100% | 0.55-0.71 (Google quota) | 240-290s |
| Gemini 3.1 Pro | 100% | 100% | 0.99-1.00 (Google quota) | 310s |

*List-price equivalent. Every coder passed these clearly specified tasks, so choose on price, speed and
policy.  Code understanding (the PR review
task) is where they differ: DeepSeek V4 Pro, GLM 5.3, Kimi K3 and Gemini 3.8 Flash scored 100%,
Grok 4.6 88%. Outside models are 3-10x slower, so run them in parallel worktrees, not in line.

## 4. Workflow snippet

```js
const WORK  = { model: 'claude-opus-5-5',   effort: 'low'  }  // default
const JUDGE = { model: 'claude-opus-5-5',   effort: 'high' }  // text people read, reviews, final call
const MECH  = { model: 'claude-sonnet-5-5', effort: 'low'  }  // coding a test decides
const CHEAP = { model: 'claude-haiku-5-5',  effort: 'low'  }  // short coding a test decides; any folder
await agent(prompt, { ...WORK, label: 'audit:claims' })
```

For an outside reviewer inside a workflow, have one `WORK` agent run `second_opinion.py`
with Bash and return its stdout. Don't use a relay agent per model.

## 4b. Check quota before routing (27 Oct 2026)

None of these run a model turn. MonoCode's footer "All" button shows them together.

| Route | Command | Shows |
|---|---|---|
| Antigravity (`agy`) | `agy -p /quota --output-format json` | Gemini and Claude/GPT groups, 5h + weekly remaining |
| DeepSeek (`dsh`) | `python3 scripts/dsh_cost.py balance` (spend: `dsh_cost.py report`) | prepaid balance |
| Cursor (`cursor`) | MonoCode's All panel; no CLI command | Auto and API pools, used %, weekly reset |
| Grok Build | none | no plan-usage source; only `grok usage <session>` |

## 5. Caveats

Two runs per setup. Tasks were 3-60 steps, not 300-step jobs. API list price stands in for
plan usage. Re-run the benchmark when models change (harness: `bakeoff/`).
