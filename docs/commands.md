# Pilot commands

For a working chatbot, start with [working-app setup](bots.md).
Use `models --kind KIND` to see a starting pair, its sources and what to test
locally. Choose `pr`, `security`, `document-qa` or `tool-use`. Use the same
kind for `init` to select that pair, or pass `--models` for an explicit
comparison. The pilot proposal records the starting shortlist separately from
the models actually selected. The commands below illustrate code review.

The coding agent normally runs these for you. All commands support `--help`.
Use one state directory per experiment. The examples below use `.eval/pilot`.
For a fresh/first-time run, choose an unused directory; do not resume or import
old samples/settings/approvals. Existing data stays untouched.

First choose Ollama-only, Ollama plus an existing Claude Code subscription, or
Ollama plus a Claude/OpenAI API baseline. Check the chosen
providers' credential presence without printing values, before preparing cases.
The example below includes Claude; for Ollama-only omit `claude-sonnet-5-5` from
`--models`. Ollama-only needs no frontier API key. Guide-led assessment needs no extra credentials. The CLI reads exported environment variables,
not `.env` files automatically. Credential presence is checked locally; actual
access is tested by paid smoke calls only after approval.

```sh
uv run review-eval --state .eval/pilot status
uv run review-eval models --kind pr
uv run review-eval --state .eval/pilot samples --repo /path/to/repo --limit 3
uv run review-eval --state .eval/pilot init \
  --models deepseek-v4.1-flash,glm-5.3-flash,claude-sonnet-5-5 --budget-usd 30
uv run review-eval --state .eval/pilot doctor
uv run review-eval --state .eval/pilot prepare \
  --repo /path/to/repo --base BASE_SHA --head HEAD_SHA --case example --kind pr
uv run review-eval --state .eval/pilot prices
uv run review-eval --state .eval/pilot pilot
```

Prepare proposed snapshots and pricing before asking for one combined approval
of the sample, models and review allowance. These local planning steps make no
model calls. To compare DeepSeek V4.1 Flash revisions, pass
`--models deepseek-v4.1-flash,deepseek-v4.1-flash-1214` to `init`. The first ID
keeps its original `:1017` pin. Review reports show the requested tags in the
existing model column. Both revisions use the same review limits.

Repeat `prepare` for each proposed change. `samples` only proposes changes; it
does not prepare or run them. For security review use `init --kind security`.
`samples` and `prepare` use the saved kind, or take an explicit `--kind security`
when preparing changes before initialization. Keep PR and security reviews in
separate state directories. The first prepared change sets the review kind if
you prepare before `init`. Later changes and `init` inherit that kind.
`prepare --mode live` accepts a current committed change.

The pilot plan makes no model calls. After reviewing it, start or resume the
connectivity checks and the full approved batch with:

```sh
uv run review-eval --state .eval/pilot pilot --run
```

After smoke passes, all selected cases run with all selected models. The guide
then saves assessments using [the grading flow](grading.md) and presents one
report. This handoff is an agent task, not a customer approval gate. Progress
updates do not require a reply. Unclear findings remain labelled in the report.

Repeating `pilot --run` reuses saved attempts and completes remaining approved
work. Fresh setup approval
covers the entire displayed sample. Pause only for execution problems or when a
change to the approved scope or allowance is needed.

The review budget includes setup checks and review attempts. The example above
allows $30 for those runs. Assessment happens
in the guiding session, whose usage is excluded from measured evaluation costs.
It is not assumed to be free. Estimates use
live uncached list prices, including reasoning output; they are not invoices.
Use a provider spending limit as well. Unknown costs stop further scheduling.
The amounts here are examples, not recommendations. Show the calculated plan
before recommending an allowance, and lead with the combined total. The planner's
reservation is distinct from that allowance and is not a guaranteed worst-case
bill. Offer fewer cases while preserving the chosen comparison before suggesting
a larger allowance. Do not promise that this allowance caps guiding-session usage.

A finding whose file or line citation does not match the pinned source is set
aside and shown in the report as not assessed; the rest of that review stands.
The pilot continues other approved reviews after an isolated invalid review or
explicitly accounted turn-limit failure. It keeps that failure and its cost in
the report. Failed smoke, provider/authentication/runner failures, unknown spending
and insufficient remaining allowance stop scheduling. No automatic retries occur. After reviews,
it hands assessment to the guide. `status` identifies saved
progress. No hidden retry or fallback model is used. Completed results remain available:

```sh
uv run review-eval --state .eval/pilot report
```

The HTML report is `.eval/pilot/reports/index.html`.

## Secret files in code reviews

The sampler skips changes that touch excluded paths. If you select such a
change directly, preparation stops, including for added or deleted files.
For other changes, the runner omits excluded files from both revisions before
reading their contents and records the skipped paths in `case.json`. Saved
snapshots are checked again before use.

The [path filter](../review_evals/cases.py) matches names case-insensitively.
Examples include `credentials.json`, `secrets.yaml`, service account key files,
`.env` and `.env.*`, private key files, and files under `.aws/` and `.ssh/`.
It does not scan file contents for secrets. Check the selected revisions for
credentials embedded in code or other files before approving hosted review.
For chatbot evaluations, check the staging data and prompts separately.

## Large repositories

`prepare` saves eligible text files from both commits. There is no default cap
on file count or total source size. Above 30 MB in either revision, it warns
about disk space and setup time and continues. Identical files can share disk
space within a case. Each review still gets its own workspace.

- Use `--max-source-mb 500` to stop if either revision exceeds 500 MB of
  included source. This optional cap counts each path, even for identical files.
- Use `--max-file-mb 5` to include individual text files up to 5 MB. The default
  is 1 MB. Both flags accept positive whole numbers in decimal MB.
- Unchanged files that were skipped are listed in `case.json`. If a changed file
  cannot be included, preparation stops. Increasing the file limit leaves
  exclusions for binary files, symlinks and sensitive paths in place.
- The diff must fit within 250 KB. Choose a smaller change if it exceeds that
  limit. The reviewer reads selected files as needed, and the same review
  round, output and spending limits apply regardless of repository size.

## Comparing repeated runs

For PR review, security review or bot conversations, add `--repeats 3` to
`init` in a fresh experiment to measure consistency. Choose 1–5, default 1.
For example, three cases and two models at three repeats schedule 18 attempts
plus two setup checks. Inspect the new allowance before approval. Each repeat
is planned in advance and uses the same evidence and rubric. Resuming the
same pilot reuses saved attempts, including failures.

PR and security reviews track their own instructions. A change to one leaves
the other reusable. If `status` identifies an earlier reviewer, use `report`
to view the saved results. Start a fresh state for a new comparison.

The report shows both the share of runs that passed and the number of cases
that passed every repeat. A model passing 3/3 on one case and 2/3 on another
passes 5/6 runs and 1/2 cases consistently. Two cases still represent two
distinct examples. With one run, the report omits consistency metrics.

- A review passes this strict check when it finds every verified issue and
  every reported finding is supported. A missed issue or unsupported finding
  fails the check. Unresolved or set-aside findings prevent a pass. Review
  cases without verified issues count toward completion, time and cost only.
- A conversation passes when all defined checks pass on the required turns.
- Incomplete and unclear runs stay in the denominator without earning a pass.
  Missing runs or pending grades on scored cases leave final rates pending.
  The minimum pass filter changes only the model comparison. Select a case
  in the full matrix to inspect individual runs.
- Costs use the mean estimate per recorded attempt. Times use the median
  elapsed time for the entire attempt, including tool and app work. Both
  include failed attempts and exclude setup and guide assessment. Missing
  measurements leave the corresponding metric unavailable.

The `comparison` field in `reports/results.json` contains the same counts
and per-case outcomes. Rebuild a report with `report` without model calls.
To explore a simulated review offline, run
`uv run review-eval --state .eval/report-preview demo`.

## Existing Claude Code setup

Choose this when the customer wants a Claude baseline using their existing
subscription. They can still use any coding agent to guide the pilot.
Anthropic documents `claude -p` subscription usage in its
[plan guidance](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan).

```sh
uv run review-eval --state .eval/pilot init \
  --models deepseek-v4.1-flash,glm-5.3-flash,claude-sonnet-5-5 \
  --claude-code-subscription --budget-usd 30
uv run review-eval --state .eval/pilot doctor
```

The agent checks the installed CLI and native login without displaying account
information. If needed, have the customer run `claude auth login` themselves and
choose their Claude subscription. Never ask for a token, read their credential
store, or transfer login credentials into OpenCode or Docker. Conflicting
Anthropic API/token/provider environment variables block this mode; explain the
conflict and have the customer relaunch from a shell without those overrides.
The customer's normal setup is not modified. Ollama API access is still needed
for the selected open candidates.

The installed Claude Code version is recorded in config and results. An upgrade
requires updating `claude_code_version` to the verified installed version and a
new smoke check. Older CLIs without restricted and safe modes must be updated.
Use a full model ID with a current price, not an alias such as `sonnet`. If actual
model usage differs, the estimate stays unavailable and the run stops.

Each review runs as a new `claude -p` session in a temporary directory containing
only the pinned before/head source and diff. It has read/search tools only,
restricted to that workspace. Personal instructions, plugins, memory, MCP and
hooks are disabled; organizational policy still applies. No customer scripts or
builds run. No guiding conversation, known answers or earlier review sessions are
passed to it. This reuses their CLI and login, not all their personal
customizations. The regular smoke, full-batch execution and guide-assessment flow
still applies. Subscription limits or failures stop the run; there is no automatic
retry, model substitution or API fallback.

**API-equivalent estimate—not billed cost.** The report multiplies measured
input/output tokens by the saved live API rates, treating cached input at the
uncached rate, just like the other candidates. It records the price source and
keeps subscription billed cost unavailable. Even a dollar amount emitted by
Claude Code is not treated as an actual subscription charge. Subscription
attempts count at this API-equivalent amount against the review scheduling
allowance. That allowance cannot cap subscription quota or any plan overages.
Guide-session assessment usage is excluded from measured costs. Confirm this
distinction before model calls and do not claim actual subscription savings.

Using Claude Code for one baseline and OpenCode for other candidates compares
review workflows, not isolated model quality. Report the engine alongside each
model. Local checks and fake-provider tests validate this path; the customer's
authorized smoke is still needed to verify their real subscription access.

## Secure credential setup

For an API-backed comparison only, when a selected provider's key is missing, say: "Anthropic API access needs
`ANTHROPIC_API_KEY`. Please enter it in your own terminal, not here. Your Claude
Code subscription does not provide API access." Adapt the provider and variable
name for Ollama or OpenAI; never request a value in chat or a question form.

For terminal users, explain these steps:
1. Exit the guiding agent, keeping the terminal in this eval directory.
2. Enter the key at a hidden prompt in that terminal. For macOS zsh:

   ```zsh
   set +x
   read -rs "ANTHROPIC_API_KEY?Anthropic API key: "; printf '\n'
   export ANTHROPIC_API_KEY
   ```

   For Bash, replace the `read` line with
   `read -r -s -p 'Anthropic API key: ' ANTHROPIC_API_KEY; printf '\n'`.
   Show only commands, never substitute a real key. The user runs them manually;
   the hidden input is not part of shell command history. Do not save the key in
   repo files, shell startup files, reports or logs.
3. Relaunch the guiding agent from this same terminal and resume the experiment.
   An export in a different terminal or an agent's child shell cannot update an
   already-running agent's environment. For other shells or GUI harnesses, use
   their supported secret injection; do not guess shell syntax.

The agent verifies only set/missing for the required variable, never its value,
prefix, suffix or length. Do not run environment dumps or read credential files
into tool output. Once config exists, `doctor` checks presence without printing
values. The approved smoke test checks actual access; presence alone is not
authentication. If access fails, show a sanitized error, never a request header.

## Choosing sample PRs

Start by asking whether the user has **PRs with known bugs and their fixes**, or
wants the agent to **find a first sample**. Three cases are a useful pilot, not
enough to establish model quality. A current committed PR is also supported.

For either route, prefer:
- Focused behavior changes: request handling, permissions, persistence, error
  handling or other logic relevant to the team's workload.
- Changes small enough to understand together with their callers and tests.
  Roughly 1–10 files and 50–500 changed lines is a starting preference, not a
  requirement or a reason to truncate a PR.
- A mix of areas and change types, rather than three near-identical changes.
- Available base/head commits and enough source context to evaluate behavior.

Avoid routine dependency-only, generated, formatting-only and docs-only changes
for the first pilot, and postpone large migrations or broad refactors. These can
be legitimate review workloads later. Inspect the diff, not just its title.

**Known fixes.** Accept links to the original PR and later fix, a linked issue,
or commit IDs; retrieve the details through repository access. A title saying
"fix" alone is not verification. Trace the repair to the earlier change and
check the original code against the reported trigger, failure and fix. A
regression test or reproducer strengthens the evidence; do not claim it was run
unless it was. The pilot does not execute customer tests.

Freeze the original change at a head where the issue still exists, with its
appropriate base. Do not review the fix itself or reverse it to invent a PR.
If the bug was fixed during review, use the earlier review head. If the origin
or expected behavior cannot be established, label the case unverified and offer
another case. Store source links, expected behavior, trigger, affected code and
fix commit under `.eval/<experiment>/references/`, outside `cases/`. Keep these
answers out of reviewer prompts, source snapshots and case names.

**Agent-selected sample.** First use history/connector access to look for:
- Bug-driven reverts: trace the revert to the original PR. Exclude release-timing,
  requirement changes and unrelated failures; verify the reported code defect.
- Fixes during review: link a substantive comment to the corrective commit and
  select the head immediately before that fix, not automatically the initial
  commit. Exclude style preferences, rejected suggestions and ambiguous matches.
- Later regression fixes: trace a bug report and repair to the introducing PR.
  Prefer evidence with a reproducer or regression test.

These are discovery signals; apply the known-fix verification above before
labelling a case. If evidence is insufficient, offer ordinary recent changes
explicitly. `samples --limit 10` searches 200 first-parent commits, skipping obvious
dependency/docs/generated-only changes and flagging whitespace-only diffs.
Whitespace can change semantics; the guide must inspect those too. Use `--history-limit N` (up to
2000) to expand local history, and repository/connector access for PR discussions
and linked fixes. The command supplies candidates and sizes, not a finished sample;
it cannot verify bugs or semantic usefulness. Inspect each diff and directly
relevant callers/tests. Include a case only when it changes real behavior, poses
an assessable correctness/security question, and has enough source context. Prefer a verified bug when the evidence supports one, plus representative areas.
Unverified changes can be useful, but label their limited assessment scope. Propose
up to three cases with links, sizes, evidence status and a concrete reason for
inclusion in the combined setup proposal. Do not pad the sample with trivial
changes. If useful cases remain scarce after inspecting broader history, propose
fewer cases or explain which scope/access change would help. Unverified cases test usefulness, operation and cost, with
no answer key. Neither an empty review nor a merged PR establishes bug-free code.

Approve the sample together with models and allowance before running inference. For known-fix cases, the guide checks
whether the saved reviews caught the specified verified issues
using [the grading flow](grading.md), keeps unresolved matches explicit, and does
not treat additional findings as false just because they are absent from the
reference. Never present these checks as recall of all bugs. Keep known-fix
results distinct from unverified samples.

## Advanced configuration

`config.json` holds models/endpoints, requested reasoning effort, review round,
output, time and context-planning limits, repeats and the review allowance.
Defaults are provisional. Changing settings requires a new successful smoke.
New experiments give DeepSeek V4.1 Flash a 64,000-token output ceiling per call;
other models retain the shared 16,000-token ceiling. The per-model
`output_tokens` field overrides the shared value. Plans and receipts use the
effective ceiling, including for smoke checks.
API reasoning controls differ by provider; a requested setting is not proof of
an identical reasoning budget. Context planning and turn limits are not hard
aggregate token caps. No cache discount is assumed.

A review has two steps. The agent explores the pinned code with read and search
tools, up to the configured round limit, and normally ends by returning its
review. For Ollama models on the default OpenCode runner, if exploration ends
without a valid review (the model stopped early, hit its output limit or used
every round), the runner then sends one separate writing request: the review's
reporting requirements and the file content the agent gathered, with no tools,
tool-call conversation or exploration instructions. Ollama does not support
`tool_choice`, so the request is built to give no reason to call a tool. If the
reply carries no text, it is asked once more; both requests are saved and
counted in tokens and cost. The report marks reviews written this way.

Setup checks exercise both steps for these models: the agent must read the
fixture diff and source, and the writing request must return a valid review,
before customer reviews start. This checks integration, not reliable completion
on every real PR. Finishing with limitations is not proof of full coverage.
For other providers, and for the alternative Claude Code engine with its native
turn limit, a review that ends without valid output is recorded as unsuccessful
with its cost.

`init --engine claude-code` is an alternative API-backed engine; direct OpenAI
models use OpenCode. Customers using local/custom endpoints must supply explicit
rates with matching endpoint/model identity; missing rates are not treated as zero.
V1's automated live-price fetch covers the standard hosted endpoints.

Assessment is guide-led: see [Grading](grading.md).

`.eval/` contains private code, receipts and experiments and must not be committed
or shared by default. Package development guidance lives in [CONTRIBUTING.md](../CONTRIBUTING.md).
