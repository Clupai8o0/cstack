import datetime
import fcntl
import json
import subprocess
from unittest import mock

from _paths import HOOKS, require
from support import Sandbox


class Reviews(Sandbox):
    def setUp(self):
        super().setUp()
        require(HOOKS / 'reviews.py')
        self.store = self.repo / '.git/claude-reviews.jsonl'
        self.path = self.repo / 'tracked file'

    def review(self, *args, **kwargs):
        return self.hook('reviews.py', *args, **kwargs).stdout.strip()

    def test_tree(self):
        self.path.write_text('start')
        (self.repo / '.gitignore').write_text('ignored\n')
        initial = self.review('tree')
        self.assertFalse((self.repo / '.git/index').exists())
        self.assertEqual(initial, self.snapshot())
        self.assertEqual(initial, self.review('tree'))
        (self.repo / 'ignored').write_text('ignore')
        self.assertEqual(initial, self.review('tree'))
        self.path.write_text('staged')
        self.git('add', self.path)
        self.path.write_text('unstaged')
        edited = self.review('tree')
        self.assertNotEqual(initial, edited)
        sub = self.repo / 'folder'
        sub.mkdir()
        (sub / 'new').write_text('content')
        status = self.git('status', '--porcelain=v1', '-z')
        index = self.repo / '.git/index'
        before = index.read_bytes()
        hook = self.repo / '.git/hooks/post-index-change'
        hook.parent.mkdir(exist_ok=True)
        hook.write_text('#!/bin/sh\ntouch "$HOME/index-changed"\n')
        hook.chmod(0o755)
        current = self.review('tree', '--cwd', sub)
        self.assertFalse((self.home / 'index-changed').exists())
        hook.unlink()
        self.assertNotEqual(edited, current)
        self.assertEqual(before, index.read_bytes())
        self.assertEqual(status, self.git('status', '--porcelain=v1', '-z'))
        self.assertEqual(self.git('show', ':' + self.path.name), 'staged')
        self.assertEqual(self.snapshot(), current)
        self.assertEqual(self.review('tree'), current)

    def test_record_status_and_list(self):
        self.assertEqual(self.review('status', codes=(1,)), 'not reviewed: no review recorded for this repo')
        self.path.write_text('content')
        tree = self.snapshot()
        self.review('record', '--route', 'codex:model', '--secs', '2.5', '--base', 'main')
        self.review('record', '--route', 'agy', '--tree', tree)
        self.review('record', '--route', 'agy')
        rows = json.loads(self.review('list', '--json'))
        self.assertEqual(json.loads(self.review('list', '--json', '-n', '2')), rows[-2:])
        self.assertEqual(len(self.review('list', '-n', '1').splitlines()), 1)
        first, _, last = rows
        self.assertEqual(set(first), {'time', 'top', 'branch', 'head', 'tree', 'base', 'route', 'secs', 'session'})
        self.assertIsNotNone(datetime.datetime.fromisoformat(first['time']).utcoffset())
        self.assertEqual((first['route'], first['session'], first['tree'], first['top'], first['secs'], first['base']),
                         ('codex:model', 'mine', tree, str(self.repo), 2.5, 'main'))
        self.assertEqual(first['head'], self.git('rev-parse', 'HEAD').strip())
        self.assertEqual(first['branch'], self.git('branch', '--show-current').strip())
        self.assertEqual(self.review('status'), f'reviewed: codex:model, agy ({last["time"]}, changes since main)')
        self.assertEqual(json.loads(self.review('status', '--json')),
                         dict(state='reviewed', tree=tree, routes=['codex:model', 'agy'], time=last['time'], changed=[],
                              base='main'))
        self.path.write_text('edited')
        self.assertEqual(self.review('status', codes=(1,)),
                         f'not reviewed: 1 file(s) changed since the agy review at {last["time"]}\n{self.path.name}')
        data = json.loads(self.review('status', '--json', codes=(1,)))
        self.assertEqual((data['state'], data['changed']), ('not_reviewed', [self.path.name]))
        for i in range(11):
            (self.repo / str(i)).touch()
        lines = self.review('status', codes=(1,)).splitlines()
        self.assertIn('12 file(s)', lines[0])
        self.assertEqual(len(lines), 11)
        self.path.write_text('content')
        self.review('record', '--tree', '1' * len(tree), '--route', 'lost')
        self.assertIn('is gone', self.review('status', codes=(1,)))

    def test_worktrees(self):
        self.path.write_text('original')
        self.snapshot()
        other = self.home / 'linked'
        self.git('worktree', 'add', '-q', '--detach', other)
        self.review('record', '--route', 'main')
        self.assertIn('reviewed: main', self.review('status', '--cwd', other))
        (other / self.path.name).write_text('different')
        self.review('record', '--route', 'linked', '--cwd', other)
        self.assertIn('reviewed: linked', self.review('status', '--cwd', other))
        self.assertIn('reviewed: main', self.review('status'))
        self.assertIn('uncommitted changes only)', self.review('status'))
        self.assertEqual(self.review('list', '--json'), self.review('list', '--json', '--cwd', other))
        # The newest stamp is the linked worktree's; an edit here is still compared with this worktree's own.
        self.path.write_text('edited here')
        self.assertIn('1 file(s) changed since the main review', self.review('status', codes=(1,)))

    def test_what_the_tree_covers(self):
        self.path.write_text('start')
        handoff = self.repo / '.claude/handoff.md'
        handoff.parent.mkdir()
        (handoff.parent / 'settings.json').write_text('{}')
        first = self.review('tree')
        handoff.write_text('written after the review')              # new and untracked
        self.assertEqual(self.review('tree'), first)
        self.snapshot()                                                # now tracked
        handoff.write_text('a later handoff')
        self.git('add', '-A')
        self.assertEqual(self.review('tree'), first)
        (handoff.parent / 'settings.json').write_text('{"changed": true}')
        second = self.review('tree')
        self.assertNotEqual(second, first)
        # Nothing is left behind in the git folder, and the real index keeps the staged handoff.
        self.assertEqual([p.name for p in (self.repo / '.git').iterdir() if p.name.startswith('tmp')], [])
        self.assertEqual(self.git('show', ':.claude/handoff.md'), 'a later handoff')
        # A file git was told to assume unchanged, or to skip, still counts once it is edited.
        self.snapshot()
        for flag in ('--assume-unchanged', '--skip-worktree'):
            before = self.review('tree')
            self.git('update-index', flag, self.path.name)
            self.path.write_text('edited under ' + flag)
            self.assertNotEqual(self.review('tree'), before, flag)
            self.assertIn(self.path.name, self.git('ls-files', '-v') if flag == '--assume-unchanged'
                          else self.git('ls-files', '-t'))
            self.git('update-index', flag.replace('--', '--no-'), self.path.name)

    def test_ignored_claude_folder(self):
        # Many repos git-ignore `.claude`; the handoff inside it must not make the stamp fail.
        self.path.write_text('start')
        (self.repo / '.gitignore').write_text('.claude\n')
        handoff = self.repo / '.claude/handoff.md'
        handoff.parent.mkdir()
        handoff.write_text('notes')
        first = self.review('tree')
        self.review('record', '--route', 'codex')
        handoff.write_text('later notes')
        self.assertEqual(self.review('tree'), first)
        self.assertIn('reviewed: codex', self.review('status'))
        self.path.write_text('edited')
        self.assertIn('not reviewed', self.review('status', codes=(1,)))

    def test_dirty_submodule_is_unknown(self):
        source = self.home / 'library'
        source.mkdir()
        # its own identity: the sandbox reads no global git config, and CI runners have no user to fall back on
        for args in (('init', '-q'), ('-c', 'user.name=Test', '-c', 'user.email=test@localhost',
                                      'commit', '-q', '--allow-empty', '-m', 'start')):
            subprocess.run(['git', *args], cwd=source, env=self.env, check=True, capture_output=True, timeout=5)
        self.path.write_text('start')
        self.git('-c', 'protocol.file.allow=always', 'submodule', 'add', '-q', str(source), 'lib')
        self.snapshot()
        self.review('record', '--route', 'first')
        self.assertIn('reviewed: first', self.review('status'))
        (self.repo / 'lib/inside.txt').write_text('an edit the tree id cannot see')
        self.assertIn('unknown: submodule lib has uncommitted changes', self.review('status', codes=(2,)))
        self.assertEqual(json.loads(self.review('status', '--json', codes=(2,)))['state'], 'unknown')

    def test_closeout(self):
        def closeout():
            return self.hook('claims.py', 'closeout').stdout.splitlines()
        clean = closeout()
        self.assertEqual(clean, ['clear: this session holds no claims, notes or queue places'])
        self.path.write_text('new')
        self.assertEqual(closeout(), ['review: not reviewed: no review recorded for this repo', *clean])
        self.review('record', '--route', 'first')
        self.snapshot()
        self.assertEqual(closeout(), ['review: ' + self.review('status'), *clean])
        self.path.write_text('edited')
        self.assertEqual(closeout(), ['review: ' + self.review('status', codes=(1,)).splitlines()[0], *clean])
        self.hook('claims.py', 'note', 'work')
        result = self.hook('claims.py', 'closeout', codes=(1,))
        self.assertIn('still held by this session', result.stdout)
        self.assertEqual(result.stdout.count('review: '), 1)
        # A damaged line is skipped, it does not hide the stamps around it or break closeout.
        good = self.store.read_text()
        self.store.write_text('{bad\n' + good + '[1]\n{"tree": 5}\n')
        self.assertEqual(self.hook('claims.py', 'closeout', codes=(1,)).stdout.count('review: not reviewed: 1 file'), 1)
        self.store.write_text('{bad')
        self.assertIn('review: not reviewed: no review recorded', self.hook('claims.py', 'closeout', codes=(1,)).stdout)

    def test_limits(self):
        for name in ('one', 'two'):
            with (self.repo / name).open('wb') as f:
                f.truncate(51 * 1024**2)
        message = 'unknown: untracked files too large to stamp (102 MB)'
        self.assertEqual(self.review('status', codes=(2,)), message)
        result = self.hook('reviews.py', 'record', '--route', 'skip', codes=(2,))
        self.assertEqual(result.stderr.strip(), message)
        self.assertFalse(self.store.exists())
        self.assertTrue(self.review('status', '--cwd', self.home, codes=(2,)).startswith('unknown:'))
        self.assertEqual(json.loads(self.review('status', '--json', codes=(2,)))['state'], 'unknown')

    def test_timeout(self):
        reviews = self.load(HOOKS / 'reviews.py')
        for args, limit in [(('add', '-A'), 20), (('write-tree',), 5)]:
            with mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('git', limit)) as run:
                with self.assertRaisesRegex(RuntimeError, 'timed out'):
                    reviews.git(self.repo, *args)
                self.assertEqual(run.call_args.kwargs['timeout'], limit)

    def test_lock_and_retention(self):
        tree = self.review('tree')
        self.store.write_text(''.join(json.dumps({'i': i}) + '\n' for i in range(2000)))
        with self.store.open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = self.hook('reviews.py', 'record', '--tree', tree, '--route', 'busy', codes=(2,))
            self.assertIn('skipped write', result.stderr)
            self.assertEqual(len(self.store.read_text().splitlines()), 2000)
        self.review('record', '--tree', tree, '--route', 'free')
        rows = self.store.read_text().splitlines()
        self.assertEqual(len(rows), 1000)
        self.assertEqual(json.loads(rows[0])['i'], 1001)
        self.assertEqual(json.loads(rows[-1])['route'], 'free')
