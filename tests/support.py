import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import home_guard
from _paths import HOOKS, ROOT, SECOND, TESTS, require

FORBIDDEN = 'launchctl codex claude grok agy cursor-agent opencode dsh kimi'.split()
STUBS = 'afplay osascript terminal-notifier kitty kitten open say'.split() + FORBIDDEN


class Sandbox(unittest.TestCase):
    def setUp(self):
        # The system temp folder, never the source tree: a run must not leave files beside the tests,
        # and two runs at once must not see each other's scratch homes.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(os.path.realpath(temp.name))
        self.repo = self.home / 'repo'
        self.repo.mkdir()
        self.rules = self.home / 'guardrails.json'
        self.violation = self.home / 'violation'
        active = home_guard.install(ROOT, self.home, str(SECOND))
        self.addCleanup(active.clear)
        self.addCleanup(self.check_home)
        site = self.home / 'site'
        site.mkdir()
        shutil.copyfile(home_guard.__file__, site / 'sitecustomize.py')
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        # Vault hooks also look beside their source for live settings. Copy code only.
        self.hooks = self.home / 'hooks'
        self.hooks.mkdir()
        for source in HOOKS.glob('*.py'):
            shutil.copyfile(source, self.hooks / source.name)
        for name in STUBS:
            self.stub(name, 'echo "${0##*/}" >> "$HOME/stub.log"\nexit 0')
        self.env = dict(HOME=str(self.home), TMPDIR=str(self.home), PATH=str(self.bin) + os.pathsep + os.defpath,
                        PYTHONPATH=str(site), CLUPAI_HOME=str(self.home),
                        TEST_ROOT=str(ROOT), PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1',
                        GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0',
                        GIT_CEILING_DIRECTORIES=os.pathsep.join((str(self.home), str(TESTS))),
                        CLAIMS_RULES=str(self.rules),
                        CLAUDE_PID=str(os.getpid()), CLAUDE_CODE_SESSION_ID='mine')
        self.registry = self.home / '.claude/sessions'
        self.registry.mkdir(parents=True)
        mine = dict(sessionId='mine', pid=os.getpid(), name='Me', cwd=str(self.repo))
        (self.registry / f'{os.getpid()}.json').write_text(json.dumps(mine))
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@localhost')

    def stub(self, name, body):
        tool = self.bin / name
        tool.write_text('#!/bin/sh\n' + body + '\n')
        tool.chmod(0o755)

    def check_home(self):
        log = self.home / 'stub.log'
        if log.exists():
            self.assertFalse(set(log.read_text().splitlines()).intersection(FORBIDDEN), log.read_text())
        if self.violation.exists():
            self.fail(self.violation.read_text())

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.repo, env=self.env, check=True, capture_output=True,
                              text=True, timeout=20).stdout      # generous: a cold CI runner is slow

    def snapshot(self):
        """Create a HEAD in this test's private repo without running commit hooks."""
        self.git('add', '-A')
        tree = self.git('write-tree').strip()
        self.git('update-ref', 'HEAD', self.git('commit-tree', tree, '-m', 'fixture').strip())
        return tree

    def python(self, *args, payload=None, codes=(0,)):
        if isinstance(args[0], Path):
            require(args[0])
        data = payload if isinstance(payload, str) else json.dumps(payload)
        result = subprocess.run([sys.executable, *args], input=data, env=self.env, cwd=self.repo,
                                capture_output=True, text=True, timeout=20)
        self.assertNotIn('Traceback', result.stderr)
        self.assertNotIn('Error in sitecustomize', result.stderr)
        self.assertIn(result.returncode, codes, (result.stdout, result.stderr))
        return result

    def hook(self, script, *args, **kwargs):
        if script == 'codex_hook.py':
            require(self.hooks / 'agent_hook.py')
        if script == 'guardrails.py':
            require(self.hooks / 'claims.py')
        return self.python(self.hooks / script, *args, **kwargs)

    def load(self, path):
        # Keep paths isolated for the entire test, including functions that expand ~ at call time.
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        for patch in (mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(sys, 'dont_write_bytecode', True),
                      mock.patch.object(tempfile, 'tempdir', str(self.home))):
            patch.start()
            self.addCleanup(patch.stop)
        path = require(ROOT / path)
        spec = importlib.util.spec_from_file_location(path.stem, path)
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except ModuleNotFoundError as exc:
            if exc.name == 'tomllib':
                self.skipTest(f'{path.name} imports tomllib, unavailable before Python 3.11')
            raise
        return mod
