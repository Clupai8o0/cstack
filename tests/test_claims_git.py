import json
import os
import shutil
import subprocess
import time
from unittest import mock

from _paths import HOOKS, require
from support import Sandbox


class ClaimsGit(Sandbox):
    def setUp(self):
        super().setUp()
        require(HOOKS / 'guardrails.py')
        record = dict(sessionId='other', pid=os.getpid(), name='Other editor', cwd=str(self.repo))
        (self.registry / 'other.json').write_text(json.dumps(record))
        self.store = self.repo / '.git/claude-claims.json'
        self.path = 'other file.txt'
        (self.repo / self.path).write_text('work in progress')
        self.claims()

    def claims(self, **changes):
        mine = dict(file='mine.txt', session='mine', at=time.time(), branch='', worktree=str(self.repo))
        other = dict(mine, session='other', file=self.path)
        other.update(changes)
        self.store.write_text(json.dumps({'claims': [mine, other]}))

    def bash(self, command, cwd=None):
        data = dict(session_id='mine', cwd=str(cwd or self.repo), tool_name='Bash', tool_input={'command': command})
        out = self.hook('claims.py', 'pretool', payload=data).stdout
        if out:
            decision = json.loads(out)['hookSpecificOutput']
            self.assertEqual(decision['permissionDecision'], 'deny')
            self.assertIn('STOP', decision['permissionDecisionReason'])
            self.assertIn('Other editor', decision['permissionDecisionReason'])
            self.reason = decision['permissionDecisionReason']
        return bool(out)

    def test_destructive_git(self):
        (self.repo / 'unrelated').touch()
        for cmd in ['git checkout -- .', 'git checkout "other file.txt"', 'git checkout HEAD -- .',
                    'git switch main', 'git stash', 'git stash push -u', 'git stash save msg', 'git clean -fd',
                    'git reset --hard HEAD', 'git reset -q --hard', 'true && git clean -f',
                    'git switch -c new', 'git switch -C main', 'git checkout -b new', 'git checkout -B main',
                    'git checkout main', 'git restore --staged .', 'git restore "other file.txt"',
                    'bash -c "git reset --hard"', 'env X=y timeout 3 sh -c "git reset --hard"',
                    # whole-tree discards that name no plain path
                    'git checkout -f', 'git checkout --force', "git checkout -- '*.txt'", "git checkout -- ':/'",
                    'git restore :/', "git restore 'other*'", 'git checkout -- $FILES',
                    'git checkout $(git rev-parse HEAD)', 'git checkout -- $(git ls-files -m)',
                    'git restore `git ls-files -m`', 'git restore --pathspec-from-file=paths.txt',
                    'git checkout --pathspec-from-file paths.txt', 'git checkout -qf',
                    'git restore unrelated $(git ls-files -m)', 'git checkout -- unrelated `cat paths`',
                    # a redirection is not a path, xargs feeds paths we cannot see, braces expand
                    'git checkout -qf HEAD 2>/dev/null', 'git checkout -f > /dev/null 2>&1',
                    'git diff --name-only -z | xargs -0 git restore --', 'git ls-files -m | xargs git checkout --',
                    'git ls-files -m | xargs git restore', 'git restore -- oth{er,ers}*', 'git restore -- {a,b}.txt',
                    'git restore -- "other file.txt">/dev/null', 'git restore -- "other file.txt" 2>&1 >log',
                    'printf x | xargs git stash push -- mine.txt', 'timeout 5 git checkout -f HEAD 2>/dev/null',
                    'nice git checkout -f >/dev/null 2>&1', 'bash -c "git checkout -f HEAD 2>/dev/null"',
                    'printf x | xargs git -C "R&D/.." restore --', 'printf x | bash -c "xargs git restore --"',
                    'cat <<EOF\ndon\'t\nEOF\ngit restore -- "other file.txt"',
                    'echo ok >`git restore -- "other file.txt"; echo log`',
                    'cat <<<"a>b" && git checkout -f', 'git checkout -f 2>$LOG',
                    'echo $(date) && timeout 5 git checkout -f HEAD 2>/dev/null',
                    'git restore -- "other file.txt"<<EOF\nx\nEOF',
                    # git's own options before the verb, and shell options before -c
                    'git -P stash', 'git --no-pager stash', 'git --git-dir=.git reset --hard',
                    'git --git-dir .git reset --hard', 'git -c core.pager=cat --no-pager clean -fd',
                    'bash -o pipefail -c "git reset --hard"', 'bash -O extglob -c "git reset --hard"',
                    'bash -eo pipefail -c "git stash"', 'git stash push -- "other file.txt"', 'git stash push --',
                    'MSG="wip test" git reset --hard', 'sudo -E git clean -fd']:
            with self.subTest(cmd=cmd):
                self.assertTrue(self.bash(cmd))
        for cmd in ['git status', 'git reset --soft HEAD', 'git reset', 'git reset --mixed',
                    'git checkout', 'git switch', 'git restore', 'git clean --dry-run', 'git clean -n',
                    'git clean -fdn', 'git checkout -- elsewhere', 'git checkout HEAD -- src',
                    'git checkout unrelated', 'git restore unrelated', 'git restore -s HEAD -- unrelated',
                    'git stash list', 'git stash show -p', 'git stash pop', 'git stash apply',
                    'git reset -- --hard', 'git diff', 'echo "git stash"', 'git cleanroom', 'git switcher',
                    'git --no-pager status', 'git -P stash list', 'git --git-dir=.git reset --soft HEAD',
                    'bash -o pipefail -c "git status"', 'echo $(date) && git checkout -- elsewhere',
                    'git stash push -- mine.txt', 'git checkout --help', 'git stash -h', 'git clean -h',
                    'git checkout -- elsewhere 2>/dev/null', 'git restore unrelated > /dev/null',
                    'git status | xargs echo; git checkout -- elsewhere', 'git restore -- ">other file.txt"',
                    'printf x | xargs git status --short && git checkout -- elsewhere']:
            with self.subTest(cmd=cmd):
                self.assertFalse(self.bash(cmd))

    def test_clean_claim_and_dirty_states(self):
        self.snapshot()
        (self.repo / 'mine.txt').touch()
        for cmd in ['git stash', 'git reset --hard', 'git clean -f', 'git checkout main', 'git switch main',
                    'git checkout -b new', 'git switch -c new', 'git checkout -- .', 'git restore .',
                    'bash -c "git reset --hard"']:
            self.assertFalse(self.bash(cmd), cmd)
        (self.repo / self.path).write_text('modified')
        self.git('branch', 'unrelated')
        (self.repo / 'unrelated').touch()
        self.assertTrue(self.bash('git checkout unrelated'))
        self.assertTrue(self.bash('git stash'))
        self.assertEqual(self.reason, 'STOP before git stash: Other editor has uncommitted edits in other file.txt '
                         'in this worktree. Ask them to commit or hand over first, or work in your own worktree.')
        self.git('add', self.path)
        self.assertTrue(self.bash('git reset --hard'))
        self.snapshot()
        (self.repo / self.path).unlink()
        self.assertTrue(self.bash('git restore .'))
        self.git('add', '-u')
        self.assertTrue(self.bash('git checkout HEAD -- "other file.txt"'))

    def test_ignored_claim(self):
        # `git status` leaves ignored files out, yet `git clean -x` and `git stash -a` take them
        (self.repo / '.gitignore').write_text('*.log\n')
        (self.repo / 'build.log').write_text('kept by the other session')
        self.claims(file='build.log')
        stops = ('git clean -fdx', 'git clean -fX', 'git clean -xf', 'git stash -a', 'git stash push --all',
                 "git clean -fdxe'*.tmp'", 'git stash push -am wip')
        passes = ('git clean -fd', 'git stash', 'git clean -fdxn', 'git reset --hard', 'git checkout -- .',
                  'git stash push -mbackup', 'git clean -fde extra')
        for cmd in stops:
            self.assertTrue(self.bash(cmd), cmd)
        for cmd in passes:
            self.assertFalse(self.bash(cmd), cmd)
        # a whole ignored folder comes back from git as one line, not one per file
        (self.repo / '.gitignore').write_text('out/\n')
        (self.repo / 'out').mkdir()
        (self.repo / 'out/build.log').write_text('kept by the other session')
        self.claims(file='out/build.log')
        for cmd in stops:
            self.assertTrue(self.bash(cmd), cmd)
        for cmd in passes:
            self.assertFalse(self.bash(cmd), cmd)

    def test_paths_and_cap(self):
        src = self.repo / 'src'
        src.mkdir()
        data = json.loads(self.store.read_text())
        for i in range(7):
            (src / str(i)).touch()
            data['claims'].append(dict(data['claims'][1], file=f'src/{i}'))
        self.store.write_text(json.dumps(data))
        for cmd in ('git restore --source HEAD src', 'git checkout HEAD -- src', 'git checkout src',
                    'git restore --staged -- src', 'git -C src restore .'):
            self.assertTrue(self.bash(cmd), cmd)
            self.assertIn('src/0, src/1, src/2, src/3, src/4 and 2 more', self.reason)
            self.assertNotIn(self.path, self.reason)
        self.assertTrue(self.bash('git restore -- src/0 src/6'))
        self.assertIn('src/0, src/6 in this worktree', self.reason)
        self.assertFalse(self.bash('git checkout -- sr'))
        self.assertFalse(self.bash('git restore -- src/other'))

    def test_git_errors_fail_open(self):
        real = shutil.which('git', path=self.env['PATH'])
        self.stub('git', 'case "$3" in status|diff) echo error >&2; exit 1;; esac\nexec "' + real + '" "$@"')
        self.assertFalse(self.bash('git stash'))
        result = self.hook('claims.py', 'guard-commit')
        self.assertEqual((result.stdout, result.stderr), ('', ''))
        claims = self.load(HOOKS / 'claims.py')
        with mock.patch.object(claims, 'repo_of', side_effect=RuntimeError), mock.patch('builtins.print') as out:
            self.assertEqual(claims.guard_commit(), 0)
            out.assert_not_called()
        with mock.patch.object(claims, 'other_claims', return_value=[(self.path, 'Other editor')]), \
                mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('git', 3)) as run:
            self.assertFalse(claims.at_risk((str(self.repo), self.store), 'mine'))
            self.assertEqual(run.call_args.kwargs['timeout'], 3)

    def test_command_directory(self):
        other = self.home / 'elsewhere'
        other.mkdir()
        self.assertFalse(self.bash('cd ../elsewhere && git clean -f'))
        self.assertFalse(self.bash('git -C ../elsewhere reset --hard'))
        self.assertTrue(self.bash('git -C ../repo switch main', other))
        self.assertTrue(self.bash('cd ../repo && git stash', other))
        # A forced checkout with no path resets the whole worktree, also when it is run from a folder inside it.
        sub = self.repo / 'sub'
        sub.mkdir()
        self.assertTrue(self.bash('git -C sub checkout -f'))
        self.assertTrue(self.bash('git checkout --force', sub))
        self.assertFalse(self.bash('git -C sub restore .'))

    def test_sandboxed_hook_keeps_claims_it_cannot_check(self):
        # Inside the sandbox the hook cannot list every registry, so a session it cannot find may still be alive.
        self.claims(session='unseen')
        self.assertFalse(self.bash('git stash'))
        self.env['AGENT_SANDBOXED'] = '1'
        data = dict(session_id='mine', cwd=str(self.repo), tool_name='Bash', tool_input={'command': 'git stash'})
        reason = json.loads(self.hook('claims.py', 'pretool', payload=data).stdout)['hookSpecificOutput']
        self.assertEqual(reason['permissionDecision'], 'deny')
        self.assertIn('another session has uncommitted edits', reason['permissionDecisionReason'])

    def test_deleted_path_and_claims_contract(self):
        self.git('add', '--', self.path)
        (self.repo / self.path).unlink()
        self.assertTrue(self.bash('git checkout "other file.txt"'))
        data = json.loads(self.hook('claims.py', 'list', '--json').stdout)
        self.assertEqual(set(data), {'top', 'here', 'claims', 'notes'})
        self.assertEqual({c['session'] for c in data['claims']}, {'mine', 'other'})
        self.assertEqual(set(data['claims'][0]), {'file', 'worktree', 'session', 'branch', 'at', 'name'})

    def test_no_other_live_claim(self):
        self.git('add', '--', self.path)
        for change in (dict(session='mine'), dict(worktree=str(self.home / 'other')),
                       dict(at=time.time() - 5 * 3600), dict(session='gone')):
            with self.subTest(change=change):
                self.claims(**change)
                self.assertFalse(self.bash('git stash'))
                self.hook('claims.py', 'guard-commit')
        self.store.write_text('{bad')
        self.assertFalse(self.bash('git clean -fd'))
        self.hook('claims.py', 'guard-commit')
        self.store.unlink()
        self.assertFalse(self.bash('git switch main'))

    def test_guard_commit_staged_only(self):
        before = self.store.read_bytes()
        self.hook('claims.py', 'guard-commit')
        (self.repo / 'mine.txt').write_text('ready')
        self.git('add', '--', 'mine.txt')
        self.hook('claims.py', 'guard-commit')
        self.git('add', '--', self.path)
        result = self.hook('claims.py', 'guard-commit', codes=(1,))
        self.assertIn(self.path, result.stdout)
        self.assertIn('Other editor', result.stdout)
        self.assertNotIn('mine.txt', result.stdout)
        self.assertEqual(before, self.store.read_bytes())
        (self.registry / 'other.json').unlink()
        self.hook('claims.py', 'guard-commit')

    def test_guard_commit_unusual_names(self):
        name = ' a\nb\tç '
        (self.repo / name).write_text('unfinished')
        self.claims(file=name)
        self.git('add', '--', name)
        self.hook('claims.py', 'guard-commit', codes=(1,))

    def test_unrelated_command_never_starts_git(self):
        tool = self.home / 'git'
        tool.write_text('#!/bin/sh\ntouch "$HOME/ran-git"\n')
        tool.chmod(0o755)
        self.env['PATH'] = str(self.home) + os.pathsep + os.defpath
        for cmd in ('echo hi', 'git status', 'git log --grep=stash', "echo 'git switch main'", 'git reset --soft',
                    'git stash list', 'git clean -n', 'git restore', 'git switch', 'git checkout'):
            self.assertFalse(self.bash(cmd))
        self.assertFalse((self.home / 'ran-git').exists())
