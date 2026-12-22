"""Publish measured outcomes from bot runs while keeping free-text evidence private."""
from collections import Counter
import html
import re

from .. import comparison as performance
from ..catalog import CANDIDATES
from .driver import INCOMPLETE_REASONS


def public_names(records, planned_cases=(), planned_models=()):
    case_ids = sorted(set(planned_cases) | {r['case_id'] for r in records if r.get('mode') != 'smoke'})
    cases = {key: f'Conversation {i}' for i, key in enumerate(case_ids, 1)}
    model_ids = set(planned_models) | {r['model_id'] for r in records}
    models = {key: f'Model {i}' for i, key in enumerate(sorted(model_ids - CANDIDATES.keys()), 1)}
    models.update({key: key for key in model_ids if key in CANDIDATES})
    return cases, models


def export_records(records, names=None):
    """Build the only records passed to either report format."""
    cases, models = names or public_names(records)
    public = []
    for r in records:
        smoke = r.get('mode') == 'smoke'
        checks = (r.get('guide_assessment') or {}).get('criteria', [])
        usage = r.get('usage') or {}
        public.append({
            'case_id': 'Setup' if smoke else cases[r['case_id']],
            'model_id': models[r['model_id']],
            'mode': 'smoke' if smoke else 'bot',
            'status': r['status'] if r.get('status') in ('format_valid', 'failed', 'interrupted') else 'unknown',
            'checks': [c['verdict'] if c.get('verdict') in ('pass', 'fail', 'unclear') else 'unclear'
                       for c in checks],
            'cost_complete': r.get('cost_complete') is True,
            'usage': {k: usage[k] for k in ('calls', 'input_tokens', 'output_tokens') if type(usage.get(k)) is int},
            'cost_estimate_usd': number(r.get('cost_estimate_usd')),
            'elapsed_seconds': number(r.get('elapsed_seconds')),
        })
        if not smoke and type(r.get('repeat')) is int:
            public[-1]['repeat'] = r['repeat']
        if r.get('report_labels'):
            public[-1]['report_labels'] = list(r['report_labels'])
        if not smoke and r.get('report_title'):
            public[-1]['report_title'] = r['report_title']
        if r.get('check_turns'):
            public[-1]['check_turns'] = list(r['check_turns'])
        if r.get('incomplete_reason') in INCOMPLETE_REASONS:
            public[-1]['incomplete_reason'] = r['incomplete_reason']
        if r.get('failure_scope') == 'runner':
            public[-1]['evaluation_error'] = True
        key = r.get('local_transcript')
        if isinstance(key, str) and re.fullmatch(r'[0-9a-f]{20}', key):
            public[-1]['run_id'] = key
    return public


def number(value):
    return value if type(value) in (float, int) else None


def verdict(record):
    return performance.outcome(record, bot=True, scored=True).capitalize()


def amount(records):
    known = [r['cost_estimate_usd'] for r in records if r['cost_estimate_usd'] is not None]
    if not known:
        return 'Unknown'
    subtotal = '' if all(r['cost_complete'] for r in records) else ' subtotal'
    return f'${sum(known):.5f}{subtotal}'


def table(headings, rows):
    head = ''.join(f'<th scope="col">{s}</th>' for s in headings)
    body = ''.join('<tr><th scope="row">'+row[0]+'</th>'+''.join(f'<td>{v}</td>' for v in row[1:])+'</tr>' for row in rows)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


STYLE = """
*{box-sizing:border-box}body{margin:0;color:#171717;background:#fff;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Helvetica Neue",Arial,sans-serif;-webkit-font-smoothing:antialiased}
main{max-width:1180px;margin:auto;padding:28px 32px 64px}nav{display:flex;align-items:center;gap:4px;padding-bottom:18px;border-bottom:1px solid #e8e8e8;margin-bottom:32px}
nav a{font-size:14px;font-weight:550;padding:6px 14px;border-radius:20px;text-decoration:none;color:#535353}nav a:hover{background:#f5f5f5}nav a[aria-current=page]{background:#171717;color:white}
a{color:inherit;text-underline-offset:.2em;text-decoration-color:#aaa}a:hover{text-decoration-color:currentColor}a:focus-visible{outline:2px solid #222;outline-offset:3px}
h1{font-size:clamp(34px,5vw,47px);letter-spacing:-.055em;line-height:1.09;margin:0 0 12px;font-weight:550}h2{font-size:22px;letter-spacing:-.035em;margin:28px 0 12px;font-weight:600}.lead{font-size:18px;color:#484848;line-height:1.45;margin:6px 0 24px}.note,small{font-size:14px;color:#5d5d5d}.note{max-width:82ch}
.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:15px;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:13px 10px;border-bottom:1px solid #e8e8e8}th:first-child{padding-left:0}thead th{font-size:13px;font-weight:550;color:#595959;border-bottom:1px solid #ccc}tbody th{font-weight:500}tbody tr:hover{background:#fafafa}.problem{font-weight:600;color:white;background:#242424;border-radius:12px;padding:3px 9px;font-size:13px}.back{display:inline-block;margin-bottom:16px;color:#555;font-size:14px}.view h1:focus{outline:none}.view[hidden]{display:none}
@media(max-width:600px){main{padding:16px 16px 40px}nav{margin-bottom:22px}th,td{padding:9px 5px;font-size:14px}thead th{font-size:12px}}
"""


def check_results(records, models):
    labels = {}
    for run in records:
        names = run.get('report_labels', [])
        labels.update(zip(names, run.get('check_turns') or [None] * len(names)))
    if not labels:
        return ''
    rows = []
    words = {'pass': 'Passed', 'fail': 'Failed', 'unclear': 'Unclear'}
    for label, turn in labels.items():
        scope = f' <small>Turn {turn}</small>' if type(turn) is int else ''
        cells = [html.escape(label) + scope]
        for model in models:
            totals = Counter()
            for run in records:
                if run['model_id'] == model:
                    graded = dict(zip(run.get('report_labels', []), run['checks']))
                    result = words[graded[label]] if label in graded else verdict(run)
                    if label not in graded and result not in ('Pending', 'Incomplete', 'Evaluation error'):
                        result = 'Ungraded'
                    totals[result] += 1
            if sum(totals.values()) == 1:
                cell = next(iter(totals))
            else:
                cell = ' · '.join(f'{count} {key.lower()}' for key, count in totals.items()) or 'No attempt'
            cells.append(f'<strong class="problem">{cell}</strong>' if 'Failed' in totals else cell)
        rows.append(cells)
    return '<h2>Individual checks</h2>' + table(['Check', *map(html.escape, models)], rows)


def document(records, metrics=None):
    metrics = metrics or performance.summarize(records, bot=True)
    models = [m['model'] for m in metrics['models']]
    runs = [r for r in records if r['mode'] != 'smoke']
    setups = [r for r in records if r['mode'] == 'smoke']
    cases = sorted({r['case_id'] for r in runs})
    pages, usage_rows = [], []
    comparison = [[label] for label in ('Runs passing all defined checks', 'Graded checks passed',
                  'Attempts that did not complete', 'Estimated cost including setup', 'Median attempt time')]
    pending = []
    for summary in metrics['models']:
        m = summary['model']
        measured = [r for r in records if r['model_id'] == m]
        conversations = [r for r in measured if r['mode'] != 'smoke']
        passed = sum(verdict(r) == 'Passed' for r in conversations)
        checks = [check for r in conversations for check in r['checks']]
        incomplete = sum(r['status'] != 'format_valid' for r in conversations)
        pending.append(sum(verdict(r) == 'Pending' for r in conversations))
        seconds = f"{summary['median_seconds']:.2f} s" if summary['median_seconds'] is not None else '—'
        values = [f'{passed} / {len(conversations)}' if conversations else '—',
                  f'{checks.count("pass")} / {len(checks)}' if checks else '—',
                  str(incomplete), amount(measured), seconds]
        for row, value in zip(comparison, values):
            row.append(value)
        usage_rows.append([html.escape(m), amount(measured), seconds] +
                          [str(sum(r['usage'].get(k, 0) for r in measured)) if measured and
                           all(k in r['usage'] for r in measured) else 'Incomplete'
                           for k in ('calls', 'input_tokens', 'output_tokens')])
    for i, case in enumerate(cases, 1):
        case_runs = [r for r in runs if r['case_id'] == case]
        case_title = html.escape(next((r['report_title'] for r in case_runs if r.get('report_title')), case))
        breakdown = []
        for m in models:
            matched = [r for r in case_runs if r['model_id'] == m]
            for r in sorted(matched, key=lambda run: run.get('repeat', 0)):
                counts = Counter(r['checks'])
                scores = ' · '.join(f'{counts[v]} {v}' for v in ('pass','fail','unclear') if counts[v])
                run_id = r.get('run_id')
                if run_id:
                    run = (f'<span class="run-id">{run_id[:8]}</span> '
                           f'<a hidden data-local-transcript="{run_id}" target="_blank" rel="noopener noreferrer">Open local transcript</a>')
                    if scores:
                        scores += (f'<br><a hidden data-local-transcript="{run_id}" data-section="checks" '
                                   'target="_blank" rel="noopener noreferrer">View individual checks</a>')
                else:
                    run = '—'
                outcome = verdict(r)
                if r.get('incomplete_reason'):
                    outcome += ' · ' + INCOMPLETE_REASONS[r['incomplete_reason']]
                if 'repeat' in r:
                    run = f"Run {r['repeat']} · " + run
                elapsed = f"{r['elapsed_seconds']:.2f} s" if r['elapsed_seconds'] is not None else '—'
                breakdown.append([html.escape(m), run, outcome, scores or '—', str(r['usage'].get('calls','—')), amount([r]), elapsed])
        pages.append(f'<article class="view" id="case-{i}" hidden><a class="back" href="#results">All conversations</a><h1 tabindex="-1">{case_title}</h1>'
                     + table(['Model','Run','Outcome','Graded checks','Calls','Estimate','Time'], breakdown)
                     + check_results(case_runs, models) + '</article>')
    setup_pass = sum(r['status']=='format_valid' for r in setups)
    if any(pending):
        comparison.append(['Runs awaiting grading', *map(str, pending)])
    overview = f'<h1 tabindex="-1">Conversation evaluation</h1><p class="lead">Conversations {metrics["cases"]} · Models {len(models)} · Recorded attempts {len(runs)}</p>'
    overview += performance.panel(metrics)
    overview += '<h2>Assessment and usage</h2>'
    overview += table(['Comparison', *map(html.escape, models)], comparison)
    overview += '<p class="note">Each repeat counts as one run. Time covers the whole attempt, including app startup and evidence collection.</p>'
    setup_rows = [[html.escape(r['model_id']), 'Passed' if r['status']=='format_valid' else 'Incomplete', amount([r])] for r in setups]
    detail = f'<h1 tabindex="-1">Run details</h1><p class="lead">{amount(records)} estimated total · {setup_pass} of {len(setups)} setup checks passed</p><h2>Model usage</h2>'
    detail += table(['Model','Estimate','Median attempt time','Calls','Input tokens','Output tokens'], usage_rows)
    detail += '<p class="note">Time includes app startup and evidence collection. Usage includes setup. Estimates exclude the guiding session.</p><h2>Setup checks</h2>'
    detail += table(['Model','Connection','Estimate'], setup_rows)
    detail += '<h2>Grading</h2><p class="note">A completed conversation passes when all its saved checks pass. An incomplete attempt or a pending assessment is reported separately. From a conversation, use Open local transcript on a model’s run to read its saved messages on this computer. The private attempt files can contain personal information.</p>'
    return f'''<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Conversation evaluation</title><style>{STYLE}{performance.STYLE}</style><main><nav aria-label="Report"><a href="#results">Overview</a><a href="#run-details">Run details</a></nav><article id="results" class="view">{overview}</article><article id="run-details" class="view" hidden>{detail}</article>{''.join(pages)}</main>
<script>if(location.protocol==='file:'){{for(const link of document.querySelectorAll('[data-local-transcript]')){{link.href='../attempts/'+link.dataset.localTranscript+'/transcript.html'+(link.dataset.section==='checks'?'#checks':'');link.hidden=false}}}}function show(){{const el=document.getElementById(location.hash.slice(1));const current=el?.classList.contains('view')?el:document.getElementById('results');for(const view of document.querySelectorAll('.view'))view.hidden=view!==current;for(const link of document.querySelectorAll('nav a')){{if(link.hash===(current.id==='run-details'?'#run-details':'#results'))link.setAttribute('aria-current','page');else link.removeAttribute('aria-current')}}if(location.hash)current.querySelector('h1').focus({{preventScroll:true}});scrollTo(0,0)}}addEventListener('hashchange',show);show()</script></html>'''
