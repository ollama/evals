import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from review_evals.catalog import initial_config
from review_evals.cases import prepare
from review_evals.experiment import execute, spent
from review_evals.cli import main
from review_evals.common import now, read_json, write_json
from review_evals.contract import usage_from_events
from review_evals.engine import collect
from review_evals.grading import packet, save
from review_evals.outcomes import blocks_run, classify
from review_evals.pilot import pilot, status


class OutcomeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git', '-C', str(self.repo), *args], stderr=subprocess.DEVNULL).decode().strip()
        git('init', '-q')
        git('config', 'user.email', 'fixture@example.invalid')
        git('config', 'user.name', 'Fixture')
        (self.repo / 'app.py').write_text('value = 1\n')
        git('add', '.')
        git('commit', '-qm', 'base')
        base = git('rev-parse', 'HEAD')
        (self.repo / 'app.py').write_text('value = 2\n')
        git('commit', '-qam', 'change')
        self.state = self.root / 'state'
        for name in ('case-a', 'case-b'):
            prepare(self.state, self.repo, base, 'HEAD', name)
        self.config = initial_config(['glm-5.3-flash', 'deepseek-v4.1-flash'], 10)
        write_json(self.state / 'config.json', self.config)
        rates = {m['id']: {'status':'available', 'input_per_million':.1, 'output_per_million':.2,
                          **{k:m[k] for k in ('provider','model','base_url')}} for m in self.config['models']}
        write_json(self.state / 'prices.json', {'fetched_at':now(), 'models':rates})
        self.calls, self.failures = [], {}
        self.checks = patch('review_evals.engine.doctor', return_value=[{'name':'fake dependencies', 'ok':True}])
        self.checks.start()
        self.runner = patch('review_evals.review.run_job', side_effect=self.fake_run)
        self.runner.start()
        self.writes = []
        self.writer = patch('review_evals.writing.send', side_effect=self.fake_send)
        self.writer.start()

    def tearDown(self):
        self.writer.stop()
        self.runner.stop()
        self.checks.stop()
        self.tmp.cleanup()

    def fake_run(self, job):
        area = job.parent
        receipt = read_json(area / 'receipt.json')
        case, model = receipt['case'], receipt['model']
        key = (case['id'], model['id'])
        self.calls.append(key)
        self.current = key
        outcome = self.failures.get(key, 'success').split('+')[0]
        events = [{'type':'tool_use','part':{'tool':'read','state':{'status':'completed',
                   'input':{'filePath':p}, 'output':'fixture content'}}} for p in
                  ('/workspace/change.diff', '/workspace/source/' + next(iter(case['files'])))]
        events.append({'type':'text','part':{'text': 'invalid final answer' if outcome == 'invalid' else
                      json.dumps({'summary':'Fixture only', 'findings':[], 'limitations':[]})}})
        if outcome != 'missing_usage':
            events.insert(0, {'type':'step_start','part':{'messageID':'m1','sessionID':'s1'}})
            events.append({'type':'step_finish','part':{'id':'one','messageID':'m1','sessionID':'s1',
                'reason':'length' if outcome == 'length' else 'stop','tokens':{
                'input':100,'output':20,'reasoning':0,'cache':{'read':0,'write':0}}}})
        if outcome == 'authentication':
            events.append({'type':'error','error':{'name':'APIError','data':{'statusCode':401}}})
        path = area / 'jobs/trial/agent/opencode.txt'
        path.parent.mkdir(parents=True)
        path.write_text('\n'.join(json.dumps(e) for e in events))
        if outcome == 'runner':
            write_json(area / 'jobs/trial/result.json', {'agent_result':{},'exception_info':{'exception_type':'AgentTimeoutError'}})
        return 1 if outcome == 'runner' else 0

    def fake_send(self, model, limits, messages):
        outcome = self.failures.get(self.current, 'success')
        self.writes.append(self.current)
        row = {'status':'received', 'content':json.dumps({'summary':'Written from evidence', 'findings':[], 'limitations':[]}),
               'tool_call':False, 'finish_reason':'stop', 'usage':{'prompt_tokens':50, 'completion_tokens':10}}
        if outcome == 'invalid':
            row['content'] = 'invalid final answer'
        if outcome.endswith('+tool_call'):
            row.update(content='', tool_call=True, finish_reason='tool_calls')
        if outcome.endswith('+transport'):
            row.update(status='transport_error', content='', usage=None, finish_reason=None)
        return row

    def grade_completed(self):
        for result_path in (self.state / 'attempts').glob('*/result.json'):
            result = read_json(result_path)
            if result['mode'] == 'smoke' or result['status'] != 'format_valid':
                continue
            value = packet(self.state, result_path.parent)['template']
            value.update(assessed_by='Fixture guide', summary='No findings; no detection claim')
            file = self.state / 'grade.json'
            write_json(file, value)
            save(self.state, result_path.parent, file)

    def test_isolated_failure_preserved_and_other_models_and_cases_continue(self):
        self.failures[('case-a','glm-5.3-flash')] = 'invalid'
        first = pilot(self.state, run=True)
        self.assertEqual(first['status'], 'assessment')
        self.assertIn(('case-a','deepseek-v4.1-flash'), self.calls)
        self.assertTrue(any(c[0] == 'case-b' for c in self.calls))
        self.assertEqual(len(first['failed_attempts']), 1)
        self.assertEqual(status(self.state)['blocking_attempts'], [])
        self.assertEqual(status(self.state)['stage'], 'assessment')
        self.assertEqual(len(self.calls), 6)  # two smoke + four reviews, no retry
        self.grade_completed()
        finished = pilot(self.state, run=True)
        self.assertEqual(finished['status'], 'complete_with_failures')
        self.assertEqual(len(self.calls), 6)
        self.assertEqual(status(self.state)['stage'], 'report')
        results = [read_json(p) for p in (self.state / 'attempts').glob('*/result.json')]
        self.assertAlmostEqual(spent(self.state), sum(r['cost_estimate_usd'] for r in results))
        report = (self.state / 'reports/index.html').read_text()
        self.assertIn('1/2', report)  # failed attempt remains in completion denominator
        self.assertIn('Failed', report)
        self.assertIn('No review JSON object', report)

    def test_three_case_batch_finishes_all_reviews_before_guide_handoff(self):
        case = read_json(self.state / 'cases/case-a/case.json')
        prepare(self.state, self.repo, case['base_sha'], case['head_sha'], 'case-c')
        result = pilot(self.state, run=True)
        self.assertEqual(result['scope'], 'all_cases')
        self.assertEqual(len(self.calls), 8)  # two smoke + six reviews
        self.assertEqual({a['case'] for a in result['pending_assessments']}, {'case-a','case-b','case-c'})
        self.grade_completed()
        self.assertEqual(status(self.state)['stage'], 'report')
        self.assertEqual(pilot(self.state, run=True)['status'], 'complete')
        self.assertEqual(len(self.calls), 8)

    def test_provider_failure_blocks_even_when_other_usage_is_present(self):
        self.failures[('case-a','glm-5.3-flash')] = 'authentication'
        with self.assertRaisesRegex(ValueError, 'stopped before additional'):
            pilot(self.state, run=True)
        self.assertNotIn(('case-a','deepseek-v4.1-flash'), self.calls)
        self.assertEqual(status(self.state)['stage'], 'inspect')
        count = len(self.calls)
        with self.assertRaises(ValueError):
            execute(self.state, self.config)
        self.assertEqual(len(self.calls), count)

    def test_unknown_usage_blocks_remaining_calls(self):
        self.failures[('case-a','glm-5.3-flash')] = 'missing_usage'
        with self.assertRaisesRegex(ValueError, 'cost is incomplete'):
            pilot(self.state, run=True)
        self.assertNotIn(('case-a','deepseek-v4.1-flash'), self.calls)

    def test_smoke_failure_is_blocking_even_with_complete_accounting(self):
        self.failures[('setup-smoke','glm-5.3-flash')] = 'invalid'
        with self.assertRaises(ValueError):
            pilot(self.state, run=True)
        self.assertEqual(self.calls, [('setup-smoke','glm-5.3-flash')])

    def test_setup_requires_a_working_writing_request_before_customer_reviews(self):
        self.failures[('setup-smoke','glm-5.3-flash')] = 'success+tool_call'
        with self.assertRaises(ValueError):
            pilot(self.state, run=True)
        self.assertEqual(self.calls, [('setup-smoke','glm-5.3-flash')])
        self.assertEqual(len(self.writes), 2)  # asked once more, then recorded
        result = read_json(next((self.state/'attempts').glob('*/result.json')))
        self.assertIn('tool call instead of a review', result['error'])
        self.assertEqual(result['usage']['input_tokens'], 200)  # both requests are counted

    def test_review_that_ran_out_of_rounds_is_written_from_saved_evidence(self):
        self.failures[('case-a', 'glm-5.3-flash')] = 'length'
        result = pilot(self.state, run=True)
        self.assertEqual(result['failed_attempts'], [])
        self.assertEqual(self.writes.count(('case-a', 'glm-5.3-flash')), 1)
        self.assertEqual(len(self.writes), 3)  # two setup checks and this review; none for reviews the agent finished
        results = [read_json(p) for p in (self.state / 'attempts').glob('*/result.json')]
        saved = next(r for r in results if r['case_id'] == 'case-a' and r['model_id'] == 'glm-5.3-flash')
        self.assertEqual((saved['status'], saved['written_by'], saved['summary']), ('format_valid', 'writing_request', 'Written from evidence'))
        self.assertEqual((saved['explore_usage']['input_tokens'], saved['usage']['input_tokens'], saved['usage']['calls']), (100, 150, 2))
        self.assertTrue(saved['cost_complete'])
        self.assertNotIn('failure_kind', saved)
        self.assertEqual(sum(r.get('written_by') == 'agent' for r in results if r['mode'] != 'smoke'), 3)
        self.assertAlmostEqual(spent(self.state), sum(r['cost_estimate_usd'] for r in results))
        self.assertIn('written by a separate request', (self.state / 'reports/index.html').read_text())
        # Reports and resumed runs never ask again.
        self.assertEqual(main(['--state', str(self.state), 'report']), 0)
        pilot(self.state, run=True)
        self.assertEqual(len(self.writes), 3)
        self.assertEqual(len(self.calls), 6)

    def test_writing_request_without_a_usage_receipt_stops_the_run(self):
        self.failures[('case-a', 'glm-5.3-flash')] = 'length+transport'
        with self.assertRaisesRegex(ValueError, 'stopped before additional'):
            pilot(self.state, run=True)
        self.assertNotIn(('case-a','deepseek-v4.1-flash'), self.calls)
        self.assertEqual(self.writes.count(('case-a', 'glm-5.3-flash')), 1)
        self.assertEqual(status(self.state)['stage'], 'inspect')

    def test_accounted_failures_still_use_allowance_and_do_not_repeat(self):
        execute(self.state, self.config, smoke=True)
        self.failures[('case-a','glm-5.3-flash')] = 'invalid'
        execute(self.state, {**self.config, 'models': self.config['models'][:1]})
        self.assertEqual(self.calls[2:], [('case-a', 'glm-5.3-flash'), ('case-b', 'glm-5.3-flash')])
        self.config['budget_usd'] = spent(self.state)
        calls = len(self.calls)
        with self.assertRaisesRegex(ValueError, 'Budget cannot cover'):
            execute(self.state, self.config)
        self.assertEqual(len(self.calls), calls)

    def test_terminal_claude_limit_can_be_accounted_but_timeout_cannot(self):
        area = self.root / 'limit'
        path = area / 'jobs/native/agent/claude-code.txt'
        path.parent.mkdir(parents=True)
        event = {'type':'result','subtype':'error_max_turns','is_error':True,
                 'usage':{'input_tokens':100,'output_tokens':20,'cache_read_input_tokens':0,'cache_creation_input_tokens':0}}
        path.write_text(json.dumps(event))
        result = {'mode':'historical','status':'failed','findings':[], 'cost_complete':False,
                  'cost_estimate_usd':.1,'usage':usage_from_events([event])}
        limited = classify(dict(result), area, {'engine':'claude-code'}, 1)
        self.assertTrue(limited['cost_complete'])
        self.assertFalse(blocks_run(limited))
        timed_out = classify(dict(result), area, {'engine':'claude-code'}, 124)
        self.assertTrue(blocks_run(timed_out))
        path.write_text(json.dumps({**event, 'subtype':'error_during_execution'}))
        self.assertTrue(blocks_run(classify(dict(result), area, {'engine':'claude-code'}, 1)))
        path.write_text(json.dumps({k:v for k,v in event.items() if k != 'usage'}))
        self.assertTrue(blocks_run(classify(dict(result), area, {'engine':'claude-code'}, 1)))

    @patch('review_evals.writing.eligible', return_value=False)
    def test_terminal_opencode_limit_continues_batch_without_retry(self, _):
        self.failures[('case-a', 'glm-5.3-flash')] = 'length'
        result = pilot(self.state, run=True)
        self.assertEqual(len(result['failed_attempts']), 1)
        self.assertEqual(len(self.calls), 6)
        area = Path(result['failed_attempts'][0]['attempt'])
        saved = read_json(area / 'result.json')
        self.assertEqual(saved['failure_kind'], 'review_limit')
        self.assertTrue(saved['cost_complete'])
        self.assertEqual(saved['findings'], [])
        pilot(self.state, run=True)
        self.assertEqual(len(self.calls), 6)

    def test_length_receipt_requires_complete_rounds_and_clean_exit(self):
        import copy
        area = self.root / 'limit'
        path = area / 'jobs/trial/agent/opencode.txt'
        path.parent.mkdir(parents=True)
        events = [{'type':'step_start','part':{'messageID':'m1','sessionID':'s1'}},
                  {'type':'step_finish','part':{'id':'f1','messageID':'m1','sessionID':'s1',
                   'reason':'length','tokens':{'input':100,'output':20,'reasoning':0,
                   'cache':{'read':0,'write':0}}}}]
        result = {'mode':'historical','status':'failed','findings':[], 'cost_complete':False,
                  'cost_estimate_usd':.1,'usage':usage_from_events(events)}
        bad_receipt = copy.deepcopy(events)
        del bad_receipt[-1]['part']['tokens']['output']
        wrong_message = copy.deepcopy(events)
        wrong_message[-1]['part']['messageID'] = 'm2'
        variants = [events[1:], events + [events[0]], bad_receipt, wrong_message,
                    events + [{'type':'error','error':{'name':'APIError'}}]]
        for variant in variants:
            path.write_text('\n'.join(json.dumps(e) for e in variant))
            self.assertTrue(blocks_run(classify(dict(result), area, {'engine':'opencode'}, 0)))
        path.write_text('\n'.join(json.dumps(e) for e in events))
        self.assertFalse(blocks_run(classify(dict(result), area, {'engine':'opencode'}, 0)))
        self.assertTrue(blocks_run(classify(dict(result), area, {'engine':'opencode'}, 124)))
        self.assertTrue(blocks_run(classify({**result, 'usage':None}, area, {'engine':'opencode'}, 0)))
        write_json(area / 'jobs/trial/result.json', {'exception_info':{'exception_type':'Timeout'}})
        self.assertTrue(blocks_run(classify(dict(result), area, {'engine':'opencode'}, 0)))

    @patch('review_evals.writing.eligible', return_value=False)
    def test_exact_local_round_guard_is_accounted_without_retry(self, _):
        # Finished paid rounds followed by our own exception BEFORE another request.
        execute(self.state, self.config, smoke=True)
        execute(self.state, {**self.config, 'models': self.config['models'][:1]})
        area = next(p.parent for p in (self.state/'attempts').glob('*/receipt.json')
                    if read_json(p)['case']['id'] == 'case-a')
        original = read_json(area/'result.json')
        receipt = read_json(area/'receipt.json')
        receipt['limits']['steps'] = 1
        write_json(area/'receipt.json', receipt)
        job = read_json(area/'job.json')
        job['agents'][0]['kwargs']['opencode_config']['plugin'][0][1]['maxRounds'] = 1
        write_json(area/'job.json', job)
        path = next((area/'jobs').glob('**/opencode.txt'))
        events = [json.loads(line) for line in path.read_text().splitlines()]
        events = [e for e in events if e['type'] != 'text']
        events[-1]['part']['reason'] = 'tool-calls'
        message = 'Review round limit reached without a final answer; no further model request permitted'
        events.append({'type':'error','error':{'name':'UnknownError','data':{'message':message}}})
        path.write_text('\n'.join(json.dumps(e) for e in events))
        exception_path = path.parent.parent/'result.json'
        write_json(exception_path, {'agent_result':{},'exception_info':{
            'exception_type':'NonZeroAgentExitCodeError','exception_message':message}})
        old = {**original, 'status':'failed','findings':[], 'cost_complete':False,
               'failure_kind':'runtime_or_provider','failure_scope':'run','continuation':'stop','error':'Runner stopped'}
        calls = len(self.calls)
        stopped = classify(collect(area, receipt['case'], receipt['model'], original['pricing']), area, receipt['model'], 1)
        self.assertEqual(stopped['failure_kind'], 'review_limit')
        self.assertEqual(stopped['status'], 'failed')
        self.assertFalse(blocks_run(stopped))
        self.assertEqual(stopped['cost_estimate_usd'], original['cost_estimate_usd'])
        self.assertEqual(stopped['usage'], original['usage'])
        self.assertEqual(len(self.calls), calls)
        # Harbor may classify source text in stdout as a network error, even
        # though the structured stream ended at our fully accounted guard.
        for label in ('NetworkConnectionError', 'AgentAuthenticationError', 'AgentRateLimitError'):
            with self.subTest(wrapper=label):
                write_json(exception_path, {'exception_info':{
                    'exception_type':label,
                    'exception_message':'Command failed (exit 1): opencode\nstdout: quoted source: Not logged in; Request timed out\n' + message}})
                wrapped = classify(collect(area, receipt['case'], receipt['model'], original['pricing']), area, receipt['model'], 0)
                self.assertEqual(wrapped['failure_kind'], 'review_limit')
                self.assertFalse(blocks_run(wrapped))
                # A genuine provider error, even with a later guard marker,
                # cannot be hidden by this recovery path.
                provider_error = {'type':'error','error':{'name':'APIError','data':{'message':'Authentication failed'}}}
                path.write_text('\n'.join(json.dumps(e) for e in [provider_error, *events]))
                self.assertTrue(blocks_run(classify(dict(old), area, receipt['model'], 0)))
                path.write_text('\n'.join(json.dumps(e) for e in events))
        write_json(exception_path, {'exception_info':{
            'exception_type':'NetworkConnectionError', 'exception_message':message}})
        self.assertTrue(blocks_run(classify(dict(old), area, receipt['model'], 0)))
        write_json(exception_path, {'exception_info':{
            'exception_type':'NonZeroAgentExitCodeError','exception_message':message}})
        # Unknown provider errors, truncated rounds and unrelated exceptions
        # must never be treated as our local guard.
        for mutation in ('wrong_error', 'extra_request', 'missing_usage', 'timeout', 'wrong_count'):
            import copy
            damaged = copy.deepcopy(events)
            if mutation == 'wrong_error': damaged[-1]['error']['data']['message'] = 'Provider failed'
            if mutation == 'extra_request': damaged.insert(-1, {'type':'step_start','part':{'messageID':'m2','sessionID':'s1'}})
            if mutation == 'missing_usage': del damaged[-2]['part']['tokens']
            if mutation == 'timeout':
                write_json(exception_path, {'exception_info':{'exception_type':'AgentTimeoutError','exception_message':message}})
            if mutation == 'wrong_count':
                receipt['limits']['steps'] = 2
                write_json(area/'receipt.json', receipt)
            path.write_text('\n'.join(json.dumps(e) for e in damaged))
            self.assertTrue(blocks_run(classify(dict(old), area, receipt['model'], 0)), mutation)
            write_json(exception_path, {'exception_info':{'exception_type':'NonZeroAgentExitCodeError','exception_message':message}})

    def test_accounted_first_case_failures_do_not_pause_before_next_case(self):
        for model in self.config['models']:
            self.failures[('case-a', model['id'])] = 'invalid'
        first = pilot(self.state, run=True)
        self.assertEqual(first['status'], 'assessment')
        self.assertEqual({a['case'] for a in first['pending_assessments']}, {'case-b'})
        self.assertEqual(len(first['failed_attempts']), 2)
        self.assertTrue(any(c[0] == 'case-b' for c in self.calls))
        pilot(self.state, run=True)
        self.assertEqual(len(self.calls), 6)

    def test_runner_error_cannot_be_mistaken_for_isolated_invalid_output(self):
        self.failures[('case-a','glm-5.3-flash')] = 'runner'
        with self.assertRaises(ValueError):
            pilot(self.state, run=True)
        self.assertNotIn(('case-a','deepseek-v4.1-flash'), self.calls)


if __name__ == '__main__':
    unittest.main()
