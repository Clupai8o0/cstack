#!/usr/bin/env python3
"""PreToolUse hook for Agent|Workflow: warn when a subagent or workflow agent asks for high effort (or none at all)
on work that is not a review or text a person reads, and fixes the call: the tool input is rewritten through PreToolUse
updatedInput, and Claude is told what changed. AGENT_EFFORT_GUARD=warn makes it warn only.

The token-economy skill says subagents run at low effort by default and high only for reviews, judging and prose.
In the week to 1 Nov 2026, 158 of 233 workflow agent setups passed effort 'high' and subagents at high cost
$1,321 against $123 at low (vault note 30-resources/token-savings-2026-11.md). This hook never blocks: it tells
Claude why, so the next call (or a relaunch) uses low. Any failure lets the call through silently.

Fixes (1 Nov 2026, owner: MonoCode sessions first, then "the same fixes in every session"):
  Agent     no effort -> low (high for a review or prose job); high on other work -> low, unless the model is fable
            (the skill keeps Fable for the hardest coding); coding whose brief names a test run and no model -> sonnet
  Workflow  every flagged high effort -> low; agent() calls with no effort are only warned about. Known limits: options
            in extra parentheses (agent(p, ({...}))) are not seen, and a regex literal right after an if (...) is
            read as code.

  agent_effort.py pretool    reads the hook JSON on stdin, prints a PreToolUse additionalContext warning or nothing
"""
import json, os, re, sys
CLUPAI_HOME = os.path.expanduser(os.environ.get('CLUPAI_HOME') or (
    '~/clupai' if os.path.isdir(os.path.expanduser('~/clupai'))
    else os.path.dirname(os.path.dirname(os.path.realpath(__file__)))))  # where this repo is installed

HIGH = ('high', 'xhigh', 'max')
# Words in an agent's description, label or opts name that mark work the skill keeps at high effort. Each starts at
# a word boundary so "preview" or "coverage" in a build label does not count.
JUSTIFIED = re.compile(r'\b(?:review|verif|judg|critic|critiq|skeptic|audit|final\b|prose|draft|write-?up|report|summar|'
                       r'essay|mentor|proposal|readme|letter|email|copy\b|docs?\b|cover\b|update for)', re.I)
EFFORT = re.compile(r'''\beffort\s*:\s*['"](\w+)['"]''')
AGENT_CALL = re.compile(r'(?<![\w.$])agent\s*\(')
OWNER = re.compile(r'(?:const|let|var|function)\s+(\w+)')
# Only short naming fields count, not briefs or schema names (a 'brief' or 'schema: REPORT' says nothing of the job).
NAME_FIELD = re.compile(r'''\b(?:label|phase|key|name|role|kind)\s*:\s*[`'"]([^`'"\n]{1,60})''')
SKILL = '$CLUPAI_HOME/skills/_core/token-economy/SKILL.md'
# Coding a test decides goes to Sonnet 5.5 low (skill rule 1b): a coding verb in the description and a test run in the brief.
CODING = re.compile(r'\b(?:implement|fix|build|add|port|refactor|wire|patch|migrat|code\b|write (?:the )?(?:code|tests?))', re.I)
TEST_RUN = re.compile(r'\b(?:npm (?:run )?test|pnpm test|yarn test|vitest|jest|pytest|cargo test|go test|tsc\b|'
                      r'unittest|make test|run the tests?|tests? (?:must |should )?pass)', re.I)
# Agent types without their own model or effort in a definition; others keep what their definition sets.
PLAIN_TYPES = ('', 'general-purpose', 'claude', 'explore')


def auto_fix():
    """On in every session since 1 Nov 2026 (owner). AGENT_EFFORT_GUARD=warn turns it back to warnings only."""
    return os.environ.get('AGENT_EFFORT_GUARD', '').lower() != 'warn'


def warn(text, updated=None):
    out = {'hookEventName': 'PreToolUse', 'additionalContext': text}
    if updated is not None:
        out['updatedInput'] = updated
    print(json.dumps({'hookSpecificOutput': out}))
    return 0


def fix_agent(inp):
    """The call with its effort (and, for coding a test decides, model) set as the skill says."""
    out, done = dict(inp), []
    effort = str(inp.get('effort') or '').lower()
    model = str(inp.get('model') or '').lower()
    kind = str(inp.get('subagent_type') or '').lower()
    desc = str(inp.get('description') or '')
    justified = JUSTIFIED.search(f"{desc} {kind}")
    if not effort and kind in PLAIN_TYPES:
        out['effort'] = 'high' if justified else 'low'
        done.append(f"effort {out['effort']} (none was passed)")
    elif effort in HIGH and not justified and model != 'fable':
        out['effort'] = 'low'
        done.append(f"effort {effort} -> low (not a review or prose job)")
    if (not model and not justified and kind in PLAIN_TYPES and out.get('effort') == 'low'
            and CODING.search(desc) and TEST_RUN.search(str(inp.get('prompt') or ''))):
        out['model'] = 'sonnet'
        done.append('model sonnet (coding a test checks)')
    if not done:
        return 0
    return warn(f"Effort guard: Agent '{desc}' was changed before it ran: {'; '.join(done)}. Low for work, "
                f"high for reviews and text a person reads; for a genuinely hard coding job pass model fable to keep "
                f"high ({SKILL}).", out)


def check_agent(inp):
    if inp.get('subagent_type') == 'fork':
        return 0                                   # forks run on the session's own model and effort by design
    if auto_fix():
        return fix_agent(inp)
    effort = str(inp.get('effort') or '').lower()
    label = f"{inp.get('description') or ''} {inp.get('subagent_type') or ''}"
    if not effort:
        return warn(f"Effort guard: this Agent call passed no effort, so it inherits the session effort. Pass "
                    f"model and effort on every Agent call: low for normal work, high only for reviews and text a "
                    f"person reads ({SKILL}).")
    if effort in HIGH and not JUSTIFIED.search(label):
        return warn(f"Effort guard: Agent '{inp.get('description') or ''}' runs at {effort} effort, but it does not "
                    f"look like a review or prose job. Opus 5.5 low did the same coding for half the cost of high; "
                    f"Sonnet 5.5 low for coding a test decides. Use low next time unless this really is a review or "
                    f"text a person reads ({SKILL}).")
    return 0


def workflow_script(inp):
    path = inp.get('scriptPath')                   # the Workflow tool runs scriptPath over script when both are given
    if isinstance(path, str) and path:
        if not os.path.isfile(os.path.expanduser(path)):
            return ''
        with open(os.path.expanduser(path), encoding='utf-8', errors='replace') as fh:
            return fh.read()
    script = inp.get('script')
    if isinstance(script, str) and script:
        return script
    return ''                                      # a saved workflow by name: nothing to read here


REGEX_BEFORE = set('(,=:[!&|?{;+-*%<>~^')        # not ')' or '}': a value can end there, so '/' divides


def regex_can_start(s, mask, i):
    """A '/' starts a regex literal, not a division, when the code before it is an operator, an opening bracket,
    the start, or a keyword such as return."""
    j = i - 1
    while j >= 0 and s[j] in ' \t\r\n':
        j -= 1
    if j < 0:
        return True
    if s[j] in REGEX_BEFORE and mask[j]:
        return s[j - 1:j + 1] not in ('++', '--')   # n++ / 2 divides
    word = re.search(r'(?:return|typeof|case|do|else|in|of|void|yield|await)$', s[max(0, j - 7):j + 1])
    return bool(word) and (j - len(word.group(0)) < 0 or not re.match(r'[\w$.]', s[j - len(word.group(0))]))


def regex_end(s, i):
    """Index just past the regex literal starting at s[i] == '/', including its flags."""
    j, in_class = i + 1, False
    while j < len(s) and s[j] != '\n':
        c = s[j]
        if c == '\\':
            j += 2
            continue
        if c == '[':
            in_class = True
        elif c == ']':
            in_class = False
        elif c == '/' and not in_class:
            j += 1
            while j < len(s) and (s[j].isalnum() or s[j] in '_$'):
                j += 1
            return j
        j += 1
    return j


def code_mask(s):
    """1 for each character of plain code, 0 inside strings, template literals (with their ${...} parts) and
    comments, so braces, effort settings and agent( calls written inside a prompt are not read as code."""
    mask = bytearray(len(s))
    stack = ['code']                               # 'code', "'", '"', '`', '//', '/*', or ['expr', brace depth]
    i, n = 0, len(s)
    while i < n:
        c, top = s[i], stack[-1]
        nxt = s[i + 1] if i + 1 < n else ''
        if top == 'code' or isinstance(top, list):
            if c == '/' and nxt and nxt in '/*':
                stack.append('/' + nxt)
                i += 2
                continue
            if c == '/' and regex_can_start(s, mask, i):
                i = regex_end(s, i)                # a regex literal: its text is not code
                continue
            if c in '\'"`':
                stack.append(c)
            elif isinstance(top, list) and c == '{':
                top[1] += 1
            elif isinstance(top, list) and c == '}':
                if top[1] == 0:
                    stack.pop()
                else:
                    top[1] -= 1
            elif top == 'code':
                mask[i] = 1
        elif top == '//':
            if c == '\n':
                stack.pop()
        elif top == '/*':
            if c == '*' and nxt == '/':
                stack.pop()
                i += 1
        elif c == '\\':
            i += 1                                 # an escaped character inside a string
        elif c == top:
            stack.pop()
        elif top == '`' and c == '$' and nxt == '{':
            stack.append(['expr', 0])
            i += 1
        elif top != '`' and c == '\n':
            stack.pop()                            # an unclosed '...' or "..." string ends at the line
        i += 1
    return mask


def enclosing(script, mask, pos, opener, closer, reach=200_000):
    """Start and end of the innermost opener...closer pair around pos, counting only code characters."""
    depth, start = 0, None
    for i in range(pos - 1, max(-1, pos - reach), -1):
        if not mask[i]:
            continue
        if script[i] == closer:
            depth += 1
        elif script[i] == opener:
            if depth == 0:
                start = i
                break
            depth -= 1
    if start is None:
        return None
    depth = 0
    for i in range(start + 1, min(len(script), start + reach)):
        if not mask[i]:
            continue
        if script[i] == opener:
            depth += 1
        elif script[i] == closer:
            if depth == 0:
                return start, i + 1
            depth -= 1
    return None


# The name an options object is assigned to, right before its brace: const WORK = {, opts = () => ({, possibly on
# the line above.
ASSIGNED = re.compile(r'(?:const|let|var)\s+(\w+)\s*=\s*(?:\([^()]*\)\s*=>\s*\(?\s*)?$')


def code_names(script, mask, start, end):
    """Naming-field values whose key is code, not text inside a prompt or a comment."""
    return [m.group(1) for m in NAME_FIELD.finditer(script, start, end) if mask[m.start()]]


def options_window(script, mask, pos):
    """The span of the options object holding an effort setting, the name it is assigned to (JUDGE, REVIEW, opts),
    and its naming fields (label, phase, key). Prompt text and schema names stay out: 'report' appears in briefs."""
    span = enclosing(script, mask, pos, '{', '}')
    if not span:
        return None, '', ''
    start, end = span
    before = ''.join(ch for ch, k in zip(script[max(0, start - 300):start], mask[max(0, start - 300):start]) if k)
    owner = ASSIGNED.search(before) or OWNER.search(script[script.rfind('\n', 0, start) + 1:start])
    owner = owner.group(1) if owner else ''
    return span, owner, ' '.join(([owner] if owner else []) + code_names(script, mask, start, end))


def passed_names(args):
    """Names an agent() call takes its options from: a top-level argument (WORK, opts()) or a spread (...opts).
    A name nested in another call, such as JSON.stringify(DATA) in the prompt, is data, not options."""
    top, depth = [], 0
    for ch in args[1:-1]:
        if ch in '([{':
            depth += 1
        elif ch in ')]}':
            depth -= 1
        top.append(ch if depth == 0 and ch not in ')]}' else ' ')
    names = set(re.findall(r'(?<![\w$.])([A-Za-z_$][\w$]*)', ''.join(top)))
    # Spreads count only straight inside an options object passed to the call: agent(p, {...opts}), not
    # agent(JSON.stringify({...DATA}), ...).
    stack = []
    for m in re.finditer(r'[()\[\]{}]|\.\.\.\s*([A-Za-z_$][\w$]*)', args[1:-1]):
        tok = m.group(0)
        if m.group(1):
            if stack == ['{']:
                names.add(m.group(1))
        elif tok in '([{':
            stack.append(tok)
        elif stack:
            stack.pop()
    return names


def check_workflow(inp):
    script = workflow_script(inp)
    mask = code_mask(script)
    calls = [m for m in AGENT_CALL.finditer(script) if mask[m.start()]]
    if not calls:
        return 0
    efforts = [m for m in EFFORT.finditer(script) if mask[m.start()]]
    # Each agent() call: its span and the code-only text of its arguments (names, option fields, spreads).
    uses = []
    for m in calls:
        span = enclosing(script, mask, m.end(), '(', ')')
        args = ''.join(ch for ch, k in zip(script[span[0]:span[1]], mask[span[0]:span[1]]) if k) if span else ''
        uses.append((m, span, args, set(re.findall(r'[A-Za-z_$][\w$]*', args)), passed_names(args)))
    pinned, flagged, spans, unpinned = set(), [], [], []
    for m in efforts:
        obj, owner, window = options_window(script, mask, m.start())
        if owner:
            pinned.add(owner)                      # const WORK = {...effort...} or opts = () => ({...effort...})
        if m.group(1).lower() not in HIGH or not obj:
            continue
        # Only agent options count: an object passed straight to an agent() call, or one an agent() call names.
        paren = enclosing(script, mask, obj[0], '(', ')')
        users = [u for u in uses if (u[1] and paren and paren[0] == u[1][0]) or (owner and owner in u[4])]
        if not users:
            continue
        # A call site that names the stage a review (agent({...opts, label: 'review'})) keeps the shared options high.
        names = ' '.join(n for u in users if u[1] for n in code_names(script, mask, u[1][0], u[1][1]))
        if not JUSTIFIED.search(f"{window} {names}"):
            flagged.append(f"line {script.count(chr(10), 0, m.start()) + 1} ({m.group(1)})")
            spans.append(m.span(1))
    for m, span, args, idents, _ in uses:
        if 'effort' in args or pinned & idents:
            continue
        unpinned.append(f"line {script.count(chr(10), 0, m.start()) + 1}")
    updated = None
    if flagged and auto_fix():
        fixed = script
        for a, b in reversed(spans):
            fixed = fixed[:a] + 'low' + fixed[b:]
        updated = {k: v for k, v in inp.items() if k != 'scriptPath'}
        updated['script'] = fixed                  # the inline script runs; scriptPath would take precedence
    notes = []
    if updated is not None:
        notes.append(f"the hook set these stages from high to low effort before the run, since they do not look like "
                     f"review or prose: {', '.join(flagged[:6])}. Name a stage with review, verify, judge or a prose "
                     f"word (label, phase or const name) to keep it at high")
    elif flagged:
        notes.append(f"it sets high effort on stages that do not look like review or prose: {', '.join(flagged[:6])}. "
                     f"Subagents at high cost about 2x low for the same coding result. Use low for work stages (or "
                     f"Sonnet 5.5 low where a test decides) and keep high for review and writing stages; for a long "
                     f"run, consider stopping and relaunching at low")
    if unpinned:
        notes.append(f"agent() calls with no effort, which inherit the session effort: {', '.join(unpinned[:6])}. "
                     f"Pin model and effort per stage")
    if notes:
        return warn(f"Effort guard: in this workflow, {'; and '.join(notes)} ({SKILL}).", updated)
    return 0


def pretool():
    data = json.load(sys.stdin)
    if not isinstance(data, dict):
        return 0
    inp = data.get('tool_input') if isinstance(data.get('tool_input'), dict) else {}
    tool = data.get('tool_name', '')
    if tool == 'Agent':
        return check_agent(inp)
    if tool == 'Workflow':
        return check_workflow(inp)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(pretool() if sys.argv[1:2] == ['pretool'] else 0)
    except Exception:
        sys.exit(0)
