"""Grade each frozen criterion against the completed conversation and its evidence."""
from ..common import digest, now, read_json, review_key, slug, write_json


def packet(root, attempt):
    from ..bot import check_case
    if attempt.resolve().parent != root.resolve() / 'attempts':
        raise ValueError('Choose an attempt inside this experiment')
    result = read_json(attempt / 'result.json')
    if result.get('mode') != 'bot' or result.get('status') != 'format_valid':
        raise ValueError('Assess a completed bot conversation')
    case = check_case(root / 'cases' / slug(result['case_id']))
    if case['fingerprint'] != read_json(attempt / 'receipt.json')['case']['fingerprint']:
        raise ValueError('Pinned case differs from the attempted case')
    checks = [{'criterion': criterion, 'verdict': '', 'reason': ''} for criterion in case['criteria']]
    for check, turn in zip(checks, case.get('check_turns', [])):
        if turn is not None:
            check['turn'] = turn
    return {'evidence': result['evidence'], 'references': case['references'],
            'instructions': ('For a numbered check, assess the answer on that turn using evidence available by then. '
                             'A later correction cannot earn credit on an earlier turn. An unnumbered check covers the conversation. '
                             'Cite the turn, record or passage. Distinguish observed behavior from an inferred cause.'),
            'template': {'result_digest': review_key(result), 'case_fingerprint': case['fingerprint'],
                         'assessed_by': '', 'criteria': checks}}


def save(root, attempt, file):
    template = packet(root, attempt)['template']
    value = read_json(file)
    for field in ('result_digest', 'case_fingerprint'):
        if value.get(field) != template[field]:
            raise ValueError('Assessment does not match the saved attempt')
    rows = value.get('criteria')
    if (not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows) or
            [r.get('criterion') for r in rows] != [r['criterion'] for r in template['criteria']]):
        raise ValueError('Assess each frozen criterion in order')
    for r, frozen in zip(rows, template['criteria']):
        if ('turn' in r) != ('turn' in frozen) or ('turn' in r and
                (type(r['turn']) is not int or r['turn'] != frozen['turn'])):
            raise ValueError('Keep the frozen turn for each criterion')
        if r.get('verdict') not in ('pass', 'fail', 'unclear') or not isinstance(r.get('reason'), str) or not r['reason'].strip():
            raise ValueError('Each criterion needs a pass/fail/unclear verdict and evidence')
    if not isinstance(value.get('assessed_by'), str) or not value['assessed_by'].strip():
        raise ValueError('Identify the assessor')
    saved = {k: value[k] for k in template}
    saved['created_at'] = now()
    path = root / 'guide-assessments' / template['result_digest'] / (digest(saved) + '.json')
    write_json(path, saved)
    return path


def load(root, result):
    grades = (root / 'guide-assessments' / review_key(result)).glob('*.json')
    return max((read_json(p) for p in grades), key=lambda g: g['created_at'], default=None)
