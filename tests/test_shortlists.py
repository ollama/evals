import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from review_evals.cli import main, review_kind
from review_evals.common import read_json


class ShortlistTests(unittest.TestCase):
    def command(self, *args, expected=0):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(list(args)), expected, err.getvalue())
        return out.getvalue() if expected == 0 else err.getvalue()

    def test_listing_and_initialization_agree_for_each_task(self):
        pairs = {
            'pr': ('deepseek-v4.1-flash', 'glm-5.3-flash'),
            'security': ('glm-5.3', 'deepseek-v4.1-flash'),
            'document-qa': ('kimi-k3.1-pro', 'deepseek-v4.1-flash'),
            'tool-use': ('glm-5.3-flash', 'glm-5.3'),
        }
        for kind, pair in pairs.items():
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as state:
                listing = self.command('models', '--kind', kind)
                self.command('--state', state, 'init', '--kind', kind)
                config = read_json(Path(state) / 'config.json')
                self.assertEqual(self.command('--state', state, 'models'), listing)
                self.assertEqual([m['id'] for m in config['models']], list(pair))
                shortlist = config['shortlist']
                self.assertEqual([c['model'] for c in shortlist['candidates']], list(pair))
                for candidate in shortlist['candidates']:
                    self.assertIn(candidate['source'], listing)
                    self.assertIn(candidate['rationale'], listing)
                self.assertIn(shortlist['limitation'], listing)
                if kind in ('pr', 'security'):
                    self.assertEqual(review_kind(Path(state), None), kind)
                else:
                    self.assertEqual(config['workload'], 'bot')

    def test_review_kind_follows_the_first_prepared_change(self):
        from review_evals.common import write_json
        with tempfile.TemporaryDirectory() as state:
            root = Path(state)
            write_json(root/'cases/one/case.json', dict(kind='security'))
            self.assertEqual(self.command('--state', state, 'models'), self.command('models', '--kind', 'security'))
            error = self.command('--state', state, 'init', '--kind', 'pr', expected=1)
            self.assertIn('separate --state', error)
            self.assertFalse((root/'config.json').exists())
            self.command('--state', state, 'init')
            self.assertEqual(read_json(root/'config.json')['shortlist']['kind'], 'security')
        with tempfile.TemporaryDirectory() as state:
            self.command('--state', state, 'init', '--kind', 'security')
            error = self.command('--state', state, 'prepare', '--kind', 'pr', '--repo', state,
                                 '--base', 'base', '--head', 'head', '--case', 'one', expected=1)
            self.assertIn('separate --state', error)
            self.assertFalse((Path(state)/'cases').exists())

    def test_bot_browsing_overrides_and_uncovered_tasks(self):
        listing = self.command('models', '--kind', 'bot')
        for label in ('document-qa', 'tool-use'):
            self.assertIn(label, listing)
        self.assertNotIn('claude-sonnet', listing)
        with tempfile.TemporaryDirectory() as state:
            self.assertIn('--kind', self.command('--state', state, 'init', '--workload', 'bot', expected=1))
            self.command('--state', state, 'init', '--workload', 'review', '--kind', 'tool-use', expected=1)
            self.assertFalse((Path(state) / 'config.json').exists())
            self.command('--state', state, 'init', '--workload', 'bot', '--models', 'glm-5.4')
            config = read_json(Path(state) / 'config.json')
            self.assertEqual([m['id'] for m in config['models']], ['glm-5.4'])
            self.assertNotIn('shortlist', config)
        with tempfile.TemporaryDirectory() as state:
            self.command('--state', state, 'init', '--kind', 'document-qa', '--models', 'glm-5.4')
            config = read_json(Path(state) / 'config.json')
            self.assertEqual([m['id'] for m in config['models']], ['glm-5.4'])
            self.assertEqual(config['shortlist']['kind'], 'document-qa')
