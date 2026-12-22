"""Shared planning, scheduling, attempt ledger, spend guard and recovery."""
import math
import time
from datetime import datetime, timezone

from .catalog import validate_config
from .claude_local import subscription
from .common import digest, now, read_json, write_json
from .outcomes import accounted, blocks_run
from .report import render
from .workloads import workload_for


def configuration(root):
    return validate_config(read_json(root / "config.json"))


def prices_for(root, config):
    prices = read_json(root / "prices.json")
    age = datetime.now(timezone.utc) - datetime.fromisoformat(prices["fetched_at"])
    if age.total_seconds() < 0 or age.total_seconds() > 24 * 3600:
        raise ValueError("Refresh prices before running: prices snapshot is older than 24 hours")
    for model in config["models"]:
        price = prices["models"].get(model["id"], {})
        if price.get("status") != "available":
            raise ValueError(f"Price unavailable for {model['id']}; no paid run started")
        for field in ('input_per_million', 'output_per_million'):
            value = price.get(field)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"Invalid price for {model['id']}")
        if any(price.get(k) != model[k] for k in ("provider", "model", "base_url")):
            raise ValueError("Model endpoint changed; refresh prices")
    return prices


def scope_digest(root, config, cases, prices):
    workload = workload_for(config)
    scope = {'config': config, 'cases': [case['fingerprint'] for _, case in cases],
             'candidate_settings': [workload.fingerprint(m, config['limits']) for m in config['models']],
             'rates': {m['id']: prices['models'][m['id']] for m in config['models']}}
    if config.get('workload', 'review') == 'review':
        scope['instructions'] = {kind: workload.instruction_digest(kind) for kind in {c['kind'] for _, c in cases}}
    return digest(scope)


def plan(root, config):
    workload = workload_for(config)
    cases = workload.selected_cases(root)
    prices = prices_for(root, config)
    items = []
    for _, case in cases:
        for model in config["models"]:
            limits = workload.limits_for(model, config['limits'])
            amount = workload.reservation(limits, prices["models"][model["id"]])
            items.append({"case": case["id"], "model": model["id"], "per_attempt_allowance_usd": amount,
                          "limits": limits,
                          "cost_basis": 'api_equivalent_estimate' if subscription(model) else 'uncached_list_price_estimate',
                          "repeats": config["repeats"]})
    result = {"prepared_at": now(), "cases": len(cases), "models": len(config["models"]),
              "budget_usd": config["budget_usd"], "items": items,
              "conservative_allowance_usd": sum(i["per_attempt_allowance_usd"] * i["repeats"] for i in items),
              "note": "Conservative scheduling allowance, not predicted spend or provider billing cap. Subscription attempts count at API-equivalent estimates, not billed cost or subscription quota."}
    write_json(root / "plan.json", result)
    return result


def attempts(root):
    return [(p.parent, read_json(p)) for p in sorted((root / "attempts").glob("*/receipt.json"))]


PREVIOUS_REVIEW = ("Saved reviews used an earlier reviewer. Use report to view them or a fresh "
                   "--state directory to evaluate the current reviewer.")


def previous_reviewer(config, saved):
    """Keep earlier paid results readable without scheduling a second review in their place."""
    if config.get('workload', 'review') != 'review':
        return False
    workload = workload_for(config)
    for path, receipt in saved:
        model = receipt.get('model')
        if receipt.get('smoke_for') or model not in config['models'] or not (path / 'result.json').exists():
            continue
        limits = workload.limits_for(model, config['limits'])
        if receipt.get('limits') != limits:
            continue
        fp = workload.fingerprint(model, config['limits'])
        if receipt['identity'] != workload.attempt_identity(receipt['case'], fp, limits, receipt.get('repeat', 1) - 1):
            return True
    return False


def spent(root):
    total = 0.0
    for path, receipt in attempts(root):
        if receipt.get("state") == "prepared":
            continue
        if not (path / "result.json").exists():
            raise ValueError("An attempt has no receipt after launch. Inspect it before starting more paid work.")
        result = read_json(path / "result.json")
        if not accounted(result):
            raise ValueError("An earlier attempt has unknown or partial cost. Reconcile it before starting more paid work.")
        if blocks_run(result):
            raise ValueError('An earlier setup/provider/runner failure needs attention before more paid work')
        total += result["cost_estimate_usd"]
    return total


def execute(root, config, smoke=False, dry=False, smoke_steps=4):
    if type(smoke_steps) is not int or not 3 <= smoke_steps <= 20:
        raise ValueError('Smoke steps must be an integer between 3 and 20')
    prices = prices_for(root, config)
    workload = workload_for(config)
    cases = [workload.smoke_case(root)] if smoke else workload.selected_cases(root)
    if not cases:
        raise ValueError("Prepare at least one case first")
    if not dry:
        failed = [c for c in workload.doctor(config) if not c["ok"]]
        if failed:
            raise ValueError("Preflight blocked: " + "; ".join(c["name"] for c in failed))
    # One process owns scheduling. A crash leaves its attempt visible for recovery.
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / "run.lock"
    import fcntl
    with lock_path.open("a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another evaluation is running")
        if not dry and previous_reviewer(config, attempts(root)):
            raise ValueError(PREVIOUS_REVIEW)
        proposal = root / 'pilot-plan.json'
        if not dry and proposal.exists() and 'scope_digest' in read_json(proposal):
            full = configuration(root)
            if scope_digest(root, full, workload.selected_cases(root), prices) != read_json(proposal)['scope_digest']:
                raise ValueError('Saved proposal differs from the current scope; inspect and approve a fresh plan')
        for case_path, case in cases:
            for model in config["models"]:
                model_fp = workload.fingerprint(model, config["limits"])
                if not smoke and not dry:
                    passing = any(r.get("smoke_for") == model_fp and (p / "result.json").exists()
                                  and read_json(p / "result.json").get("status") == "format_valid"
                                  and read_json(p / "result.json").get("cost_complete") for p, r in attempts(root))
                    if not passing:
                        raise ValueError(f"Run a successful smoke test for {model['id']} with these settings first")
                limits = workload.limits_for(model, config['limits'], smoke_steps if smoke else None)
                rate = prices["models"][model["id"]]
                for repeat in range(1 if smoke else config["repeats"]):
                    identity = workload.attempt_identity(case, model_fp, limits, repeat)
                    previous = [(p, r) for p, r in attempts(root) if r["identity"] == identity]
                    if previous and not dry:
                        p, r = previous[-1]
                        if (p / "result.json").exists():
                            if blocks_run(read_json(p / 'result.json')):
                                raise ValueError('Saved attempt blocks scheduling; inspect its setup/provider/usage failure')
                            print(f"Saved attempt: {case['id']} / {model['id']} (not rerun)")
                            continue
                        if r["state"] != "prepared":
                            raise ValueError("Unfinished attempt needs recovery before it can be rerun")
                    area = root / ("dry-run" if dry else "attempts") / identity[:20]
                    if not area.exists():
                        area.mkdir(parents=True)
                    workload.prepare_attempt(case_path, area, model, limits)
                    if dry:
                        print(f"Validated attempt: {area}")
                        continue
                    allowance = workload.reservation(limits, rate)
                    if spent(root) + allowance > config["budget_usd"]:
                        raise ValueError("Budget cannot cover the next attempt's conservative allowance; no call started")
                    receipt = {"identity": identity, "case": case, "model": model, "limits": limits,
                               "price_snapshot": prices, "state": "prepared", "prepared_at": now(),
                               "smoke_for": model_fp if smoke else None, "reserved_usd": allowance}
                    if not smoke:
                        receipt["repeat"] = repeat + 1
                    write_json(area / "receipt.json", receipt)
                    receipt.update(state="running", started_at=now())
                    write_json(area / "receipt.json", receipt)
                    print(f"Running {'setup smoke' if smoke else case['id']} / {model['id']}; allowance ${allowance:.3f}", flush=True)
                    try:
                        started = time.monotonic()
                        result = workload.run_attempt(case_path, area, case, model, limits, rate)
                        if not smoke:
                            result["repeat"] = repeat + 1
                        result['elapsed_seconds'] = round(time.monotonic() - started, 3)
                        write_json(area / "result.json", result)
                        receipt.update(state="finished", finished_at=now())
                        write_json(area / "receipt.json", receipt)
                        label = 'API-equivalent estimate (not billed cost)' if subscription(model) else 'cost estimate'
                        print(f"{result['status']}; {label}: {result['cost_estimate_usd']}")
                    finally:
                        render(root)
                    if blocks_run(result):
                        raise ValueError("Setup/provider/runner failed or cost is incomplete; stopped before additional paid work")
                    if result['status'] != 'format_valid':
                        print('Recorded unsuccessful attempt and its cost; continuing other approved attempts without retrying it.', flush=True)
