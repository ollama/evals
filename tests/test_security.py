"""Security-specific expectations, using only local fixtures."""
import json
from pathlib import Path
import tempfile
import unittest

from review_evals.common import read_json, write_json
from review_evals.comparison import panel, summarize
from review_evals.prompts import prompt, requirements
from review_evals.report import render
from review_evals.writing import messages


def review(n, issues, findings):
    return dict(model_id='A', case_id='one', repeat=n, mode='historical', status='format_valid',
                guide_assessment=dict(known_issues=[dict(outcome=i) for i in issues],
                                      findings=[dict(verdict=f) for f in findings]))


class SecurityReviewTests(unittest.TestCase):
    def test_security_scope_in_both_review_and_final_writing(self):
        security = prompt('security')
        self.assertIn('Compare the old and new behavior', security)
        self.assertIn('Do not edit files', security)
        for kind in ('pr', 'security', 'smoke'):
            self.assertIn('Use the read tool on /workspace/change.diff', prompt(kind))
            self.assertIn('at least one relevant file', prompt(kind))
            self.assertNotIn('Use the read tool', requirements(kind))
        self.assertNotIn('Compare the old and new behavior', prompt('pr'))
        packet = json.loads(messages('security', [])[1]['content'])
        rules = packet['review_requirements']
        self.assertEqual(rules, requirements('security'))
        self.assertNotIn('Compare the old and new behavior', rules)
        for text in ('protected data or action', 'contrary evidence', 'severity by impact'):
            self.assertIn(text, rules)
            self.assertIn(text, security)
            self.assertNotIn(text, prompt('pr'))

    def test_detection_is_independent_of_pass_and_warning_counts(self):
        runs = [review(1, ['found', 'found'], ['supported', 'unsupported']),
                review(2, ['found', 'missed'], ['supported'])]
        data = summarize(runs, security=True, repeats=2)
        row = data['models'][0]
        self.assertEqual((row['passed'], row['consistent']), (0, 0))
        self.assertEqual(row['security'], dict(found=3, issues=4, unsupported=1, findings=3,
                                               unclear_issues=0, unresolved_findings=0))
        html = panel(data)
        for item in ('Known issues found', '3/4', 'Unsupported findings', '1/3', 'PRs passed every run'):
            self.assertIn(item, html)
        self.assertNotIn('Unsupported findings', panel(summarize(runs, repeats=2)))

    def test_empty_pending_and_incomplete_are_distinct(self):
        empty = review(1, ['missed'], [])
        html = panel(summarize([empty], security=True))
        self.assertIn('No findings', html)
        self.assertIn('0/1', html)
        for run in (dict(empty, guide_assessment=None), dict(empty, status='failed'),
                    dict(empty, uncited_findings=[{}]), review(1, ['unclear'], ['unclear'])):
            self.assertNotIn('No findings', panel(summarize([run], security=True, verified=['one'])))
        self.assertNotIn('No findings', panel(summarize([empty], security=True, repeats=2)))

    def test_security_kind_comes_from_prepared_changes(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            write_json(root/'config.json', dict(shortlist=dict(kind='pr'), models=[dict(id='A')]))
            write_json(root/'cases/one/case.json', dict(kind='security'))
            html = render(root).read_text()
            self.assertIn('<title>Security review</title>', html)
            self.assertIn('Unsupported findings', html)
            self.assertNotIn('Known issues found', html)
            self.assertTrue(read_json(root/'reports/results.json')['comparison']['security'])
            write_json(root/'cases/two/case.json', dict(kind='pr'))
            with self.assertRaisesRegex(ValueError, 'separate --state'):
                render(root)
            self.assertEqual((root/'reports/index.html').read_text(), html)

    def test_security_grading_uses_the_same_template(self):
        from unittest.mock import patch
        from review_evals.grading import packet
        case = dict(kind='pr', id='one', fingerprint='abc')
        result = dict(findings=[], case_id='one', model_id='model', status='format_valid')
        with patch('review_evals.grading.context', return_value=(result, case, Path('one'), None)):
            pr = packet(Path('work'), Path('one'))
            case['kind'] = 'security'
            security = packet(Path('work'), Path('one'))
        self.assertIn('security requirement', security['instructions'])
        self.assertNotIn('security requirement', pr['instructions'])
        self.assertEqual(pr['template'], security['template'])

    def test_security_detection_requires_a_supported_match(self):
        from unittest.mock import patch
        from review_evals.grading import packet, save
        case = dict(kind='security', id='one', fingerprint='abc')
        result = dict(findings=[dict(id='F1')], case_id='one', model_id='model', status='format_valid')
        refs = dict(issues=[dict(id='R1')])
        with tempfile.TemporaryDirectory() as work, patch(
                'review_evals.grading.context', return_value=(result, case, Path('one'), refs)):
            root = Path(work)
            grade = packet(root, root)['template']
            grade.update(assessed_by='fixture', summary='fixture')
            grade['findings'][0].update(reason='Insufficient evidence')
            grade['known_issues'][0].update(outcome='found', finding_ids=['F1'], reason='fixture')
            write_json(root/'grade.json', grade)
            with self.assertRaisesRegex(ValueError, 'supported finding'):
                save(root, root, root/'grade.json')

    def test_setup_requests_both_required_reads(self):
        from review_evals.engine import build_task, make_smoke_case
        from review_evals.contract import check_reads
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            case = make_smoke_case(root)
            task = build_task(case, root/'task')
            instruction = (task/'instruction.md').read_text()
            events = []
            for path in ('/workspace/change.diff', '/workspace/source/arithmetic.py'):
                self.assertIn(path, instruction)
                events.append(dict(type='tool_use', part=dict(tool='read', state=dict(
                    status='completed', input=dict(filePath=path)))))
            with self.assertRaisesRegex(ValueError, 'at least one source file'):
                check_reads(events[:1])
            self.assertEqual(len(check_reads(events)), 2)
            for kind in ('pr', 'security'):
                self.assertNotIn('arithmetic.py', prompt(kind))
