import ast
import os
import pwd
import re
import sys

from _paths import HOOKS, ROOT, SECOND, TESTS
from support import Sandbox


class Syntax(Sandbox):
    def test_live_python(self):
        files = list(ROOT.rglob('*.py'))
        if SECOND.is_file() and SECOND not in files:
            files.append(SECOND)
        self.assertTrue(files)
        for path in files:
            with self.subTest(path=path):
                kwargs = {'feature_version': (3, 9)} if HOOKS in path.parents else {}
                ast.parse(path.read_text(), filename=str(path), **kwargs)

    def test_published_files(self):
        forbidden = re.compile(
            rb'sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|'
            rb'AIza[0-9A-Za-z_-]{30,}|xox[abprs]-[A-Za-z0-9-]{10,}|[a-fA-F0-9]{40,}|'
            rb'-----BEGIN [A-Z ]*PRIVATE KEY-----|/Users' rb'/[^/\s]+|/home' rb'/[^/\s]+/|'
            rb'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}')
        for path in TESTS.rglob('*'):
            if path.is_file() and '__pycache__' not in path.parts and self.home not in path.parents:
                with self.subTest(file=path.name):
                    self.assertIsNone(forbidden.search(path.read_bytes()), path.name)

    def test_real_home_guard(self):
        result = self.python('-c', 'import os,pwd; print(pwd.getpwuid(os.getuid()).pw_dir)')
        self.assertEqual(result.stdout.strip(), str(self.home))
        # Exercise the audit guard without actually attempting a write, even if the guard breaks.
        real = pwd.getpwuid(os.getuid()).pw_dir
        for flags in (os.O_CREAT, os.O_WRONLY, os.O_TRUNC):
            with self.assertRaises(PermissionError):
                sys.audit('open', os.path.join(real, '.codex', 'config.toml'), 'w', flags)
            self.assertTrue(self.violation.exists())
            self.violation.unlink()
