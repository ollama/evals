"""Case-level consistency and per-attempt economics for both report types."""
from collections import Counter, defaultdict
from html import escape
from statistics import mean, median


def outcome(run, bot, scored):
    if bot and run.get('evaluation_error'):
        return 'evaluation error'
    if run['status'] != 'format_valid':
        return 'incomplete'
    if bot:
        checks = run['checks']
        if not checks:
            return 'pending'
        if 'fail' in checks:
            return 'failed'
        return 'unclear' if 'unclear' in checks else 'passed'
    if not scored:
        return 'completed'
    grade = run.get('guide_assessment') or {}
    issues = [i['outcome'] for i in grade.get('known_issues', [])]
    if not issues:
        return 'pending'
    findings = [f['verdict'] for f in grade['findings']]
    if 'missed' in issues or 'unsupported' in findings:
        return 'failed'
    if 'unclear' in issues or 'unclear' in findings or run.get('uncited_findings'):
        return 'unclear'
    return 'passed'


def security_counts(runs):
    """Show comparable totals only for complete, assessed review batches."""
    if not runs or any(r['status'] != 'format_valid' or not r.get('guide_assessment') for r in runs):
        return None
    grades = [r['guide_assessment'] for r in runs]
    issues = Counter(i['outcome'] for grade in grades for i in grade['known_issues'])
    findings = Counter(f['verdict'] for grade in grades for f in grade['findings'])
    uncited = sum(len(r.get('uncited_findings', [])) for r in runs)
    return dict(found=issues['found'], issues=issues.total(), unclear_issues=issues['unclear'],
                unsupported=findings['unsupported'], findings=findings.total(),
                unresolved_findings=findings['unclear'] + uncited)


def summarize(records, *, repeats=1, cases=(), models=(), verified=(), bot=False, security=False):
    """Include the full planned matrix, even if execution stopped early."""
    groups = defaultdict(list)
    by_model = defaultdict(list)
    scored = set(verified)
    titles = {}
    for r in records:
        if r.get('mode') == 'smoke':
            continue
        model, case = r['model_id'], r['case_id']
        groups[model, case].append(r)
        by_model[model].append(r)
        if bot and r.get('report_title'):
            titles[case] = r['report_title']
        if (r.get('guide_assessment') or {}).get('known_issues'):
            scored.add(case)
    recorded = sorted({c for m, c in groups})
    anchors = {case: i for i, case in enumerate(recorded, 1)}
    cases = sorted(set(cases) | set(recorded))
    scored = set(cases) if bot else scored.intersection(cases)
    rows = []
    for model in sorted(set(models) | set(by_model)):
        cells = []
        runs = by_model[model]
        for case in cases:
            attempts = groups[model, case]
            counts = Counter(outcome(r, bot, case in scored) for r in attempts)
            if len(attempts) < repeats:
                counts['missing'] = repeats - len(attempts)
            # Never pool surplus attempts or duplicate repeat numbers as independent successes.
            numbers = [r['repeat'] for r in attempts if 'repeat' in r]
            exact = (len(attempts) == repeats and len(set(numbers)) == len(numbers)
                     and all(i in range(1, repeats + 1) for i in numbers))
            cells.append(dict(case=case, anchor=anchors.get(case), title=titles.get(case, case), scored=case in scored,
                              counts=dict(counts), exact=exact,
                              completed=sum(r['status'] == 'format_valid' for r in attempts)))
        eligible = [c for c in cells if c['scored']]
        complete = all(c['exact'] for c in cells)
        ready = complete and all('pending' not in c['counts'] for c in eligible)
        amounts = [r.get('cost_estimate_usd') for r in runs]
        times = [r.get('elapsed_seconds') for r in runs]
        rows.append(dict(
            model=model, cells=cells, recorded=len(runs), ready=ready, complete=complete,
            passed=sum(c['counts'].get('passed', 0) for c in eligible),
            consistent=sum(c['exact'] and c['counts'].get('passed') == repeats for c in eligible)
                       if repeats > 1 and ready and eligible else None,
            completed_every_time=sum(c['completed'] == repeats for c in cells)
                                 if repeats > 1 and complete else None,
            completed=sum(c['completed'] for c in cells),
            mean_cost=mean(amounts) if runs and None not in amounts and all(r.get('cost_complete') for r in runs) else None,
            api_equivalent=any(r.get('cost_basis') == 'api_equivalent_estimate' for r in runs),
            median_seconds=median(times) if runs and None not in times else None))
        if security:
            rows[-1]['security'] = security_counts(runs) if ready else None
    result = dict(repeats=repeats, cases=len(cases), scored_cases=len(scored), models=rows, bot=bot)
    if security:
        result['security'] = True
    return result


STYLE = """
.compare{--ink:#155f55;--line:#dfe5e3;font-variant-numeric:tabular-nums;margin:26px 0 32px}
.compare h2{margin:0;font-size:23px;letter-spacing:-.03em}.compare p{font-size:14px;color:#52605e;margin:8px 0 14px}
.compare .tools{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.compare label{font-size:14px;font-weight:500}.compare select{border:1px solid #becac6;border-radius:6px;padding:7px;background:white;color:#193e37;font:inherit}
.compare .grid{overflow:auto;border:1px solid var(--line);border-radius:10px;background:white}
.compare table{border-collapse:collapse;width:100%;font-size:14px;white-space:nowrap}
.compare th,.compare td{font-size:14px;font-weight:450;text-align:left;padding:14px;border:0;border-bottom:1px solid var(--line);vertical-align:middle}
.compare thead th{background:#f4f7f6;color:#41514c;font-size:13px;font-weight:550}
.compare tbody th{font-weight:550}.compare tbody tr:last-child>*{border-bottom:0}
.compare a{color:inherit;text-underline-offset:3px;text-decoration-color:#8ba89e}
.compare .track{display:block;width:100%;min-width:80px;height:5px;border-radius:5px;background:#edf0ef;overflow:hidden;margin-top:6px}
.compare .track i{display:block;height:100%;background:var(--ink)}.compare .spend i{background:#5272a1}.compare .time i{background:#82719d}
.compare small{display:block;color:#586763;font-size:12px}.compare .all{color:#116356;background:#edf8f4}.compare .mixed{color:#834610;background:#fff7ea}
.compare .matrix{margin:26px 0 10px;font-size:19px}
.compare th:first-child{position:sticky;left:0;background:#f4f7f6;white-space:normal;overflow-wrap:anywhere;min-width:96px;max-width:230px}
.compare td,.compare th{box-sizing:border-box}.compare thead th{white-space:normal;line-height:1.35}
.compare thead th:not(:first-child){min-width:116px}.compare .pct{color:#53645f;font-size:12px}
.compare .none{background:#fff1ec;color:#893b25}
@media(max-width:600px){.compare th,.compare td{padding:10px}.compare th:first-child{max-width:122px}.compare thead th:not(:first-child){min-width:105px}}
@supports not selector(:has(*)){.compare .tools label{display:none}}
"""


def bar(value, total, text, kind=''):
    width = 100 * value / total if total else 0
    return (text + f'<span class="track {kind}" aria-hidden="true">'
            f'<i style="width:{min(width, 100):.3f}%"></i></span>')


def ratio(count, total):
    if count is None or not total:
        return '—'
    return bar(count, total, f'{count}/{total} <span class="pct">· {count/total:.0%}</span>')


def grid(headers, rows):
    columns = ''.join(f'<th scope="col">{escape(h)}</th>' for h in headers)
    return (f'<div class="grid"><table><thead><tr>{columns}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def matrix_cell(cell, repeats, *, compact=False):
    counts = cell['counts']
    measure = 'passed' if cell['scored'] else 'completed'
    count = counts.get(measure, 0)
    if not cell['exact'] and 'missing' not in counts:
        return '<td>Check repeat history</td>'
    extra = ' · '.join(f'{n} {k}' for k, n in counts.items() if k != measure)
    if count == 0:
        style = 'none' if 'failed' in counts or 'incomplete' in counts else ''
        return f'<td class="{style}">{escape(extra)}</td>'
    style = 'all' if count == repeats and cell['scored'] else 'mixed' if extra else ''
    if compact and set(counts) <= {'passed', 'failed'}:
        return f'<td class="{style}">{count}/{repeats} passed</td>'
    return f'<td class="{style}">{count}/{repeats} {measure}<small>{escape(extra)}</small></td>'


THRESHOLDS = (50, 75, 80, 90, 95, 100)
# Keep local review pages script-free. The matrix always shows the complete sample.
STYLE += '.compare .empty{display:none}' + ''.join(
    f'.compare:has(option[value="{n}"]:checked) tr[data-pass]:not([data-pass~="{n}"]){{display:none}}'
    f'.compare:has(option[value="{n}"]:checked):not(:has([data-pass~="{n}"])) .empty{{display:table-row}}'
    for n in THRESHOLDS
)


def panel(data):
    models, repeats, cases = data['models'], data['repeats'], data['cases']
    if not models or not cases:
        return ''
    scored = data['scored_cases']
    planned, tested = cases * repeats, scored * repeats
    maximum_cost = max(m['mean_cost'] or 0 for m in models)
    maximum_time = max(m['median_seconds'] or 0 for m in models)
    rows = []
    bot = data['bot']
    unit = 'Cases' if bot else 'PRs'
    show_completion = bot or not scored or any(not m['complete'] or m['completed'] != planned for m in models)
    headings = ['Model']
    if data.get('security'):
        if scored:
            headings.append('Known issues found')
        headings.append('Unsupported findings')
    if scored:
        headings += ['Runs passed']
    if repeats > 1:
        if scored:
            headings += [unit + ' passed every run']
        if show_completion:
            headings += [unit + ' completed every run']
    if show_completion:
        headings += ['Runs completed']
    headings += ['Mean cost / run', 'Median total time']
    for m in models:
        thresholds = ' '.join(str(n) for n in THRESHOLDS if tested and m['ready'] and 100*m['passed'] >= n*tested)
        values = []
        if data.get('security'):
            counts = m['security']
            if scored:
                values.append(ratio(counts['found'], counts['issues']) if counts and not counts['unclear_issues'] else '—')
            if not counts or counts['unresolved_findings']:
                values.append('—')
            elif counts['findings']:
                values.append(f"{counts['unsupported']}/{counts['findings']}")
            else:
                values.append('No findings')
        if scored:
            values.append(ratio(m['passed'], tested) if m['ready'] else 'Pending')
        if repeats > 1:
            if scored:
                values.append(ratio(m['consistent'], scored))
            if show_completion:
                values.append(ratio(m['completed_every_time'], cases))
        cost, seconds = m['mean_cost'], m['median_seconds']
        if show_completion:
            values.append(ratio(m['completed'], planned) if m['complete'] else f"{m['recorded']}/{planned} recorded")
        values.append(bar(cost, maximum_cost, f'${cost:.5f}', 'spend') if cost is not None else '—')
        if m['api_equivalent']:
            values[-1] += '<small>API-equivalent estimate</small>'
        values.append(bar(seconds, maximum_time, f'{seconds:.2f} s', 'time') if seconds is not None else '—')
        rows.append(f'<tr data-pass="{thresholds}"><th scope="row">{escape(m.get("model_label", m["model"]))}</th>'
                    + ''.join(f'<td>{v}</td>' for v in values) + '</tr>')
    controls = ''
    if scored:
        options = ''.join(f'<option value="{n}">At least {n}%</option>' for n in THRESHOLDS)
        rows.append(f'<tr class="empty"><td colspan="{len(headings)}">No models meet this threshold.</td></tr>')
        controls = ('<label>Runs passed <select id="minimum-pass"><option value="0">All models</option>'
                    + options + '</select></label>')
    if bot:
        rule = 'A conversation passes when all defined checks pass on the required turns.'
    elif scored:
        rule = 'A review passes when it finds every verified issue and all reported findings are supported.'
        if scored < cases:
            rule += f' Pass rates cover {scored} of {cases} PRs. The rest measure completion only.'
    else:
        rule = 'No verified issues. This comparison measures completion only. Detection is unmeasured.'
    note = (f'{repeats} runs per case and model. Repeats measure consistency on the same cases.'
            if repeats > 1 else 'One run per case. Consistency requires multiple runs.')
    if any(not m['ready'] for m in models):
        note += ' Final rates require the planned runs and their assessments.'
    matrix = []
    for i, cell in enumerate(models[0]['cells']):
        link = escape(cell['title'])
        if cell['anchor']:
            link = f'<a href="#case-{cell["anchor"]}">{link}</a>'
        if not cell['scored']:
            link += '<small>Completion only</small>'
        matrix.append(f'<tr><th scope="row">{link}</th>' +
                      ''.join(matrix_cell(m['cells'][i], repeats, compact=not bot) for m in models) + '</tr>')
    if not bot:
        summary = rule if not scored or scored < cases else ''
        if any(not m['ready'] for m in models):
            summary += ' Results are provisional until all runs and assessments are complete.'
        return ('<section class="compare"><div class="tools"><h2>Model comparison</h2>' + controls
                + '</div>' + (f'<p>{summary}</p>' if summary else '') + grid(headings, rows)
                + '<h2 class="matrix">Results by PR</h2>'
                + grid(['PR', *[m.get('model_label', m['model']) for m in models]], matrix) + '</section>')
    return ('<section class="compare"><div class="tools"><h2>Performance by model</h2>' + controls
            + '</div><p>' + rule + ' ' + note + '</p>' + grid(headings, rows)
            + '<p>Estimates and elapsed time include failed runs and exclude setup. '
            'Bars use the largest value in each cost or time column. A dash means data is unavailable.</p>'
            '<h2 class="matrix">Results by case</h2>'
            + grid(['Case', *[m['model'] for m in models]], matrix) + '</section>')
