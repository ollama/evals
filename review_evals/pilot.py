"""Guide a prepared experiment through setup, execution and assessment."""
from .common import read_json, write_json
from .experiment import PREVIOUS_REVIEW, previous_reviewer, scope_digest
from .experiment import attempts, configuration, execute, plan, prices_for, spent
from .outcomes import blocks_run
from .workloads import workload_for


def status(root):
    if not (root / "config.json").exists():
        return {"stage": "setup", "next": "Choose the task, models and experiment allowance, then run init."}
    config = configuration(root)
    workload = workload_for(config)
    cases = workload.selected_cases(root)
    saved = attempts(root)
    results = [(p, read_json(p / "result.json")) for p, _ in saved if (p / "result.json").exists()]
    failed = [str(p) for p, r in results if r.get("status") != "format_valid"]
    blocking = [str(p) for p, r in results if blocks_run(r)]
    unfinished = [str(p) for p, r in saved if r.get("state") == "running" and not (p / "result.json").exists()]
    smoke = {m["id"]: any(r.get("smoke_for") == workload.fingerprint(m, config["limits"])
                           and (p / "result.json").exists()
                           and read_json(p / "result.json").get("status") == "format_valid"
                           and read_json(p / "result.json").get("cost_complete") for p, r in saved) for m in config["models"]}
    try:
        prices_for(root, config)
        fresh = True
    except (OSError, ValueError, KeyError):
        fresh = False
    import fcntl
    active = False
    for path in (root / 'pilot.lock', root / 'run.lock'):
        if path.exists():
            with path.open('r') as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    active = True
                else:
                    fcntl.flock(lock, fcntl.LOCK_UN)
    expected = expected_attempts(workload, cases, config)
    historical = previous_reviewer(config, saved)
    finished = {r['identity']: read_json(p / 'result.json') for p, r in saved
                if r['identity'] in expected and (p / 'result.json').exists()
                and not blocks_run(read_json(p / 'result.json'))}
    pending = [r for r in finished.values() if r.get('status') == 'format_valid' and workload.grading.load(root, r) is None]
    if active:
        stage, next_step = 'running', 'The pilot is running. Wait for its result; do not start a second run.'
    elif unfinished or blocking:
        stage, next_step = 'inspect', 'Inspect setup/provider/runner failures or unknown spending before continuing. Do not silently repeat paid attempts.'
    elif not cases:
        stage, next_step = 'samples', 'Prepare the selected cases for this workload.'
    elif historical:
        stage, next_step = 'report', PREVIOUS_REVIEW
    elif pending:
        stage, next_step = 'assessment', 'Guide: assess saved attempts with grade --attempt PATH, then save with --file. Continue assessment and rebuild the final report in this session; no additional customer approval is needed.'
    elif expected and expected == set(finished):
        stage, next_step = 'report', 'Open reports/index.html. All selected attempts are accounted for; failed attempts remain failures. Guide assessment covers completed attempts only.'
    elif not fresh:
        stage, next_step = 'prices', 'Run prices to fetch current rates, then pilot to inspect the plan.'
    elif not all(smoke.values()):
        stage, next_step = 'smoke', 'Inspect the pilot plan, confirm the allowance, then pilot --run. Smoke checks run first.'
    else:
        stage, next_step = 'run', 'Run pilot --run to resume; existing identical attempts are not repeated.'
    return {"stage": stage, "next": next_step, "previous_reviewer": historical,
            "models": [m["id"] for m in config["models"]],
            "cases": [c["id"] for _, c in cases], "smoke_passed": smoke,
            "completed_attempts": sum(r.get("mode") != "smoke" and r.get("status") == "format_valid" for _, r in results),
            "failed_attempts": failed, "blocking_attempts": blocking, "unfinished_attempts": unfinished,
            "prices_current": fresh, "report": str(root / "reports/index.html")}


def pilot(root, run=False):
    if not run:
        return _pilot(root, run)
    import fcntl
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'pilot.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Another pilot is running')
        return _pilot(root, run)


def _pilot(root, run=False):
    """One supported path; no tuning, hidden retries, or new execution engine."""
    from .report import render
    config = configuration(root)
    workload = workload_for(config)
    progress = status(root)
    if progress['previous_reviewer']:
        raise ValueError(PREVIOUS_REVIEW)
    if not progress["cases"]:
        raise ValueError("Prepare at least one case before the pilot")
    planned = plan(root, config)
    prices = prices_for(root, config)
    smoke_allowance = sum(workload.reservation(workload.limits_for(m, config['limits'], 8), prices['models'][m['id']])
                          for m in config['models'] if not progress['smoke_passed'][m['id']])
    checks = workload.doctor(config)
    output = {"mode": "execute" if run else "plan_only", "models": progress["models"], "cases": progress["cases"],
              "attempt_budget_usd": config["budget_usd"],
              "total_budget_usd": config["budget_usd"],
              "assessment": "Guide session; usage excluded from measured evaluation costs",
              "conservative_allowance_usd": planned["conservative_allowance_usd"] + smoke_allowance,
              "preflight": checks, "progress": progress, "scope": "all_cases",
              "note": "Allowances are scheduling guards, not invoices or hard provider caps. Guide-session usage is excluded, not zero. Saved attempts are reused. Accounted case failures remain in results while other approved cases continue; setup/provider/runner failures or unknown spending stop paid work."}
    from .claude_local import subscription
    if any(subscription(m) for m in config['models']):
        output['review_budget_basis'] = 'API-equivalent scheduling allowance; subscription charges and quota unavailable'
        output['subscription_models'] = [m['id'] for m in config['models'] if subscription(m)]
        output['note'] += ' Subscription reviews consume Claude plan usage. Their API-equivalent estimates count against the scheduling allowance, but are not billed costs or evidence of savings against a subscription. Different engines compare workflows, not models alone.'
    cases = workload.selected_cases(root)
    output['workload'] = config.get('workload', 'review')
    output['sample'] = [workload.describe(case) for _, case in cases]
    output['candidates'] = config['models']
    if 'shortlist' in config:
        output['starting_shortlist'] = config['shortlist']
    output['limits'] = config['limits']
    output['repeats'] = config['repeats']
    output['planned_attempts'] = len(cases) * len(config['models']) * config['repeats']
    output['scope_digest'] = scope_digest(root, config, cases, prices)
    path = root / 'pilot-plan.json'
    if run and path.exists() and read_json(path).get('scope_digest', output['scope_digest']) != output['scope_digest']:
        raise ValueError('Experiment scope or prices changed. Inspect a fresh pilot plan and approve it before running.')
    write_json(path, output)
    if not run:
        return output
    if any(not c["ok"] for c in checks):
        raise ValueError("Preflight blocked: " + "; ".join(c["name"] for c in checks if not c["ok"]))
    if progress["blocking_attempts"] or progress["unfinished_attempts"]:
        raise ValueError("Inspect blocking or unfinished attempts first; pilot will not silently skip them")
    spent(root)  # Reject unknown prior accounting before any model calls.
    # All setup checks pass before case execution.
    try:
        missing = [m for m in config['models'] if not progress['smoke_passed'][m['id']]]
        if missing:
            execute(root, {**config, 'models': missing}, smoke=True, smoke_steps=8)
        execute(root, config)
    finally:
        render(root)
    reviews = current_attempts(root, config)
    pending = [{'attempt': str(area), 'case': r['case_id'], 'model': r['model_id']}
               for area, r in reviews if workload.grading.load(root, r) is None]
    attempted = current_attempts(root, config, include_failed=True)
    failed_attempts = [{'attempt': str(area), 'case': r['case_id'], 'model': r['model_id']}
                      for area, r in attempted if r['status'] != 'format_valid']
    all_done = len(attempted) == len(progress['cases']) * len(config['models']) * config['repeats']
    return {**output, 'status': 'assessment' if pending else
            (('complete_with_failures' if failed_attempts else 'complete') if all_done else 'run'),
            'pending_assessments': pending,
            'failed_attempts': failed_attempts,
            'next': 'Guide: inspect the saved evidence and criteria, save grade --attempt PATH --file FILE, then rebuild the report. Continue this assessment in the guiding session without asking for permission. Mark unresolved judgments unclear and surface them in the final report; pause only if an execution issue prevents progress.',
            'report': str(root / 'reports/index.html')}


def current_attempts(root, config, include_failed=False):
    workload = workload_for(config)
    expected = expected_attempts(workload, workload.selected_cases(root), config)
    records = {}
    for path, receipt in attempts(root):
        if receipt['identity'] not in expected or not (path / 'result.json').exists():
            continue
        result = read_json(path / 'result.json')
        if result.get('status') == 'format_valid' or (include_failed and not blocks_run(result)):
            records[receipt['identity']] = (path, result)
    return list(records.values())


def expected_attempts(workload, cases, config):
    expected = set()
    for model in config['models']:
        fingerprint = workload.fingerprint(model, config['limits'])
        limits = workload.limits_for(model, config['limits'])
        for _, case in cases:
            for repeat in range(config['repeats']):
                expected.add(workload.attempt_identity(case, fingerprint, limits, repeat))
    return expected
