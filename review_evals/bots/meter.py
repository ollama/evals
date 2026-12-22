"""Meter the model requests a staging bot makes during one attempt."""
import http.client
import json
import os
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

from ..common import now, write_json
from ..pricing import estimate


def request_body(handler):
    maximum = 4_000_000  # transport bytes, independent of the token planning allowance
    if handler.headers.get('Transfer-Encoding', '').lower() == 'chunked':
        data = bytearray()
        while True:
            size = int(handler.rfile.readline(128).split(b';')[0].strip(), 16)
            if size < 0 or len(data) + size > maximum:
                raise ValueError('Invalid bot request size')
            if not size:
                handler.rfile.readline(128)
                break
            data.extend(handler.rfile.read(size))
            if handler.rfile.read(2) != b'\r\n':
                raise ValueError('Invalid chunked request')
    else:
        size = int(handler.headers.get('Content-Length', 0))
        if not 0 < size <= maximum:
            raise ValueError('Invalid bot request size')
        data = handler.rfile.read(size)
    body = json.loads(data)
    if not isinstance(body, dict):
        raise ValueError('Expected a chat request')
    return body


def provider_request(route, body, model, timeout):
    conn = http.client.HTTPSConnection('ollama.com', timeout=timeout)
    try:
        conn.request('POST', route, body=json.dumps(body).encode(), headers={
            'Content-Type': 'application/json', 'Authorization': 'Bearer ' + os.environ[model['key_env']]})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f'Provider returned HTTP {response.status}')
        return response.getheader('Content-Type', 'application/json'), response.read()
    finally:
        conn.close()


def response_receipt(route, body, raw):
    native = route == '/api/chat'
    if not body.get('stream'):
        frames = [json.loads(raw)]
    elif native:
        frames = [json.loads(line) for line in raw.splitlines() if line.strip()]
    else:
        lines = [line[5:].strip() for line in raw.splitlines() if line.startswith(b'data:')]
        if not lines or lines[-1] != b'[DONE]':
            raise ValueError('Incomplete provider stream')
        frames = [json.loads(line) for line in lines[:-1] if line]
    if not frames or any(not isinstance(f, dict) or f.get('error') for f in frames):
        raise ValueError('Incomplete provider response')
    models = {f.get('model') for f in frames if f.get('model')}
    requested = body['model']
    if not models or not models <= {requested, requested + ':latest'}:
        raise ValueError('Provider returned an unexpected model')
    if native:
        last = frames[-1]
        if not last.get('done'):
            raise ValueError('Incomplete native response')
        sent, written = last.get('prompt_eval_count'), last.get('eval_count')
        output_limit = last.get('done_reason') == 'length'
    else:
        usage = next((f['usage'] for f in reversed(frames) if f.get('usage')), {})
        sent, written = usage.get('prompt_tokens'), usage.get('completion_tokens')
        output_limit = any(isinstance(choice, dict) and choice.get('finish_reason') == 'length'
                           for frame in frames for choice in (frame.get('choices') or []))
    if any(type(n) is not int or n < 0 for n in (sent, written)):
        raise ValueError('Missing provider token counts')
    return {'input_tokens': sent, 'output_tokens': written}, output_limit


class Meter:
    def __init__(self, area, model, limits, rate):
        self.path = area / 'calls.json'
        self.model = model
        self.limits = limits
        self.rate = rate
        self.calls = []
        self.failure = None

    def forward(self, route, body):
        if self.failure:
            raise ValueError(self.failure)
        if route not in ('/api/chat', '/v1/chat/completions'):
            raise ValueError('Unsupported provider route')
        if body.get('model') not in ('byo-candidate', self.model['model']):
            raise ValueError('App requested a different model')
        if len(self.calls) >= self.limits['steps']:
            raise ValueError('Attempt request limit reached')
        body['model'] = self.model['model']
        ceiling = self.limits['output_tokens']
        if route == '/api/chat':
            options = body.setdefault('options', {})
            existing = options.get('num_predict', ceiling)
            options['num_predict'] = min(ceiling, existing) if existing > 0 else ceiling
        else:
            existing = body.pop('max_completion_tokens', body.get('max_tokens', ceiling))
            body['max_tokens'] = min(ceiling, existing)
            if body.get('stream'):
                body['stream_options'] = {'include_usage': True}
        # Reserve one whole call before every send. Context is a planning estimate.
        reserve = estimate({'input_tokens': self.limits['context_tokens'], 'output_tokens': ceiling}, self.rate)
        if sum(c['cost_estimate_usd'] for c in self.calls) + reserve > reserve * self.limits['steps'] + 1e-12:
            raise ValueError('Remaining attempt allowance is insufficient')
        row = {'model': self.model['model'], 'route': route, 'started_at': now()}
        self.calls.append(row)
        write_json(self.path, self.calls)
        start = time.monotonic()
        try:
            content_type, raw = provider_request(route, body, self.model, self.limits['timeout_sec'])
            usage, output_limit = response_receipt(route, body, raw)
            row.update(usage=usage, cost_estimate_usd=estimate(usage, self.rate))
            if output_limit:
                row['finish_reason'] = 'length'
            return content_type, raw
        except Exception as error:
            self.failure = str(error) if isinstance(error, ValueError) else type(error).__name__
            row['error'] = self.failure
            raise
        finally:
            row['seconds'] = round(time.monotonic() - start, 3)
            write_json(self.path, self.calls)

    def totals(self):
        complete = all('usage' in row for row in self.calls)
        known = [row for row in self.calls if 'usage' in row]
        usage = {k: sum(row['usage'][k] for row in known) for k in ('input_tokens', 'output_tokens')}
        usage['calls'] = len(self.calls)
        return {'cost_complete': complete, 'usage': usage,
                'cost_estimate_usd': sum(row['cost_estimate_usd'] for row in known) if complete or known else None}

    @contextmanager
    def listen(self, port):
        meter = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.connection.settimeout(meter.limits['timeout_sec'])
                try:
                    kind, raw = meter.forward(self.path, request_body(self))
                    self.send_response(200)
                    self.send_header('Content-Type', kind)
                    self.send_header('Content-Length', str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except Exception as error:
                    meter.failure = meter.failure or (str(error) if isinstance(error, ValueError) else type(error).__name__)
                    self.send_error(400, 'Experiment request stopped')

        with HTTPServer(('127.0.0.1', port), Handler) as server:
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.1})
            thread.start()
            try:
                yield server.server_port
            finally:
                server.shutdown()
                thread.join()
