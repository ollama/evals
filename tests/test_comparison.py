"""Offline regression checks for repeat and quality denominators."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest

from review_evals.cli import main
from review_evals.catalog import initial_config, validate_config
from review_evals.common import read_json, write_json
from review_evals.comparison import panel, summarize
from review_evals.report import render


def review(case, repeat, issue='found', finding='supported'):
    return dict(model_id='A', case_id=case, repeat=repeat, mode='historical',
                status='format_valid', elapsed_seconds=repeat, cost_estimate_usd=.01,
                cost_complete=True, guide_assessment=dict(
                    known_issues=[dict(outcome=issue)] if issue else [],
                    findings=[dict(verdict=finding)] if finding else []))


class ComparisonTests(unittest.TestCase):
    def test_pinned_revisions_in_review_reports_keep_distinct_ids(self):
        ids = ['deepseek-v4.1-flash', 'deepseek-v4.1-flash-1214']
        config = validate_config(initial_config(ids, 5))
        old, new = config['models']
        self.assertEqual(new, dict(old, id=ids[1], model='deepseek-v4.1-flash:1214'))
        self.assertEqual(old['model'], 'deepseek-v4.1-flash:1017')
        runs = [dict(model_id=m['id'], case_id='one', mode='historical', status='format_valid',
                     repeat=1, findings=[], pricing={'model': m['model']}) for m in (old, new)]
        for kind in ('pr', 'security'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as work:
                root = Path(work)
                write_json(root/'config.json', dict(config, shortlist={'kind': kind}))
                html = render(root, runs).read_text()
                for m in (old, new):
                    name = m['model']
                    self.assertIn(f'<h1>{name} · Run 1</h1>', html)
                    self.assertIn(f'<th scope="col">{name}</th>', html)
                    self.assertIn(f'<td>{name}</td>', html)
                    self.assertEqual(html.count(f'<th scope="row">{name}</th>'), 2)
                data = read_json(root/'reports/results.json')
                self.assertEqual([r['model_id'] for r in data['records']], ids)
                self.assertEqual([r['model'] for r in data['comparison']['models']], ids)
                self.assertIn(new['model'], render(root, runs[:1]).read_text())

    def test_historical_review_uses_saved_version_without_a_catalog_lookup(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            run = dict(model_id='example', case_id='one', mode='historical', status='failed',
                       pricing={'model': 'example:old'})
            write_json(root/'config.json', dict(models=[dict(id='example', model='example:new')]))
            html = render(root, [run]).read_text()
            self.assertIn('example:old', html)
            self.assertNotIn('example:new', html)
            newer = dict(run, pricing={'model': 'example:new'})
            html = render(root, [run, newer]).read_text()
            self.assertIn('<h1>example:old</h1>', html)
            self.assertIn('<h1>example:new</h1>', html)
            self.assertIn('example:new / example:old', html)

    def test_quality_and_completion_have_separate_denominators(self):
        runs = [review('known', i) for i in range(1, 4)]
        runs += [review('ordinary', i, None, None) for i in range(1, 4)]
        runs += [review('other', 1), review('other', 2, 'missed', None),
                 dict(review('other', 3), status='failed', elapsed_seconds=100, cost_estimate_usd=.10)]
        runs.append(dict(review('setup', 1), mode='smoke', cost_estimate_usd=2))
        data = summarize(runs, repeats=3)
        row = data['models'][0]
        self.assertEqual((data['scored_cases'], data['cases']), (2, 3))
        self.assertEqual((row['passed'], row['consistent']), (4, 1))
        self.assertEqual((row['completed'], row['completed_every_time']), (8, 2))
        self.assertAlmostEqual(row['mean_cost'], .02)
        self.assertEqual(row['median_seconds'], 2)
        html = panel(data)
        for text in ('4/6', '1/2', '2/3', '8/9', '3/3 completed', '1 failed', '1 incomplete'):
            self.assertIn(text, html)

    def test_all_issues_and_findings_must_be_resolved(self):
        runs = [review('one', 1, finding='unsupported'), review('one', 2, 'unclear'),
                dict(review('one', 3), uncited_findings=[{}]), review('one', 4)]
        runs[-1]['guide_assessment']['known_issues'].append({'outcome': 'missed'})
        row = summarize(runs, repeats=4)['models'][0]
        self.assertEqual(row['consistent'], 0)
        self.assertEqual(row['cells'][0]['counts'], {'unclear': 2, 'failed': 2})

    def test_unverified_empty_or_single_run_does_not_establish_consistency(self):
        data = summarize([review('ordinary', 1, None, None)])
        self.assertIsNone(data['models'][0]['consistent'])
        self.assertNotIn('Runs passed', panel(data))
        self.assertNotIn('PRs completed every run', panel(data))
        self.assertIn('Detection is unmeasured', panel(data))

    def test_no_perfect_score_from_partial_or_ambiguous_history(self):
        first = review('one', 1)
        for runs in ([first], [first, first], [first, dict(review('one', 2), guide_assessment=None)],
                     [first, review('one', 2), review('one', 3)]):
            data = summarize(runs, repeats=2)
            self.assertFalse(data['models'][0]['ready'])
            self.assertIsNone(data['models'][0]['consistent'])
            self.assertIn('data-pass=""', panel(data))
        data = summarize([first], cases=['one', 'unstarted'], models=['A', 'B'])
        self.assertEqual(data['models'][1]['cells'][1]['counts'], {'missing': 1})
        self.assertFalse(data['models'][0]['ready'])

    def test_bot_export_keeps_unstarted_private_and_unavailable_values_unknown(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            write_json(root/'config.json', dict(workload='bot', repeats=2, models=[dict(id='private-model')]))
            for name in ['private-case', 'private-unstarted']:
                write_json(root/'cases'/name/'case.json', {})
            run = dict(model_id='private-model', case_id='private-case', mode='bot', report_title='<Example>',
                       status='format_valid', cost_estimate_usd=.2, cost_complete=True, elapsed_seconds=3,
                       guide_assessment=dict(criteria=[dict(verdict='pass', reason='private-reason')]))
            write_json(root/'attempts'/'one'/'result.json', dict(run, repeat=1))
            write_json(root/'attempts'/'two'/'receipt.json', dict(state='running', repeat=2,
                       model=dict(id='private-model'), case=dict(id='private-case')))
            html = render(root).read_text()
            data = read_json(root/'reports/results.json')
            self.assertNotIn('private-', html + json.dumps(data))
            self.assertIn('&lt;Example&gt;', html)
            self.assertEqual(data['comparison']['cases'], 2)
            row = data['comparison']['models'][0]
            self.assertIsNone(row['mean_cost'])
            self.assertIsNone(row['median_seconds'])
            self.assertIsNone(row['consistent'])

    def test_cli_and_simulated_report(self):
        with tempfile.TemporaryDirectory() as work, redirect_stdout(io.StringIO()):
            root = Path(work)
            for kind in ('pr', 'security', 'tool-use'):
                self.assertEqual(main(['--state', str(root/kind), 'init', '--kind', kind, '--repeats', '3']), 0)
                self.assertEqual(read_json(root/kind/'config.json')['repeats'], 3)
            self.assertEqual(main(['--state', work, 'demo']), 0)
            report = (root/'reports/demo.html').read_text()
            self.assertIn('No model was evaluated', report)
            self.assertIn('data-pass="50 75 80 90 95 100"', report)
            self.assertIn('data-pass="50 75 80"', report)
            self.assertIn('href="#attempt-1"', report)
            self.assertNotIn('<script', report)
            summary = report.split('<section id="overview"', 1)[1]
            self.assertIn('PRs passed every run', summary)
            self.assertIn('Results by PR', summary)
            self.assertNotIn('Results by case', summary)
            self.assertNotIn('Runs completed', summary)
            self.assertEqual(summary.count('<table>'), 2)
            self.assertNotIn('Guide-led assessment', summary)
            self.assertNotIn('Input tokens', summary)
            self.assertIn('id="assessment"', report)
            self.assertIn('id="usage"', report)
            self.assertEqual(report.count('class="view attempt"'), 27)
