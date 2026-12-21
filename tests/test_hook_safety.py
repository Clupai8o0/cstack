from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
import time

from support import Sandbox


class HookSafety(Sandbox):
    def test_busy_locks_leave_state_alone(self):
        state = self.home / '.local/state'
        alerts = state / 'claude-alerts'
        recall = state / 'memory-recall'
        alerts.mkdir(parents=True)
        recall.mkdir()
        pending = alerts / 'pending-mine.json'
        pending.write_text('{}')
        transcript = self.home / '.claude-exec/projects/sample/mine.jsonl'
        transcript.parent.mkdir(parents=True)
        target = self.home / '.claude/projects/sample/memory'
        key = hashlib.sha1(str(target).encode()).hexdigest()[:12]
        cases = [
            (alerts / '.lock', 'alerts.py', 'clear', 'end'),
            (state / 'session-mirror.json.lock', 'session_mirror.py', 'sync'),
            (recall / f'share-{key}.lock', 'memory_recall.py', 'session-start'),
        ]
        payload = dict(session_id='mine', cwd=str(self.repo), transcript_path=str(transcript))
        with ExitStack() as stack:
            for lock, *_ in cases:
                fcntl.flock(stack.enter_context(lock.open('a')), fcntl.LOCK_EX)
            with ThreadPoolExecutor(max_workers=3) as pool:
                results = [pool.submit(self.hook, *args, payload=payload) for _, *args in cases]
                for result in results:
                    result.result()  # every subprocess has a 5 second timeout
            self.assertTrue(pending.exists())
            self.assertFalse((state / 'session-mirror.json').exists())
            self.assertFalse(target.exists())
        for _, *args in cases:
            self.hook(*args, payload=payload)
        self.assertFalse(pending.exists())
        self.assertTrue((state / 'session-mirror.json').exists())
        self.assertTrue(target.is_dir())

    def test_precompact_refreshes_one_marker(self):
        folder = self.repo / '.claude'
        handoff = folder / 'handoff.md'
        subdir = self.repo / 'src'
        subdir.mkdir()
        data = dict(session_id='mine', cwd=str(subdir), trigger='manual')
        self.hook('reset.py', 'precompact', payload=data)
        self.assertFalse(handoff.exists())
        data['trigger'] = 'auto'
        out = self.hook('reset.py', 'precompact', payload=data).stdout
        self.assertEqual(json.loads(out)['hookSpecificOutput']['hookEventName'], 'PreCompact')
        self.assertIn(b'precompact', handoff.read_bytes())
        handoff.write_bytes(b'# Notes\r\nKeep this')
        stale = time.time() - 3600
        os.utime(handoff, (stale, stale))
        self.hook('reset.py', 'precompact', payload=data)
        first = handoff.read_bytes()
        self.hook('reset.py', 'precompact', payload=data)
        second = handoff.read_bytes()
        self.assertTrue(second.startswith(b'# Notes\r\nKeep this\n'))
        self.assertNotEqual(first, second)
        self.assertEqual(second.count(b'<!-- precompact:'), 1)
        self.assertAlmostEqual(handoff.stat().st_mtime, stale, places=4)
        self.hook('reset.py', 'precompact', payload='{')
        handoff.unlink()
        target = self.home / 'shared-notes'
        target.write_text('unchanged')
        handoff.symlink_to(target)
        self.hook('reset.py', 'precompact', payload=data)
        self.assertEqual(target.read_text(), 'unchanged')
        # Outside a project nothing is created: a session in the home folder gets no ~/.claude/handoff.md.
        loose = self.home / 'not-a-project'
        loose.mkdir()
        self.assertEqual(self.hook('reset.py', 'precompact', payload=dict(data, cwd=str(loose))).stdout, '')
        self.assertFalse((loose / '.claude').exists())
