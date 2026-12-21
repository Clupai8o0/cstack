import contextlib
import io
import json
import os
import subprocess
import sys
from unittest import mock

from _paths import HOOKS, SECOND, require
from support import Sandbox


class SecretScan(Sandbox):
    def setUp(self):
        super().setUp()
        self.so = self.load(SECOND)
        self.so.POLICY_FILE = str(self.home / 'model-policy.json')
        self.key = 'sk-proj-' + 'X' * 36

    def test_examples(self):
        mixed = 'a1B2c3D4' * 4
        vendors = ['sk-', 'sk-ant-', 'sk-live-', 'sk-or-', 'sk-svcacct-', 'xai-', 'github_pat_', 'glpat-',
                   'sk_live_', 'sk_test_', 'rk_live_', 'rk_test_']
        vendors += ['gh' + kind + '_' for kind in 'pousr'] + ['xox' + kind + '-' for kind in 'baprs']
        values = [prefix + mixed for prefix in vendors]
        values += ['-----BEGIN ' + kind + 'PRIVATE KEY-----' for kind in ('RSA ', 'OPENSSH ', '', 'EC ')]
        for value in values + [self.key, 'AKIA' + 'A' * 16, 'ASIA' + 'B' * 16, 'AIza' + 'q' * 35,
                               'Authorization: Bearer eyJ' + '.'.join(['z' * 14] * 3),
                               'Bearer ' + mixed, 'api_key = "' + mixed + '"', 'token=' + mixed[:20],
                               '-----BEGIN PGP PRIVATE KEY BLOCK-----', 'csrf_token = "' + mixed + '"',
                               'refresh_token: ' + mixed, 'GITHUB_TOKEN=' + mixed, "client_secret = '" + mixed + "'",
                               'password = "' + mixed + '"', 'aws_secret_access_key = wJa1/' + mixed,
                               'npm_' + mixed + 'a1B2', 'hf_' + mixed, 'pypi-' + mixed + mixed, 'whsec_' + mixed,
                               'xapp-' + mixed, 'SG.' + mixed[:16] + '.' + mixed[:16], 'ya29.' + mixed,
                               'https://hooks.slack.com/services/T0000/B0000/' + mixed]:
            self.assertEqual(self.so.secret_scan('hello\n' + value, 'request.txt'), 'request.txt:2', value)
        for value in ['', 'e4f0' * 10, '53cbdead-2e0b-41d4-a716-446655440000', 'sk-proj-short',
                      'apiKey: process.env.OPENROUTER_API_KEY,', 'access_token = credentials.refresh_access_token(scope)',
                      'token = get_session_token_from_request(req)', 'TOKEN=$GITHUB_TOKEN_FOR_RELEASES',
                      'Authorization: Bearer $' + '{process.env.API_TOKEN_VALUE}', '-----BEGIN CERTIFICATE-----',
                      '-----BEGIN PUBLIC KEY-----', 'secret_key = settings.DJANGO_SECRET_KEY_FROM_ENVIRONMENT',
                      'token=' + mixed[:19], 'apiKey=' + 'a' * 20 + '12', 'Bearer ab' + '1' * 30,
                      'secret_key = ' + 'ACCESS_TOKEN_' + 'VERSION_12345',
                      'AKIA' + 'A' * 15, 'export API_KEY=$API_KEY', 'ghp_example', '-----END PRIVATE KEY-----',
                      'token = base64_encode_sha256(payload)', 'access_token = create_access_token_hs256_v2(user)',
                      'token = uuid4_hex_32_chars_long_identifier_v1', 'max_tokens = 4096000000000000000000abc',
                      'password = os.environ["DB_PASSWORD_FOR_PROD_123"]', 'tokenizer = ' + mixed,
                      'secret = settings.SECRET_VALUE_FROM_ENV_123', 'npm_config_registry_' + 'a' * 30,
                      'token = "/api/v1/users/123/refresh"', 'sk-' + 'skeleton-card-header-avatar-placeholder']:
            self.assertFalse(self.so.secret_scan(value), value)

    def test_hunks(self):
        diff = ('diff --git a/source.txt b/source.txt\n--- a/source.txt\n+++ b/source.txt\n'
                '@@ -12,3 +14,4 @@\n unchanged\n-deleted\n+replacement\n+')
        self.assertEqual(self.so.secret_scan(diff + self.key), 'source.txt:16')
        self.assertEqual(self.so.secret_scan(diff.replace('deleted', self.key)), 'source.txt:13')
        self.assertEqual(self.so.secret_scan(diff + '\n@@ -31 +44 @@\n+' + self.key), 'source.txt:44')

    def dispatch(self, *args, client=False, respond=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        argv = ['second_opinion.py', *args, '--cwd', str(self.repo)]
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(sys, 'argv', argv))
            stack.enter_context(mock.patch.object(self.so, 'client_folder', return_value=client))
            stack.enter_context(mock.patch.object(self.so, 'policy_for', return_value=('open', {'agy', 'codex', 'dsh'})))
            stack.enter_context(mock.patch.object(self.so, 'dsh_gate', side_effect=AssertionError('unexpected probe')))
            attempt = stack.enter_context(mock.patch.object(self.so, 'attempt', side_effect=respond,
                                                            return_value=(True, 'ok', {})))
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = self.so.main()
        self.assertNotIn(self.key, stdout.getvalue() + stderr.getvalue())
        return code, [call.args[0] for call in attempt.call_args_list], stderr.getvalue()

    def test_skips_only_non_codex(self):
        source = self.home / 'ask.txt'
        source.write_text('\ncheck this\n' + self.key)
        code, calls, err = self.dispatch(str(source), '--ladder', 'dsh:example,agy:model,codex:model')
        self.assertEqual((code, calls), (0, ['codex:model']))
        self.assertEqual(err.count('ask.txt:3'), 2)
        self.assertIn('skipped', err)
        self.assertEqual(self.dispatch(str(source), '--ladder', 'agy')[:2], (1, []))
        source.write_text('check the patch')
        self.assertEqual(self.dispatch(str(source), '--ladder', 'agy')[:2], (0, ['agy']))

    def test_staged_diff_and_automatic_review(self):
        (self.repo / 'config.ini').write_text('first\nsecond\n' + self.key)
        self.git('add', 'config.ini')
        code, calls, err = self.dispatch('-', '--review', '--ladder', 'agy,codex', client=True)
        self.assertEqual((code, calls), (0, ['codex']))
        self.assertEqual(err.count('config.ini:3'), 2)
        self.assertIn(self.so.GEMINI_REVIEW, err)

    def test_inline_untracked_content(self):
        (self.repo / 'added.txt').write_text('intro\n' + self.key)
        self.so.MAX_INLINE = 15
        prompt = self.so.review_prompt(str(self.repo), '', '')
        with mock.patch.object(self.so, 'client_folder', return_value=True):
            with mock.patch.object(self.so, 'vertex_call', side_effect=AssertionError('sent private text')):
                ok, text, info = self.so.attempt('vertex:model', prompt, str(self.repo), False, 2, False)
        self.assertFalse(ok)
        self.assertIn('added.txt:2', info['error'])
        self.assertNotIn(self.key, str(info) + text)

    def test_review_from_a_subfolder_covers_the_whole_repo(self):
        # diff.relative would cut the diff down to --cwd while the stamp names the whole repository
        (self.repo / 'top.txt').write_text('first\n')
        (self.repo / 'sub').mkdir()
        (self.repo / 'sub/inner.txt').write_text('first\n')
        self.git('add', '-A')
        self.git('commit', '-qm', 'two files')
        self.git('config', 'diff.relative', 'true')
        (self.repo / 'top.txt').write_text('edited at the top\n')
        (self.repo / 'sub/inner.txt').write_text('edited inside\n')
        prompt = self.so.review_prompt(str(self.repo / 'sub'), '', '')
        self.assertIn('edited at the top', prompt)
        self.assertIn('edited inside', prompt)

    def test_new_file_with_a_key(self):
        (self.repo / 'tracked.txt').write_text('a change to review')
        self.git('add', 'tracked.txt')
        (self.repo / 'notes.local').write_text('one\ntwo\n' + self.key)
        code, calls, err = self.dispatch('-', '--review', '--ladder', 'agy,codex')
        self.assertEqual((code, calls), (0, ['codex']))
        self.assertIn('notes.local:3', err)
        self.assertFalse((self.repo / '.git/claude-reviews.jsonl').exists() and 'agy' in
                         (self.repo / '.git/claude-reviews.jsonl').read_text())

    def test_failed_review_leaves_no_stamp(self):
        (self.repo / 'example.txt').write_text('content')
        code, calls, err = self.dispatch('-', '--review', '--ladder', 'codex:a,agy:b',
                                         respond=lambda *a: (False, '', {}))
        self.assertEqual((code, calls), (1, ['codex:a', 'agy:b']))
        self.assertFalse((self.repo / '.git/claude-reviews.jsonl').exists())

    def test_unlisted_new_files_leave_no_stamp(self):
        self.so.MAX_NEW = 3
        stamps = self.repo / '.git/claude-reviews.jsonl'
        for n in range(4):
            (self.repo / f'new{n}.txt').write_text('text')
        code, calls, err = self.dispatch('-', '--review', '--ladder', 'codex')
        self.assertEqual((code, calls), (0, ['codex']))
        self.assertIn('1 new file(s) past the first 3', err)
        self.assertFalse(stamps.exists())
        (self.repo / 'new3.txt').unlink()
        self.assertEqual(self.dispatch('-', '--review', '--ladder', 'codex')[:2], (0, ['codex']))
        self.assertEqual(len(stamps.read_text().splitlines()), 1)

    def test_no_shared_route_means_no_route(self):
        a, b = self.home / 'a', self.home / 'b'
        a.mkdir()
        b.mkdir()
        (a / 'link').symlink_to(b, target_is_directory=True)
        policy = {'routes': {'vault': ['grok'], 'open': ['dsh'], 'personal': ['codex', 'dsh']},
                  'rules': [{'path': str(a), 'policy': 'vault'}, {'path': str(b), 'policy': 'open'}]}
        (self.home / 'model-policy.json').write_text(json.dumps(policy))
        self.assertEqual(self.so.policy_for(str(a)), ('vault', {'grok'}))
        self.assertEqual(self.so.policy_for(str(b)), ('open', {'dsh'}))
        self.assertEqual(self.so.policy_for(str(a / 'link')), ('vault', set()))    # never widened to a default
        policy['rules'][1]['policy'] = 'personal'
        (self.home / 'model-policy.json').write_text(json.dumps(policy))
        self.assertEqual(self.so.policy_for(str(b)), ('personal', {'codex', 'dsh'}))
        self.assertEqual(self.so.policy_for(str(self.home / 'unlisted')), ('confidential', {'codex', 'agy'}))

    def test_a_tier_set_to_nothing_stays_nothing(self):
        folder = self.home / 'o'
        folder.mkdir()
        policy = {'routes': {'confidential': [], 'open': ['grok']}, 'rules': [{'path': str(folder), 'policy': 'open'}]}
        (self.home / 'model-policy.json').write_text(json.dumps(policy))
        self.assertEqual(self.so.policy_for(str(self.home / 'unlisted')), ('confidential', set()))
        self.assertEqual(self.so.policy_for(str(folder)), ('open', set()))     # grok is never an open route
        policy['routes'] = {'open': 'codex'}                                   # not a list: as if not set
        (self.home / 'model-policy.json').write_text(json.dumps(policy))
        self.assertEqual(self.so.policy_for(str(folder)), ('open', {'codex', 'agy'}))

    def test_cut_diff_with_files_it_cannot_name_leaves_no_stamp(self):
        stamps = self.repo / '.git/claude-reviews.jsonl'
        for name in ('a.txt', 'b.txt', 'c.txt'):
            (self.repo / name).write_text('as committed\n')
        self.snapshot()
        for name in ('a.txt', 'b.txt', 'c.txt'):
            (self.repo / name).write_text('edited\n' * 40)
        with mock.patch.object(self.so, 'MAX_DIFF', 200), mock.patch.object(self.so, 'MAX_NAMES', 5):
            self.assertEqual(self.dispatch('-', '--review', '--ladder', 'codex')[:2], (0, ['codex']))
            self.assertEqual(len(stamps.read_text().splitlines()), 1)          # cut, but every file is named
        (self.repo / 'a.txt').write_text('edited again\n' * 40)
        with mock.patch.object(self.so, 'MAX_DIFF', 200), mock.patch.object(self.so, 'MAX_NAMES', 2):
            code, calls, err = self.dispatch('-', '--review', '--ladder', 'codex')
        self.assertEqual((code, calls), (0, ['codex']))
        self.assertIn('1 changed file(s) past the first 2 were not even named', err)
        self.assertEqual(len(stamps.read_text().splitlines()), 1)

    def test_edit_git_was_told_not_to_see_leaves_no_stamp(self):
        stamps = self.repo / '.git/claude-reviews.jsonl'
        (self.repo / 'quiet.txt').write_text('as committed')
        self.snapshot()
        self.git('update-index', '--assume-unchanged', 'quiet.txt')
        (self.repo / 'seen.txt').write_text('a new file to review')
        self.assertEqual(self.so.hidden_edits(str(self.repo)), [])
        self.assertEqual(self.dispatch('-', '--review', '--ladder', 'codex')[:2], (0, ['codex']))
        self.assertEqual(len(stamps.read_text().splitlines()), 1)
        (self.repo / 'quiet.txt').write_text('edited where the diff cannot see')
        self.assertEqual(self.so.hidden_edits(str(self.repo)), ['quiet.txt'])
        (self.repo / 'quiet.txt').write_text('as committed')
        self.assertEqual(self.so.hidden_edits(str(self.repo)), [])
        os.chmod(self.repo / 'quiet.txt', 0o755)                               # only the executable bit changed
        self.assertEqual(self.so.hidden_edits(str(self.repo)), ['quiet.txt'])
        (self.repo / 'quiet.txt').write_text('edited where the diff cannot see')
        code, calls, err = self.dispatch('-', '--review', '--ladder', 'codex')
        self.assertEqual((code, calls), (0, ['codex']))
        self.assertIn('1 edited file(s) are marked assume-unchanged', err)
        self.assertEqual(len(stamps.read_text().splitlines()), 1)

    def test_key_deep_in_a_big_new_file(self):
        (self.repo / 'big.log').write_text('line\n' * 500_000 + self.key + '\n')      # past the first 2 MB
        self.assertEqual(self.so.untracked_secret(str(self.repo), 'big.log'), 'big.log')
        (self.repo / 'big.log').write_text('line\n' * 500_000)
        self.assertIsNone(self.so.untracked_secret(str(self.repo), 'big.log'))
        (self.repo / 'small.txt').write_text('one\n' + self.key)
        self.assertEqual(self.so.untracked_secret(str(self.repo), 'small.txt'), 'small.txt:2')

    def test_reviewer_without_tools_is_not_stamped_for_a_cut_change(self):
        self.so.UNTRACKED, self.so.MAX_INLINE = ['a.txt', 'b.txt'], 10
        (self.repo / 'a.txt').write_text('0123456789')
        (self.repo / 'b.txt').write_text('more')
        text, secret = self.so.inline_untracked(str(self.repo))
        self.assertIn('new files cut', text)
        self.assertEqual((secret, self.so.unseen_by_vertex()), (None, 'not every new file fitted inline'))
        self.so.MAX_INLINE = 60000
        self.so.inline_untracked(str(self.repo))
        self.assertEqual(self.so.unseen_by_vertex(), '')

    def test_broken_pause_file_pauses_every_route(self):
        pause = self.home / 'paused-routes.json'
        self.so.PAUSE_FILE = str(pause)
        self.assertEqual(self.so.paused('codex'), '')                          # no file: nothing is paused
        pause.write_text('{"paused": {"dsh": "too dear"}}')
        self.assertEqual((self.so.paused('dsh:model'), self.so.paused('codex')), ('too dear', ''))
        pause.write_text('{"paused": {"dsh": ""}}')                            # no reason given: still paused
        self.assertEqual((self.so.paused('dsh:model'), self.so.paused('codex')), ('paused', ''))
        pause.write_text('{"_about": "no paused key"}')
        self.assertEqual(self.so.paused('codex'), '')
        for broken in ('{"paused": {"dsh": "too dear",}}', '["dsh"]', '{"paused": ["dsh"]}', '{"paused": []}',
                       '{"paused": ""}'):
            pause.write_text(broken)                                           # e.g. a line deleted, its comma left
            self.assertIn('not valid JSON', self.so.paused('codex'), broken)
        with mock.patch.dict(os.environ, {'SECOND_OPINION_UNPAUSE': '1'}):
            self.assertEqual(self.so.paused('codex'), '')
        (self.repo / 'example.txt').write_text('content')
        code, calls, err = self.dispatch('-', '--review', '--ladder', 'codex')
        self.assertEqual((code, calls), (1, []))
        self.assertIn('not valid JSON', err)
        self.assertFalse((self.repo / '.git/claude-reviews.jsonl').exists())

    def test_effort_line_alone_is_no_review(self):
        (self.repo / 'example.txt').write_text('content')
        stamps = self.repo / '.git/claude-reviews.jsonl'
        for empty in ('Effort: medium now, high needed (review needs care).\n', '  \n', ''):
            code, calls, err = self.dispatch('-', '--review', '--ladder', 'codex:a,agy:b',
                                             respond=lambda *a, empty=empty: (True, empty, {}))
            self.assertEqual((code, calls), (1, ['codex:a', 'agy:b']), repr(empty))
            self.assertIn('empty answer', err)
            self.assertFalse(stamps.exists())
        answers = iter(['Effort: low now, high needed (review).', 'Effort: high now, high needed (ok).\n\nNo findings.'])
        code, calls, err = self.dispatch('-', '--review', '--ladder', 'codex:a,agy:b',
                                         respond=lambda *a: (True, next(answers), {}))
        self.assertEqual((code, calls), (0, ['codex:a', 'agy:b']))
        self.assertEqual([json.loads(line)['route'] for line in stamps.read_text().splitlines()], ['agy:b'])

    def test_diff_cut_does_not_hide_a_key(self):
        (self.repo / 'release file').write_text('comment\n' + self.key)
        self.git('add', 'release file')
        self.so.MAX_DIFF = self.git('diff', '--cached').index(self.key) + 8
        code, calls, err = self.dispatch('-', '--review', '--ladder', 'agy')
        self.assertEqual((code, calls), (1, []))
        self.assertIn('release file:2', err)

    def test_headless_flag(self):
        flag = '--dangerously-bypass-hook-trust'
        for help_text in ('usage ' + flag, 'old version', subprocess.TimeoutExpired('codex', 5), OSError()):
            self.so.codex_hook_flag.cache_clear()
            with mock.patch.object(subprocess, 'run') as probe:
                if isinstance(help_text, Exception):
                    probe.side_effect = help_text
                else:
                    probe.return_value.stdout = help_text
                for write in (False, True):
                    with mock.patch.object(self.so, 'run', return_value=(1, '', 'offline')) as run:
                        self.so.attempt('codex', 'task', str(self.repo), False, 3, write)
                    cmd = run.call_args.args[0]
                    self.assertEqual(cmd[:2], ['codex', 'exec'])
                    self.assertEqual(flag in cmd, help_text == 'usage ' + flag)
                    self.assertEqual('--ignore-user-config' in cmd, not write)
                    self.assertEqual('project_doc_max_bytes=131072' in cmd, not write)
                self.assertEqual(probe.call_count, 1)
                self.assertEqual(probe.call_args.args[0], ['codex', 'exec', '--help'])
                self.assertEqual(probe.call_args.kwargs['timeout'], 5)

    def test_review_stamps(self):
        require(HOOKS / 'reviews.py')
        path = self.repo / 'example.txt'
        path.write_text('original')
        self.snapshot()
        path.write_text('before')
        expected = self.hook('reviews.py', 'tree').stdout.strip()
        store = self.repo / '.git/claude-reviews.jsonl'

        def respond(entry, *args):
            if entry == 'agy:old':
                path.write_text('during')
                return False, '', {}
            return True, 'ok', {'secs': 17}

        self.dispatch('-', '--ladder', 'codex')
        self.assertFalse(store.exists())
        code, calls, err = self.dispatch('-', '--review', '--base', 'HEAD', '--ladder', 'agy:old,codex:new',
                                         client=True, respond=respond)
        self.assertEqual(code, 0, err)
        rows = [json.loads(line) for line in store.read_text().splitlines()]
        self.assertEqual([r['route'] for r in rows], ['codex:new', self.so.GEMINI_REVIEW])
        for r in rows:
            self.assertEqual((r['tree'], r['base'], r['secs']), (expected, 'HEAD', 17))

    def test_stamp_failure_preserves_result(self):
        (self.repo / 'example.txt').write_text('content')
        with mock.patch('importlib.util.spec_from_file_location', side_effect=OSError('missing\nmodule')):
            code, calls, err = self.dispatch('-', '--review', '--ladder', 'codex')
        self.assertEqual((code, calls), (0, ['codex']))
        self.assertIn('review stamp: missing module', err)
        self.assertFalse((self.repo / '.git/claude-reviews.jsonl').exists())
