import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from .catalog import CANDIDATES, initial_config, validate_config
from .cases import prepare, review_kind
from .common import write_json
from .experiment import configuration, plan, execute
from .pricing import refresh
from .report import render
from .claude_local import inspect_cli
from .workloads import workload_for
from .shortlists import SHORTLISTS


def list_models(kind):
    workload = "bot" if kind == "bot" else SHORTLISTS[kind].workload
    kinds = [key for key, entry in SHORTLISTS.items() if entry.workload == "bot"] if kind == "bot" else [kind]
    for key in kinds:
        shortlist = SHORTLISTS[key]
        print(f"{shortlist.task} ({key}) · evidence checked {shortlist.reviewed_on}")
        for candidate in shortlist.candidates:
            print(f"  {candidate.model} — {candidate.rationale}\n    {candidate.source}")
        print(f"  {shortlist.limitation}\n")
    supported = [name for name, c in CANDIDATES.items() if workload == "review" or c["provider"] == "ollama"]
    print("Supported IDs for an explicit comparison: " + ", ".join(supported))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Guided code review and working-bot evaluations")
    parser.add_argument("--state", default=".eval", help="Local state directory (default .eval)")
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("doctor", help="Check local dependencies and credential presence; no model calls")
    models = subs.add_parser("models", help="Show evidence-backed candidates")
    models.add_argument("--kind", choices=[*SHORTLISTS, "bot"],
                        help="Use case, or bot to browse working-app shortlists. Defaults to the experiment's kind.")
    init = subs.add_parser("init", help="Save selected models and budget")
    init.add_argument("--workload", choices=["review", "bot"], help="Inferred from --kind when supplied")
    init.add_argument("--kind", choices=SHORTLISTS, help="Use the starting comparison for this task")
    init.add_argument("--models", help="Override the starting comparison with comma-separated model IDs")
    init.add_argument("--budget-usd", type=float, default=5)
    init.add_argument("--repeats", type=int, default=1, choices=range(1, 6),
                      help="Attempts per case and model (default 1). Use 3 to compare consistency. Setup runs once.")
    init.add_argument("--engine", choices=["opencode", "claude-code"], default="opencode")
    init.add_argument('--claude-code-subscription', action='store_true',
                      help='Use native signed-in Claude Code for selected Anthropic baselines; estimates are API-equivalent, not subscription bills')
    prep = subs.add_parser("prepare", help="Pin a committed change without executing repository code")
    for flag in ["repo", "base", "head", "case"]:
        prep.add_argument("--" + flag, required=True)
    prep.add_argument("--kind", choices=["pr", "security"])
    prep.add_argument("--mode", choices=["historical", "live"], default="historical")
    prep.add_argument("--max-source-mb", type=int,
                      help="Optional per-revision limit in decimal MB (default: warn above 30 MB, no cap)")
    prep.add_argument("--max-file-mb", type=int, default=1,
                      help="Maximum size per source file in decimal MB (default 1)")
    inspect = subs.add_parser("inspect-bot", help="Inspect a working-app checkout from its root without executing it")
    inspect.add_argument("--repo", required=True)
    bot_case = subs.add_parser("prepare-bot", help="Pin a working-bot case, turns and private criteria")
    bot_case.add_argument("--file", required=True, help="Local case manifest prepared by the guide")
    subs.add_parser("prices", help="Fetch live rates and save provenance")
    subs.add_parser("plan", help="Show conservative allowances without model calls")
    for name in ("smoke", "run"):
        p = subs.add_parser(name)
        p.add_argument("--dry-run", action="store_true", help="Validate prepared inputs without starting the app or calling a model")
        if name == "smoke":
            p.add_argument("--steps", type=int, default=4, help="Smoke-only model round limit; review limits stay unchanged")
    subs.add_parser("report", help="Rebuild HTML from saved results; no model calls")
    subs.add_parser("status", help="Show saved progress and the next step; no model calls")
    sample = subs.add_parser("samples", help="Suggest a few changes from local Git history; no model calls")
    sample.add_argument("--repo", required=True)
    sample.add_argument("--limit", type=int, default=3)
    sample.add_argument('--history-limit', type=int, default=200, help='First-parent commits to search, 1–2000 (default 200)')
    sample.add_argument("--kind", choices=["pr", "security"])
    guided = subs.add_parser("pilot", help="Plan or run the evaluation, then hand results to the guide for assessment")
    guided.add_argument("--run", action="store_true", help="Start/resume paid work within the displayed allowances")
    grade = subs.add_parser('grade', help='Prepare or save guide-led assessment; no model calls')
    grade.add_argument('--attempt', required=True)
    grade.add_argument('--file', help='Completed assessment JSON; omit to get the template and source paths')
    subs.add_parser("demo", help="Render explicitly simulated output; no model calls")
    args = parser.parse_args(argv)
    root = Path(args.state).expanduser().resolve()
    try:
        if args.command == "models":
            kind = args.kind
            if not kind and (root / "config.json").exists():
                config = configuration(root)
                kind = config.get("shortlist", {}).get("kind") or config.get("workload")
            list_models(review_kind(root) if kind in (None, "review") else kind)
        elif args.command == "doctor":
            config = configuration(root) if (root / "config.json").exists() else None
            checks = workload_for(config or {}).doctor(config)
            for c in checks:
                print(f"{'OK' if c['ok'] else 'BLOCKED'}  {c['name']}  {c.get('detail', '')}")
            return 0 if all(c["ok"] for c in checks) else 1
        elif args.command == "init":
            if (root / "config.json").exists():
                raise ValueError("Configuration exists; edit it to preserve progress, or choose another --state directory")
            kind = args.kind
            if args.workload != 'bot' and kind in (None, 'pr', 'security'):
                kind = review_kind(root, kind)
            shortlist = SHORTLISTS.get(kind)
            if shortlist and args.workload and shortlist.workload != args.workload:
                raise ValueError(f"{kind} belongs to the {shortlist.workload} workload")
            workload = shortlist.workload if shortlist else args.workload
            if args.models is not None:
                names = [name.strip() for name in args.models.split(",")]
            elif shortlist:
                names = [candidate.model for candidate in shortlist.candidates]
            else:
                raise ValueError("Choose a bot use case from 'models --kind bot' with --kind, or supply --models for another task")
            config = validate_config(initial_config(names, args.budget_usd))
            config["repeats"] = args.repeats
            if shortlist:
                config["shortlist"] = {"kind": kind, **asdict(shortlist)}
            for model in config["models"]:
                model["engine"] = args.engine
            if workload == "bot":
                if args.claude_code_subscription or args.engine != "opencode":
                    raise ValueError("Bot evaluations use the running app and Ollama Cloud")
                if root.exists() and any(root.iterdir()):
                    raise ValueError("Initialize bot experiments in an unused directory")
                config["workload"] = "bot"
                config["limits"] = {"steps": 7, "context_tokens": 16000, "output_tokens": 2048, "timeout_sec": 240}
                for model in config["models"]:
                    model.pop("output_tokens", None)
                    model.pop("engine")
                    model.pop("effort")
            if args.claude_code_subscription:
                baselines = [m for m in config['models'] if m['provider'] == 'anthropic']
                if not baselines:
                    raise ValueError('--claude-code-subscription requires an Anthropic baseline in --models')
                native = inspect_cli()
                for model in baselines:
                    model.update(engine='claude-code', auth='claude-code-subscription', claude_code_version=native['version'])
            validate_config(config)
            write_json(root / "config.json", config)
            print(root / "config.json")
        elif args.command == "prepare":
            print(prepare(root, Path(args.repo).expanduser().resolve(), args.base, args.head, args.case,
                          args.kind, args.mode, max_source_mb=args.max_source_mb, max_file_mb=args.max_file_mb))
        elif args.command == "inspect-bot":
            from .bot import inspect_repo
            print(json.dumps(inspect_repo(Path(args.repo).expanduser().resolve()), indent=2))
        elif args.command == "prepare-bot":
            if configuration(root).get("workload") != "bot":
                raise ValueError("Initialize a bot experiment with init --workload bot")
            from .bot import prepare_case
            print(prepare_case(root, Path(args.file).expanduser().resolve()))
        elif args.command == "prices":
            result = refresh(configuration(root)["models"])
            write_json(root / "prices.json", result)
            for name, rate in result["models"].items():
                print(name, rate["status"], rate.get("note", rate.get("reason")))
        elif args.command == "plan":
            print(json.dumps(plan(root, configuration(root)), indent=2))
        elif args.command in ("smoke", "run"):
            execute(root, configuration(root), smoke=args.command == "smoke", dry=args.dry_run,
                    smoke_steps=getattr(args, 'steps', 4))
        elif args.command == "report":
            print(render(root))
        elif args.command in ("samples", "status", "pilot"):
            from .sampling import samples
            from .pilot import status, pilot
            if args.command == "samples":
                result = samples(Path(args.repo).expanduser().resolve(), args.limit, review_kind(root, args.kind), args.history_limit)
                write_json(root / "sample-suggestions.json", result)
            elif args.command == "status":
                result = status(root)
            else:
                result = pilot(root, args.run)
            print(json.dumps(result, indent=2))
        elif args.command == 'grade':
            grading = workload_for(configuration(root) if (root / 'config.json').exists() else {}).grading
            attempt = Path(args.attempt).expanduser().resolve()
            if args.file:
                path = grading.save(root, attempt, Path(args.file).expanduser().resolve())
                print(json.dumps({'assessment': str(path), 'report': str(render(root))}, indent=2))
            else:
                print(json.dumps(grading.packet(root, attempt), indent=2))
        elif args.command == "demo":
            from .demo import simulated_reviews
            print(render(root, list(simulated_reviews()), demo=True))
    except (ValueError, OSError, KeyError, ImportError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
