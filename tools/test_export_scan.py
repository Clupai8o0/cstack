"""The leak scan has to see everything a push would publish, not only the files on disk.

Each test builds a throwaway repo with a copy of export.py, a one-term denylist and a remote, then runs
`export.py --scan` in it. Run: python3 -m unittest discover -s tools -p 'test_*.py'
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TERM = 'zebra' + 'fruit'    # a made-up private term, split so this file never holds it whole


class Scan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = os.path.join(self.tmp, 'repo')
        os.makedirs(os.path.join(self.repo, 'tools'))
        shutil.copy(os.path.join(HERE, 'export.py'), os.path.join(self.repo, 'tools', 'export.py'))
        self.write('tools/denylist.local.txt', TERM + '\n')
        self.write('.gitignore', 'tools/denylist.local.txt\ntools/export.local.json\n__pycache__/\n')
        self.write('page.txt', 'one\ntwo\nthree\n')
        self.env = dict(os.environ, HOME=self.tmp, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                        GIT_AUTHOR_NAME='tester', GIT_AUTHOR_EMAIL='tester@users.noreply.example.org',
                        GIT_COMMITTER_NAME='tester', GIT_COMMITTER_EMAIL='tester@users.noreply.example.org')

    def write(self, rel, text, mode='w'):
        path = os.path.join(self.repo, rel)
        with open(path, mode) as f:
            f.write(text)
        return path

    def git(self, *args):
        return subprocess.run(['git', '-C', self.repo, *args], env=self.env, capture_output=True, text=True, check=True)

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-q', '--allow-empty', '-m', message)

    def start(self):
        """A repo whose first commit is already on the remote, like a real checkout."""
        self.git('init', '-q')
        self.git('symbolic-ref', 'HEAD', 'refs/heads/main')
        remote = os.path.join(self.tmp, 'remote.git')
        subprocess.run(['git', 'init', '-q', '--bare', remote], env=self.env, check=True)
        self.git('remote', 'add', 'origin', remote)
        self.commit('first')
        self.git('push', '-q', 'origin', 'main')

    def scan(self):
        run = subprocess.run([sys.executable, os.path.join('tools', 'export.py'), '--scan'], cwd=self.repo,
                             env=self.env, capture_output=True, text=True)
        self.assertNotIn(TERM, run.stdout + run.stderr, 'the scan must never print the term it found')
        return run.returncode, run.stdout

    def assertClean(self):
        code, out = self.scan()
        self.assertEqual(code, 0, out)
        self.assertIn('leak scan: 0 hit(s)', out)

    def assertCaught(self, where):
        code, out = self.scan()
        self.assertEqual(code, 1, out)
        self.assertIn(where, out)

    def test_clean_repo(self):
        self.start()
        self.assertClean()
        self.write('page.txt', 'one\ntwo\nthree\nfour\n')
        self.commit('a public change')
        self.assertClean()

    def test_no_git_and_no_commit(self):
        self.assertClean()                              # a plain copy: only the files on disk
        self.git('init', '-q')
        self.assertClean()                              # a new repo with no commit yet
        self.write('page.txt', TERM)
        self.assertCaught('page.txt:1')

    def test_staged_but_fixed_on_disk(self):
        self.start()
        self.write('page.txt', 'about ' + TERM + '\n')
        self.git('add', 'page.txt')
        self.write('page.txt', 'fixed\n')
        self.assertCaught('staged page.txt')

    def test_committed_then_fixed(self):
        self.start()
        self.write('page.txt', 'old Mac line ending\rabout ' + TERM + '\n', 'w')
        self.commit('add a line')
        self.write('page.txt', 'fixed\n')
        self.commit('fix it')
        self.assertCaught('page.txt')

    def test_commit_message(self):
        self.start()
        self.commit('notes for ' + TERM)
        self.assertCaught('(author or message)')

    def test_rename_only(self):
        self.start()
        self.git('mv', 'page.txt', TERM + '.txt')
        self.commit('rename')
        self.git('mv', TERM + '.txt', 'page.txt')
        self.commit('rename back')
        self.assertCaught('commit ')

    def test_empty_file_name(self):
        self.start()
        self.write(TERM, '')
        self.commit('add an empty file')
        os.remove(os.path.join(self.repo, TERM))
        self.commit('remove it')
        self.assertCaught('commit ')

    def test_file_name_with_other_letters(self):
        """git prints such a name as octal escapes unless told not to, and the term would hide in them."""
        name = 'zebra' + 'fr\u00fccht'
        self.write('tools/denylist.local.txt', TERM + '\n' + name + '\n')
        self.start()
        self.write(name + '.txt', '')
        self.commit('add an empty file')
        os.remove(os.path.join(self.repo, name + '.txt'))
        self.commit('remove it')
        code, out = self.scan()
        self.assertEqual(code, 1, out)
        self.assertIn('commit ', out)
        self.assertNotIn(name, out)

    def test_commit_only_on_another_remote(self):
        """A private mirror having the commit does not make it public: only origin counts."""
        self.start()
        mirror = os.path.join(self.tmp, 'mirror.git')
        subprocess.run(['git', 'init', '-q', '--bare', mirror], env=self.env, check=True)
        self.git('remote', 'add', 'mirror', mirror)
        self.write('page.txt', 'one\n' + TERM + '\n')
        self.commit('edit')
        self.write('page.txt', 'one\ntwo\n')
        self.commit('fix')
        self.git('push', '-q', 'mirror', 'main')
        self.assertCaught('commit ')

    def test_binary_file(self):
        self.write('old.bin', b'\x00\x01 already public', 'wb')
        self.start()
        os.remove(os.path.join(self.repo, 'old.bin'))
        self.commit('drop a binary the remote already has')
        self.assertClean()                              # deleting one publishes nothing new
        self.write('blob.bin', b'\x00\x01\xff' + TERM.encode() + b'\x00\xfe', 'wb')
        self.git('add', 'blob.bin')
        os.remove(os.path.join(self.repo, 'blob.bin'))
        self.assertCaught('staged blob.bin: binary file')
        self.git('commit', '-q', '-m', 'add a binary')  # commits the index as it is, with the file
        self.commit('remove it')
        self.assertCaught('blob.bin: binary file')

    def test_merge_resolution(self):
        self.start()
        self.git('checkout', '-q', '-b', 'side')
        self.write('page.txt', 'one\nside\nthree\n')
        self.commit('side change')
        self.git('checkout', '-q', 'main')
        self.write('page.txt', 'one\nmain\nthree\n')
        self.commit('main change')
        merge = subprocess.run(['git', '-C', self.repo, 'merge', '-q', 'side'], env=self.env, capture_output=True)
        self.assertNotEqual(merge.returncode, 0, 'the test needs a conflict')
        self.write('page.txt', 'one\n' + TERM + '\nthree\n')      # the term exists only in the merge commit
        self.commit('merge side')
        self.write('page.txt', 'one\nboth\nthree\n')
        self.commit('tidy')
        self.assertCaught('page.txt')

    def test_link_target(self):
        self.start()
        try:
            os.symlink(os.path.join(TERM, 'file'), os.path.join(self.repo, 'link'))
        except (OSError, NotImplementedError):
            self.skipTest('no symlinks here')
        self.assertCaught('link:1')

    def test_private_input_tracked(self):
        self.start()
        self.git('add', '-f', 'tools/denylist.local.txt')
        code, out = self.scan()
        self.assertEqual(code, 1, out)
        self.assertIn('private export input is tracked', out)
        self.assertIn('private export input is staged or committed', out)

    def test_git_that_cannot_answer(self):
        self.start()
        self.write('.git/HEAD', 'not a ref\n')
        code, out = self.scan()
        self.assertEqual(code, 1, out)
        self.assertIn('were NOT checked', out)


if __name__ == '__main__':
    unittest.main()
