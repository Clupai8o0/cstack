#!/usr/bin/env python3
"""Refresh this public repo from the private working copy of the system, then scan it for leaks.

    python3 tools/export.py            copy the allowlist, apply rewrites, then run the leak scan
    python3 tools/export.py --check    show what would change, write nothing, then run the leak scan
    python3 tools/export.py --scan     only run the leak scan
    python3 tools/export.py --drift    one line: how many files are behind the live layer (exit 1 if any)

Three steps, in order:
  1. allowlist  ALLOWLIST below maps a source file to a path in this repo. Nothing else is ever copied.
  2. rewrites   private rewrites from tools/export.local.json (paths, names), then the generic code rewrites
                below (base dir from $CLUPAI_HOME, agent folders under agents/).
  3. leak scan  every file git would publish is checked against tools/denylist.local.txt plus built-in secret
                patterns; so is what is staged, and every commit the public remote (origin) lacks (author, message, added lines).
                Any hit prints file:line and the exit code is 1.

Private inputs stay out of git (see .gitignore):
  tools/export.local.json   where the sources live, and the rewrites that name private things.
                            Format: tools/export.local.example.json
  tools/denylist.local.txt  terms that must never appear. Format: tools/denylist.txt

Hand-written files (README, docs/, rules/, examples/, install.sh, bakeoff/tasks.example.json) are never touched.
"""
import argparse, json, os, re, subprocess, sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCAL_CONFIG = os.path.join(REPO, 'tools', 'export.local.json')
DENYLIST = os.path.join(REPO, 'tools', 'denylist.local.txt')
MANIFEST = os.path.join(REPO, 'tools', 'exported.txt')   # what the last export wrote, so stale files get removed
LOCAL_FILES = {'tools/export.local.json', 'tools/denylist.local.txt'}

# (source root key, path under that root) -> path in this repo. Source roots come from export.local.json.
SHARED = 'shared'     # the shared agent layer: rules, hooks, ui, per-agent deltas
SKILLS = 'skills'     # the skill library
BAKEOFF = 'bakeoff'   # the bake-off runner
ALLOWLIST = [
    (SHARED, 'hooks/agent_hook.py', 'hooks/agent_hook.py'),
    (SHARED, 'hooks/claims.py', 'hooks/claims.py'),
    (SHARED, 'hooks/queues.py', 'hooks/queues.py'),
    (SHARED, 'hooks/guardrails.py', 'hooks/guardrails.py'),
    (SHARED, 'hooks/memory_guard.py', 'hooks/memory_guard.py'),
    (SHARED, 'hooks/memory_recall.py', 'hooks/memory_recall.py'),
    (SHARED, 'hooks/effort_gate.py', 'hooks/effort_gate.py'),
    (SHARED, 'hooks/codex_hook.py', 'hooks/codex_hook.py'),
    (SHARED, 'hooks/stacks.py', 'hooks/stacks.py'),
    (SHARED, 'hooks/reset.py', 'hooks/reset.py'),
    (SHARED, 'hooks/session_mirror.py', 'hooks/session_mirror.py'),
    (SHARED, 'hooks/alerts.py', 'hooks/alerts.py'),
    (SHARED, 'mods/side-checklist/.claude-plugin/plugin.json', 'mods/side-checklist/.claude-plugin/plugin.json'),
    (SHARED, 'mods/side-checklist/hooks/hooks.json', 'mods/side-checklist/hooks/hooks.json'),
    (SHARED, 'mods/side-checklist/hooks/register.tsx', 'mods/side-checklist/hooks/register.tsx'),
    (SHARED, 'mods/side-checklist/types/index.d.ts', 'mods/side-checklist/types/index.d.ts'),
    (SHARED, 'mods/side-checklist/tsconfig.json', 'mods/side-checklist/tsconfig.json'),
    (SHARED, 'mods/side-checklist/tests/checklist.test.tsx', 'mods/side-checklist/tests/checklist.test.tsx'),
    (SHARED, 'ui/statusline.py', 'ui/statusline.py'),
    (SHARED, 'ui/palette.py', 'ui/palette.py'),
    (SHARED, 'ui/palette.json', 'ui/palette.json'),
    (SHARED, 'output-styles/on-the-go.md', 'output-styles/on-the-go.md'),
    (SHARED, 'codex/DELTA.md', 'agents/codex/DELTA.md'),
    (SHARED, 'codex/hooks.json', 'agents/codex/hooks.json'),
    (SHARED, 'dsh/DELTA.md', 'agents/dsh/DELTA.md'),
    (SHARED, 'dsh/hooks.json', 'agents/dsh/hooks.json'),
    (SHARED, 'kimi/DELTA.md', 'agents/kimi/DELTA.md'),
    (SHARED, 'opencode/DELTA.md', 'agents/opencode/DELTA.md'),
    (SHARED, 'grok/DELTA.md', 'agents/grok/DELTA.md'),
    (SHARED, 'opencode/shared-agent-layer.js', 'agents/opencode/shared-agent-layer.js'),
    (SHARED, 'sync-agents.py', 'scripts/sync-agents.py'),
    (SKILLS, '_core/token-economy/SKILL.md', 'skills/_core/token-economy/SKILL.md'),
    (SKILLS, '_core/token-economy/scripts/second_opinion.py', 'scripts/second_opinion.py'),
    (SKILLS, '_core/token-economy/scripts/cx_run.py', 'skills/_core/token-economy/scripts/cx_run.py'),
    (SHARED, 'usage_report.py', 'scripts/usage_report.py'),
    (SKILLS, 'engineering/production-ready/SKILL.md', 'skills/production-ready/SKILL.md'),
    (SKILLS, 'engineering/production-ready/checklist.md', 'skills/production-ready/checklist.md'),
    (SKILLS, 'engineering/production-ready/security-lists.md', 'skills/production-ready/security-lists.md'),
    (SKILLS, '_core/tool-scoping/SKILL.md', 'skills/_core/tool-scoping/SKILL.md'),
    (SKILLS, '_core/vault-skills/SKILL.md', 'skills/_core/vault-skills/SKILL.md'),
    (SKILLS, '_tools/build_index.py', 'scripts/build_index.py'),
    (SHARED, 'hooks/agent_effort.py', 'hooks/agent_effort.py'),
    (SHARED, 'hooks/multimodel.py', 'hooks/multimodel.py'),
    (SHARED, 'hooks/worktree_cleanup.py', 'hooks/worktree_cleanup.py'),
    (SHARED, 'hooks/remote_control.py', 'hooks/remote_control.py'),
    (SHARED, 'hooks/reviews.py', 'hooks/reviews.py'),
    (SHARED, 'agy/DELTA.md', 'agents/agy/DELTA.md'),
    # agy/plugin/ is generated by sync-agents.py with the installer's own paths, so it is not exported
    (SHARED, 'hooks/chrome_profile.py', 'hooks/chrome_profile.py'),   # sync-agents.py --ui wires it
    (SHARED, 'route-balance.json', 'examples/route-balance.example.json'),
    (SHARED, 'paused-routes.json', 'examples/paused-routes.example.json'),
    (SKILLS, '_core/token-economy/scripts/dsh_cost.py', 'scripts/dsh_cost.py'),
    # usage-aware builder pools; the tests sit beside the scripts because they import them by name
    (SKILLS, '_core/token-economy/scripts/route_policy.py', 'scripts/route_policy.py'),
    (SKILLS, '_core/token-economy/scripts/routing-vectors.json', 'scripts/routing-vectors.json'),
    (SKILLS, '_core/token-economy/scripts/test_route_policy.py', 'scripts/test_route_policy.py'),
    (SKILLS, '_core/token-economy/scripts/test_second_opinion_usage.py', 'scripts/test_second_opinion_usage.py'),
    (SKILLS, '_core/ship/SKILL.md', 'skills/_core/ship/SKILL.md'),
    (SKILLS, 'engineering/workflow-upgrade/SKILL.md', 'skills/workflow-upgrade/SKILL.md'),
    (SHARED, 'tests/_paths.py', 'tests/_paths.py'),
    (SHARED, 'tests/home_guard.py', 'tests/home_guard.py'),
    (SHARED, 'tests/support.py', 'tests/support.py'),
    (SHARED, 'tests/fixtures/claude-hooks.json', 'tests/fixtures/claude-hooks.json'),
    (SHARED, 'tests/test_claims_git.py', 'tests/test_claims_git.py'),
    (SHARED, 'tests/test_codex_effort_gate.py', 'tests/test_codex_effort_gate.py'),
    (SHARED, 'tests/test_guardrails.py', 'tests/test_guardrails.py'),
    (SHARED, 'tests/test_hook_safety.py', 'tests/test_hook_safety.py'),
    (SHARED, 'tests/test_hook_smoke.py', 'tests/test_hook_smoke.py'),
    (SHARED, 'tests/test_reviews.py', 'tests/test_reviews.py'),
    (SHARED, 'tests/test_secret_scan.py', 'tests/test_secret_scan.py'),
    (SHARED, 'tests/test_sync_codex_doc.py', 'tests/test_sync_codex_doc.py'),
    (SHARED, 'tests/test_syntax.py', 'tests/test_syntax.py'),
    (SHARED, 'tests/test_usage_cache.py', 'tests/test_usage_cache.py'),
    (BAKEOFF, 'bakeoff.py', 'bakeoff/bakeoff.py'),
    (BAKEOFF, 'review.py', 'bakeoff/review.py'),
    (BAKEOFF, 'quality.py', 'bakeoff/quality.py'),
]

HOME_DEFAULT = '~/clupai'
HOME_LINE = ("CLUPAI_HOME = os.path.expanduser(os.environ.get('CLUPAI_HOME') or (\n"
             "    '~/clupai' if os.path.isdir(os.path.expanduser('~/clupai'))\n"
             "    else os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))  # where this repo is installed")
HOOK_CMD = 'python3 "${CLUPAI_HOME:-$HOME/clupai}"/'

# Generic rewrites, applied after the private ones. By then every private base path reads $CLUPAI_HOME/...
# Each entry: dest glob-ish prefix ('' = every file), pattern (re), replacement.
CODE_REWRITES = [
    # python: a path under the base dir comes from the env var, not a home path
    ('.py', r"os\.path\.expanduser\('\$CLUPAI_HOME/([^']*)'\)", r"os.path.join(CLUPAI_HOME, '\1')"),
    ('.py', r"os\.path\.expanduser\('\$CLUPAI_HOME'\)", 'CLUPAI_HOME'),
    # sync-agents.py: the repo root is the shared folder; agent folders live under agents/, the rules under rules/
    ('scripts/sync-agents.py', r"^SHARED = os\.path\.dirname\(os\.path\.abspath\(__file__\)\)$",
     'SHARED = os.path.abspath(CLUPAI_HOME)   # the repo root holds rules/, hooks/, agents/, skills/, ui/'),
    ('scripts/sync-agents.py', r"^VAULT = .*$", 'VAULT = SHARED   # skills/_core lives in the same folder'),
    ('scripts/sync-agents.py', r"os\.path\.join\(SHARED, '(codex|opencode|dsh|kimi|grok|agy)'", r"os.path.join(SHARED, 'agents', '\1'"),
    ('scripts/sync-agents.py', r"os\.path\.join\(SHARED, 'AGENTS\.md'\)", "os.path.join(SHARED, 'agents', 'codex', 'AGENTS.md')"),
    ('scripts/sync-agents.py', r"os\.path\.join\(SHARED, 'CLAUDE\.md'\)", "os.path.join(SHARED, 'rules', 'CLAUDE.md')"),
    ('scripts/sync-agents.py', r"^SHARED_SKILLS = .*$",
     "SHARED_SKILLS = [s for s in os.environ.get('CLUPAI_SHARED_SKILLS', '').split(',') if s]"
     "  # extra skills from ~/.claude/skills"),
    ('scripts/sync-agents.py', r"^COMMANDS = .*$",
     "COMMANDS = [c for c in os.environ.get('CLUPAI_COMMANDS', '').split(',') if c]"
     "  # slash commands from ~/.claude/commands, e.g. review.md"),
    ('scripts/sync-agents.py', r"^REPO_ROOTS = .*$",
     "REPO_ROOTS = [os.path.expanduser(p) for p in os.environ.get('CLUPAI_REPOS', '~/projects').split(os.pathsep)]"),
    ('scripts/sync-agents.py', r'this vault folder', 'this shared folder ($CLUPAI_HOME)'),
    # two of the owner's core skills are not in this repo, so the public list leaves them out (install.sh has the same four)
    ('scripts/sync-agents.py', r"^(CORE_SKILLS = \[.*?)'media-gen', 'html-preview', ", r'\1'),
    # hook configs and the OpenCode plugin find the scripts through $CLUPAI_HOME, with a default
    ('hooks.json', r'python3 \$CLUPAI_HOME/', HOOK_CMD.replace('"', '\\"')),
    ('agents/', r'Its source is the vault: ', 'Its source is this repo: '),
    ('agents/', r'Source: vault `', 'Source: `'),
    ('agents/', r'Source: vault ', 'Source: '),
    ('agents/opencode/shared-agent-layer.js', r'const HOOK = "\$CLUPAI_HOME/hooks/agent_hook\.py";',
     'const HOOK = (process.env.CLUPAI_HOME || (process.env.HOME + "/clupai")) + "/hooks/agent_hook.py";'),
    # Codex delta: drop the owner's terminal notes
    ('agents/codex/DELTA.md', r'(?s)\n## Codex-only environment notes\n.*?(?=\n## )', ''),
    # tool-scoping: the change log lives wherever the user keeps notes
    ('skills/_core/tool-scoping/SKILL.md', r'`30-resources/skills/index\.md` in the vault', '`skills/CHANGES.md`'),
    # bake-off runner: optional node path and Claude config dir from the environment
    ('bakeoff/', r"^os\.environ\['PATH'\] = os\.path\.expanduser\('[^']*'\) \+ ':' \+ os\.environ\['PATH'\].*$",
     "if os.environ.get('BAKEOFF_NODE_BIN'):   # e.g. a pinned Node version's bin dir\n"
     "    os.environ['PATH'] = os.environ['BAKEOFF_NODE_BIN'] + ':' + os.environ['PATH']"),
    ('bakeoff/', r"'https://api\.moonshot\.ai/v1/[u]sers/me/balance'",
     "'/'.join(['https://api.moonshot.ai/v1', 'users', 'me', 'balance'])"),
    ('bakeoff/', r"os\.path\.expanduser\('~/\.claude-alt'\)",
     "os.path.expanduser(os.environ.get('BAKEOFF_CLAUDE_CONFIG_DIR', '~/.claude'))"),
]

CODE_REWRITES += [
    # plan names that describe one person's situation (more live in export.local.json)
    ('', r'SuperGrok Lite plan', 'Grok plan quota'),
    ('', r'SuperGrok plan pool', 'Grok plan quota'),
    ('', r'your SuperGrok plan', 'your Grok plan'),
    ('.md', r'\bno gain\b', 'no meaningful gain'),
    ('scripts/build_index.py', r'skills/_tools/build_index\.py', 'scripts/build_index.py'),
    ('.md', r'claude-shared/usage_report\.py', 'scripts/usage_report.py'),
    ('', r'the three Claude accounts', 'the Claude accounts'),
    ('hooks/reset.py', r' \(guardrail g25\)', ''),
    # private folder names and guardrail ids left in docstrings; the public layout is the repo root
    ('hooks/alerts.py', r'claude-shared/alerts\.json', '$CLUPAI_HOME/alerts.json'),
    ('hooks/alerts.py', r', guardrail g25\)', ')'),
    ('scripts/sync-agents.py', r'claude-shared/mods/', '$CLUPAI_HOME/mods/'),
    ('scripts/second_opinion.py', r'\(claude-shared, the skills/commands dirs\)', '($CLUPAI_HOME, the skills/commands dirs)'),
    ('scripts/second_opinion.py', r'that is the g65 bug', 'an over-broad allow'),
    ('scripts/second_opinion.py', r'which is the g65 bug', 'which is the worse failure'),
    ('scripts/second_opinion.py', r'\(that is the g65 class of bug\)', '(an over-broad allow)'),
    # memory_guard names a private wrapper command; point at the script itself
    ('hooks/memory_guard.py', r'claude-sessions close-idle', 'memory_guard.py close-idle'),
    ('skills/_core/token-economy/SKILL.md', r'full data in the vault bake-off note', 'full data in `docs/bake-off.md`'),
    ('bakeoff/bakeoff.py', r'^(    # Meta Muse Code CLI .*)$', r'\1 (owner-only lane)'),
    # tomllib is Python 3.11+; stock macOS python3 is 3.9, so the public copy imports it lazily (see PATCHES)
    ('scripts/second_opinion.py', r'^(import [^\n]*), tomllib$', r'\1'),
    # one projects root everywhere: the hook says ~/projects, so the script must not say ~/Documents/projects
    ('scripts/second_opinion.py', r"os\.path\.join\(HOME, 'Documents', 'projects', ", "os.path.join(HOME, 'projects', "),
    # multimodel.py: here the repo root holds scripts/, and the weekly audit goes to the state folder
    ('hooks/multimodel.py', r"^VAULT = .*\n", ''),
    ('hooks/multimodel.py', r"^REPORT = .*$",
     "REPORT = os.path.join(HOME, '.local', 'state', 'claude-multimodel', 'multimodel-audit.md')"),
    ('hooks/multimodel.py', r"^SECOND_OPINION = .*$", "SECOND_OPINION = os.path.join(SHARED, 'scripts', 'second_opinion.py')"),
    ('hooks/multimodel.py', r"^PROBE_DIR = .*$",
     "PROBE_DIR = os.path.expanduser(os.environ.get('CLUPAI_PROBE_DIR', '~/projects'))"
     "  # a folder whose policy lets every route run"),
    ('hooks/multimodel.py', r"scripts = os\.path\.join\(HOME, '[^']*token-economy/scripts'\)",
     "scripts = os.path.join(SHARED, 'scripts')"),
    ('hooks/multimodel.py', r"Note: 30-resources/multimodel-audit\.md", 'Note: {REPORT}'),
    ('hooks/chrome_profile.py', r'claude-shared/chrome-profiles\.json', '$CLUPAI_HOME/chrome-profiles.json'),
    ('hooks/worktree_cleanup.py', r'^CLAIMS = .*$',
     'CLAIMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "claims.py")'),
]

# Safety patches for the public copy of sync-agents.py. Each is an exact literal that must appear exactly `count`
# times after the rewrites above. If the source changed so a patch no longer applies, the export FAILS (exit 3).
SYNC = 'scripts/sync-agents.py'
PATCHES = [
    # tomllib is Python 3.11+; stock macOS python3 is 3.9, so load it lazily and skip the model read without it
    ('scripts/second_opinion.py', 1, "    try:\n        with open(os.path.join(HOME, '.codex', 'config.toml'), 'rb') as f:\n",
     "    try:\n        import tomllib                             # Python 3.11+\n"
     "        with open(os.path.join(HOME, '.codex', 'config.toml'), 'rb') as f:\n"),
    ('scripts/second_opinion.py', 1, "    except (OSError, ValueError):\n        return None\n",
     "    except (ImportError, OSError, ValueError):\n        return None\n"),
    # the read wall re-allows the layer itself: a '$CLUPAI_HOME' string would not expand, so use the variable
    ('scripts/second_opinion.py', 1,
     "    '$CLUPAI_HOME',  # hooks, rules, model-policy/guardrails/queues json\n"
     "    '$CLUPAI_HOME/skills/_core',                      # core skills the CLIs symlink in\n",
     "    CLUPAI_HOME,  # hooks, rules, model-policy/guardrails/queues json\n"
     "    os.path.join(CLUPAI_HOME, 'skills', '_core'),     # core skills the CLIs symlink in\n"),
    # usage_report.py: the report note lives in the repo root, not a vault three folders up
    ('scripts/usage_report.py', 1,
     "VAULT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', '..'))\n",
     "VAULT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))   # the repo root\n"),
    ('scripts/usage_report.py', 1, "NOTE = os.path.join(VAULT, '30-resources', 'claude-usage.md')\n",
     "NOTE = os.path.join(VAULT, 'claude-usage.md')\n"),
    ('scripts/usage_report.py', 1, 'What the three Claude Code accounts spent', 'What your Claude Code accounts spent'),
    # no stacks.json yet: start empty instead of crashing (`stacks.py add` creates it)
    ('hooks/stacks.py', 1, "def load_config():\n    with open(CONFIG) as f:\n        cfg = json.load(f)\n",
     "def load_config():\n    try:\n        with open(CONFIG) as f:\n            cfg = json.load(f)\n"
     "    except FileNotFoundError:\n        cfg = {'runtime': 'docker-desktop', 'stacks': {}}\n"),
    # the Obsidian graph maps are private to the vault; the public index builder skips them
    ('scripts/build_index.py', 1,
     "# Keep the Obsidian graph maps in step with the index.\n"
     "import subprocess, sys\n"
     "subprocess.run([sys.executable, os.path.join(LIB, '_tools', 'build_graph_maps.py')], check=False)\n", ''),
    # tomllib is Python 3.11+; older Pythons skip the parse check instead of crashing
    # (each literal carries the line after it: a bare 'import tomllib' also sits inside set_codex_doc_limit's own try)
    (SYNC, 1, '    import tomllib\n    from collections import Counter\n    try:\n        cfg = tomllib.loads(text)\n',
     '    try:\n'
     '        import tomllib                             # Python 3.11+\n'
     '    except ImportError:\n'
     '        tomllib = None                             # older Python: skip the parse check below\n'
     '    from collections import Counter\n'
     '    if tomllib is None:                            # older Python: a plain text check instead of a parse\n'
     "        return 'other' if 'agent_hook.py --agent grok' in text else 'none'\n"
     '    try:\n        cfg = tomllib.loads(text)\n'),
    (SYNC, 1, '    import tomllib\n    text = open(path).read()\n',
     '    try:\n'
     '        import tomllib                             # Python 3.11+\n'
     '    except ImportError:\n'
     '        tomllib = None                             # older Python: skip the parse check below\n'
     '    text = open(path).read()\n'),
    (SYNC, 1, '        cfg = tomllib.loads(new)\n',
     "        cfg = tomllib.loads(new) if tomllib else {'compat': {'claude': {'hooks': False}}}\n"),
    # project links only when asked (--repos), and only at a git repo's own top level
    (SYNC, 1,
     "    ap.add_argument('--repos', nargs='*', default=REPO_ROOTS, help='folders of repos to give an AGENTS.md link')\n",
     "    ap.add_argument('--repos', nargs='*', default=None,\n"
     "                    help='folders of repos to give an AGENTS.md link (none listed: $CLUPAI_REPOS, else ~/projects). '\n"
     "                         'Off unless given.')\n"
     "    ap.add_argument('--ui', action='store_true',\n"
     "                    help='also set the statusline and theme in Claude settings.json and Codex [tui] (off by default)')\n"),
    (SYNC, 1, "    if not a.only or a.only == 'projects':\n        install_project_rules(a.repos, a.check)\n",
     "    if a.repos is not None and (not a.only or a.only == 'projects'):\n"
     "        install_project_rules(a.repos or REPO_ROOTS, a.check)\n"),
    # (two patches, so the size warning that sits between the link and the ignore step stays as the source has it)
    (SYNC, 1,
     "                link(claude_md, agents_md, check)\n"
     "                size = os.path.getsize(claude_md)\n",
     "                top = git(repo, 'rev-parse', '--show-toplevel')\n"
     "                if not top:\n"
     "                    continue                       # an umbrella folder is in no repo: never link there\n"
     "                link(claude_md, agents_md, check)\n"
     "                size = os.path.getsize(claude_md)\n"),
    (SYNC, 1,
     "                # a folder inside a repo (app/docs) is ignored by its path from the repo's top; an umbrella\n"
     "                # folder is in no repo, so git finds no top and there is nothing to ignore\n"
     "                top = git(repo, 'rev-parse', '--show-toplevel')\n"
     "                if top:\n"
     "                    name = os.path.relpath(os.path.join(os.path.realpath(repo), 'AGENTS.md'), os.path.realpath(top))\n"
     "                    git_ignore_locally(top, name, check)\n",
     "                # a folder inside a repo is git-ignored by its path from the repo's top\n"
     "                name = os.path.relpath(os.path.join(os.path.realpath(repo), 'AGENTS.md'), os.path.realpath(top))\n"
     "                git_ignore_locally(top, name, check)\n"),
    # the drift check compares the owner's private layer with this repo; it has no meaning in the public copy
    (SYNC, 1, "    if not a.only:\n        check_public_drift()\n", ''),
    (SYNC, 1,
     "def check_public_drift():\n"
     "    export = os.path.join(HOME, 'projects/cstack/tools/export.py')\n"
     "    if not os.path.isfile(export):\n"
     "        return\n"
     "    try:\n"
     "        result = subprocess.run([sys.executable, export, '--drift'], capture_output=True,\n"
     "                                text=True, errors='replace', timeout=20)\n"
     "        lines = (result.stdout or result.stderr).splitlines()\n"
     "        if result.returncode in (1, 3) and lines:      # 1 = files behind, 3 = an export patch no longer applies\n"
     "            say('warn', lines[0])\n"
     "    except (OSError, subprocess.SubprocessError):\n"
     "        pass\n"
     "\n\n", ''),
    # hooks already merged by install.sh --settings carry a ${CLUPAI_HOME:-...} path; match on the hooks/<script> ending
    (SYNC, 1, "                if any(isinstance(h, dict) and h.get('command') == cmd\n",
     "                tail = lambda c: c[c.find('/hooks/') + 1:] if isinstance(c, str) and '/hooks/' in c else c\n"
     "                if any(isinstance(h, dict) and tail(h.get('command')) == tail(cmd)\n"),
    # UI changes are opt-in
    (SYNC, 1, "    if not a.only or a.only == 'ui':\n        install_ui(a.check)\n",
     "    if a.ui or a.only == 'ui':\n        install_ui(a.check)\n"),
    (SYNC, 1, '--check reports what is missing or stale and changes nothing.\n',
     '--check reports what is missing or stale and changes nothing.\n'
     '--ui opts in to the ui step (Claude settings.json statusLine and theme, Codex [tui]); off by default.\n'
     '--repos opts in to the projects step; without it no repo is touched.\n'
     'A folder holding a .sync-agents-skip file never gets an AGENTS.md link.\n'),
]


class PatchError(Exception):
    pass


# Secrets that must never ship, whatever the denylist says.
BUILTIN_DENY = [
    (r'sk-[A-Za-z0-9_-]{20,}', 'API key (sk-)'),
    (r'ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}', 'GitHub token'),
    (r'AIza[0-9A-Za-z_-]{30,}', 'Google API key'),
    (r'xox[abprs]-[A-Za-z0-9-]{10,}', 'Slack token'),
    (r'(?<![0-9a-fA-F])[0-9a-fA-F]{40,}(?![0-9a-fA-F])', 'long hex string'),
    (r'-----BEGIN [A-Z ]*PRIVATE KEY-----', 'private key'),
    (r'/[U]sers/[A-Za-z]', 'macOS home path'),   # [U] so this line never matches itself
    (r'/home/[a-z][a-z0-9_-]+/', 'Linux home path'),
    (r'[A-Za-z0-9._%+-]+@(?:g[m]ail|outlook|hotmail|icloud|yahoo)\.[a-z]{2,}', 'personal email'),
]


# A GitHub Action pinned to a commit is a public 40-character id, not a secret.
PINNED_ACTION = re.compile(r'(\buses:\s*[\w.-]+/[\w./-]+@)[0-9a-f]{40}\b')


def fail(msg):
    print(f'export: {msg}', file=sys.stderr)
    sys.exit(2)


def load_local():
    if not os.path.exists(LOCAL_CONFIG):
        fail(f'{os.path.relpath(LOCAL_CONFIG, REPO)} is missing. Copy tools/export.local.example.json and fill it in.')
    cfg = json.load(open(LOCAL_CONFIG))
    for key in (SHARED, SKILLS):
        if key not in cfg.get('sources', {}):
            fail(f'sources.{key} is not set in {os.path.relpath(LOCAL_CONFIG, REPO)}')
    return cfg


def apply(text, rules):
    """rules: [[from, to], ...]. A 'from' starting with 're:' is a regex (multiline), else a literal."""
    for frm, to in rules:
        if frm.startswith('re:'):
            text = re.sub(frm[3:], to, text, flags=re.M)   # add (?s) to the pattern to let . match newlines
        else:
            text = text.replace(frm, to)
    return text


def matches(dest, prefix):
    return prefix == '' or dest == prefix or dest.endswith('/' + prefix) \
        or (prefix.endswith('/') and dest.startswith(prefix)) \
        or (prefix.startswith('.') and dest.endswith(prefix))


def ensure_home_line(text):
    """A .py file that uses CLUPAI_HOME gets it defined right after its first import line."""
    if 'CLUPAI_HOME' not in re.sub(r'#.*|"""[\s\S]*?"""', '', text) or re.search(r'^CLUPAI_HOME = ', text, re.M):
        return text
    lines = text.split('\n')
    first = next((i for i, l in enumerate(lines) if re.match(r'(?:import|from) ', l)), None)
    if first is None:
        return text
    last = first
    while last + 1 < len(lines) and re.match(r'(?:import|from) ', lines[last + 1]):
        last += 1                                  # after the whole first block of imports
    return '\n'.join(lines[:last + 1] + [HOME_LINE] + lines[last + 1:])


def drop_hooks(text, needle):
    """JSON hook config: remove every hook whose command mentions needle, and any group left empty."""
    data = json.loads(text)
    for event, groups in list(data.get('hooks', {}).items()):
        kept = []
        for g in groups:
            g['hooks'] = [h for h in g.get('hooks', []) if needle not in json.dumps(h)]
            if g['hooks']:
                kept.append(g)
        if kept:
            data['hooks'][event] = kept
        else:
            del data['hooks'][event]
    return json.dumps(data, indent=2) + '\n'


def transform(dest, text, cfg):
    text = apply(text, cfg.get('rewrites', []))
    text = apply(text, cfg.get('file_rewrites', {}).get(dest, []))
    for prefix, pat, repl in CODE_REWRITES:
        if matches(dest, prefix):
            text, n = re.subn(pat, repl, text, flags=re.M)
            if n == 0 and prefix == dest:          # a rewrite aimed at one file must still apply
                raise PatchError(f'{dest}: rewrite {pat!r} no longer matches')
    for target, count, old, new in PATCHES:
        if target == dest:
            found = text.count(old)
            if found != count:
                raise PatchError(f'{dest}: patch expected {count} match(es), found {found}: {old[:70]!r}')
            text = text.replace(old, new)
    if dest.endswith('.py') and not dest.startswith('tests/'):   # tests name CLUPAI_HOME only as an env key they set
        text = ensure_home_line(text)
    if dest.endswith('hooks.json'):
        for needle in cfg.get('drop_hooks_matching', []):
            text = drop_hooks(text, needle)
    return text


def export(check):
    cfg = load_local()
    roots = {k: os.path.expanduser(v) for k, v in cfg['sources'].items()}
    old = set(open(MANIFEST).read().split()) if os.path.exists(MANIFEST) else set()
    written, changed = [], 0
    for root, src, dest in ALLOWLIST:
        if root not in roots:
            if os.path.exists(os.path.join(REPO, dest)):
                written.append(dest)               # an optional source left unset must not delete what is published
            print(f'skip     {dest} (sources.{root} not set)')
            continue
        path = os.path.join(roots[root], src)
        if not os.path.isfile(path):
            # name the source by its key: this output gets pasted, and the full path holds a home folder
            if os.path.exists(os.path.join(REPO, dest)):
                written.append(dest)               # a source that moved must not delete the copy already published
                print(f'kept     {dest} (source missing: {root}:{src})')
            else:
                print(f'missing  {root}:{src}')
            continue
        try:
            text = transform(dest, open(path, encoding='utf-8').read(), cfg)
        except PatchError as e:
            print(f'export: PATCH FAILED, stopping. {e}', file=sys.stderr)
            sys.exit(3)
        out = os.path.join(REPO, dest)
        written.append(dest)
        if os.path.exists(out) and open(out, encoding='utf-8').read() == text:
            continue
        changed += 1
        print(f'{"would" if check else "wrote"}    {dest}')
        if not check:
            os.makedirs(os.path.dirname(out), exist_ok=True)
            with open(out, 'w', encoding='utf-8') as f:
                f.write(text)
            if os.access(path, os.X_OK):
                os.chmod(out, 0o755)
    for stale in sorted(old - set(written)):
        changed += 1                               # a pending delete is drift too
        print(f'{"would remove" if check else "removed"}  {stale} (no longer in the allowlist)')
        if not check and os.path.exists(os.path.join(REPO, stale)):
            os.remove(os.path.join(REPO, stale))
    if not check:
        with open(MANIFEST, 'w') as f:
            f.write('\n'.join(sorted(written)) + '\n')
    print(f'{len(written)} files exported, {changed} changed')
    return changed


def load_denylist():
    rules = [(re.compile(p), why) for p, why in BUILTIN_DENY]
    if not os.path.exists(DENYLIST):
        print('scan: tools/denylist.local.txt is missing, so only built-in secret patterns are checked', file=sys.stderr)
        return rules, False
    for line in open(DENYLIST, encoding='utf-8'):
        line = line.rstrip('\n')
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        if line.startswith('re:'):
            rules.append((re.compile(line[3:], re.I), 'denylist'))
        else:
            rules.append((re.compile(re.escape(line.strip()), re.I), 'denylist'))
    return rules, True


def published_files():
    """Every file git would publish: tracked plus untracked-but-not-ignored. Falls back to a plain walk."""
    try:
        out = subprocess.run(['git', '-C', REPO, 'ls-files', '--cached', '--others', '--exclude-standard', '-z'],
                             capture_output=True, text=True, check=True).stdout
        files = [f for f in out.split('\0') if f]
    except (OSError, subprocess.CalledProcessError):
        files = []
        for d, dirs, names in os.walk(REPO):
            dirs[:] = [x for x in dirs if x != '.git']
            files += [os.path.relpath(os.path.join(d, n), REPO) for n in names]
    return sorted(f for f in files if f not in LOCAL_FILES
                  and (os.path.isfile(os.path.join(REPO, f)) or os.path.islink(os.path.join(REPO, f))))


class GitError(Exception):
    pass


def git_out(*args, must=False):
    """stdout of one git command in this repo. must=True: a failure is an error, never an empty answer.
    Decoded by hand, so a lone carriage return stays inside its line instead of starting a new one."""
    try:
        # core.quotePath=false: a path with non-ASCII letters is printed as it is, not as octal escapes
        return subprocess.run(['git', '-C', REPO, '-c', 'core.quotePath=false', *args], capture_output=True,
                              check=True).stdout.decode('utf-8', 'replace')
    except (OSError, subprocess.CalledProcessError) as exc:
        if must:
            # only the subcommand and the exit code: git's own message can hold a private path
            raise GitError(f'git {args[0]} failed ({getattr(exc, "returncode", "not found")})') from None
        return ''


BINARY = 'binary'    # pending() marks a binary change with this instead of text
PUBLIC_REMOTE = 'origin'   # commits are checked until THIS remote has them; a private mirror does not count


def pending():
    """(where, text, kind) for what a push would publish beyond the files on disk: content staged in the index,
    and every commit the public remote does not have yet (author, message, added lines, paths). A file fixed on disk can still be
    wrong there. kind is True for a path, False for a line, BINARY for a binary file that was added or changed.
    Renames are shown as a new file and a merge against each parent, so neither hides what it adds.
    Raises GitError when git cannot answer."""
    def added(where, lines):
        path = ''
        for line in lines:
            if line.startswith('diff --git '):
                # an empty new file has no "+++" line, so the path is read from here; with --no-renames both
                # sides name the same path
                rest = line[11:]
                n = (len(rest) - 5) // 2
                path = rest[2:2 + n] if rest[2 + n:5 + n] == ' b/' and rest[5 + n:] == rest[2:2 + n] else rest
                yield f'{where} {path}', path, True
            elif line.startswith('+++ '):
                path = line[6:] if line[4:6] == 'b/' else line[4:]
                yield f'{where} {path}', path, True
            elif line.startswith('+'):
                yield f'{where} {path}', line[1:], False
            elif line.startswith('Binary files ') and not line.endswith(' and /dev/null differ'):
                yield f'{where} {path}', '', BINARY       # a hunk line never starts like this, so it is git's own
    diff = ('--no-color', '--no-ext-diff', '--no-textconv', '--no-renames', '-U0')
    unpushed = ('HEAD', '--not', f'--remotes={PUBLIC_REMOTE}')
    yield from added('staged', git_out('diff', '--cached', *diff, must=True).split('\n'))
    if not git_out('rev-parse', '-q', '--verify', 'HEAD'):
        return                                            # no commit yet: nothing beyond the index
    mark = 'commit-' + os.urandom(12).hex()               # starts each commit; file content cannot hold it by chance
    commit = ''
    for line in git_out('log', f'--format={mark} %h%n%an <%ae>%n%cn <%ce>%n%B', *unpushed, must=True).split('\n'):
        if line.startswith(mark):
            commit = 'commit' + line[len(mark):]
        else:
            yield f'{commit} (author or message)', line, False
    commit, patch = '', []
    for line in git_out('log', '-p', '-m', *diff, f'--format={mark} %h', *unpushed, must=True).split('\n') + [mark]:
        if line.startswith(mark):
            yield from added(commit, patch)
            commit, patch = 'commit' + line[len(mark):], []
        else:
            patch.append(line)


def scan():
    rules, full = load_denylist()
    hits = 0

    def shown(where):
        """A location that is safe to print: a path can hold a private term too, and scan output gets pasted."""
        for rx, _ in rules:
            where = rx.sub('[hidden]', where)
        return where
    try:
        if os.path.exists(os.path.join(REPO, '.git')):    # a plain copy has no index and no commits to check
            tracked = set(git_out('ls-files', '--cached', '-z', must=True).split('\0'))
            for rel in sorted(LOCAL_FILES & tracked):
                print(f'{rel}:0: private export input is tracked by git; run git rm --cached on it')
                hits += 1
            for where, line, kind in pending():
                if kind == BINARY:
                    print(f'{shown(where)}: binary file, not scanned; take it out of the commit or check it by hand')
                    hits += 1
                    continue
                if kind is True and line in LOCAL_FILES:
                    print(f'{shown(where)}: private export input is staged or committed; take it out of the commit')
                    hits += 1
                line = PINNED_ACTION.sub(r'\1<commit>', line)
                for rx, why in rules:
                    if rx.search(line):
                        print(f'{shown(where)}: {why} ({"pattern #" + str(rules.index((rx, why)))})')
                        hits += 1
    except GitError as exc:
        # a scan that could not look must not read as a clean one
        print(f'leak scan: {exc}; staged content and commits not pushed yet were NOT checked')
        hits += 1
    for rel in published_files():
        try:
            if os.path.islink(os.path.join(REPO, rel)):
                lines = [os.readlink(os.path.join(REPO, rel))]   # git publishes where a link points, not the file there
            else:
                lines = open(os.path.join(REPO, rel), encoding='utf-8').read().splitlines()
        except UnicodeDecodeError:
            print(f'{shown(rel)}: binary file, not scanned; remove it or check it by hand')
            hits += 1
            continue
        for rel_check in (rel,):   # the path itself can leak too
            for rx, why in rules:
                if rx.search(rel_check):
                    print(f'{shown(rel)}:0: {why}: the path itself matches ({"pattern #" + str(rules.index((rx, why)))})')
                    hits += 1
        for n, line in enumerate(lines, 1):
            line = PINNED_ACTION.sub(r'\1<commit>', line)
            for rx, why in rules:
                if rx.search(line):
                    # never echo the matched term itself: the scan output may be pasted somewhere public
                    print(f'{shown(rel)}:{n}: {why} ({"pattern #" + str(rules.index((rx, why)))})')
                    hits += 1
    print(f'leak scan: {hits} hit(s) in {len(published_files())} files'
          + ('' if full else ' (built-in patterns only)'))
    return 1 if hits else 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--check', action='store_true', help='show what would change, write nothing')
    ap.add_argument('--scan', action='store_true', help='only run the leak scan')
    ap.add_argument('--drift', action='store_true',
                    help='one line saying how many files are behind the live layer; exit 1 if any, no scan, writes nothing')
    a = ap.parse_args()
    if a.drift:
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):    # the per-file lines are noise here
            behind = export(True)
        print(f'cstack: {behind} file(s) behind the live layer' + ('; run python3 tools/export.py' if behind else ''))
        return 1 if behind else 0
    if not a.scan:
        export(a.check)
    return scan()


if __name__ == '__main__':
    sys.exit(main())
