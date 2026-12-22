"""Persist the guiding agent's evidence-backed assessment. No inference calls."""

from .cases import check_case
from .common import digest, now, read_json, review_key, slug, write_json


def reference_set(root, case):
    path = root / 'references' / (slug(case['id']) + '.json')
    if not path.exists():
        return None
    refs = read_json(path)
    if refs.get('case_fingerprint') != case['fingerprint']:
        raise ValueError('Reference issues must match the pinned case fingerprint')
    issues = refs.get('issues')
    if not isinstance(issues, list) or not issues:
        raise ValueError('A known-fix reference set must contain verified issues; omit it for unverified samples')
    ids = set()
    for issue in issues:
        for field in ('id', 'title', 'reason'):
            nonempty(issue.get(field), 'Reference ' + field)
        if issue['id'] in ids:
            raise ValueError('Duplicate reference issue ID')
        ids.add(issue['id'])
        sources = issue.get('sources')
        if not isinstance(sources, list) or not sources or not all(isinstance(s, str) and s.strip() for s in sources):
            raise ValueError('Reference issues need source links or saved evidence paths')
    return refs


def nonempty(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(label + ' must be nonempty text')


def context(root, attempt):
    root, attempt = root.resolve(), attempt.resolve()
    if attempt.parent != root / 'attempts':
        raise ValueError('Choose an attempt inside this experiment')
    result = read_json(attempt / 'result.json')
    if result.get('status') != 'format_valid' or result.get('mode') == 'smoke':
        raise ValueError('Grade a completed review, not a setup or failed attempt')
    receipt = read_json(attempt / 'receipt.json')
    case_dir = root / 'cases' / slug(result['case_id'])
    case = check_case(case_dir)
    if case['fingerprint'] != receipt['case']['fingerprint']:
        raise ValueError('Saved review and pinned source do not match')
    return result, case, case_dir, reference_set(root, case)


def packet(root, attempt):
    result, case, case_dir, refs = context(root, attempt)
    instructions = (
        "Assess saved findings against the pinned source. Fetch missing context yourself. "
        "For known fixes, verify and register the same reference issues for every model. "
        "Never send answers to reviewers. Fill the template and save with grade --attempt PATH --file FILE. "
        "No judge calls are made.")
    if case['kind'] == 'security':
        instructions += (
            " For each finding, verify the security requirement, the claimed condition and its impact. "
            "Explain any severity overstatement in the reason. A contradicted condition or an ordinary "
            "bug without security impact is unsupported. Mark missing evidence unclear. "
            "Credit a known issue only for a supported finding with the same mechanism.")
    return {'review': result, 'source_directory': str(case_dir), 'references': refs,
            'reference_file': str(root / 'references' / (case['id'] + '.json')),
            'instructions': instructions,
            'template': {'schema_version': 1, 'review_digest': review_key(result),
                'case_fingerprint': case['fingerprint'], 'reference_digest': digest(refs) if refs else None,
                'assessed_by': '', 'summary': '',
                'findings': [{'id': f['id'], 'verdict': 'unclear', 'reason': '', 'citations': []}
                             for f in result['findings']],
                'known_issues': [{'id': i['id'], 'outcome': 'unclear', 'finding_ids': [], 'reason': ''}
                                 for i in (refs or {}).get('issues', [])]}}


def validate(value, result, case, refs):
    if (value.get('schema_version') != 1 or value.get('review_digest') != review_key(result)
            or value.get('case_fingerprint') != case['fingerprint']
            or value.get('reference_digest') != (digest(refs) if refs else None)):
        raise ValueError('Assessment must match the saved review, pinned case and current reference set')
    for field in ('assessed_by', 'summary'):
        nonempty(value.get(field), field)
    def rows(name, expected):
        values = value.get(name)
        if (not isinstance(values, list) or not all(isinstance(v, dict) for v in values)
                or len(values) != len(expected) or {v.get('id') for v in values} != expected):
            raise ValueError('Assess every ' + name + ' item exactly once')
        for v in values:
            nonempty(v.get('reason'), name + ' reason')
        return values
    findings = {f['id'] for f in result['findings']}
    for f in rows('findings', findings):
        if f.get('verdict') not in ('supported', 'unsupported', 'unclear'):
            raise ValueError('Finding verdict: supported, unsupported or unclear')
        citations = f.get('citations')
        if not isinstance(citations, list) or (not citations and f['verdict'] != 'unclear'):
            raise ValueError('Supported/unsupported findings need pinned code citations')
        for cite in citations:
            if not isinstance(cite, dict) or cite.get('side') not in ('head', 'base'):
                raise ValueError('Cite the head or base snapshot')
            files = case['files' if cite['side'] == 'head' else 'before_files']
            meta = files.get(cite.get('file'))
            start, end = cite.get('line'), cite.get('end_line')
            if not meta or type(start) is not int or type(end) is not int or not 1 <= start <= end <= meta['lines']:
                raise ValueError('Code citation must identify an existing pinned file and line range')
    for issue in rows('known_issues', {i['id'] for i in (refs or {}).get('issues', [])}):
        if issue.get('outcome') not in ('found', 'missed', 'unclear'):
            raise ValueError('Known issue outcome: found, missed or unclear')
        matches = issue.get('finding_ids')
        if (not isinstance(matches, list) or not all(isinstance(m, str) for m in matches)
                or set(matches) - findings or len(matches) != len(set(matches))):
            raise ValueError('Known issue matches must name actual findings')
        if (issue['outcome'] == 'found' and not matches) or (issue['outcome'] == 'missed' and matches):
            raise ValueError('Found issues need matching finding IDs; missed issues cannot have matches')
    return value


def save(root, attempt, file):
    result, case, _, refs = context(root, attempt)
    value = validate(read_json(file), result, case, refs)
    # Apply the security rubric to new grades without invalidating historical assessments.
    if case['kind'] == 'security':
        supported = {f['id'] for f in value['findings'] if f['verdict'] == 'supported'}
        for issue in value['known_issues']:
            if issue['outcome'] == 'found' and not supported.intersection(issue['finding_ids']):
                raise ValueError('A detected security issue must match a supported finding')
    # Keep only known fields; billing and authorship are never inherited from
    # an arbitrary input payload. Revisions preserve earlier assessments.
    saved = {k: value[k] for k in ('schema_version', 'review_digest', 'case_fingerprint',
             'reference_digest', 'assessed_by', 'summary', 'findings', 'known_issues')}
    saved.update(method='guide', references=refs, created_at=now(), usage=None,
                 cost_estimate_usd=None, cost_note='Guide-session assessment usage is excluded from measured evaluation costs; not free or independent certification.')
    path = root / 'guide-assessments' / review_key(result) / (digest(saved) + '.json')
    write_json(path, saved)
    return path


def load(root, result):
    """Only reuse assessments tied to the same review and reference evidence."""
    key = review_key(result)
    paths = list((root / 'guide-assessments' / key).glob('*.json'))
    if not paths:
        return None
    case = check_case(root / 'cases' / slug(result['case_id']))
    refs = reference_set(root, case)
    valid = []
    for path in paths:
        value = read_json(path)
        if (value.get('case_fingerprint') != case['fingerprint']
                or value.get('reference_digest') != (digest(refs) if refs else None)):
            continue  # Changed evidence requires a new assessment, not a review rerun.
        validate(value, result, case, refs)
        valid.append(value)
    return max(valid, key=lambda a: a['created_at']) if valid else None
