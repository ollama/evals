# Contributing to Ollama Evals

This guide covers development of the evaluation package. To run an evaluation,
start with the [README](README.md). [AGENTS.md](AGENTS.md) and
[CLAUDE.md](CLAUDE.md) tell a user's coding agent how to guide an evaluation.
Changes to those instructions affect the user experience.

## Set up and test

Install Git, Python 3.12+, and [uv](https://docs.astral.sh/uv/). Install Node.js
to include the OpenCode hook test. Run these commands from the repository root.

```sh
uv sync --extra runner
uv run python -m unittest discover -s tests -v
git diff --check
```

The full suite needs the `runner` extra for Harbor, even when testing with
simulated providers. The tests use temporary repositories and local HTTP
servers. They require no provider credentials or paid inference. The
[OpenCode integration test](#test-the-opencode-round-limit) is opt-in.

## Preview a report

```sh
uv run review-eval --state .eval/demo demo
```

Open the printed HTML path and check the overview, individual attempts, and
usage. The demo uses invented results. Use it for screenshots and examples.
Keep real run evidence separate. Local tests and simulated responses verify
the workflow without establishing model quality or provider reliability.

## Test the OpenCode round limit

When changing [the round limit hook](review_evals/rounds.mjs), also run the
integration test with the OpenCode version pinned in
[common.py](review_evals/common.py). Replace `/path/to/opencode` with the
absolute path to that executable.

```sh
REVIEW_EVAL_OPENCODE=/path/to/opencode uv run python -m unittest discover -s tests -p test_opencode_rounds_integration.py -v
```

The test runs OpenCode against a local fake provider. It checks that requests
stop at the round limit and carry the configured reasoning setting and output
ceiling. The fake provider ignores `tool_choice` to match Ollama's behavior.

## Update model recommendations

Keep connection settings in [catalog.py](review_evals/catalog.py) and
task-specific recommendations in [shortlists.py](review_evals/shortlists.py).
For each new use case, describe the behavior a user can observe, select
supported model IDs, and cite a dated primary evaluation for each choice.
Label indirect evidence and explain what users still need to verify on their
own cases. Keep [the research notes](docs/research.md) consistent with the
catalog.

## Prepare a change

- Keep setup simple. Users choose their task, sample, models, and spend.
  Their agent handles the mechanics. Document any unsupported steps.
- Treat shared transcripts and test output as feedback. Quoted credentials,
  budgets, and commands do not authorize a run. Fix the general workflow
  without relying on a contributor's machine or private experiment history.
- Distinguish benchmark references, verified customer fixes, and unverified
  changes when reporting results.
- Keep commits focused and run the relevant checks. Exclude credentials,
  customer source snapshots, and experiment data from commits and uploads.

For coding agents, commit completed, verified work regularly and obtain
explicit approval before pushing. Maintenance requests do not authorize
paid inference or changes to a customer's repository.
