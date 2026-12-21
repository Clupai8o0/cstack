import json
from pathlib import Path
import re
import shlex
import sys
import time
import unittest

from _paths import CLAUDE, CODEX, HOOKS, require
from support import Sandbox


class HookSmoke(Sandbox):
    @unittest.skipUnless(sys.platform == 'darwin', 'macOS alerts, browser, terminal and memory pressure')
    def mac_hook(self, *args, **kwargs):
        return self.hook(*args, **kwargs)

    def test_wired_commands(self):
        path = self.repo / 'example.py'
        path.write_text('version = 1\n')
        transcript = self.home / '.claude/projects/sample/mine.jsonl'
        transcript.parent.mkdir(parents=True)
        transcript.touch()
        tools = {
            'Edit': dict(file_path=str(path), old_string='1', new_string='2'),
            'Write': dict(file_path=str(self.repo / 'new.py'), content='version = 2\n'),
            'Bash': dict(command='git status --short'),
            'exec_command': dict(cmd='git status --short', workdir=str(self.repo)),
            'Agent': dict(description='Check version', prompt='Read example.py', subagent_type='Explore'),
            'mcp__claude-in-chrome__tabs_context_mcp': dict(createIfEmpty=False),
        }
        seen = set()
        for config in (CODEX, CLAUDE):
            if not config.is_file():
                with self.subTest(config=config.name):
                    require(config)
                continue
            count = 0
            for event, groups in json.loads(config.read_text())['hooks'].items():
                for group in groups:
                    for hook in group['hooks']:
                        argv = [s.replace('{HOOKS}', str(HOOKS)).replace('{HOME}', str(self.home))
                                for s in shlex.split(hook['command'])]
                        if len(argv) < 2 or Path(argv[1]).parent.name != 'hooks':
                            continue
                        script = Path(argv[1]).name
                        count += 1
                        names = ['']
                        if event in ('PreToolUse', 'PostToolUse', 'PostToolUseFailure'):
                            names = [t for t in tools if re.fullmatch(group.get('matcher', '.*'), t)]
                            self.assertTrue(names, group)
                        for tool in names:
                            seen.update((event, tool))
                            with self.subTest(config=config.name, event=event, command=argv[1:], tool=tool):
                                require(HOOKS / script)
                                mac = script in ('alerts.py', 'chrome_profile.py', 'memory_guard.py', 'reset.py')
                                data = dict(session_id='mine', cwd=str(self.repo), hook_event_name=event,
                                            transcript_path=str(transcript), tool_name=tool,
                                            tool_input=tools.get(tool, {}), prompt='Check the example version',
                                            source='compact' if group.get('matcher') == 'clear|compact' else 'startup',
                                            last_assistant_message='The version check passed.', stop_hook_active=False,
                                            notification_type='permission_prompt', message='Allow this edit?',
                                            reason='prompt_input_exit', permission_mode='default')
                                if event == 'PostToolUseFailure':
                                    data['error'] = 'Operation failed'
                                if event == 'PostToolUse':
                                    data['tool_response'] = {'success': True}
                                start = time.monotonic()
                                run = self.mac_hook if mac else self.hook
                                result = run(script, *argv[2:], payload=data, codes=(0, 2))
                                self.assertLess(time.monotonic() - start, 5)
                                out = result.stdout.strip()
                                if out.startswith(('{', '[')):
                                    json.loads(out)
                                else:
                                    self.assertNotIn('\0', out)
                                    self.assertNotIn('Traceback', out)
            self.assertGreater(count, 0, config)
        if CLAUDE.is_file():
            self.assertTrue({'Edit', 'Write', 'Bash', 'UserPromptSubmit', 'SessionStart', 'Stop'} <= seen)
