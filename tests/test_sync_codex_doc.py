import json
import shutil
import subprocess
import sys
import unittest
from unittest import mock
try:
    import tomllib
except ImportError:
    tomllib = None

from _paths import CODEX, HOOKS, PUBLIC, ROOT, SYNC, require
from support import Sandbox

needs_toml = unittest.skipUnless(tomllib, 'Codex config editing requires tomllib (Python 3.11+)')


class CodexDoc(Sandbox):
    def setUp(self):
        super().setUp()
        self.shared = self.home / 'vault/30-resources/_meta/claude-shared'
        self.env['CLUPAI_HOME'] = str(self.shared)
        self.script = self.shared / SYNC.relative_to(ROOT)
        for source in (require(SYNC), require(CODEX), HOOKS / 'remote_control.py'):
            if source.is_file():
                dest = self.shared / source.relative_to(ROOT)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
        self.source = self.shared / ('rules/CLAUDE.md' if PUBLIC else 'CLAUDE.md')
        self.source.parent.mkdir(exist_ok=True)
        self.source.write_text('Rules')
        for agent in ('opencode', 'dsh', 'kimi'):
            (self.shared / CODEX.parent.parent.relative_to(ROOT) / agent).mkdir()
        self.configs = [self.home / home / 'config.toml' for home in ('.codex', '.codex-plus', '.codex-3')]
        for config in self.configs:
            config.parent.mkdir()

    def sync(self, *args):
        return self.python(self.script, '--only', 'codex', *args).stdout

    @needs_toml
    def test_all_homes_and_idempotence(self):
        existing = (b'# unrelated text\r\nmodel = "sample"\r\n  project_doc_max_bytes  =  32_768  # old\r\n'
                    b'\r\n[tui]\r\nproject_doc_max_bytes = 7\r\ntheme = "own"')
        nested = b'# project_doc_max_bytes = 16\n[other]\nproject_doc_max_bytes = 123\n'
        self.configs[0].write_bytes(existing)
        self.configs[0].chmod(0o600)
        self.configs[1].write_bytes(nested)
        self.assertIn('project_doc_max_bytes', self.sync('--check'))
        self.assertEqual(self.configs[0].read_bytes(), existing)
        self.assertEqual(self.configs[1].read_bytes(), nested)
        self.assertFalse(self.configs[2].exists())
        self.sync()
        self.assertEqual(self.configs[0].read_bytes(), existing.replace(b'32_768', b'131072'))
        self.assertEqual(self.configs[1].read_bytes(), b'project_doc_max_bytes = 131072\n' + nested)
        for path in self.configs:
            self.assertEqual(tomllib.loads(path.read_text())['project_doc_max_bytes'], 131072)
        # a config that was there is kept beside the new one; nothing half-written is left behind
        self.assertEqual((self.configs[0].parent / 'config.toml.bak-shared-agent-layer').read_bytes(), existing)
        self.assertFalse((self.configs[2].parent / 'config.toml.bak-shared-agent-layer').exists())
        self.assertEqual([p.name for home in self.configs for p in home.parent.glob('*.tmp-*')], [])
        # a private config stays private, and so does its backup
        for path in (self.configs[0], self.configs[0].parent / 'config.toml.bak-shared-agent-layer'):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        before = [(path.stat().st_mtime_ns, path.read_bytes()) for path in self.configs]
        self.assertNotIn('project_doc_max_bytes', self.sync())
        self.assertEqual(before, [(path.stat().st_mtime_ns, path.read_bytes()) for path in self.configs])

    def test_remote_control_waits_for_a_saved_choice(self):
        settings = self.home / '.claude/settings.json'
        settings.parent.mkdir(exist_ok=True)

        def synced(text):
            settings.write_text(text)
            self.python(self.script, '--only', 'ui')
            return json.loads(settings.read_text())
        # nobody chose a scope yet: the account's own setting is left exactly as it is
        self.assertIs(synced('{"remoteControlAtStartup": false}')['remoteControlAtStartup'], False)
        self.assertNotIn('remoteControlAtStartup', synced('{}'))
        for broken in ('{"scope": "all",', '{"scope": "everywhere"}', '["all"]'):
            # a file that is cut short or holds an unknown scope is no saved choice either
            (self.shared / 'remote-control.json').write_text(broken)
            self.assertIs(synced('{"remoteControlAtStartup": false}')['remoteControlAtStartup'], False, broken)
        (self.shared / 'remote-control.json').write_text(json.dumps({'scope': 'all', 'updatedAt': 1, 'by': 'test'}))
        self.assertIs(synced('{"remoteControlAtStartup": false}')['remoteControlAtStartup'], True)

    @needs_toml
    def test_quoted_key_and_multiline_string(self):
        original = b'message = """\nproject_doc_max_bytes = 8\n"""\n"project_doc_max_bytes"=2048 # keep'
        path = self.configs[0]
        path.write_bytes(original)
        self.sync()
        self.assertEqual(path.read_bytes(), original.replace(b'2048', b'131072'))

    @needs_toml
    def test_normal_sync_keeps_tui_and_other_bytes(self):
        original = b'# keep me\r\nmodel="example"\r\n[local]\r\nproject_doc_max_bytes = 123\r\n'
        self.configs[0].write_bytes(original)
        ui = ('--ui',) if PUBLIC else ()                # the public copy changes UI settings only when asked
        self.python(self.script, *ui)
        before = [path.read_bytes() for path in self.configs]
        self.assertIn(original, before[0])
        self.assertIn('status_line', tomllib.loads(before[0].decode())['tui'])
        for config in before:
            self.assertEqual(tomllib.loads(config.decode())['project_doc_max_bytes'], 131072)
        self.python(self.script, *ui)
        self.assertEqual(before, [path.read_bytes() for path in self.configs])

    def test_missing_tomllib(self):
        sync = self.load(self.script)
        with mock.patch.dict(sys.modules, tomllib=None):
            sync.set_codex_doc_limit(str(self.configs[0].parent), False)
        self.assertFalse(self.configs[0].exists())

    def test_project_size(self):
        self.source.write_text('a' * 150000)
        self.assertNotIn('warn', self.sync('--check'))
        path = self.repo / 'CLAUDE.md'
        path.write_bytes(b'a' * 118000)
        args = ('--only', 'projects', '--repos', self.home, self.home)
        self.assertNotIn('warn', self.python(self.script, *args, '--check').stdout)
        path.write_text('é' * 59001)
        for flags in [('--check',), (), ('--check',)]:
            out = self.python(self.script, *args, *flags).stdout
            self.assertEqual(out.count('warn'), 1)
            for item in [str(path), '118,002', '131,072']:
                self.assertIn(item, out)
        (self.repo / '.sync-agents-skip').touch()
        self.assertNotIn('warn', self.python(self.script, *args, '--check').stdout)

    def test_skill_and_effort(self):
        sync = self.load(self.script)
        self.assertIn('ship', sync.CORE_SKILLS)
        self.assertEqual(sync.CLAUDE_ENV['CLAUDE_CODE_SUBAGENT_EFFORT'], 'low')
        self.assertEqual(sync.CLAUDE_ENV['CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS'], '20')

    def test_public_drift(self):
        if PUBLIC:
            self.skipTest('the public copy has no private layer to compare itself with')
        export = self.home / 'projects/cstack/tools/export.py'
        export.parent.mkdir(parents=True)
        for code in (0, 2, 1, 3):
            export.write_text("import sys\nfrom pathlib import Path\n"
                              "Path(__file__).with_suffix('.log').write_text(sys.argv[-1])\n"
                              "print('public drift')\nprint('extra detail')\n"
                              f"sys.exit({code})\n")
            marker = export.with_suffix('.log')
            self.sync('--check')
            self.assertFalse(marker.exists())
            for flags in [('--check',), ()]:
                out = self.python(self.script, *flags).stdout
                self.assertEqual(marker.read_text(), '--drift')
                marker.unlink()
                self.assertEqual('public drift' in out, code in (1, 3))
                self.assertNotIn('extra detail', out)

        sync = self.load(self.script)
        with mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('export', 20)) as run:
            sync.check_public_drift()
            self.assertEqual(run.call_args.args[0], [sys.executable, str(export), '--drift'])
            self.assertEqual(run.call_args.kwargs['timeout'], 20)
        self.assertEqual(sync.changes, [])
