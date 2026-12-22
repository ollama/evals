from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from review_evals.catalog import initial_config
from review_evals.cases import prepare, check_case
from review_evals.common import now, write_json
from review_evals.review import fingerprint, attempt_identity
from review_evals.sampling import samples
from review_evals.pilot import status, pilot
from review_evals.overview import overview
from review_evals.contract import final_review


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.git('init', '-q')
        self.git('config', 'user.email', 'fixture@example.invalid')
        self.git('config', 'user.name', 'Fixture')
        (self.repo / 'app.py').write_text('value = 1\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'base')
        self.base = self.git('rev-parse', 'HEAD')
        (self.repo / 'app.py').write_text('value = 2\n')
        self.git('commit', '-qam', 'change')
        self.head = self.git('rev-parse', 'HEAD')
        self.state = self.root / 'state'
        self.config = initial_config(['glm-5.3-flash'], 5)
        write_json(self.state / 'config.json', self.config)
        rate = {'status': 'available', 'input_per_million': .1, 'output_per_million': .2,
                **{k: self.config['models'][0][k] for k in ('provider','model','base_url')}}
        write_json(self.state / 'prices.json', {'fetched_at': now(), 'models': {'glm-5.3-flash': rate}})
        self.case = check_case(prepare(self.state, self.repo, self.base, self.head, 'example'))

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], stderr=subprocess.DEVNULL).decode().strip()

    def saved(self, smoke=False, assessed=False):
        model = self.config['models'][0]
        fp = fingerprint(model, self.config['limits'])
        identity = 'smoke-fixture' if smoke else attempt_identity(self.case, fp, self.config['limits'], 0)
        area = self.state / 'attempts' / identity[:20]
        result = {'model_id': model['id'], 'case_id': 'setup-smoke' if smoke else 'example',
                  'mode': 'smoke' if smoke else 'historical', 'status': 'format_valid',
                  'findings': [], 'cost_complete': True, 'cost_estimate_usd': .01,
                  'usage': {'input_tokens': 100, 'output_tokens': 10, 'calls': 1}}
        write_json(area / 'receipt.json', {'identity': identity, 'state': 'finished',
                   'model': model, 'case': self.case, 'limits': self.config['limits'],
                   'smoke_for': fp if smoke else None})
        write_json(area / 'result.json', result)
        if assessed:
            from review_evals.grading import packet, save
            value = packet(self.state, area)['template']
            value.update(assessed_by='Fixture guide', summary='No findings; detection unmeasured')
            write_json(self.state / 'grade.json', value)
            save(self.state, area, self.state / 'grade.json')
        return area

    def test_suggestions_pin_parents_and_do_not_claim_verified_bugs(self):
        (self.repo / '.env').write_text('DUMMY=fixture\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'do not select secret change')
        result = samples(self.repo)
        self.assertEqual(len(result['suggestions']), 1)
        self.assertEqual(result['suggestions'][0]['head'], self.head)
        self.assertEqual(result['suggestions'][0]['base'], self.base)
        self.assertEqual(result['suggestions'][0]['reference_status'], 'unverified')
        self.assertEqual(len(result['skipped']), 1)
        with self.assertRaises(ValueError):
            samples(self.repo, 0)

    def test_status_tracks_smoke_review_assessment_and_done_without_calls(self):
        self.assertEqual(status(self.root / 'empty')['stage'], 'setup')
        self.assertEqual(status(self.state)['stage'], 'smoke')
        self.saved(smoke=True)
        self.assertEqual(status(self.state)['stage'], 'run')
        self.saved()
        self.assertEqual(status(self.state)['stage'], 'assessment')
        self.saved(assessed=True)
        self.assertEqual(status(self.state)['stage'], 'report')
        self.config['limits']['steps'] = 12
        write_json(self.state / 'config.json', self.config)
        self.assertEqual(status(self.state)['stage'], 'smoke')

    def test_sampler_skips_dependency_and_docs_only_but_keeps_mixed_code_changes(self):
        for name in ('go.mod', 'README.md', 'generated/types.ts'):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture\n')
            self.git('add', '.')
            self.git('commit', '-qm', 'maintenance')
        result = samples(self.repo)
        self.assertEqual([r['head'] for r in result['suggestions']], [self.head])
        self.assertEqual(len(result['skipped']), 3)
        (self.repo / 'app.py').write_text('value = 3\n')
        (self.repo / 'go.mod').write_text('changed\n')
        self.git('commit', '-qam', 'mixed behavioral change')
        self.assertEqual(samples(self.repo)['suggestions'][0]['head'], self.git('rev-parse', 'HEAD'))

    def test_search_reaches_older_behavioral_changes_instead_of_padding(self):
        for n in range(41):
            (self.repo / 'README.md').write_text(str(n))
            self.git('add', '.')
            self.git('commit', '-qm', 'documentation')
        shallow = samples(self.repo, history_limit=40)
        self.assertEqual(shallow['suggestions'], [])
        expanded = samples(self.repo)
        self.assertEqual(expanded['history_limit'], 200)
        self.assertEqual([r['head'] for r in expanded['suggestions']], [self.head])
        self.assertTrue(expanded['suggestions'][0]['needs_diff_review'])
        self.assertEqual(expanded['suggestions'][0]['added_lines'], 1)
        with self.assertRaises(ValueError):
            samples(self.repo, history_limit=2001)

    def test_whitespace_hint_is_not_a_claim_of_semantic_equivalence(self):
        (self.repo / 'app.py').write_text('value  =  2\n')
        self.git('commit', '-qam', 'spacing')
        result = samples(self.repo)
        self.assertEqual(result['suggestions'][0]['head'], self.head)
        self.assertTrue(result['suggestions'][1]['whitespace_only_hint'])

    def test_fresh_state_has_no_inherited_experiment_or_approval(self):
        self.saved(smoke=True)
        self.saved(assessed=True)
        old = (self.state / 'config.json').read_bytes()
        fresh = self.root / 'fresh'
        self.assertEqual(status(fresh)['stage'], 'setup')
        write_json(fresh / 'config.json', self.config)
        prepare(fresh, self.repo, self.base, self.head, 'example')
        self.assertEqual(status(fresh)['completed_attempts'], 0)
        self.assertFalse(any(status(fresh)['smoke_passed'].values()))
        self.assertEqual((self.state / 'config.json').read_bytes(), old)

    @patch('review_evals.engine.doctor', return_value=[{'name':'fixture','ok':True}])
    @patch('review_evals.review.doctor', return_value=[{'name':'fixture','ok':True}])
    def test_approved_pilot_schedules_entire_sample(self, *_):
        prepare(self.state, self.repo, self.base, self.head, 'second')
        self.saved(smoke=True)
        self.saved(assessed=True)
        with patch('review_evals.pilot.execute') as execute:
            result = pilot(self.state, run=True)
            self.assertEqual(result['scope'], 'all_cases')
            execute.assert_called_once_with(self.state, self.config)
        self.assertEqual(status(self.state)['stage'], 'run')

    @patch('review_evals.engine.doctor', return_value=[{'name':'fixture','ok':True}])
    def test_execution_failure_stops_full_batch(self, *_):
        prepare(self.state, self.repo, self.base, self.head, 'second')
        self.saved(smoke=True)
        with patch('review_evals.pilot.execute', side_effect=ValueError('review incomplete')) as execute:
            with self.assertRaisesRegex(ValueError, 'review incomplete'):
                pilot(self.state, run=True)
            self.assertEqual(execute.call_count, 1)
            execute.assert_called_once_with(self.state, self.config)

    def test_status_distinguishes_active_run_from_abandoned_attempt(self):
        import fcntl
        write_json(self.state / 'attempts/unfinished/receipt.json',
                   {'identity':'unfinished','state':'running'})
        with (self.state / 'pilot.lock').open('a+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(status(self.state)['stage'], 'running')
        self.assertEqual(status(self.state)['stage'], 'inspect')

    @patch('review_evals.engine.doctor', return_value=[{'name':'fixture','ok':True}])
    def test_plan_makes_no_inference(self, doctor):
        with patch('review_evals.pilot.execute') as execute:
            planned = pilot(self.state)
            self.assertEqual(planned['total_budget_usd'], 5)
            self.assertIn('excluded', planned['assessment'])
            self.assertEqual(doctor.call_args.args[0]['models'], self.config['models'])
            self.assertEqual(planned['mode'], 'plan_only')
            execute.assert_not_called()

    @patch('review_evals.engine.doctor', return_value=[{'name':'fixture','ok':True}])
    @patch('review_evals.review.doctor', return_value=[{'name':'fixture','ok':True}])
    def test_guide_assessment_needs_no_live_prices_or_further_approval(self, *_):
        self.saved(smoke=True)
        self.saved()
        output = pilot(self.state, run=True)
        self.assertEqual(output['status'], 'assessment')
        self.assertIn('without asking for permission', output['next'])
        (self.state / 'prices.json').unlink()
        self.assertEqual(status(self.state)['stage'], 'assessment')
        self.saved(assessed=True)
        self.assertEqual(status(self.state)['stage'], 'report')

    @patch('review_evals.engine.doctor', return_value=[{'name':'fixture','ok':True}])
    def test_smoke_failure_prevents_all_real_reviews(self, doctor):
        with patch('review_evals.pilot.execute', side_effect=ValueError('smoke failed')) as execute:
            with self.assertRaisesRegex(ValueError, 'smoke failed'):
                pilot(self.state, run=True)
            self.assertEqual(execute.call_count, 1)
            self.assertTrue(execute.call_args.kwargs['smoke'])
            self.assertTrue((self.state / 'reports/index.html').exists())

    @patch('review_evals.engine.doctor', return_value=[{'name':'fixture','ok':True}])
    @patch('review_evals.review.doctor', create=True)
    def test_resume_reuses_paid_reviews_and_assessments(self, unused, doctor):
        # execute resolves doctor from its engine import in cli.
        unused.return_value = [{'name':'fixture','ok':True}]
        self.saved(smoke=True)
        self.saved(assessed=True)
        with patch('review_evals.review.run_job') as run_job:
            result = pilot(self.state, run=True)
            self.assertEqual(result['status'], 'complete')
            run_job.assert_not_called()

    @patch('review_evals.engine.doctor', return_value=[{'name':'API key','ok':False}])
    def test_missing_credentials_stop_before_smoke(self, doctor):
        with patch('review_evals.pilot.execute') as execute:
            with self.assertRaisesRegex(ValueError, 'Preflight blocked'):
                pilot(self.state, run=True)
            execute.assert_not_called()

    def test_api_baseline_jobs_validate_without_credentials_or_model_calls(self):
        from review_evals.engine import build_task, job_config, validate_job
        task = build_task(self.state / 'cases/example', self.root / 'baseline-task')
        for name in ('claude-sonnet-5-5', 'gpt-6.1-sol'):
            config = initial_config([name], 10)
            job = job_config(task, config['models'][0], config['limits'], self.root / name)
            validate_job(job, task)
            self.assertIn('ReviewOpenCode', job['agents'][0]['import_path'])
            self.assertEqual(job['agents'][0]['model_api_key_name'], config['models'][0]['key_env'])

    def test_report_does_not_rank_empty_or_incomplete_reviews_as_good(self):
        records = [{'case_id':'<change>', 'model_id':'A', 'status':'format_valid', 'mode':'live',
                    'findings':[], 'cost_complete':True, 'cost_estimate_usd':.1,
                    'usage':{'input_tokens':100,'output_tokens':20},
                    'guide_assessment':{'findings':[],'known_issues':[]}},
                   {'case_id':'<change>', 'model_id':'B', 'status':'failed','mode':'live',
                    'findings':[], 'error':'<script>bad</script>', 'cost_complete':False}]
        output = overview(records)
        self.assertIn('detection unmeasured', output)
        self.assertIn('Inspect incomplete reviews', output)
        self.assertIn('Incomplete receipts', output)
        self.assertIn('&lt;script&gt;', output)
        self.assertNotIn('<script>', output)
        self.assertNotIn('winner', output)

    def test_literal_dictionary_normalization_is_data_only_and_final_only(self):
        text = "Note.\n{'summary': 'A quoted \\\'value\\\'', 'limitations': [], 'findings': []}"
        review = final_review([{'type':'result','result':text}], {'files':{},'before_files':{}})
        self.assertEqual(review['summary'], "A quoted 'value'")
        self.assertEqual(review['output_format'], 'literal_dictionary_with_preamble')
        for invalid in [text + '\ntrailing text', text + text, text[:-1],
                        "{'summary': __import__('os').getcwd(), 'limitations': [], 'findings': []}",
                        "{'summary': 'ok', 'limitations': set(), 'findings': []}"]:
            with self.assertRaises(ValueError):
                final_review([{'type':'result','result':invalid}], {'files':{},'before_files':{}})

    def test_review_cache_depends_on_review_behavior_not_report(self):
        model = self.config['models'][0]
        original = Path.read_bytes
        def changed(path):
            data = original(path)
            return data+b'\n# fixture change' if path.name in ('report.py','grading.py','contract.py','pilot.py') else data
        before = fingerprint(model, self.config['limits'])
        with patch.object(Path, 'read_bytes', changed):
            self.assertEqual(before, fingerprint(model, self.config['limits']))
    @patch('review_evals.review.doctor', return_value=[])
    def test_only_effective_instructions_change_review_and_plan_identity(self, _):
        from review_evals import prompts
        from review_evals.experiment import scope_digest
        from review_evals.common import read_json
        prices = read_json(self.state / 'prices.json')
        model = self.config['models'][0]
        limits = self.config['limits']

        def keys(kind):
            case = dict(self.case, kind=kind)
            identity = attempt_identity(case, fingerprint(model, limits), limits, 0)
            return identity, scope_digest(self.state, self.config, [(None, case)], prices)

        pr, security = keys('pr'), keys('security')
        self.saved(smoke=True)
        self.saved(assessed=True)
        pilot(self.state)
        with patch.object(prompts, 'SECURITY_REVIEW', 'changed security instructions'):
            self.assertEqual(keys('pr'), pr)
            for old, new in zip(security, keys('security')):
                self.assertNotEqual(old, new)
            self.assertEqual(status(self.state)['stage'], 'report')
            with patch('review_evals.review.run_job') as run:
                self.assertEqual(pilot(self.state, run=True)['status'], 'complete')
                run.assert_not_called()
        with patch.object(prompts, 'PR_REVIEW', 'changed PR instructions'):
            self.assertEqual(keys('security'), security)
            for old, new in zip(pr, keys('pr')):
                self.assertNotEqual(old, new)
        with patch.object(prompts, 'requirements', return_value='changed writing instructions'):
            self.assertNotEqual(pr, keys('pr'))
            self.assertNotEqual(security, keys('security'))

    def test_mixed_reviews_rejected_before_sampling_or_execution(self):
        from review_evals.review import selected_cases, smoke_case
        with self.assertRaisesRegex(ValueError, 'separate --state'):
            prepare(self.state, self.repo, self.base, self.head, 'second', 'security')
        self.assertFalse((self.state / 'cases/second').exists())
        other = prepare(self.root / 'second-state', self.repo, self.base, self.head, 'second', 'security')
        other.rename(self.state / 'cases/second')
        for operation in (selected_cases, smoke_case, status):
            with self.assertRaisesRegex(ValueError, 'separate --state'):
                operation(self.state)
        self.assertFalse((self.state / 'smoke-case').exists())

    @patch('review_evals.review.doctor', return_value=[])
    def test_completed_reviews_remain_readable_after_prompt_change(self, _):
        from review_evals.experiment import execute
        from review_evals.report import render
        self.saved(smoke=True)
        self.saved(assessed=True)
        with patch('review_evals.prompts.PR_REVIEW', 'new PR instructions'):
            progress = status(self.state)
            self.assertTrue(progress['previous_reviewer'])
            self.assertEqual(progress['stage'], 'report')
            self.assertIn('Guide-led assessment', render(self.state).read_text())
            with patch('review_evals.review.run_job') as run:
                with self.assertRaisesRegex(ValueError, 'earlier reviewer'):
                    pilot(self.state, run=True)
                with self.assertRaisesRegex(ValueError, 'earlier reviewer'):
                    execute(self.state, self.config)
                run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
