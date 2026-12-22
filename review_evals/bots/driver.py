"""Run one external staging-app integration per case and candidate."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile

from ..common import write_json


INCOMPLETE_REASONS = {
    'output_limit': 'Output limit reached',
    'no_answer': 'No answer returned',
    'partial_answer': 'Partial answer',
}


class IncompleteTurn(ValueError):
    """The app finished handling the request but could not complete its answer."""

    def __init__(self, reason=None):
        self.reason = reason
        super().__init__(INCOMPLETE_REASONS.get(reason, 'The saved transcript did not complete the prepared turns'))


def identify(path):
    if not path.is_file() or not os.access(path, os.X_OK):
        raise ValueError('Provide an executable, trusted local bot driver')
    with path.open('rb') as binary:
        return {'path': str(path), 'sha256': hashlib.file_digest(binary, 'sha256').hexdigest()}


def verify(case):
    if identify(Path(case['driver']['path'])) != case['driver']:
        raise ValueError('The driver changed after preparation. Prepare a new case and plan.')


def run(case, area, model, limits, meter):
    verify(case)
    # The framework owns the provider key. The driver receives only public
    # inputs and explicit access to its staging app through its normal setup.
    env = {k: os.environ[k] for k in ('PATH', 'LANG', 'TMPDIR') if k in os.environ}
    with meter.listen(case['meter_port']) as port, tempfile.TemporaryFile() as output:
        payload = {'protocol': 1, 'target': case['target'], 'model': model['model'],
                   'provider_url': f'http://127.0.0.1:{port}', 'turns': case['turns'],
                   'timeout_seconds': limits['timeout_sec']}
        driver = Path(case['driver']['path'])
        process = subprocess.Popen([str(driver)], cwd=driver.parent, env=env, stdin=subprocess.PIPE,
                                   stdout=output, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            process.communicate(json.dumps(payload).encode(), timeout=limits['timeout_sec'])
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
            raise
        if process.returncode:
            detail = ''
            if meter.calls and meter.calls[-1].get('finish_reason') == 'length':
                detail = '. The provider reported an output limit on the last metered call'
            raise ValueError(f'Bot driver exited with status {process.returncode}{detail}')
        output.seek(0)
        data = output.read(8_000_001)
        if len(data) > 8_000_000:
            raise ValueError('Driver evidence exceeds 8 MB')
        response = json.loads(data)
    if not isinstance(response, dict) or response.get('protocol') != 1:
        raise ValueError('Invalid bot driver response protocol')
    evidence = response.get('evidence', {})
    turns = response.get('turns')
    if not isinstance(evidence, dict) or not isinstance(turns, list):
        raise ValueError('Expected turns and an evidence object')
    write_json(area / 'evidence.json', {'turns': turns, 'app': evidence})
    if meter.failure:
        raise ValueError(meter.failure)
    if not meter.calls:
        raise ValueError('No metered inference reached the evaluator; verify the staging configuration')
    if len(turns) > len(case['turns']) or not all(
            isinstance(t, dict) and t.get('question') == q and isinstance(t.get('answer', ''), str)
            for t, q in zip(turns, case['turns'])):
        raise ValueError('Driver turns must match the prepared questions in order')
    outcome = response.get('outcome', 'completed')
    if outcome == 'incomplete':
        reason = response.get('reason')
        if not isinstance(reason, str) or reason not in INCOMPLETE_REASONS or not turns:
            raise ValueError('An incomplete response needs a supported reason and its attempted turn')
        if any(not t.get('answer', '').strip() for t in turns[:-1]):
            raise ValueError('Only the final attempted turn may be incomplete')
        raise IncompleteTurn(reason)
    if outcome != 'completed' or 'reason' in response:
        raise ValueError('Invalid driver outcome')
    if len(turns) != len(case['turns']) or any(not t.get('answer', '').strip() for t in turns):
        raise IncompleteTurn()
