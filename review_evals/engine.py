import importlib.metadata
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

from .common import HARBOR_VERSION, OPENCODE_VERSION, CLAUDE_CODE_VERSION, now, read_json, write_json
from .prompts import prompt


def doctor(config=None):
    checks = [{"name": "Python 3.12+", "ok": sys.version_info >= (3, 12)}]
    for binary in ["git", "docker"]:
        checks.append({"name": binary, "ok": shutil.which(binary) is not None})
    try:
        p = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, timeout=10)
        checks.append({"name": "Local Docker engine", "ok": p.returncode == 0,
                       "detail": p.stdout.decode().strip() if p.returncode == 0 else "Start or repair your local Docker runtime"})
    except (OSError, subprocess.TimeoutExpired):
        checks.append({"name": "Local Docker engine", "ok": False, "detail": "Docker unavailable"})
    try:
        version = importlib.metadata.version("harbor")
    except importlib.metadata.PackageNotFoundError:
        version = "not installed"
    checks.append({"name": f"Harbor {HARBOR_VERSION}", "ok": version == HARBOR_VERSION, "detail": version})
    for model in (config or {}).get("models", []):
        is_local = urlsplit(model["base_url"]).hostname in ("localhost", "127.0.0.1", "host.docker.internal")
        checks.append({"name": f"{model['id']} credentials", "ok": is_local or bool(os.getenv(model["key_env"])),
                       "detail": "Local endpoint" if is_local else model["key_env"] + " presence only; connectivity tested by smoke"})
    return checks


def make_smoke_case(root):
    path = root / "smoke-case"
    path.mkdir(parents=True, exist_ok=True)
    for folder in ("source", "before"):
        (path / folder).mkdir(exist_ok=True)
        (path / folder / "arithmetic.py").write_text("def add(a, b):\n    return " + ("a + b" if folder == "source" else "b + a") + "\n")
    (path / "change.diff").write_text("--- a/arithmetic.py\n+++ b/arithmetic.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return b + a\n+    return a + b\n")
    import hashlib
    metadata = {"arithmetic.py": {"lines": 2, "sha256": hashlib.sha256((path / 'source/arithmetic.py').read_bytes()).hexdigest()}}
    before = {"arithmetic.py": {"lines": 2, "sha256": hashlib.sha256((path / 'before/arithmetic.py').read_bytes()).hexdigest()}}
    case = {"id": "setup-smoke", "kind": "smoke", "mode": "smoke", "files": metadata,
            "before_files": before, "changed_files": ["arithmetic.py"], "fingerprint": "setup-smoke-v2"}
    write_json(path / "case.json", case)
    return path


def build_task(case_path, task_dir, engine="opencode"):
    """Package only the pinned snapshots; reference answers never enter the agent image."""
    case = read_json(case_path / "case.json")
    env = task_dir / "environment"
    env.mkdir(parents=True)
    for folder in ("source", "before"):
        shutil.copytree(case_path / folder, env / folder)
    shutil.copyfile(case_path / "change.diff", env / "change.diff")
    shutil.copyfile(Path(__file__).with_name('rounds.mjs'), env / 'rounds.mjs')
    # Install the pinned engines before copying case data so the layer is cached.
    (env / "Dockerfile").write_text("FROM node:22-bookworm-slim\n"
        "RUN apt-get update && apt-get install -y --no-install-recommends python3 curl ca-certificates git ripgrep procps "
        "&& ln -s /usr/bin/python3 /usr/local/bin/python && rm -rf /var/lib/apt/lists/*\n"
        f"RUN npm install -g opencode-ai@{OPENCODE_VERSION} @anthropic-ai/claude-code@{CLAUDE_CODE_VERSION} "
        "&& npm cache clean --force && opencode --version && claude --version\n"
        "COPY rounds.mjs /opt/review-evals/rounds.mjs\n"
        "WORKDIR /workspace\nRUN git init -q\nCOPY source /workspace/source\nCOPY before /workspace/before\nCOPY change.diff /workspace/change.diff\n")
    (task_dir / "instruction.md").write_text(prompt(case["kind"]))
    (task_dir / "task.toml").write_text('schema_version = "1.4"\n'
        'artifacts = [{source = "/logs/agent/' + engine + '.txt", destination = "review-events.jsonl"}]\n'
        '[metadata]\nkind = "' + case["kind"] + '"\n'
        '[agent]\ntimeout_sec = 900\n'
        '[environment]\ncpus = 2\nmemory_mb = 2048\n')
    # Harbor's task layout requires a test script. Its verifier is disabled:
    # output is validated locally in collect().
    (task_dir / "tests").mkdir()
    (task_dir / "tests" / "test.sh").write_text('#!/bin/sh\nexit 0\n')
    return task_dir


def agent_config(model, limits):
    provider = model["provider"]
    model_id = model["model"]
    base_url = model["base_url"].replace("localhost", "host.docker.internal").replace("127.0.0.1", "host.docker.internal")
    if model.get("engine", "opencode") == "claude-code":
        if provider == "openai":
            raise ValueError("Claude Code requires an Anthropic-compatible endpoint; use OpenCode for direct OpenAI access")
        return {"import_path": "review_evals.harbor_agent:ReviewClaudeCode",
                "model_name": model_id, "skip_model_parsing": True,
                "base_url": base_url.removesuffix('/v1'), "model_api_key_name": model["key_env"],
                "override_timeout_sec": limits["timeout_sec"],
                "kwargs": {"version": CLAUDE_CODE_VERSION, "reasoning_effort": model["effort"],
                    "max_turns": limits["steps"], "permission_mode": "dontAsk",
                    "allowed_tools": "Read,Grep,Glob", "disallowed_tools": "mcp__*", "disable_web_search": True}}
    model_settings = {"name": model_id, "limit": {"context": limits["context_tokens"], "output": limits["output_tokens"]},
                      "options": {"reasoningEffort": model["effort"], "maxOutputTokens": limits["output_tokens"]}}
    # Native Anthropic options differ from the OpenAI-compatible provider.
    if provider == "anthropic":
        model_settings["options"] = {"thinking": {"type": "adaptive"}, "effort": model["effort"],
                                     "maxOutputTokens": limits["output_tokens"]}
    provider_config = {"options": {"baseURL": base_url, "apiKey": "{env:" + model["key_env"] + "}"},
                       "models": {model_id: model_settings}}
    if provider == "ollama":
        provider_config["npm"] = "@ai-sdk/openai-compatible"
    config = {"model": provider + "/" + model_id, "default_agent": "reviewer", "share": "disabled",
              "autoupdate": False, "instructions": [],
              "plugin": [["file:///opt/review-evals/rounds.mjs", {"maxRounds": limits["steps"],
                          "outputTokens": limits['output_tokens']}]], "mcp": {},
              "snapshot": False, "lsp": False, "formatter": False,
              "agent": {"title": {"disable": True}, "summary": {"disable": True},
                    # rounds.mjs enforces the limit before the generic max-step prompt.
                    "reviewer": {"mode": "primary", "steps": limits["steps"] + 1,
                    "permission": {"*": "deny", "read": {"*": "deny", "change.diff": "allow",
                        "source": "allow", "source/**": "allow", "before": "allow", "before/**": "allow"},
                                   "glob": "allow", "grep": "allow", "list": "allow"}}},
              "provider": {provider: provider_config}, "compaction": {"auto": False}}
    return {"import_path": "review_evals.harbor_agent:ReviewOpenCode",
            "model_name": provider + "/" + model_id, "skip_model_parsing": True,
            "base_url": base_url, "model_api_key_name": model["key_env"],
            "override_timeout_sec": limits["timeout_sec"],
            "kwargs": {"version": OPENCODE_VERSION, "disable_web_search": True, "opencode_config": config}}


def job_config(task, model, limits, attempt):
    return {"schema_version": 1, "job_name": "trial", "jobs_dir": str(attempt / "jobs"),
            "n_concurrent_trials": 1, "n_attempts": 1, "retry": {"max_retries": 0},
            "environment": {"type": "docker", "delete": True},
            # Output is validated locally in collect(); nothing runs in a verifier.
            "verifier": {"disable": True},
            "tasks": [{"path": str(task)}], "agents": [agent_config(model, limits)]}


def validate_job(config, task_dir):
    from harbor.models.job.config import JobConfig
    from harbor.models.task.task import Task
    from harbor.agents.installed.opencode import OpenCodeOptions
    from harbor.agents.installed.claude_code import ClaudeCodeOptions
    parsed = JobConfig.model_validate(config)
    options = ClaudeCodeOptions if "ReviewClaudeCode" in (parsed.agents[0].import_path or "") else OpenCodeOptions
    options.model_validate(parsed.agents[0].kwargs)
    Task(task_dir=task_dir)
    return parsed


def run_job(config_file):
    binary = Path(sys.executable).parent / "harbor"
    if not binary.exists():
        found = shutil.which("harbor")
        if not found:
            raise ValueError("Install the runner: uv sync --extra runner")
        binary = Path(found)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    env["HARBOR_TELEMETRY"] = "off"
    env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(read_json(config_file.parent / "receipt.json")["limits"]["output_tokens"])
    # Do not capture environment values in saved config or console output.
    with (config_file.parent / "harbor.log").open("w") as log:
        proc = subprocess.run([str(binary), "run", "--config", str(config_file)],
                              env=env, stdout=log, stderr=subprocess.STDOUT)
    return proc.returncode


def collect(attempt, case, model, rate):
    """Read one attempt's saved files into a result. Makes no model calls."""
    from . import writing
    from .contract import completed, final_review, review_from_text, parse_events, usage_from_events, check_reads
    from .pricing import estimate
    engine = model.get("engine", "opencode")
    logs = sorted((attempt / "jobs").glob("**/agent/" + engine + ".txt"))
    events = parse_events(logs[0].read_text()) if len(logs) == 1 else []
    result_files = [p for p in (attempt / "jobs").glob("**/result.json") if "agent_result" in read_json(p)]
    trial = read_json(result_files[0]) if len(result_files) == 1 else {}
    result = {"model_id": model["id"], "engine": engine, "case_id": case["id"], "mode": case["mode"],
              "status": "failed", "quality": "not_assessed", "findings": [], "recorded_at": now(),
              "usage": usage_from_events(events), "pricing": rate, "error": None}
    replies = writing.saved(attempt)
    if replies:
        result["explore_usage"] = result["usage"]
        result["usage"] = writing.total_usage(result["usage"], replies)
        result["writing"] = {"requests": len(replies), "complete": result["usage"] is not None,
                             "tool_call_replies": sum(bool(r.get("tool_call")) for r in replies)}
    result["cost_estimate_usd"] = estimate(result["usage"], rate)
    # A failed/incomplete request can have additional unreported billed work.
    result["cost_complete"] = completed(events) and not trial.get("exception_info")
    try:
        if replies:
            reply = replies[-1]
            if reply.get("status") != "received":
                raise ValueError("Writing request failed; inspect the saved reply")
            if reply.get("tool_call") or not reply.get("content", "").strip():
                raise ValueError("Writing request returned a tool call instead of a review")
            if reply.get("finish_reason") != "stop":
                raise ValueError("Writing request did not finish its reply")
            review = review_from_text(reply["content"], case)
        else:
            review = final_review(events, case)
            if not completed(events) or trial.get("exception_info"):
                raise ValueError("Review did not finish successfully; inspect the saved trial")
            if case["mode"] == "smoke" and writing.eligible(model):
                check_reads(events)  # Explain a missing read before requesting a separate write.
                raise ValueError("Setup has not exercised the writing request")
        result["read_paths"] = check_reads(events)
        result.update(review)
        result["written_by"] = "writing_request" if replies else "agent"
        result["status"] = "format_valid"
    except (ValueError, KeyError, TypeError) as exc:
        result["error"] = str(exc)
    result["cost_complete"] = bool(result["cost_complete"] and result["usage"] is not None and result["cost_estimate_usd"] is not None)
    return result
