"""PR and security workloads over pinned code changes."""
from pathlib import Path

from . import grading, writing
from .cases import check_case, review_kind
from .catalog import review_limits
from .claude_local import subscription, prepare_native, run_native, collect_native, doctor
from .common import HARBOR_VERSION, OPENCODE_VERSION, CLAUDE_CODE_VERSION, digest, read_json, write_json
from .engine import build_task, collect, job_config, make_smoke_case, run_job, validate_job
from .outcomes import accounted, classify
from .pricing import reservation
from .prompts import instruction_digest
from .report import review_document as report_document

def selected_cases(root):
    cases = [(p.parent, check_case(p.parent)) for p in sorted((root / "cases").glob("*/case.json"))]
    review_kind(root, prepared=(case['kind'] for _, case in cases))
    return cases


def fingerprint(model, limits):
    import hashlib
    # Only reviewer behavior invalidates paid review reuse. Reports, assessment
    # and local output parsing are downstream and must not trigger new reviews.
    directory = Path(__file__).parent
    files = ('engine.py', 'harbor_agent.py', 'rounds.mjs', 'writing.py')
    if subscription(model):
        files += ('claude_local.py',)
    code = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in files}
    code['setup'] = instruction_digest('smoke')
    return digest({"model": model, "limits": limits, "harbor": HARBOR_VERSION,
                   "opencode": OPENCODE_VERSION, "claude_code": CLAUDE_CODE_VERSION, "implementation": code})


def attempt_identity(case, model_fp, limits, repeat):
    return digest({"case": case["fingerprint"], "model": model_fp, "repeat": repeat,
                   "limits": limits, "instructions": instruction_digest(case['kind'])})


def smoke_case(root):
    review_kind(root)
    path = make_smoke_case(root)
    return path, read_json(path / 'case.json')


def limits_for(model, limits, smoke_steps=None):
    effective = review_limits(model, limits)
    if smoke_steps is not None:
        effective.update(steps=smoke_steps, context_tokens=16000, timeout_sec=300)
    return effective


def prepare_attempt(case_path, area, model, limits):
    if subscription(model):
        prepare_native(case_path, area, model, limits)
    else:
        if not (area / 'task').exists():
            build_task(case_path, area / "task", model.get("engine", "opencode"))
        job = job_config(area / "task", model, limits, area)
        validate_job(job, area / "task")
        write_json(area / "job.json", job)


def run_attempt(case_path, area, case, model, limits, rate):
    code = (run_native if subscription(model) else run_job)(area / "job.json")
    result = (collect_native if subscription(model) else collect)(area, case, model, rate)
    result = classify(result, area, model, code)
    if (not subscription(model) and writing.eligible(model) and accounted(result)
            and result['status'] != 'format_valid' and result.get('failure_scope') == 'review'
            and writing.write_review(area, case, model, limits)):
        result = classify(collect(area, case, model, rate), area, model, code)
    return result


def describe(case):
    return {k: case[k] for k in ('id', 'kind', 'mode', 'base', 'head', 'fingerprint') if k in case}
