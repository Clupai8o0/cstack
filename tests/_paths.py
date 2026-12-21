"""Locate the source tree by its files, independent of cwd and the user's installation."""
from pathlib import Path
import unittest

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
HOOKS = ROOT / 'hooks'
SCRIPTS = ROOT / 'scripts'
PUBLIC = not (ROOT / 'sync-agents.py').is_file() and (SCRIPTS / 'sync-agents.py').is_file()
SYNC = (SCRIPTS if PUBLIC else ROOT) / 'sync-agents.py'
USAGE = SYNC.with_name('usage_report.py')
CODEX = (ROOT / 'agents' if PUBLIC else ROOT) / 'codex/hooks.json'
CLAUDE = TESTS / 'fixtures/claude-hooks.json'
SECOND = SCRIPTS / 'second_opinion.py'
if not PUBLIC and not SECOND.is_file():
    SECOND = (ROOT / '../../../scripts/second_opinion.py').resolve()


def require(path):
    if not path.is_file():
        raise unittest.SkipTest(f'missing target: {path.name}')
    return path
