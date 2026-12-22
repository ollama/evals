import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from review_evals.catalog import initial_config, validate_config
from review_evals.claude_local import checks, inspect_cli, native_env, collect_native
from review_evals.experiment import execute, spent
from review_evals.cli import main
from review_evals.common import now, read_json, write_json
from review_evals.report import render


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = initial_config(['claude-sonnet-5-5'], 30)
        self.model = self.config['models'][0]
        self.model.update(engine='claude-code', auth='claude-code-subscription', claude_code_version='2.1.335')
        self.rate = {'status': 'available', 'input_per_million': 3, 'output_per_million': 15,
                     **{k: self.model[k] for k in ('provider', 'model', 'base_url')}}
        write_json(self.root / 'config.json', self.config)
        write_json(self.root / 'prices.json', {'fetched_at': now(), 'models': {self.model['id']: self.rate}})
        # A local executable exercises real subprocess/cwd/environment handling;
        # it has no network code and cannot use a provider or subscription.
        self.binary = self.root / 'fake-claude'
        self.binary.write_text('#!' + str(Path(sys.executable).resolve()) + '\n' + '''
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if '--version' in args:
    print('2.1.335 (Claude Code)')
elif '--help' in args:
    print('--restricted --safe-mode --strict-mcp-config --no-session-persistence')
elif 'auth' in args:
    print(json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'email': 'must-not-be-returned'}))
else:
    assert '--restricted' in args and '--safe-mode' in args
    assert args[args.index('--tools')+1] == 'Read,Grep,Glob'
    assert args[args.index('--settings')+1] == '{"disableAllHooks":true,"autoMemoryEnabled":false}'
    assert '--continue' not in args and '--resume' not in args
    assert not {'OLLAMA_API_KEY', 'OPENAI_API_KEY', 'ANTHROPIC_API_KEY', 'CLAUDECODE'} & set(os.environ)
    assert {p.name for p in Path.cwd().iterdir()} == {'source','before','change.diff'}
    instruction = sys.stdin.read()
    assert str(Path.cwd()) + '/change.diff' in instruction
    assert 'HIDDEN_REFERENCE' not in instruction
    for i, name in enumerate(('change.diff', 'source/arithmetic.py')):
        path = str(Path.cwd() / name)
        print(json.dumps({'type':'assistant','message':{'id':str(i),'content':[{'type':'tool_use','name':'Read','id':str(i),'input':{'file_path':path}}]}}))
        print(json.dumps({'type':'user','message':{'content':[{'type':'tool_result','tool_use_id':str(i),'content':Path(path).read_text()}]}}))
    print(json.dumps({'type':'result', 'subtype':'success', 'is_error':False,
        'result':json.dumps({'summary':'Fixture only', 'limitations':[], 'findings':[]}),
        'usage':{'input_tokens':100, 'output_tokens':20,'cache_read_input_tokens':50,'cache_creation_input_tokens':30},
        'modelUsage':{'claude-sonnet-5-5':{}}, 'total_cost_usd':999}))
''')
        self.binary.chmod(0o700)
        original = shutil.which
        self.which = patch('shutil.which', side_effect=lambda name: str(self.binary) if name == 'claude' else original(name))
        self.which.start()
        self.env = patch.dict(os.environ, {'PATH': os.environ['PATH'], 'HOME': str(self.root),
                            'OLLAMA_API_KEY': 'fixture-secret', 'OPENAI_API_KEY': 'fixture-secret',
                            'CLAUDECODE': '1'}, clear=True)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.which.stop()
        self.temp.cleanup()

    def test_auth_status_is_allowlisted_and_conflicting_auth_blocks(self):
        self.assertEqual(inspect_cli(), {'version':'2.1.335', 'authenticated':True})
        self.assertTrue(all(c['ok'] for c in checks(self.model)))
        for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_BASE_URL', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_USE_BEDROCK'):
            with patch.dict(os.environ, {key:'private-value'}):
                result = checks(self.model)
                self.assertFalse(all(c['ok'] for c in result))
                self.assertNotIn('private-value', json.dumps(result))
                self.assertNotIn(key, native_env())
        self.model['claude_code_version'] = '2.1.334'
        self.assertFalse(all(c['ok'] for c in checks(self.model)))

    def test_native_smoke_isolated_and_estimated_without_billed_cost(self):
        (self.root / 'references').mkdir()
        (self.root / 'references/answer.txt').write_text('HIDDEN_REFERENCE')
        with patch('review_evals.review.doctor', return_value=[{'name':'fake dependencies', 'ok':True}]), patch('review_evals.review.run_job') as harbor:
            execute(self.root, self.config, smoke=True)
            harbor.assert_not_called()
        area = next((self.root / 'attempts').iterdir())
        result = read_json(area / 'result.json')
        self.assertEqual(result['status'], 'format_valid')
        self.assertEqual(result['usage']['input_tokens'], 180)
        self.assertAlmostEqual(result['cost_estimate_usd'], .00084)
        self.assertTrue(result['cost_complete'])
        self.assertIsNone(result['billed_cost_usd'])
        self.assertEqual(result['cost_basis'], 'api_equivalent_estimate')
        self.assertEqual(spent(self.root), result['cost_estimate_usd'])
        self.assertFalse(Path(read_json(area / 'native-workspace.json')['path']).exists())
        self.assertNotIn('fixture-secret', (area / 'job.json').read_text())
        html = render(self.root).read_text()
        self.assertIn('API-equivalent estimates—not billed cost', html)
        self.assertIn('billed cost unavailable', html)
        self.assertNotIn('$999', html)
        # Identical approved work is reused, not charged again.
        with patch('review_evals.review.doctor', return_value=[{'ok':True}]), patch('review_evals.review.run_native') as launch:
            execute(self.root, self.config, smoke=True)
            launch.assert_not_called()
        # A different actual model must not inherit the selected model's rate.
        log = area / 'jobs/native/agent/claude-code.txt'
        log.write_text(log.read_text().replace('"claude-sonnet-5-5": {}', '"another-model": {}'))
        result = collect_native(area, read_json(self.root / 'smoke-case/case.json'), self.model, self.rate)
        self.assertIsNone(result['cost_estimate_usd'])
        self.assertFalse(result['cost_complete'])

    def test_native_failure_stops_and_keeps_attempt(self):
        with patch('review_evals.review.doctor', return_value=[{'ok':True}]), patch('review_evals.review.run_native', return_value=124) as launch:
            with self.assertRaisesRegex(ValueError, 'failed or cost is incomplete'):
                execute(self.root, self.config, smoke=True)
            self.assertEqual(launch.call_count, 1)
        result = read_json(next((self.root / 'attempts').glob('*/result.json')))
        self.assertEqual(result['status'], 'failed')
        self.assertFalse(result['cost_complete'])
        self.assertIsNone(result['billed_cost_usd'])
        self.assertIn('no automatic retry or API fallback', result['error'])

    def test_cli_selects_subscription_only_for_anthropic(self):
        state = self.root / 'new'
        self.assertEqual(main(['--state', str(state), 'init', '--models',
                              'glm-5.3-flash,claude-sonnet-5-5', '--claude-code-subscription']), 0)
        models = read_json(state / 'config.json')['models']
        self.assertEqual(models[0]['engine'], 'opencode')
        self.assertNotIn('auth', models[0])
        self.assertEqual(models[1]['auth'], 'claude-code-subscription')
        self.assertEqual(models[1]['claude_code_version'], '2.1.335')
        self.assertEqual(main(['--state', str(self.root / 'invalid'), 'init', '--claude-code-subscription']), 1)

    def test_subscription_cannot_be_routed_to_api_engine_or_endpoint(self):
        validate_config(self.config)
        for key, value in [('engine','opencode'), ('base_url','https://other.invalid/v1'),
                           ('provider','ollama'), ('model','sonnet'), ('claude_code_version','unknown')]:
            with patch.dict(self.model, {key:value}):
                with self.assertRaises(ValueError):
                    validate_config(self.config)

    def test_report_separates_api_and_subscription_estimates(self):
        row = {'model_id':'Claude', 'case_id':'a', 'mode':'live', 'engine':'claude-code',
               'status':'format_valid', 'findings':[], 'cost_complete':True,
               'cost_estimate_usd':.5, 'cost_basis':'api_equivalent_estimate',
               'usage':{'input_tokens':180,'output_tokens':20}}
        api = {**row, 'model_id':'GLM', 'engine':'opencode', 'cost_estimate_usd':.1,
               'cost_basis':'uncached_list_price_estimate'}
        report = render(self.root, [row, api]).read_text()
        self.assertIn('subscription attempts: $0.5000 API-equivalent', report)
        self.assertIn('API-backed attempts: $0.1000', report)
        self.assertIn('Completed-review API-equivalent estimate', report)
        self.assertIn('not actual spend or savings against a subscription', report)


if __name__ == '__main__':
    unittest.main()
