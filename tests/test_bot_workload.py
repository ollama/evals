"""Offline working-app lifecycle through the same CLI used by the guide."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from review_evals.cli import main
from review_evals.common import now, read_json, write_json
from review_evals.bots.meter import response_receipt
from review_evals.outcomes import blocks_run

# A test process speaking the public contract. No product integration or provider account.
DRIVER = """#!/usr/bin/env python3
import json, sys, os
from urllib.request import urlopen, Request
p = json.load(sys.stdin)
assert p['protocol'] == 1 and 'OLLAMA_API_KEY' not in os.environ
assert not any(k in p for k in ('criteria','references','driver'))
turns = []
for q in p['turns']:
    body = {'model':p['model'], 'stream':False, 'messages':[{'role':'user','content':q}]}
    req = Request(p['provider_url']+'/api/chat', data=json.dumps(body).encode())
    with urlopen(req, timeout=5) as reply:
        frame = json.load(reply)
    turns.append({'question':q,'answer':frame['message']['content']})
    if frame.get('done_reason') == 'length':
        if p['target'].get('broken_driver'):
            sys.exit(1)
        print(json.dumps({'protocol':1, 'outcome':'incomplete','reason':'output_limit',
                          'turns':turns,'evidence':{'observed':True}}))
        sys.exit(0)
print(json.dumps({'protocol':1, 'turns':turns,'evidence':{'observed':True}}))
"""


class BotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.root = self.work / 'experiment'
        self.driver = self.work / 'driver'
        self.driver.write_text(DRIVER)
        self.driver.chmod(0o700)
        self.spec = {'id':'conversation','app_revision':'fixture-v1','driver':'driver','target':{},
                     'turns':['First?','Follow-up?'],'criteria':['Supported by the evidence.'],
                     'reference_files':['private.txt'], 'meter_port':0}
        (self.work / 'private.txt').write_text('HIDDEN_REFERENCE')
        self.spec_path = self.work / 'case.json'
        write_json(self.spec_path, self.spec)
        self.cmd('init','--kind','tool-use','--budget-usd','.2')
        self.cmd('prepare-bot','--file',str(self.spec_path))
        models = read_json(self.root/'config.json')['models']
        rates = {m['id']:{**{k:m[k] for k in ('provider','model','base_url')},'status':'available',
                          'input_per_million':.3,'output_per_million':1.2} for m in models}
        write_json(self.root/'prices.json',{'fetched_at':now(),'models':rates})
        self.calls = []
        self.receipts = True
        self.truncate = False
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {'OLLAMA_API_KEY':'unit-test-placeholder'}).start()
        patch('review_evals.bots.meter.provider_request', side_effect=self.reply).start()

    def reply(self, route, body, model, timeout):
        self.assertNotIn('HIDDEN_REFERENCE', str(body))
        self.calls.append((model['id'],body['messages'][0]['content']))
        result = {'model':model['model'],'done':True,'message':{'content':'fixture reply'},
                  'prompt_eval_count':11,'eval_count':3}
        if not self.receipts and body['messages'][0]['content'] != 'Reply with OK.':
            del result['eval_count']
        if self.truncate and model['id']=='glm-5.3-flash' and body['messages'][0]['content']=='Follow-up?':
            result.update(done_reason='length', message={'content':'partial reply'}, eval_count=body['options']['num_predict'])
        return 'application/json',json.dumps(result).encode()

    def cmd(self, *args, success=True):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(['--state', str(self.root), *args])
        if success:
            self.assertEqual(code,0,stderr.getvalue())
        else:
            self.assertNotEqual(code,0)
        return stdout.getvalue() if success else stderr.getvalue()

    def test_repeats_are_planned_metered_graded_and_reused(self):
        original = json.loads(self.cmd('pilot'))
        config = read_json(self.root/'config.json')
        config['repeats'] = 2
        write_json(self.root/'config.json', config)
        plan = json.loads(self.cmd('pilot'))
        self.assertEqual(plan['planned_attempts'], 4)
        self.assertGreater(plan['conservative_allowance_usd'], original['conservative_allowance_usd'])
        self.assertLess(plan['conservative_allowance_usd'], 2*original['conservative_allowance_usd'])
        self.cmd('pilot','--run')
        self.assertEqual(len(self.calls), 10)
        for path in (self.root/'attempts').glob('*/result.json'):
            result = read_json(path)
            if result['mode'] == 'smoke':
                continue
            grade = json.loads(self.cmd('grade','--attempt',str(path.parent)))['template']
            grade['assessed_by'] = 'Fixture grader'
            missed = result['model_id'] == 'glm-5.3-flash' and result['repeat'] == 2
            grade['criteria'][0].update(verdict='fail' if missed else 'pass', reason='Fixture evidence')
            write_json(self.work/'grade.json', grade)
            self.cmd('grade','--attempt',str(path.parent),'--file',str(self.work/'grade.json'))
        self.cmd('pilot','--run')
        self.assertEqual(len(self.calls), 10)
        metrics = read_json(self.root/'reports/results.json')['comparison']
        self.assertEqual([r['consistent'] for r in metrics['models']], [1, 0])
        self.assertEqual([r['passed'] for r in metrics['models']], [2, 1])

    def test_from_plan_through_private_grading_and_resume(self):
        plan = json.loads(self.cmd('pilot'))
        self.assertEqual(plan['starting_shortlist'], read_json(self.root/'config.json')['shortlist'])
        self.assertEqual(plan['models'], ['glm-5.3-flash', 'glm-5.3'])
        self.assertEqual(plan['sample'][0]['app_revision'],'fixture-v1')
        self.assertEqual(self.calls,[])
        self.cmd('pilot','--run')
        self.assertEqual(len(self.calls),6)
        self.assertEqual([q for _,q in self.calls[:2]],['Reply with OK.']*2)
        for receipt in (self.root/'attempts').glob('*/receipt.json'):
            result = read_json(receipt.parent/'result.json')
            if result['mode']=='smoke':
                continue
            self.assertEqual(result['evidence']['app'],{'observed':True})
            self.assertEqual(result['usage'],{'input_tokens':22,'output_tokens':6,'calls':2})
            packet = json.loads(self.cmd('grade','--attempt',str(receipt.parent)))
            grade = packet['template']
            self.assertEqual(packet['references']['private.txt'],'HIDDEN_REFERENCE')
            grade['assessed_by']='test guide'
            grade['criteria'][0].update(verdict='pass',reason='Both fixture replies and the saved observation match.')
            path=self.work/'grade.json'
            write_json(path,grade)
            self.cmd('grade','--attempt',str(receipt.parent),'--file',str(path))
        self.cmd('pilot','--run')
        self.assertEqual(len(self.calls),6)
        self.assertEqual(json.loads(self.cmd('status'))['stage'],'report')
        self.cmd('report')
        self.assertIn('1 pass',(self.root/'reports/index.html').read_text())
        exported = read_json(self.root/'reports/results.json')['records']
        self.assertEqual(len(exported),4)
        html = (self.root/'reports/index.html').read_text()
        for private_text in ('First?', 'fixture reply', 'HIDDEN_REFERENCE', 'test guide',
                             'Both fixture replies', 'Supported by the evidence.', 'observed'):
            self.assertNotIn(private_text, html)
            self.assertNotIn(private_text, json.dumps(exported))
        bot_records = [r for r in exported if r['mode'] == 'bot']
        for r in bot_records:
            run_id = r['run_id']
            self.assertIn(f'data-local-transcript="{run_id}"', html)
            transcript = self.root / 'attempts' / run_id / 'transcript.html'
            self.assertEqual(transcript.stat().st_mode & 0o777, 0o600)
            private = transcript.read_text()
            self.assertIn(r['model_id'], private)
            self.assertIn('First?', private)
            self.assertIn('fixture reply', private)
            self.assertIn('id="checks"', private)
            self.assertIn('Supported by the evidence.', private)
            self.assertIn('Both fixture replies', private)
            self.assertIn(f'data-local-transcript="{run_id}" data-section="checks"', html)
            self.assertNotIn('HIDDEN_REFERENCE', private)
        self.assertEqual(len({r['run_id'] for r in bot_records}), 2)
        self.assertFalse(any('run_id' in r for r in exported if r['mode'] == 'smoke'))
        self.assertIn('href="#run-details"', html)
        self.assertEqual({r['case_id'] for r in exported}, {'Setup', 'Conversation 1'})


    def test_missing_receipt_blocks_following_model_and_resume(self):
        self.receipts=False
        self.cmd('pilot','--run',success=False)
        self.assertEqual(len(self.calls),3)
        failed=[read_json(p) for p in (self.root/'attempts').glob('*/result.json') if read_json(p)['mode']=='bot']
        self.assertEqual(len(failed),1)
        self.assertTrue(blocks_run(failed[0]))
        self.assertFalse(failed[0]['cost_complete'])
        self.cmd('pilot','--run',success=False)
        self.assertEqual(len(self.calls),3)

    def test_accounted_truncated_reply_preserves_evidence_and_continues(self):
        self.truncate = True
        self.cmd('pilot','--run')
        attempts = [read_json(p) for p in (self.root/'attempts').glob('*/result.json')]
        cases = {r['model_id']: r for r in attempts if r['mode']=='bot'}
        failed = cases['glm-5.3-flash']
        self.assertFalse(blocks_run(failed))
        self.assertEqual(failed['status'], 'failed')
        self.assertEqual(failed['failure_scope'], 'case')
        self.assertEqual(failed['incomplete_reason'], 'output_limit')
        self.assertEqual(failed['call_receipts'][-1]['finish_reason'], 'length')
        self.assertEqual(failed['usage']['output_tokens'], 2051)
        self.assertGreater(failed['cost_estimate_usd'], 0)
        self.assertEqual([t['answer'] for t in failed['evidence']['turns']], ['fixture reply','partial reply'])
        self.assertEqual(cases['glm-5.3']['status'], 'format_valid')
        self.cmd('pilot','--run')
        self.assertEqual(len(self.calls), 6)
        html = (self.root/'reports/index.html').read_text()
        self.assertIn('Incomplete · Output limit reached', html)
        self.assertIn('Attempts that did not complete</th><td>0</td><td>1', html)
        self.assertNotIn('partial reply', html)

    def test_crashed_driver_after_length_receipt_still_blocks(self):
        self.spec.update(id='a-broken', target={'broken_driver': True})
        write_json(self.spec_path, self.spec)
        self.cmd('prepare-bot','--file',str(self.spec_path))
        self.truncate = True
        self.cmd('pilot','--run',success=False)
        failed = next(read_json(p) for p in (self.root/'attempts').glob('*/result.json')
                      if read_json(p)['status']=='failed')
        self.assertTrue(blocks_run(failed))
        self.assertEqual(failed['failure_scope'], 'runner')
        self.assertIn('output limit on the last metered call', failed['error'])
        self.assertEqual(len(self.calls), 4)

    def test_planned_case_cannot_change_silently(self):
        self.cmd('pilot')
        self.spec['id']='another'
        write_json(self.spec_path,self.spec)
        self.cmd('prepare-bot','--file',str(self.spec_path))
        self.assertIn('scope',self.cmd('pilot','--run',success=False))
        self.assertEqual(self.calls,[])

    def test_budget_and_driver_changes_block_work(self):
        config=read_json(self.root/'config.json')
        config['budget_usd']=.0000001
        write_json(self.root/'config.json',config)
        self.assertIn('Budget',self.cmd('pilot','--run',success=False))
        self.assertEqual(self.calls,[])
        self.driver.write_text(DRIVER+'\n')
        self.assertIn('driver changed',self.cmd('pilot','--run',success=False).lower())
        self.assertEqual(self.calls,[])
        self.assertIn('driver changed',self.cmd('run','--dry-run',success=False).lower())

    def test_invalid_turn_or_public_title_cannot_be_frozen(self):
        self.spec['id'] = 'another'
        check = {'report_label':'First response', 'criterion':'Gives the documented answer.'}
        for turn in (0, 3, True, 1.5, None):
            self.spec['criteria'] = [{**check, 'turn':turn}]
            write_json(self.spec_path, self.spec)
            self.assertIn('turn', self.cmd('prepare-bot','--file',str(self.spec_path),success=False))
        self.spec.update(criteria=[check], report_title='two\nlines')
        write_json(self.spec_path, self.spec)
        self.assertIn('title', self.cmd('prepare-bot','--file',str(self.spec_path),success=False))
        self.assertFalse((self.root/'cases'/'another').exists())

    def test_export_omits_private_labels_and_errors_even_for_interrupted_runs(self):
        from review_evals.bots.report import document, export_records

        record = {'model_id': 'private-deployment-name', 'case_id': 'private-customer-id',
                  'mode': 'bot', 'status': 'interrupted', 'error': 'private-provider-message',
                  'evidence': {'email': 'customer@example.test'},
                  'usage': {'input_tokens': 10, 'extra': 'private-extra'}}
        public = export_records([record])
        rendered = document(public) + json.dumps(public)
        for text in ('private-', 'customer@example.test'):
            self.assertNotIn(text, rendered)
        self.assertIn('Incomplete', rendered)
        self.assertEqual(public[0]['model_id'], 'Model 1')

    def test_private_transcript_escapes_app_text_and_handles_partial_turns(self):
        from review_evals.bots.transcript import write_transcript
        area = self.work / ('a' * 20)
        area.mkdir()
        write_json(area/'evidence.json', {'turns': [{'question': '<script>alert(1)</script>'}]})
        self.assertEqual(write_transcript(area, {'mode': 'interrupted'}), area.name)
        output = (area/'transcript.html').read_text()
        self.assertIn('&lt;script&gt;', output)
        self.assertNotIn('<script>', output)
        self.assertIn('No message recorded.', output)

    def test_document_search_case_publishes_only_its_declared_check_names(self):
        self.spec.update(id='source-lookup', report_title='Invitation & renewal', criteria=[
            {'report_label':'Answer accuracy', 'turn':1, 'criterion':'Gives the account-specific answer.'},
            {'report_label':'Source citation', 'criterion':'Cites the private account handbook.'}])
        write_json(self.spec_path, self.spec)
        self.cmd('prepare-bot','--file',str(self.spec_path))
        proposed = next(c for c in json.loads(self.cmd('pilot'))['sample'] if c['id']=='source-lookup')
        self.assertEqual(proposed['report_labels'], ['Answer accuracy','Source citation'])
        self.cmd('pilot','--run')
        for path in (self.root/'attempts').glob('*/result.json'):
            result = read_json(path)
            if result['case_id'] != 'source-lookup':
                continue
            grade = json.loads(self.cmd('grade','--attempt',str(path.parent)))['template']
            grade['assessed_by'] = 'Fixture grader'
            self.assertEqual(grade['criteria'][0]['turn'], 1)
            self.assertNotIn('turn', grade['criteria'][1])
            for check in grade['criteria']:
                check.update(verdict='pass', reason='Private evidence for the fixture.')
            if result['model_id']=='glm-5.3-flash':
                grade['criteria'][1]['verdict'] = 'fail'
            write_json(self.work/'grade.json', grade)
            self.cmd('grade','--attempt',str(path.parent),'--file',str(self.work/'grade.json'))
            self.assertIn('Show evidence', (path.parent/'transcript.html').read_text())
            grade['criteria'][0]['turn'] = 2
            write_json(self.work/'grade.json', grade)
            self.assertIn('frozen turn', self.cmd('grade','--attempt',str(path.parent),'--file',str(self.work/'grade.json'),success=False))
        self.cmd('report')
        html = (self.root/'reports/index.html').read_text()
        self.assertIn('Source citation</th><td>Passed</td><td><strong class="problem">Failed', html)
        self.assertIn('Answer accuracy <small>Turn 1</small></th><td>Passed</td><td>Passed', html)
        self.assertIn('Invitation &amp; renewal', html)
        overview = html.split('<article id="run-details"')[0]
        self.assertIn('Graded checks passed</th><td>2 / 2</td><td>1 / 2', overview)
        self.assertIn('Runs awaiting grading</th><td>1</td><td>1', overview)
        self.assertIn('Median attempt time', overview)
        self.assertNotIn('source-lookup', html)
        self.assertNotIn('private account handbook', html)
        self.assertNotIn('Private evidence for the fixture.', html)

    def test_usage_frame_validation(self):
        chunk={'model':'fixture','usage':{'prompt_tokens':19,'completion_tokens':1}}
        raw=b'data: '+json.dumps(chunk).encode()+b'\n\ndata: [DONE]\n'
        self.assertEqual(response_receipt('/v1/chat/completions',{'model':'fixture','stream':True},raw),
                         ({'input_tokens':19,'output_tokens':1}, False))
        with_length = b'data: {"choices":[{"finish_reason":"length"}]}\n\n' + raw
        self.assertTrue(response_receipt('/v1/chat/completions',{'model':'fixture','stream':True},with_length)[1])
        with self.assertRaises(ValueError):
            response_receipt('/v1/chat/completions',{'model':'different','stream':True},raw)
        with self.assertRaises(ValueError):
            response_receipt('/v1/chat/completions',{'model':'fixture','stream':True},raw.split(b'data: [DONE]')[0])
