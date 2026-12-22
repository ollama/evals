import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from review_evals import writing
from review_evals.catalog import initial_config
from review_evals.prompts import prompt, requirements

MODEL = initial_config(['deepseek-v4.1-flash'], 5)['models'][0]
LIMITS = {'output_tokens': 64000, 'timeout_sec': 30}


def tool(name, args, output, status='completed'):
    return {'type': 'tool_use', 'part': {'tool': name, 'state': {'status': status, 'input': args, 'output': output}}}


EVENTS = [tool('read', {'filePath': '/workspace/change.diff'}, '-value = 1\n+value = 2'),
          tool('read', {'filePath': '/workspace/source/app.py', 'offset': 10}, '10: value = 2 ñ'),
          tool('grep', {'pattern': 'value', 'path': '/workspace/source', 'include': '*.py'}, 'Found 1 match'),
          tool('glob', {'pattern': '**/*.py'}, '/workspace/source/app.py'),
          tool('bash', {'command': 'ls'}, 'unavailable tool', status='error'),
          tool('read', {'filePath': '/workspace'}, 'denied by rule', status='error')]


def stream(*chunks):
    lines = ['data: ' + json.dumps(c) + '\n\n' for c in chunks] + ['data: [DONE]\n\n']
    return io.BytesIO(''.join(lines).encode())


class WritingTests(unittest.TestCase):
    def test_request_carries_requirements_and_evidence_but_nothing_that_invites_a_tool_call(self):
        system, user = writing.messages('pr', EVENTS)
        self.assertEqual((system['role'], user['role']), ('system', 'user'))
        packet = json.loads(user['content'])
        self.assertEqual(packet['review_requirements'], requirements('pr'))
        self.assertEqual(packet['evidence'], [
            {'shows': 'File content: /workspace/change.diff', 'content': '-value = 1\n+value = 2'},
            {'shows': 'File content: /workspace/source/app.py from line 10', 'content': '10: value = 2 ñ'},
            {'shows': 'Lines matching "value" in /workspace/source (*.py)', 'content': 'Found 1 match'},
            {'shows': 'Files matching "**/*.py" in the workspace', 'content': '/workspace/source/app.py'}])
        sent = json.dumps([system, user])
        for leak in ('filePath', 'Work in three stages', 'Read surrounding code', 'bash', 'unavailable tool', 'denied by rule'):
            self.assertNotIn(leak, sent)
        for kind in ('pr', 'security'):
            self.assertIn(requirements(kind).split('\n\n', 1)[1], prompt(kind))
            self.assertIn('"findings"', requirements(kind))

    def test_send_reads_a_streamed_reply_and_usage_without_saving_the_key(self):
        reply = stream({'choices': [{'delta': {'content': '{"summary":'}}]},
                       {'choices': [{'delta': {'content': '"ok"}'}, 'finish_reason': 'stop'}]},
                       {'choices': [], 'usage': {'prompt_tokens': 50, 'completion_tokens': 10}})
        with patch.dict('os.environ', {'OLLAMA_API_KEY': 'fixture-secret'}), \
                patch('urllib.request.urlopen', return_value=reply) as opened:
            row = writing.send(MODEL, LIMITS, [{'role': 'user', 'content': 'x'}])
        request = opened.call_args.args[0]
        body = json.loads(request.data)
        self.assertEqual(request.full_url, 'https://ollama.com/v1/chat/completions')
        self.assertEqual(request.get_header('Authorization'), 'Bearer fixture-secret')
        self.assertEqual((body['model'], body['max_tokens'], body['reasoning_effort']), (MODEL['model'], 64000, MODEL['effort']))
        self.assertTrue(body['stream_options']['include_usage'])
        self.assertFalse({'tools', 'tool_choice'} & set(body))
        self.assertEqual((row['status'], row['content'], row['finish_reason'], row['tool_call']), ('received', '{"summary":"ok"}', 'stop', False))
        self.assertEqual(row['usage'], {'prompt_tokens': 50, 'completion_tokens': 10})
        self.assertNotIn('fixture-secret', json.dumps(row))
        called = stream({'choices': [{'delta': {'tool_calls': [{'index': 0}]}, 'finish_reason': 'tool_calls'}]})
        with patch('urllib.request.urlopen', return_value=called):
            self.assertTrue(writing.send(MODEL, LIMITS, [])['tool_call'])
        with patch('urllib.request.urlopen', side_effect=OSError('refused')):
            failed = writing.send(MODEL, LIMITS, [])
        self.assertEqual((failed['status'], failed['usage']), ('transport_error', None))

    def test_one_reask_only_when_the_reply_has_no_text(self):
        good = {'status': 'received', 'content': '{}', 'tool_call': False, 'finish_reason': 'stop',
                'usage': {'prompt_tokens': 50, 'completion_tokens': 10}}
        call = {**good, 'content': '', 'tool_call': True, 'finish_reason': 'tool_calls'}
        cut = {**good, 'content': '', 'finish_reason': 'length'}
        down = {**good, 'status': 'transport_error', 'content': ''}
        unknown = {**call, 'usage': {}}
        partial = {**call, 'usage': {'prompt_tokens': 50}}
        for replies, expected in (([good], 1), ([call, good], 2), ([call, call, good], 2), ([cut, good], 1), ([down, good], 1),
                                  ([unknown, good], 1), ([partial, good], 1)):
            with tempfile.TemporaryDirectory() as tmp:
                attempt = Path(tmp)
                log = attempt / 'jobs/trial/agent/opencode.txt'
                log.parent.mkdir(parents=True)
                log.write_text('\n'.join(json.dumps(e) for e in EVENTS))
                with patch('review_evals.writing.send', side_effect=list(replies)) as send:
                    self.assertTrue(writing.write_review(attempt, {'kind': 'pr'}, MODEL, LIMITS))
                self.assertEqual(send.call_count, expected)
                self.assertEqual(len(writing.saved(attempt)), expected)
                log.write_text(json.dumps(EVENTS[0]))  # the change was read, but no source
                with patch('review_evals.writing.send') as send:
                    self.assertFalse(writing.write_review(attempt, {'kind': 'pr'}, MODEL, LIMITS))
                    send.assert_not_called()

    def test_total_usage_needs_every_receipt(self):
        explored = {'input_tokens': 100, 'output_tokens': 20, 'reasoning_tokens': 5,
                    'cache_read_tokens': 0, 'cache_write_tokens': 0, 'calls': 3}
        row = {'status': 'received', 'usage': {'prompt_tokens': 50, 'completion_tokens': 10,
               'completion_tokens_details': {'reasoning_tokens': 4}}}
        total = writing.total_usage(explored, [row, row])
        self.assertEqual((total['input_tokens'], total['output_tokens'], total['reasoning_tokens'], total['calls']), (200, 40, 13, 5))
        self.assertEqual(explored['calls'], 3)
        plain = {'status': 'received', 'usage': {'prompt_tokens': 50, 'completion_tokens': 10}}
        self.assertIsNone(writing.total_usage(explored, [plain])['reasoning_tokens'])
        for missing in ({'status': 'transport_error', 'usage': None}, {'status': 'received', 'usage': {'prompt_tokens': 50}}):
            self.assertIsNone(writing.total_usage(explored, [row, missing]))
        self.assertIsNone(writing.total_usage(None, [row]))

    def test_only_ollama_models_on_the_default_runner_are_written_for(self):
        self.assertTrue(writing.eligible(MODEL))
        self.assertFalse(writing.eligible({**MODEL, 'engine': 'claude-code'}))
        self.assertFalse(writing.eligible({**MODEL, 'provider': 'anthropic'}))
