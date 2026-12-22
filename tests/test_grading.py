import copy
import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from review_evals.cases import prepare, check_case
from review_evals.common import write_json, read_json
from review_evals.cli import main
from review_evals.grading import packet, save, load
from review_evals.report import render


class GradingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        repo = self.root / 'repo'
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(['git', '-C', str(repo), *args], stderr=subprocess.DEVNULL).decode().strip()
        git('init', '-q')
        git('config', 'user.email', 'fixture@example.invalid')
        git('config', 'user.name', 'Fixture')
        (repo / 'app.py').write_text('value = 1\n')
        git('add', '.')
        git('commit', '-qm', 'base')
        base = git('rev-parse', 'HEAD')
        (repo / 'app.py').write_text('value = 2\n')
        git('commit', '-qam', 'change')
        self.case = check_case(prepare(self.root, repo, base, 'HEAD', 'example'))
        self.attempt = self.root / 'attempts' / 'fixture'
        self.result = {'case_id':'example', 'model_id':'fixture', 'mode':'historical',
                       'status':'format_valid', 'findings':[{'id':'F1','title':'Example issue',
                           'file':'app.py','line':1,'end_line':1,'side':'head','severity':'medium',
                           'root_cause':'Example mechanism','evidence':'Example evidence'}],
                       'cost_complete':True,'cost_estimate_usd':.1,
                       'usage':{'input_tokens':100,'output_tokens':20}}
        write_json(self.attempt / 'result.json', self.result)
        write_json(self.attempt / 'receipt.json', {'case':self.case})
        self.refs = {'case_fingerprint':self.case['fingerprint'], 'issues':[
            {'id':'R1', 'title':'Verified issue', 'reason':'Fixture repair evidence',
             'sources':['https://example.invalid/fix']}]}

    def tearDown(self):
        self.tmp.cleanup()

    def value(self, known=False):
        if known:
            write_json(self.root / 'references/example.json', self.refs)
        value = packet(self.root, self.attempt)['template']
        value.update(assessed_by='Fixture guide', summary='Evidence supports finding')
        value['findings'][0].update(verdict='supported', reason='Pinned code shows the mechanism',
            citations=[{'side':'head','file':'app.py','line':1,'end_line':1}])
        if known:
            value['known_issues'][0].update(outcome='found', finding_ids=['F1'], reason='Same mechanism')
        return value

    def persist(self, value):
        file = self.root / 'grade.json'
        write_json(file, value)
        return save(self.root, self.attempt, file)

    def test_known_issue_assessment_and_report(self):
        saved = self.persist(self.value(known=True))
        html = render(self.root).read_text()
        self.assertIn('1/1 found', html)
        self.assertIn('Guide-led assessment', html)
        self.assertIn('F1: supported', html)
        self.assertIn('app.py:1', html)
        self.assertIn('excluded from measured evaluation costs', html)
        self.assertNotIn('Assessment calls: 0', html)
        self.assertIsNone(read_json(saved)['cost_estimate_usd'])
        self.assertEqual(read_json(self.attempt / 'result.json'), self.result)
        self.assertEqual(load(self.root, self.result)['method'], 'guide')

    def test_unverified_sample_has_no_invented_known_bug_score(self):
        value = self.value()
        self.assertEqual(value['known_issues'], [])
        self.persist(value)
        html = render(self.root).read_text()
        self.assertNotIn('Known issues found', html)
        self.assertNotIn('1/1 found', html)

    def test_empty_review_can_miss_but_cannot_find_reference(self):
        self.result['findings'] = []
        write_json(self.attempt / 'result.json', self.result)
        write_json(self.root / 'references/example.json', self.refs)
        value = packet(self.root, self.attempt)['template']
        value.update(assessed_by='Fixture guide', summary='Known issue missed')
        value['known_issues'][0].update(outcome='missed', reason='No finding reports this mechanism')
        self.persist(value)
        html = render(self.root).read_text()
        self.assertIn('0/1 found · 1 missed', html)
        value['known_issues'][0].update(outcome='found', finding_ids=['invented'])
        with self.assertRaises(ValueError):
            self.persist(value)

    def test_revisions_preserved_and_changed_reference_requires_new_grade(self):
        value = self.value(known=True)
        first = self.persist(value)
        value['summary'] = 'Revised conclusion after inspection'
        second = self.persist(value)
        self.assertNotEqual(first, second)
        self.assertTrue(first.exists())
        self.assertEqual(load(self.root, self.result)['summary'], value['summary'])
        self.refs['issues'][0]['reason'] = 'Clarified reference evidence'
        write_json(self.root / 'references/example.json', self.refs)
        self.assertIsNone(load(self.root, self.result))
        with self.assertRaisesRegex(ValueError, 'current reference set'):
            self.persist(value)

    def test_grades_cover_all_findings_and_references_and_bind_to_snapshot(self):
        original = self.value(known=True)
        mutations = [lambda v:v.update(review_digest='wrong'),
                     lambda v:v.update(case_fingerprint='wrong'),
                     lambda v:v.update(findings=[]),
                     lambda v:v.update(known_issues=[]),
                     lambda v:v['findings'][0].update(verdict='supported', citations=[]),
                     lambda v:v['findings'][0]['citations'][0].update(line=2),
                     lambda v:v['findings'][0]['citations'][0].update(file='../outside'),
                     lambda v:v['known_issues'][0].update(outcome='missed')]
        for mutate in mutations:
            value = copy.deepcopy(original)
            mutate(value)
            with self.assertRaises(ValueError):
                self.persist(value)
        (self.root / 'cases/example/source/app.py').write_text('modified\n')
        with self.assertRaises(ValueError):
            self.persist(original)

    def test_unclear_and_escaped_reason_need_no_brittle_quote_matching(self):
        value = self.value()
        value['findings'][0].update(verdict='unclear', citations=[],
                                  reason='Dependency behavior unavailable <script>')
        self.persist(value)
        html = render(self.root).read_text()
        self.assertIn('F1: unclear', html)
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('<script>', html)

    def test_grade_cli_prepares_template_and_saves_report_without_credentials(self):
        value = self.value()
        file = self.root / 'submitted.json'
        write_json(file, value)
        args = ['--state', str(self.root), 'grade', '--attempt', str(self.attempt)]
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(args), 0)
        self.assertEqual(json.loads(output.getvalue())['template']['findings'][0]['id'], 'F1')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main([*args, '--file', str(file)]), 0)
        self.assertTrue(Path(json.loads(output.getvalue())['report']).exists())


if __name__ == '__main__':
    unittest.main()
