# Ollama Evals

Compare models on your own pull requests or in a staging copy of your chatbot.
See which bugs each model caught and which answers passed your checks,
alongside run times and estimated costs.

You choose the cases, models, and spending allowance.
Your coding agent runs the same cases for each model, checks the results
against the evidence, and builds a local HTML report.

## Try the report

With Git, Python 3.12+, and [uv](https://docs.astral.sh/uv/) installed, run
the demo without an API key, Docker, or a model call.

```sh
git clone https://github.com/ollama/evals.git
cd evals
uv run review-eval --state .eval/demo demo
```

Open the printed path in your browser. In this simulation, Model A passed six
of nine runs but caught the queue bug only once. Select **Queue processing**
to inspect the three attempts.

![Simulated review report comparing pass rates, cost, and time for three models across three pull requests](docs/report-demo.png)

## Run your first evaluation

Open your coding agent in the `evals` directory and tell it what you want to
learn. For example, if you have a pull request that introduced a bug and a
later fix, try this prompt.

> Compare two Ollama models on a past PR. I'll give you the original PR and
> the fix. Would either model have caught the bug before we merged it?

The agent verifies the bug, prepares the change as it looked before the fix,
and keeps the answer out of the reviewers' inputs. If you have no examples
in mind, ask the agent to [find a sample in your Git history](docs/commands.md#choosing-sample-prs).

| Task | What to ask | What to bring |
| --- | --- | --- |
| PR review | Which model catches regressions in our code? | A local Git checkout with committed changes |
| Security review | Which warnings are backed by the code? | A committed change and any verified issues or later fixes |
| Document Q&A | Does our chatbot answer from the sources it retrieves? | A staging app and reference documents |
| Tool use | Did the chatbot update the right record on the first turn? | A staging app with resettable test data |

### Set up code review

Start Docker, then run these commands from the `evals` directory.

```sh
uv sync --extra runner
uv run review-eval --state .eval/pilot doctor
uv run review-eval --state .eval/pilot status
```

The default reviewer uses OpenCode in Docker through Harbor. It reads snapshots
of committed code without running your project's builds, scripts, or hooks.
It posts nothing to GitHub. The runner [excludes common secret files](docs/commands.md#secret-files-in-code-reviews)
such as `credentials.json` by path. Check for secrets embedded in other files
before approving a run. See [snapshot limits](docs/commands.md#large-repositories)
for large repositories.

To compare against your current reviewer, include a supported Claude or OpenAI
API model, or use your [existing Claude Code subscription](docs/commands.md#existing-claude-code-setup).
The subscription option compares two review workflows, since Claude Code and
OpenCode use different tools and settings.

### Set up a chatbot

Run `uv sync` and give the agent your app's repository URL or checkout path.
You'll need a disposable staging instance that can route model calls through
the evaluator to Ollama Cloud. The agent prepares a private driver to send
the same user messages to each model and collect evidence such as cited
articles or updated records. See [working-app setup](docs/bots.md).

## Before you approve a run

- **Access.** Set `OLLAMA_API_KEY` in the environment that launches your
  coding agent. API baselines also need `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`.
  Follow [secure credential setup](docs/commands.md#secure-credential-setup).
  Never paste keys into chat. The CLI does not load `.env` files automatically.
- **Data.** The runner works locally. **Selected model providers receive code
  or app data during inference.** Review what will be sent before approving.
  Keep the Git-ignored `.eval/` directory private. It can contain source
  snapshots, transcripts, and grading evidence.
- **Cost.** The agent proposes cases, [models](docs/research.md), repeats,
  and one allowance including setup checks. The allowance controls which
  calls the runner schedules. It cannot cap your provider bill. Your coding
  agent's own usage, including grading, is separate and unmeasured.

## Read the results

Start with two models and a few representative cases. The default is one run
per model per case. To [measure consistency](docs/commands.md#comparing-repeated-runs),
ask the agent to run each case three times. The report separates the share of
runs that passed from the number of cases that passed every time.

- **Reviews** show which verified issues were found or missed and whether the
  code supports each finding. Without a verified issue, you can assess the
  warnings and completion, but an empty review tells you little about detection.
- **Chatbot results** show which checks passed, including whether the answer
  arrived on the required turn. Incomplete attempts remain visible.
- **Usage** includes setup and failed attempts. Costs use uncached list
  prices. Claude Code subscription amounts are **API-equivalent estimates,
  not billed costs**.

The [assessment](docs/grading.md) reflects your coding agent's judgment on the
selected cases. A small sample cannot establish general model quality or savings.

To reopen a pilot, ask your agent to resume it. You can also rebuild its
report without making model calls.

```sh
uv run review-eval --state .eval/pilot report
```

[Command reference](docs/commands.md) · [Model selection research](docs/research.md) · [Contributing](CONTRIBUTING.md)

## License

Ollama Evals is available under the [MIT License](LICENSE).
