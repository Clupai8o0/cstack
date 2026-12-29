import json
import unittest

from support import Sandbox


class CodexEffortGate(Sandbox):
    def gate(self, meta, effort='medium', auto=True):
        rollout = self.home / 'rollout.jsonl'
        rollout.write_text('\n'.join(json.dumps(line) for line in (
            dict(type='session_meta', payload=meta),
            dict(type='turn_context', payload=dict(effort=effort)))) + '\n')
        if auto:
            self.env['MONOCODE_EFFORT_AUTO'] = '1'
        else:
            self.env.pop('MONOCODE_EFFORT_AUTO', None)
        payload = dict(session_id='codex-thread', cwd=str(self.repo), hook_event_name='UserPromptSubmit',
                       transcript_path=str(rollout), prompt='Plan the storage design for this service')
        return str(self.hook('agent_hook.py', '--agent', 'codex', 'prompt', payload=payload))

    def test_only_a_chat_the_app_drives_may_stop(self):
        stop = 'end your reply right after that line'
        chat = dict(originator='monocode', source='vscode')
        self.assertIn(stop, self.gate(chat))
        spawned = dict(chat, source=dict(subagent=dict(thread_spawn={})), thread_source='subagent')
        for name, meta, auto in (('exec', dict(originator='codex_exec', source='exec'), True),
                                 ('subagent', spawned, True), ('switch off', chat, False)):
            with self.subTest(name):
                out = self.gate(meta, auto=auto)
                self.assertIn('REQUIRED FIRST LINE', out)
                self.assertNotIn(stop, out)

    def test_a_watched_parent_does_not_make_the_run_watched(self):
        self.env['CLAUDE_CODE_SESSION_ATTENDED'] = '1'
        self.assertIn('never stop', self.gate(dict(originator='codex_exec', source='exec')))

    def test_ultra_is_the_top_level(self):
        self.assertIn('Session effort is max', self.gate(dict(originator='monocode'), effort='ultra'))


if __name__ == '__main__':
    unittest.main()
