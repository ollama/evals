"""A compact, evidence-led overview; no automatic winner or quality equivalence."""
import html



def assessment(r):
    return r.get('guide_assessment') or {}


def overview(records, labels=None):
    labels = labels or {}
    e = lambda x: html.escape(str(x), quote=True)
    reviews = [r for r in records if r.get('mode') != 'smoke']
    if not reviews:
        return ''
    models = sorted({r['model_id'] for r in reviews})
    rows = []
    has_known = any(r.get('guide_assessment', {}).get('known_issues') for r in reviews)
    for model in models:
        runs = [r for r in reviews if r['model_id'] == model]
        good = [r for r in runs if r.get('status') == 'format_valid']
        assessed = [r for r in good if assessment(r)]
        findings = [f for r in assessed for f in assessment(r).get('findings', [])]
        quality = (f"{sum(f['verdict']=='supported' for f in findings)} supported · "
                   f"{sum(f['verdict']=='unsupported' for f in findings)} unsupported · "
                   f"{sum(f['verdict']=='unclear' for f in findings)} unresolved") if assessed else 'Not assessed'
        if assessed and len(assessed) < len(good):
            quality += f" · {len(good)-len(assessed)} reviews pending"
        if assessed and not any(r.get('findings') for r in assessed):
            quality = ('No reported findings; see known-issue coverage' if any(r.get('guide_assessment', {}).get('known_issues') for r in assessed)
                       else 'No reported findings to assess; detection unmeasured')
        complete_cost = all(r.get('cost_complete') for r in runs)
        cost = sum(r.get('cost_estimate_usd') or 0 for r in runs)
        cost_label = f'${cost:.4f}' + ('' if complete_cost else ' subtotal')
        if all(r.get('cost_estimate_usd') is None for r in runs):
            cost_label = 'Unknown'
        if any(r.get('cost_basis') == 'api_equivalent_estimate' for r in runs):
            cost_label += ' API-equivalent; billed cost unavailable'
        usage_complete = all(r.get('usage') for r in runs)
        tokens = [f"{sum(r['usage'].get(k, 0) for r in runs):,}" if usage_complete else 'Incomplete receipts'
                  for k in ('input_tokens', 'output_tokens')]
        cells = [labels.get(model, model), f'{len(good)}/{len(runs)}', quality,
                 cost_label, *tokens]
        if has_known:
            issues = [i for r in good for i in r.get('guide_assessment', {}).get('known_issues', [])]
            cells.insert(2, (f"{sum(i['outcome']=='found' for i in issues)}/{len(issues)} found · {sum(i['outcome']=='missed' for i in issues)} missed · {sum(i['outcome']=='unclear' for i in issues)} unclear" if issues else 'Not assessed against known issues'))
        rows.append('<tr>' + ''.join('<td>' + e(c) + '</td>' for c in cells) + '</tr>')
    for r in reviews:
        if r.get('status') != 'format_valid':
            rows.append(f'<tr><td>{e(labels.get(r["model_id"], r["model_id"]))}</td><td colspan="{6 if has_known else 5}">'
                        f'{e(r["case_id"])} · {e(r.get("error") or r["status"])}</td></tr>')
    failed = any(r.get('status') != 'format_valid' for r in reviews)
    from .outcomes import blocks_run
    blocking = any(blocks_run(r) for r in reviews)
    pending = any(not assessment(r) for r in reviews if r.get('status') == 'format_valid')
    insufficient = any(f['verdict']=='unclear' for r in reviews for f in assessment(r).get('findings', []))
    if any(i['outcome'] == 'unclear' for r in reviews for i in r.get('guide_assessment', {}).get('known_issues', [])):
        insufficient = True
    if blocking:
        next_step = 'Inspect incomplete reviews before comparing models. Change one relevant setting on the same inputs, preserving this run; do not expand the sample yet.'
    elif pending:
        next_step = 'Assess the saved findings before drawing a quality conclusion. The guide can inspect the pinned source and save an assessment without repeating reviews.'
    elif insufficient:
        next_step = 'Add the missing caller, dependency or guard evidence to assessment first. Do not send reference answers back to the reviewer.'
    elif failed:
        next_step = 'Compare completed reviews alongside the recorded failure rate and costs. Failed reviews remain in the comparison; any targeted retry is a separate, explicit experiment.'
    else:
        next_step = 'Add PRs with independently verified bugs. Supported findings measure evidence for reported issues; they do not measure everything a reviewer missed.'
    return (
            '<div class="table"><table><tr><th>Model</th><th>Completed</th>' + ('<th>Known issues</th>' if has_known else '') + '<th>Finding assessment</th><th>Review estimate</th><th>Input tokens</th><th>Output tokens</th></tr>' + ''.join(rows) + '</table></div>'
            '<details><summary>Suggested next step</summary><p>' + e(next_step) + '</p></details>')
