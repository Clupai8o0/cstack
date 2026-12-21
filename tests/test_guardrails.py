import json
import time

from support import Sandbox


class Guardrails(Sandbox):
    def rail(self, *args, **kwargs):
        return self.hook('guardrails.py', *args, **kwargs).stdout

    def test_wrappers(self):
        self.rules.write_text(json.dumps({'rules': [{'id': 'g1', 'match': r'^git\s+push\b',
                                                     'dir': str(self.repo), 'why': 'publishes'}]}))
        matches = [
            'git push', 'bash -c "git push origin HEAD" dummy', "/bin/sh -c 'git push'",
            "zsh -lc 'echo ok && git push'", 'eval "git push"', 'eval git push',
            """MSG="a b" bash -c 'git push'""",
            'timeout 20s git push origin', 'timeout -k 2 --signal=INT 1m git push',
            'nice -n 10 git push', 'nice git push', 'env FOO=bar git push', 'env -i MSG="a b" git push',
            'echo main | xargs -n 1 git push origin', 'xargs -0 -I {} git push origin {}',
            r'find . -type f -exec git push {} \;', 'find . -exec git push {} +',
            r'''find . -exec sh -c "git push" sh {} \;''',
            '''env A=b timeout 5 nice -n 2 bash -c 'eval "git push origin main"' ''',
            '''bash -c 'echo "a;b"; sh -c "git push"' ''',
            f"cd ..; bash -c 'git push'; cd {self.repo.name}; bash -c 'git push'",
            'bash -o pipefail -c "git push"', 'bash -eo pipefail -c "git push"', 'bash -O extglob -c "git push"',
            'bash -co pipefail "git push"', "bash --rcfile /dev/null -c 'git push'",
            'GIT_SSH_COMMAND="ssh -i key" git push', '''A='x y' B="p q" git push origin''', 'sudo -E git push',
            'sudo -u someone git push', 'time -p git push', 'sudo -- git push', 'MSG="a b" sudo -E nice git push',
        ]
        misses = [
            "echo 'git push'", 'bash -c "echo git push"', "sh -c 'echo safe' 'git push'",
            "eval 'echo git push'", 'git pushy', 'timeout 10 echo git push', 'nice -n 5 echo git push',
            "env TEXT='git push' true", "xargs echo git push", r'find . -exec echo git push {} \;',
            "cat <<'END'\nbash -c 'git push'\nEND", "true # bash -c 'git push'",
            "bash -c 'cd .. && git push'", "bash -c 'git push",
            "env --chdir=.. git push", "bash script.sh -c 'git push'",
            "bash -o pipefail script.sh -c 'git push'", 'bash -co "git push"',
            'MSG="git push" true', 'sudo -u git push', 'NOTE="a b" echo git push',
        ]
        for command in matches + misses:
            with self.subTest(command=command):
                self.assertEqual(self.rail('test', command).startswith('g1 '), command in matches)

    def test_learn_check_and_legacy_rules(self):
        args = ('learn', '--match', '^git push\\b', '--why', 'publishes', '--dir', str(self.repo))
        for pair in [('--must-match', 'git push'), ('--must-not-match', 'git pull'),
                     ('--must-match', 'echo git push', '--must-not-match', 'git pull'),
                     ('--must-match', 'git push', '--must-not-match', 'sh -c "git push"')]:
            self.assertIn('refused', self.rail(*args, *pair, codes=(2,)))
        self.assertFalse(self.rules.exists())
        self.rail('learn', '--match', '^deploy', '--why', 'legacy')
        self.rail(*args, '--must-match', 'timeout 5 git push', '--must-not-match', 'git pushy')
        self.assertIn('pass', self.rail('check'))
        data = json.loads(self.rules.read_text())
        legacy, rule = data['rules']
        self.assertNotIn('tests', legacy)
        self.assertEqual(rule['tests'], {'must_match': 'timeout 5 git push', 'must_not_match': 'git pushy'})
        for pattern in ('^git pull', '^git push', '['):
            rule['match'] = pattern
            self.rules.write_text(json.dumps(data))
            self.assertIn(rule['id'], self.rail('check', codes=(1,)))
        rule['retired'] = 'bad rule'                                   # a retired rule no longer fails the check
        self.rules.write_text(json.dumps(data))
        self.assertIn('pass', self.rail('check'))
        self.assertIn(legacy['id'], self.rail('test', 'deploy'))

    def test_pretool_only_blocks(self):
        cmd = dict(session_id='mine', cwd=str(self.repo), tool_name='Bash', tool_input={'command': 'sh -c "git push"'})
        edit = dict(cmd, tool_name='Write', tool_input={'file_path': str(self.repo / 'release.txt')})
        for action in ('warn', 'queue', 'stop', 'deny'):
            for data, rule in [(cmd, {'match': '^git push'}), (edit, {'path': 'release.txt$'})]:
                with self.subTest(action=action, rule=rule):
                    rule.update(id='g1', why='publishes', action=action, queue='release')
                    self.rules.write_text(json.dumps({'rules': [rule]}))
                    out = self.rail('pretool', payload=data)
                    if action in ('stop', 'deny'):
                        decision = json.loads(out)['hookSpecificOutput']
                        self.assertEqual(decision['permissionDecision'], 'deny')
                        self.assertEqual('STOP' in decision['permissionDecisionReason'], action == 'stop')
                        self.assertIn('publishes', decision['permissionDecisionReason'])
                        # Today's claims wiring still has to enforce both actions.
                        self.assertIn('deny', self.hook('claims.py', 'pretool', payload=data).stdout)
                    else:
                        self.assertEqual(out, '')
                        self.assertEqual(json.loads(self.rules.read_text())['rules'], [rule])
        self.assertEqual(self.rail('pretool', payload='{bad'), '')
        self.assertEqual(self.rail('pretool', payload=[]), '')
        state = self.home / '.local/state/claude-claims'
        state.mkdir(parents=True, exist_ok=True)
        (state / 'guardrail-acks.json').write_text(json.dumps({'mine': {'g1': {'at': time.time()}}}))
        self.rules.write_text(json.dumps({'rules': [dict(id='g1', action='stop', match='^git push')]}))
        self.assertEqual(self.rail('pretool', payload=cmd), '')
        self.assertIn('additionalContext', self.hook('claims.py', 'pretool', payload=cmd).stdout)
