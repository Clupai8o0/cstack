---
name: workflow-upgrade
description: Upgrade the shared agent workflow (rules, hooks, scripts, skills, routing) from evidence, then publish it to cstack. Use when the user says "upgrade my workflow", "improve my setup", "what's new for Claude Code or Codex", "update cstack", asks for a retro on how the agents worked, or when `sync-agents.py --check` says cstack is behind.
---

# Workflow upgrade

The shared layer lives in the vault (``, `skills/_core/`). cstack
(`~/projects/cstack`, public on GitHub) is its published copy. An upgrade is only done when both match.

## Order

| # | Step | How |
|---|---|---|
| 1 | **Drift first** | `python3 ~/projects/cstack/tools/export.py --drift`. Also `git -C ~/projects/cstack status -sb` and `git branch`: work made there but never applied live has happened before (3 Nov 2026), and a fresh export would overwrite it. Save it on a branch first |
| 2 | **Own evidence** | What failed or cost too much since the last sweep: `guardrails.py list` (hits and acks), `claims.py history`, `30-resources/claude-usage.md`, `30-resources/multimodel-audit.md`, `second_opinion.py --usage`, open rows in cstack `docs/roadmap.md` |
| 3 | **Web sweep** | Three or four research agents in parallel (Opus low, read-only), one topic each: Claude Code changes; the other CLIs (Codex, Antigravity, Grok, Cursor, OpenCode); multi-agent workflow practice; safety and cost. Brief each with the date of the last sweep, the cstack README and roadmap as context, "primary sources, mark what you could not open as UNVERIFIED", and no private names in queries |
| 4 | **Verify** | Before acting on a finding, check it yourself: grep the tool's changelog (`gh api repos/anthropics/claude-code/contents/CHANGELOG.md -H "Accept: application/vnd.github.raw"`), run the CLI's `--help`, or probe the behaviour. Researchers report in the same confident tone whether or not they opened the source |
| 5 | **Pick** | Do now: small, checkable, and either fixes a failure from step 2 or closes a gap the owner already named. Everything else goes to `docs/roadmap.md` as a row with its source. Anything that changes what every session may do (deny rules, fail-closed hooks, settings on other machines) is the owner's call: list it, don't flip it |
| 6 | **Build off to the side** | Copy the live files into a scratch git repo (`~/projects/cstack-worktrees/NAME/live/`), record their hashes, write a brief with the contract and the tests required, and hand it to an outside builder (`second_opinion.py BRIEF --write`). Hooks run on every prompt and tool call of every live session: never edit them in place while building |
| 7 | **Check and review** | Run the layer's tests (`python3 -m unittest discover -s tests` in `claude-shared/`), read the whole diff, then one review by a model that did not write it (Opus 5.5 high for hooks) |
| 8 | **Apply live** | Copy a file over its vault source only if the source still has the hash recorded in step 6; otherwise merge by hand. Then `sync-agents.py --check`, then `sync-agents.py`. A changed Codex `hooks.json` needs one interactive launch per Codex home before `codex exec` works again |
| 9 | **Publish** | In cstack: add new files to `ALLOWLIST` in `tools/export.py`, run `python3 tools/export.py`, bring `rules/CLAUDE.md`, README and docs in line, add a `CHANGELOG.md` entry, commit, run `python3 tools/export.py --scan` on its own line, push only on 0 hits |
| 10 | **Write it down** | A dated tool-radar note in `30-resources/` (what was adopted, what was skipped and why), the cstack project note, and the cstack handoff |

## Rules that came from doing this

- **Live wins.** cstack is an export, never the place to write a feature. The export rewrites private paths and
  fails loudly when a patch no longer applies; fix the patch, don't hand-edit the exported file.
- **Wiring is separate from code.** A new hook entry point can ship unwired. Turning it on for every session is a
  second, smaller step with its own check.
- **Measure before a cost rule.** A setting that trades one token price for another (cache lifetime, effort
  defaults) goes on the roadmap with the measurement that would settle it, unless a changelog or benchmark already does.
- **Hand-written cstack files never name** a client, a private project, a person or a machine. The scan only
  catches the terms in `tools/denylist.local.txt`.
