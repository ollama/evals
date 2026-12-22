"""Opt-in real pinned-engine test; only a loopback fake provider, no credentials.

REVIEW_EVAL_OPENCODE=/path/to/opencode python -m unittest discover -s tests -p test_opencode_rounds_integration.py
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from review_evals import writing
from review_evals.catalog import initial_config, review_limits
from review_evals.common import OPENCODE_VERSION
from review_evals.contract import check_reads, parse_events
from review_evals.engine import agent_config
from review_evals.outcomes import opencode_round_receipts


@unittest.skipUnless(os.getenv('REVIEW_EVAL_OPENCODE'), 'Set REVIEW_EVAL_OPENCODE for the real-engine fake-provider test')
class OpenCodeRoundLimitIntegration(unittest.TestCase):
    def test_exploration_stops_at_the_round_limit_with_evidence_and_receipts_saved(self):
        binary = os.environ['REVIEW_EVAL_OPENCODE']
        self.assertEqual(subprocess.check_output([binary, '--version'], text=True).strip(), OPENCODE_VERSION)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            (root/'source').mkdir()
            (root/'source/app.py').write_text('value = 2\n')
            (root/'change.diff').write_text('-value = 1\n+value = 2\n')
            requests = []

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *_):
                    pass

                def do_POST(self):
                    body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    requests.append(body)
                    # A model that never stops exploring, and a provider that
                    # ignores tool_choice, matching Ollama's unsupported field.
                    delta = {'role':'assistant', 'tool_calls':[
                        {'index':i, 'id':f'call-{len(requests)}-{i}', 'type':'function',
                         'function':{'name':'read','arguments':json.dumps({'filePath':str(root/p)})}}
                        for i,p in enumerate(('change.diff', 'source/app.py'))]}
                    self.send_response(200)
                    self.send_header('Content-Type','text/event-stream')
                    self.end_headers()
                    for chunk in (
                        {'choices':[{'index':0,'delta':delta,'finish_reason':None}]},
                        {'choices':[{'index':0,'delta':{},'finish_reason':'tool_calls'}],
                         'usage':{'prompt_tokens':100,'completion_tokens':20,'total_tokens':120}}):
                        self.wfile.write(('data: '+json.dumps({'id':'fixture','object':'chat.completion.chunk',
                            'model':body['model'], **chunk})+'\n\n').encode())
                    self.wfile.write(b'data: [DONE]\n\n')

            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            config = initial_config(['deepseek-v4.1-flash'], 5)
            model = config['models'][0]
            model['base_url'] = f'http://127.0.0.1:{server.server_port}/v1'
            # agent_config maps local endpoints for Docker; this test is native.
            generated = agent_config(model, review_limits(model, config['limits']))['kwargs']['opencode_config']
            generated['provider']['ollama']['options'] = {'baseURL':model['base_url'], 'apiKey':'synthetic-fixture'}
            generated['plugin'][0] = [Path(__file__).resolve().parents[1].joinpath('review_evals/rounds.mjs').as_uri(),
                {'maxRounds':3, 'outputTokens':64000}]
            (root/'opencode.json').write_text(json.dumps(generated))
            env = {k:v for k,v in os.environ.items() if k in ('PATH','SYSTEMROOT','TMPDIR','LANG')}
            env.update(HOME=str(root/'home'), XDG_CONFIG_HOME=str(root/'config'),
                       XDG_DATA_HOME=str(root/'data'), XDG_CACHE_HOME=str(root/'cache'),
                       OPENCODE_CONFIG=str(root/'opencode.json'), OPENCODE_DISABLE_MODELS_FETCH='1')
            try:
                result = subprocess.run([binary, 'run', '--format=json', '--title','fixture',
                    'Read change.diff and source/app.py, then return the requested review JSON.'],
                    cwd=root, env=env, capture_output=True, text=True, timeout=90)
            except subprocess.TimeoutExpired as exc:
                logs = '\n'.join(p.read_text(errors='replace')[-4000:] for p in (root/'data').glob('**/log/*.log'))
                self.fail(f'Runner timed out after {len(requests)} provider requests. '
                          f'Output: {(exc.stdout or b"")[-2500:]!r}; stderr: {(exc.stderr or b"")[-1500:]!r}; logs: {logs[-6000:]}')
            finally:
                server.shutdown()
                server.server_close()
            events = parse_events(result.stdout)
            self.assertEqual(len(requests), 3, result.stderr[-2500:])
            self.assertTrue(all(r['tools'] for r in requests))
            self.assertEqual(requests[0].get('reasoning_effort'), model['effort'])
            self.assertEqual(requests[-1].get('max_tokens', requests[-1].get('max_completion_tokens')), 64000)
            self.assertIn('last of 3 rounds', json.dumps(requests[-1]['messages']))
            self.assertEqual(requests[0]['messages'][0], requests[1]['messages'][0])  # stable system prompt
            self.assertEqual(events[-1]['type'], 'error')
            self.assertIn('Review round limit reached', json.dumps(events[-1]))
            self.assertTrue(opencode_round_receipts(events[:-1]))
            check_reads(events, str(root))
            shown = json.dumps(writing.evidence(events))
            self.assertIn('value = 2', shown)
            self.assertIn('source/app.py', shown)
