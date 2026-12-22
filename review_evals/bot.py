"""Conversation workload. Target adapters drive a real application; the meter observes its calls."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

from .bots import BOT_SOURCE_ALIASES, driver, assessment as grading
from .bots.meter import Meter
from .common import digest, read_json, slug, write_json
from .pricing import estimate


def inspect_repo(repo):
    from .cases import excluded, git
    revision = git(repo, 'rev-parse', '--verify', 'HEAD^{commit}').decode().strip()
    files = git(repo, 'ls-tree', '-r', '-z', '--name-only', revision).decode(errors='replace').split('\0')
    setup_names = {'pyproject.toml', 'package.json', 'pom.xml', 'go.mod', 'cargo.toml', 'dockerfile',
                   'compose.yaml', 'docker-compose.yml', 'docker-compose.yaml'}
    paths = [name for name in files if name and not excluded(name)]
    entrypoints = [name for name in paths if Path(name).name.lower().startswith('readme')
                   or Path(name).name.lower() in setup_names]
    return {'checkout': str(repo), 'revision': revision, 'setup_files': sorted(entrypoints, key=lambda p: p.count('/'))[:40],
            'next': 'Inspect the app startup instructions, chat handler, model configuration and observable outcomes. Prepare a private staging driver and case; see docs/bots.md.'}


def text_list(value, field):
    if not isinstance(value, list) or not value or not all(isinstance(s, str) and s.strip() for s in value):
        raise ValueError(f'{field} must be a nonempty list of text')
    return value


def prepare_case(root, manifest):
    spec = read_json(manifest)
    if not isinstance(spec, dict) or not isinstance(spec.get('target'), dict):
        raise ValueError('Provide a case object with a target configuration')
    if not isinstance(spec.get('driver'), str):
        raise ValueError('Provide the path to the private staging driver')
    executable = driver.identify((manifest.parent / spec['driver']).resolve())
    if not isinstance(spec.get('id'), str):
        raise ValueError('Provide a case ID')
    case_id = slug(spec['id'])
    if case_id == 'setup-smoke':
        raise ValueError('Choose a case ID distinct from setup-smoke')
    port = spec.get('meter_port', 17476)
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError('meter_port must be a port number')
    refs = {}
    paths = spec.get('reference_files', [])
    if not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths):
        raise ValueError('reference_files must be a list of paths')
    for name in paths:
        path = manifest.parent / name
        if path.name in refs:
            raise ValueError('Reference filenames must be distinct')
        refs[path.name] = path.read_text()
    if not isinstance(spec.get('app_revision'), str) or not spec['app_revision'].strip():
        raise ValueError('Record the version of the staged app')
    criteria = spec.get('criteria')
    turns = text_list(spec.get('turns'), 'turns')
    check_turns = []
    labels = []
    if isinstance(criteria, list) and any(isinstance(c, dict) for c in criteria):
        if not all(isinstance(c, dict) for c in criteria):
            raise ValueError('Provide a report_label and criterion for each named check')
        labels = [label.strip() for label in text_list([c.get('report_label') for c in criteria], 'report labels')]
        if len(set(labels)) != len(labels) or any(len(label) > 64 or not label.isprintable() for label in labels):
            raise ValueError('Use distinct, single-line report labels of at most 64 characters')
        for check in criteria:
            turn = check.get('turn')
            if 'turn' in check and (type(turn) is not int or not 1 <= turn <= len(turns)):
                raise ValueError('A check turn must be a whole number from 1 to the number of prepared turns')
            check_turns.append(turn)
        criteria = [c.get('criterion') for c in criteria]
    case = {'id': case_id, 'kind': 'bot', 'mode': 'bot', 'driver': executable, 'meter_port': port,
            'app_revision': spec['app_revision'], 'target': spec['target'],
            'turns': turns, 'criteria': text_list(criteria, 'criteria'),
            'references': refs}
    if 'report_title' in spec:
        title = spec['report_title']
        if not isinstance(title, str) or not title.strip() or len(title) > 64 or not title.isprintable():
            raise ValueError('Use a nonempty, single-line report title of at most 64 characters')
        case['report_title'] = title.strip()
    if any(check_turns):
        case['check_turns'] = check_turns
    if labels:
        case['report_labels'] = labels
    scoped = list(zip(case['criteria'], check_turns or [None] * len(case['criteria'])))
    if len(set(scoped)) != len(scoped):
        raise ValueError('Assessment criteria must be distinct within each turn or conversation')
    case['fingerprint'] = digest(case)
    path = root / 'cases' / case_id
    path.mkdir(parents=True, exist_ok=False)
    write_json(path / 'case.json', case)
    return path


def check_case(path):
    case = read_json(path / 'case.json')
    if (case.get('kind') != 'bot' or case.get('id') != path.name
            or case.get('fingerprint') != digest({k: v for k, v in case.items() if k != 'fingerprint'})):
        raise ValueError('Prepared bot case changed; prepare a new case')
    return case


def selected_cases(root):
    return [(f.parent, check_case(f.parent)) for f in sorted((root / 'cases').glob('*/case.json'))]


def smoke_case(root):
    case = {'id': 'setup-smoke', 'mode': 'smoke', 'kind': 'bot', 'fingerprint': digest('bot-connectivity-v1')}
    return root, case


def doctor(config):
    return [{'name': key, 'ok': bool(os.getenv(key)), 'detail': 'set' if os.getenv(key) else 'missing'}
            for key in sorted({m['key_env'] for m in config['models']})]


def limits_for(model, limits, smoke_steps=None):
    if smoke_steps is not None:
        return {**limits, 'steps': 1}
    return dict(limits)


def fingerprint(model, limits):
    code = [Path(__file__), Path(__file__).parent / 'bots/meter.py', Path(driver.__file__)]
    hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in code]
    hashes[0] = BOT_SOURCE_ALIASES.get(hashes[0], hashes[0])
    return digest([model, limits, hashes])


def attempt_identity(case, model_fp, limits, repeat):
    return digest([case['fingerprint'], model_fp, limits, repeat])


def reservation(limits, rate):
    if rate.get('context_tiers'):
        raise ValueError('Bot metering requires a flat input/output rate')
    return limits['steps'] * estimate({'input_tokens': limits['context_tokens'],
                                      'output_tokens': limits['output_tokens']}, rate)


def prepare_attempt(case_path, area, model, limits):
    if (case_path / 'case.json').is_file():
        driver.verify(check_case(case_path))


def run_attempt(case_path, area, case, model, limits, rate):
    meter = Meter(area, model, limits, rate)
    result = {'case_id': case['id'], 'model_id': model['id'], 'mode': case['mode'],
              'workload': 'bot', 'engine': 'staging app' if case['mode'] == 'bot' else 'ollama', 'pricing': rate}
    for field in ('report_labels', 'report_title', 'check_turns'):
        if field in case:
            result[field] = case[field]
    try:
        if case['mode'] == 'smoke':
            _, raw = meter.forward('/api/chat', {'model': model['model'], 'stream': False,
                                   'messages': [{'role': 'user', 'content': 'Reply with OK.'}]})
            if not json.loads(raw)['message']['content'].strip():
                raise ValueError('Setup response was empty')
        else:
            driver.run(case, area, model, limits, meter)
        if meter.failure:
            raise ValueError(meter.failure)
        result['status'] = 'format_valid'
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.TimeoutExpired) as error:
        result.update(status='failed', error=meter.failure or str(error), failure_scope='runner')
        if isinstance(error, driver.IncompleteTurn) and not meter.failure:
            result['failure_scope'] = 'case'
            if error.reason:
                result['incomplete_reason'] = error.reason
    result.update(meter.totals())
    # Without a metered app call, a misrouted staging app may have incurred unknown spend.
    if case['mode'] != 'smoke' and not meter.calls:
        result.update(cost_complete=False)
        result['cost_estimate_usd'] = None
    path = area / 'evidence.json'
    evidence = read_json(path) if path.exists() else {}
    result.update(evidence=evidence, call_receipts=meter.calls)
    return result


def describe(case):
    driver.verify(case)
    return {k: case[k] for k in ('id', 'driver', 'app_revision', 'target', 'turns', 'criteria', 'report_labels', 'report_title', 'check_turns', 'meter_port', 'fingerprint') if k in case}
