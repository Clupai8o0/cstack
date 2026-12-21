---
name: ship
description: Finish a code change in one fixed order, so nothing is skipped - checks, an outside review recorded against the exact tree, fixes, the queue turn for a shared target, merge or push, then closeout. Use when a change is ready to be called done, before merging, pushing or deploying, when the user says "ship it", "wrap this up", "merge it" or "is this done?", and before writing a close line after code edits.
---

# Ship

One order for calling a change done. Do the steps in order. Skip one only when its "skip when" applies, and name
every skipped step in the recap.

```bash
H=$CLUPAI_HOME/hooks
SO=$CLUPAI_HOME/scripts/second_opinion.py
```

| # | Step | Command or rule | Skip when |
|---|---|---|---|
| 1 | **Scope** | `git status -sb`, `git diff --stat` (add `BASE...HEAD` on a branch). The change holds only your files: check `python3 $H/claims.py list`, and commit by path, never `git add -A`, when other sessions share the tree | never |
| 2 | **Checks** | The project's own check command (its `CLAUDE.md` or `.claude/handoff.md` names it), else the tests and type check for what you touched. Behaviour a person sees is proven in the running app, not only in tests. A red check stops the ship | docs-only change |
| 3 | **Acceptance** | Write 1-5 lines saying what "done" means for this change, from the spec or the request, into a focus file. The reviewer grades against them | a fix of a few lines |
| 4 | **Review** | `python3 $SO FOCUS_FILE --cwd REPO --review [--base BASE] --ladder ROUTES < /dev/null`, routes as the shared rules' "Code review" section says for this folder. Each route that answers is stamped against the tree | docs-only change |
| 5 | **Fix** | Fold in what the review confirms. Reject the rest with a one-line reason. Re-run step 2 | no findings |
| 6 | **Stamp** | `python3 $H/reviews.py status` must print `reviewed`. It prints the files changed since the last review otherwise: review again when the fixes went past a few lines, or say in the recap why the gap is fine | docs-only change |
| 7 | **Commit** | By path, with a message that says why | already committed |
| 8 | **Queue** | When a guardrail or the project names a shared target (a deploy, a shared branch, a simulator): `python3 $H/queues.py join NAME "what"`, `wait NAME` as a background task, act on your turn, `done NAME "result"` | no shared target |
| 9 | **Merge or push** | As the project's rules say. Outward-facing steps (a public repo, a release, a store upload, a production deploy) need the owner's OK unless the project already gives it | nothing to publish |
| 10 | **Workflow change** | When the change touched the shared layer (rules, hooks, scripts, core skills, mods, routing): export it to cstack, as the shared rules say | anything else |
| 11 | **Close out** | `python3 $H/claims.py note "..."`, write the handoff when follow-ups remain, `python3 $H/claims.py closeout`, then the close line | never |

## Recap lines this adds

- **Checks:** the command and its result (counts, not "passed").
- **Review:** which routes answered, and what `reviews.py status` said.
- **Skipped:** each skipped step and why.

## Why this order

- Checks come before the review so the reviewer never spends its run on a broken build.
- Acceptance lines come before the review because a reviewer with no definition of done approves working-looking
  code that misses the point.
- The stamp is on the tree, not on a claim that a review happened: a fix made after the review shows up as a gap.
- The queue comes after the review so a session never holds a shared turn while it waits for a reviewer.
