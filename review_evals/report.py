import html

from . import comparison
from .cases import single_review_kind
from .common import now, read_json, write_json


STYLE = """
*{box-sizing:border-box}
body{background:#fff;color:#192522;font:15px/1.5 system-ui,sans-serif;margin:0}
main{max-width:1096px;margin:auto;padding:20px 28px 40px;overflow-wrap:anywhere}
nav{display:flex;align-items:center;gap:6px;border-bottom:1px solid #e1e8e5;padding-bottom:15px;flex-wrap:wrap}
a{color:#155f55;text-underline-offset:3px}
nav a,.demo{color:#495853;font-size:14px;font-weight:550;padding:6px 13px;border-radius:20px;text-decoration:none}
nav a:hover{background:#f2f6f5}
.demo{margin-left:auto;background:#fff3dc;color:#804a11;font-size:12px}
.view{display:none;scroll-margin-top:100px;padding-top:22px}
.view:target,#overview{display:block}
.view:target~#overview{display:none}
main:not(:has(.view:target)) a[href="#overview"],main:has(#overview:target) nav a[href="#overview"],
main:has(#assessment:target) nav a[href="#assessment"],main:has(#usage:target) nav a[href="#usage"]{background:#192522;color:white}
h1{font-size:34px;letter-spacing:-.04em;margin:0;line-height:1.25}
h2{font-size:21px;letter-spacing:-.025em;margin:24px 0 10px}
.meta{color:#55645e;font-size:14px;margin:6px 0}
.notice{color:#794312;background:#fff6e8;padding:10px 14px;margin:12px 0;border-radius:6px}
.table{overflow:auto;margin-top:16px}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
td,th{padding:10px 12px;text-align:left;border-bottom:1px solid #e1e8e5;font-size:14px}
th{font-weight:550;background:#f4f7f6}
details{border-top:1px solid #dfe5e3;margin:18px 0;padding-top:12px}
#usage p>strong{margin-left:.4em}summary{cursor:pointer;font-weight:550}article{border-top:1px solid #ddd}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f7f6;padding:12px;font-size:13px}
#overview .compare{margin:18px 0}#overview .compare h2{font-size:19px}
#overview .tools{margin-bottom:10px}#overview .compare td,#overview .compare th{padding:10px 14px}
#overview .compare .matrix{margin-top:22px}
.back{display:inline-block;margin-bottom:12px;font-size:14px}
.attempt{max-width:760px}.attempt h1{font-size:28px}
@media(max-width:640px){main{padding:14px}nav a,.demo{padding:5px 8px;font-size:13px}
h1{font-size:28px}
#overview .matrix+.grid th,#overview .matrix+.grid td{min-width:0;padding:8px 5px;white-space:normal;font-size:12px}
#overview .matrix+.grid table{min-width:330px}#overview .matrix+.grid th:first-child{width:26%}
#overview .matrix+.grid{overflow-wrap:anywhere}
#overview .compare td,#overview .compare th{padding:9px}.demo{margin-left:0}}
"""


def load_records(root, grading, *, local_transcripts=False):
    records = []
    for path in sorted((root / "attempts").glob("*/result.json")):
        record = read_json(path)
        guide = grading.load(root, record)
        if guide:
            record['guide_assessment'] = guide
        if local_transcripts:
            from .bots.transcript import write_transcript
            record['local_transcript'] = write_transcript(path.parent, record)
        records.append(record)
    return records


def review_label(key, name):
    """Show the requested tag without losing custom comparison aliases."""
    if not name or ':' not in name:
        return key
    if key in (name.split(':')[0], name.replace(':', '-')):
        return name
    return f'{key} ({name})'


def render(root, records=None, demo=False):
    from .workloads import workload_for
    config_path = root / 'config.json'
    config = read_json(config_path) if config_path.exists() and not demo else {}
    workload = workload_for(config)
    models = [m['id'] for m in config.get('models', [])]
    cases = [p.parent.name for p in (root / 'cases').glob('*/case.json')] if records is None else []
    records = records if records is not None else load_records(
        root, workload.grading, local_transcripts=config.get('workload') == 'bot')
    repeats = max((r.get('repeat', 1) for r in records), default=1) if demo else config.get('repeats', 1)
    # A process interrupted after launch may have no final result.
    if not demo:
        for path in sorted((root / 'attempts').glob('*/receipt.json')):
            if not (path.parent / 'result.json').exists():
                receipt = read_json(path)
                if receipt.get('state') == 'running':
                    interrupted = {'case_id': receipt.get('case', {}).get('id', 'Unknown'),
                                    'model_id': receipt.get('model', {}).get('id', 'Unknown'),
                                    'mode': 'smoke' if receipt.get('smoke_for') else 'interrupted',
                                    'status': 'interrupted', 'cost_complete': False,
                                    'cost_estimate_usd': None, 'error': 'Missing final usage receipt'}
                    if 'repeat' in receipt:
                        interrupted['repeat'] = receipt['repeat']
                    if config.get('workload') == 'bot':
                        from .bots.transcript import write_transcript
                        for field in ('report_labels', 'report_title', 'check_turns'):
                            if field in receipt.get('case', {}):
                                interrupted[field] = receipt['case'][field]
                        interrupted['local_transcript'] = write_transcript(path.parent, interrupted)
                    records.append(interrupted)
    if config.get('workload') == 'bot':
        from .bots.report import document as bot_document, export_records, public_names
        case_names, model_names = public_names(records, cases, models)
        records = export_records(records, names=(case_names, model_names))
        metrics = comparison.summarize(records, repeats=repeats, cases=case_names.values(),
                                       models=model_names.values(), bot=True)
        document = bot_document(records, metrics)
    else:
        verified, kinds = [], set()
        for case in cases:
            manifest = read_json(root / 'cases' / case / 'case.json')
            kinds.add(manifest.get('kind'))
            if (root / 'references' / (case + '.json')).is_file() and workload.grading.reference_set(root, manifest):
                verified.append(case)
        kind = single_review_kind(kinds) if kinds else config.get('shortlist', {}).get('kind')
        metrics = comparison.summarize(records, repeats=repeats, cases=cases, models=models,
                                       verified=verified, security=kind == 'security')
        # Price snapshots pin the request model. Only unrecorded versions need config.
        planned = {m['id']: m.get('model') for m in config.get('models', [])}
        labels = {}
        for r in records:
            key = r['model_id']
            name = (r.get('pricing') or {}).get('model') or planned.get(key)
            labels.setdefault(key, set()).add(review_label(key, name))
        for row in metrics['models']:
            key = row['model']
            label = ' / '.join(sorted(labels[key])) if key in labels else review_label(key, planned.get(key))
            if label != key:
                row['model_label'] = label
        document = workload.report_document(records, demo, metrics)
    folder = root / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("demo.html" if demo else "index.html")
    path.write_text(document)
    write_json(folder / ("demo.json" if demo else "results.json"), {"demo": demo, "records": records, "comparison": metrics})
    return path


def review_document(records, demo, metrics=None):
    from .overview import overview
    e = lambda value: html.escape(str(value), quote=True)
    metrics = metrics or comparison.summarize(records)
    labels = {m['model']: m.get('model_label', m['model']) for m in metrics['models']}

    def attempt_label(r):
        key = r['model_id']
        pinned = (r.get('pricing') or {}).get('model')
        return review_label(key, pinned) if pinned else labels.get(key, key)

    completed = [r for r in records if r.get("mode") != "smoke" and r.get("status") == "format_valid"]
    history = [r for r in records if r.get("mode") == "smoke" or r.get("status") != "format_valid"]
    reviews = [r for r in records if r.get("mode") != "smoke"]
    prs = sorted({r["case_id"] for r in reviews})
    anchors = {pr: i for i, pr in enumerate(prs, 1)}
    index = {id(r): n for n, r in enumerate(records, 1)}
    has_reference_checks = any(r.get('guide_assessment', {}).get('known_issues') for r in completed)
    has_subscription = any(r.get('cost_basis') == 'api_equivalent_estimate' for r in records)

    def reference_count(r):
        guide = r.get('guide_assessment')
        if guide:
            issues = guide['known_issues']
            if not issues:
                return 'No verified reference set'
            return f"{sum(i['outcome'] == 'found' for i in issues)}/{len(issues)} found · {sum(i['outcome'] == 'missed' for i in issues)} missed · {sum(i['outcome'] == 'unclear' for i in issues)} unclear"
        return 'Not assessed'

    def cost_text(record):
        value = record.get("cost_estimate_usd")
        if value is None:
            if record.get('cost_basis') == 'api_equivalent_estimate':
                return 'API-equivalent estimate unavailable; billed cost unavailable'
            return "No usage receipt" if not record.get("usage") else "Price not available"
        text = f"${value:.4f}" + (" (partial receipt)" if not record.get("cost_complete") else "")
        if record.get('cost_basis') == 'api_equivalent_estimate':
            text += ' API-equivalent; billed cost unavailable'
        return text

    def table(items, audit=False):
        rows = []
        for r in items:
            usage = r.get("usage") or {}
            status = {"format_valid": "Completed; accuracy pending", "failed": "Failed", "interrupted": "Interrupted"}.get(r.get("status"), r.get("status", "Status not recorded"))
            if r.get("mode") == "smoke" and r.get("status") == "format_valid":
                status = "Setup check passed"
            values = [r["case_id"], attempt_label(r), r.get("engine", "Not recorded"),
                      usage.get("calls", "No usage receipt"),
                      len(r.get("findings", [])) if r.get("status") == "format_valid" else "Review not completed",
                      usage.get("input_tokens", "No usage receipt"), usage.get("output_tokens", "No usage receipt"), cost_text(r)]
            values += [r.get("repeat", "—"), f"{r['elapsed_seconds']:.2f} s" if r.get("elapsed_seconds") is not None else "—"]
            if audit:
                values.insert(3, status)
            elif has_reference_checks:
                values.insert(5, reference_count(r))
            link = f'<a href="#attempt-{index[id(r)]}">{e(values[0])}</a>'
            rows.append(f"<tr><td>{link}</td>" + "".join(f"<td>{e(v)}</td>" for v in values[1:]) + "</tr>")
        headings = ["PR", "Model", "Engine", "Model rounds", "Reported issues", "Input tokens", "Output tokens", "Cost estimate", "Run", "Time"]
        if audit:
            headings.insert(3, "Status")
        elif has_reference_checks:
            headings.insert(5, 'Known issues found')
        return '<div class="table"><table><thead><tr>' + ''.join(f'<th>{v}</th>' for v in headings) + '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table></div>'

    def pr_page(pr):
        # Older receipts have no repeat numbers. Keep those links separate.
        groups = {}
        for r in reviews:
            if r['case_id'] == pr:
                groups.setdefault(r['model_id'], []).append(r)
        rows = []
        columns = list(range(1, metrics['repeats'] + 1))
        numbers = {r.get("repeat") for runs in groups.values() for r in runs}
        if numbers == {None}:
            columns = [None]
        else:
            columns.extend(sorted(n for n in numbers if n is not None and n not in columns))
            if None in numbers:
                columns.append(None)
        for model in metrics['models']:
            cells = []
            runs = groups.get(model['model'], [])
            for number in columns:
                links = []
                for r in runs:
                    if r.get('repeat') != number:
                        continue
                    guide = r.get('guide_assessment') or {}
                    label = comparison.outcome(r, bot=False, scored=bool(guide.get('known_issues')))
                    if not guide and label == 'completed':
                        label = 'assessment pending'
                    links.append(f'<a href="#attempt-{index[id(r)]}">{label.capitalize()}</a>')
                cells.append('<td>' + (' · '.join(links) or '—') + '</td>')
            rows.append(f'<tr><th scope="row">{e(labels[model["model"]])}</th>{"".join(cells)}</tr>')
        headings = ''.join(f'<th>Run {n}</th>' if n else '<th>Reviews</th>' for n in columns)
        return (f'<section class="view" id="case-{anchors[pr]}"><a class="back" href="#overview">← All PRs</a>'
                f'<h1>{e(pr)}</h1><div class="table"><table><thead><tr><th>Model</th>{headings}</tr></thead>'
                f'<tbody>{"".join(rows)}</tbody></table></div></section>')

    def detail(r):
        findings = "".join(f"<article><h3>{e(f['title'])}</h3><p class='meta'>{e(f['severity'])} · {e(f['file'])}:{e(f['line'])} · {e(f['side'])}</p><p>{e(f['root_cause'])}</p><pre>{e(f['evidence'])}</pre></article>" for f in r.get("findings", []))
        if not findings:
            findings = "<p>No issues reported. This does not establish that the change is safe.</p>" if r.get("status") == "format_valid" else "<p>No completed review to assess.</p>"
        usage = r.get("usage") or {}
        reasoning = usage.get("reasoning_tokens")
        reasoning_text = (str(reasoning) + " tokens (a subset of output)") if reasoning is not None else ("Not reported separately; total output is recorded." if usage else "No usage receipt for this attempt.")
        limitations = r.get("limitations")
        for f in r.get("uncited_findings", []):
            findings += f"<article><h3>Set aside, not assessed: {e(f['title'])}</h3><p class='meta'>{e(f['citation_problem'])} · {e(f['file'])}</p><p>{e(f['root_cause'])}</p></article>"
        limitation_text = "; ".join(limitations) if limitations else ("None stated by reviewer" if r.get("status") == "format_valid" else "See failure reason above")
        guide = r.get('guide_assessment')
        quality = ('Guide-led assessment · ' + guide['summary']) if guide else 'Assessment pending'
        verdicts = ''
        if guide:
            verdicts += f"<p class='meta'>Assessed by {e(guide['assessed_by'])}</p>"
            references = {i['id']: i for i in (guide.get('references') or {}).get('issues', [])}
            for issue in guide['known_issues']:
                ref = references[issue['id']]
                verdicts += f"<article><h3>{e(ref['title'])} · {e(issue['outcome'])}</h3><p>{e(issue['reason'])}</p><p class='meta'>Matching findings: {e(', '.join(issue['finding_ids']) or 'None')}. Reference: {e(ref['reason'])}</p>"
                for source in ref['sources']:
                    verdicts += f'<p class="meta"><a href="{e(source)}" rel="noreferrer">{e(source)}</a></p>' if source.startswith('https://') else f'<p class="meta">{e(source)}</p>'
                verdicts += '</article>'
            for finding in guide['findings']:
                verdicts += f"<article><h3>{e(finding['id'])}: {e(finding['verdict'])}</h3><p>{e(finding['reason'])}</p>"
                for cite in finding['citations']:
                    verdicts += f"<p class='meta'>{e(cite['side'])} · {e(cite['file'])}:{cite['line']}–{cite['end_line']}</p>"
                verdicts += '</article>'
        billing = '<p><strong>API-equivalent estimate—not billed cost.</strong> ' + e(r.get('billing_note', '')) + '</p>' if r.get('cost_basis') == 'api_equivalent_estimate' else ''
        if r.get('pricing_error'):
            billing += '<p>' + e(r['pricing_error']) + '</p>'
        runtime = '<p class="meta">Installed Claude Code version: ' + e(r['claude_code_version']) + '</p>' if r.get('claude_code_version') else ''
        if r.get('written_by') == 'writing_request':
            runtime += '<p class="meta">The agent ended exploration without a review; this one was written by a separate request from the evidence it had gathered. That request is included in the tokens and cost.</p>'
        if r.get('continuation') == 'continue_other_reviews':
            runtime += '<p class="meta">Failed review retained with complete usage accounting. Other approved reviews may continue; this attempt is not automatically retried or graded as an empty successful review.</p>'
        number = f" · Run {e(r['repeat'])}" if 'repeat' in r else ''
        back = ('<a class="back" href="#usage">← Usage</a>' if r.get('mode') == 'smoke' else
                f'<a class="back" href="#case-{anchors[r["case_id"]]}">← {e(r["case_id"])}</a>')
        assessment = (f'<p>{e(quality)}</p>{verdicts}' if r.get('mode') != 'smoke' and r.get('status') == 'format_valid' else '')
        return (f'<section class="view attempt" id="attempt-{index[id(r)]}">{back}'
                f'<h1>{e(attempt_label(r))}{number}</h1>'
                f'<p class="meta">{e(r.get("engine", "Engine not recorded"))} · {e(cost_text(r))}</p>'
                f'<p>{e(r.get("summary") or r.get("error") or "No response saved")}</p>'
                f'{findings}{assessment}{billing}{runtime}'
                f'<details><summary>Limitations and usage</summary><p>{e(limitation_text)}</p>'
                f'<p>Reasoning breakdown · {e(reasoning_text)}</p>'
                f'<p>Price source · {e((r.get("pricing") or {}).get("source", "Price source not recorded"))}</p>'
                '</details></section>')

    incomplete = [r for r in records if not r.get("cost_complete")]
    completed_cost = sum(r.get("cost_estimate_usd") or 0 for r in completed)
    known = sum(r.get("cost_estimate_usd") or 0 for r in records)
    grading_note = 'Guide-session assessment usage is excluded from measured evaluation costs. It is not assumed to be free.'
    complete_accounting = all(r.get("cost_complete") for r in completed)
    total_note = 'Incomplete accounting. Only recorded amounts are included.' if incomplete else ''
    title = "Security review" if metrics.get('security') else "Code review"
    scoring = ('<p>Known issues count once per review. Unsupported findings are shown out of all findings. '
               'A dash means the assessment is incomplete or unresolved.</p>' if metrics.get('security') else '')

    def count(n, label):
        return f"{n} {label}" + ('' if n == 1 else 's')

    warnings = []
    failed = sum(r.get('status') != 'format_valid' for r in records)
    if failed:
        warnings.append(f'{count(failed, "incomplete attempt")}. <a href="#usage">See run log</a>')
    if incomplete:
        warnings.append('Cost records are incomplete.')
    if has_subscription:
        warnings.append('Subscription amounts are API-equivalent estimates, not billed cost.')
    if not completed:
        warnings.append('No completed reviews yet.')
    notice = '<div class="notice">' + ' '.join(warnings) + '</div>' if warnings else ''
    billing_notice = ''
    if has_subscription:
        subscription_total = sum(r.get('cost_estimate_usd') or 0 for r in records if r.get('cost_basis') == 'api_equivalent_estimate')
        api_total = known - subscription_total
        billing_notice = (f'<div class="notice"><strong>API-equivalent estimates—not billed cost.</strong> '
            f'Claude Code subscription attempts: ${subscription_total:.4f} API-equivalent. '
            f'API-backed attempts: ${api_total:.4f} estimated at uncached list prices. '
            'Both are recorded subtotals if receipts are incomplete. Subscription charges and remaining quota are unavailable. '
            'Combined totals below are normalized estimates, not actual spend or savings against a subscription. '
            'Claude Code and OpenCode results compare review workflows, not models alone.</div>')
    estimate_label = 'Completed-review API-equivalent estimate' if has_subscription else 'Completed-review estimate'
    accounting_label = 'Recorded API-equivalent estimate across all attempts' if has_subscription else 'Recorded estimate across all attempts'
    demo_label = '<span class="demo" title="No model was evaluated.">Simulated data</span>' if demo else ''
    recorded = count(len(completed), "completed review")
    repeat_label = count(metrics['repeats'], 'run') + ' per PR'
    return f"""<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{'Simulated ' if demo else ''}{title}</title><style>{STYLE}{comparison.STYLE}</style><main>
<nav aria-label="Report"><a href="#overview">Overview</a><a href="#assessment">Findings</a><a href="#usage">Usage</a>{demo_label}</nav>
<section id="assessment" class="view"><h1>Findings</h1>
{overview(records, labels) or '<p>No reviews recorded.</p>'}
<details><summary>Scoring</summary>{scoring}
<p>A review passes if it finds every verified issue and all its reported findings are supported. PRs without verified issues measure completion only.</p>
<p>The guide’s assessment covers the pinned source and supplied issues. It is not independent certification.</p></details></section>
<section id="usage" class="view"><h1>Usage</h1>
<p>{accounting_label}: <strong>${known:.4f}</strong>. {e(total_note)}</p>
<p>{estimate_label}<strong>${completed_cost:.4f}{'' if complete_accounting else ' (partial)'}</strong></p>
<details><summary>Cost and timing</summary><p>{e(grading_note)} Estimates use uncached list prices.
Input includes cached tokens across rounds. Output includes reasoning.</p>
<p>Mean cost and median elapsed time include failed reviews and exclude setup.</p>{billing_notice}</details>
<details id="attempt-history"><summary>Setup and failed attempts · {len(history)}</summary>
{table(history, True) if history else '<p>No setup or failed attempts.</p>'}</details>
<details><summary>Completed reviews · {len(completed)}</summary>
{table(completed) if completed else '<p>No completed reviews yet.</p>'}</details>
<p class="meta">Generated {e(now()[:16].replace('T', ' '))} UTC</p></section>
{''.join(pr_page(pr) for pr in prs)}
{''.join(detail(r) for r in records)}
<section id="overview" class="view"><h1>{title}</h1>
<p class="meta">{count(metrics['cases'], 'PR')} · {count(len(metrics['models']), 'model')} · {repeat_label} · {recorded}</p>
{notice}{comparison.panel(metrics)}
</section></main></html>"""
