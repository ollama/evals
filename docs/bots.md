# Bring a working app

Open your coding agent with the evaluation repo available. Say “Evaluate the
chatbot in this repository” and give the **root checkout path or public repository
URL**. If the checkout contains several products, name the bot you use. The guide
finds its chat interface, model settings and staging instructions. The customer
chooses representative tasks, candidates and an allowance. The guide prepares
the connection, cases, assessments and report.

## From a fresh checkout to a proposal

1. For a repository URL, fetch the selected revision to an isolated local
   checkout. Run `inspect-bot --repo /path/to/checkout` to identify the commit
   and tracked entry points. Read the relevant setup guide, chat handlers and
   provider configuration. Confirm how the product preserves conversation
   history, how to start a fresh test session and where to observe success.
   A source checkout alone may need a staging service, build artifact or login.
   Check available access before asking for anything missing.
2. Use a disposable staging instance or runnable artifact. Keep the customer's
   checkout read-only. Work from a separately authorized test copy if startup or
   build steps are needed. Select a case that a user could actually perform in
   the product. Capture only the minimum app state needed to verify each task. Pin the app revision, test inputs, starting data, private
   reference material and success criteria before looking at model outputs.
3. Reuse an existing compatible driver or prepare a thin executable that talks
   to this app, following the contract below. Keep app-specific code, documents,
   settings and evidence in a private local work directory outside this package.
   The guide writes this integration when needed. The customer supplies access
   and product judgment. The framework never selects an executable from a
   customer checkout automatically.
4. Configure the app's model backend to use the evaluator's loopback meter.
   The supported backend is **Ollama Cloud** through native chat or
   OpenAI-compatible chat completions. Other providers need a metering
   integration. Disable unrelated traffic and model fallbacks in the staging
   deployment. A closed hosted bot that cannot switch models or expose their
   calls needs integration work before a metered comparison is possible.

## Choose models for the task

Choose by what makes a conversation successful. For answers grounded in
retrieved material, use `document-qa`, even when the app retrieves documents
through a tool. For looking up or changing application records, use `tool-use`.
If both matter, show both lists, explain which behavior drives the proposed
comparison, and run every selected model on the same cases.

Run `models --kind bot` to browse the lists, or name the kind directly.
Explain why each candidate is worth testing, cite the dated evidence, and
identify what the benchmark leaves for the app to verify. For a different
task, look for benchmarks measuring that behavior and check model versions and
provider support. If direct evidence is missing, say so and agree an exploratory
comparison or use the customer's baseline. Initialize that comparison with
`init --workload bot --models ...` and include the rationale in the proposal.

## Commands for the guide

Initialize an unused state directory. These example amounts and candidates
illustrate the command; present the priced plan before requesting approval.

```sh
uv run review-eval inspect-bot --repo /path/to/checkout
uv run review-eval models --kind document-qa
uv run review-eval --state /private/work/pilot init --kind document-qa --budget-usd 0.10
uv run review-eval --state /private/work/pilot prepare-bot --file /private/work/case.json
uv run review-eval --state /private/work/pilot doctor
uv run review-eval --state /private/work/pilot prices
uv run review-eval --state /private/work/pilot pilot
```

The guide's private case manifest has this shape. `target` is a JSON object of
nonsecret settings understood only by this driver. Relative file paths resolve
against the manifest directory. The case pins the driver's SHA-256 and copies
the reference files' text. Use separate files for public inputs and private
grading references. Keep credentials out of these files and the proposal.

```json
{
  "id": "support-followup",
  "report_title": "Invitation renewal",
  "app_revision": "commit or deployed build identifier",
  "driver": "./drive-staging-app",
  "target": {"url": "http://127.0.0.1:8000"},
  "turns": ["How do I renew an invitation?", "Does renewal have a fee?"],
  "criteria": [
    {"report_label": "Renewal steps", "turn": 1, "criterion": "Gives the documented renewal procedure."},
    {"report_label": "Fee accuracy", "turn": 2, "criterion": "Answers the fee question within the available evidence."}
  ],
  "reference_files": ["help-article.txt"],
  "meter_port": 17476
}
```

For each task, choose observable outcomes before running the models. Use a short
`report_label` (usually two to five words) naming one behavior and a private
`criterion` explaining exactly how the guide will check it. Labels are published
verbatim in HTML and JSON. Review them in the proposal for personal details,
customer content and reference answers. Keep those details in private criteria
and evidence. String-only criteria remain private and can be inspected locally.

Use an optional `report_title` to give the conversation a shareable name.
Review it alongside the labels in the proposal. Omitting it gives the conversation
a numbered name. A check with `turn: 1` grades the first answer, even if a
follow-up corrects it. Use a later turn number for an outcome needed on that
turn. Omit `turn` when success anywhere in the conversation satisfies the check.

Use `meter_port: 0` when the driver can configure the app at startup and
should receive an available port. Use a fixed port for a preconfigured service.
Repeat preparation for additional cases. Explain which test prompts, app
instructions, tool definitions and retrieved data will go to Ollama. Review
the driver and its side effects with the proposal. Once the customer approves
the sample, candidates and allowance, run `pilot --run`. It checks each model,
then calls the driver once per case, candidate and repeat. Reusing the same
state resumes accounted work. Provider or runtime errors, missing usage and
insufficient allowance stop scheduling. The guide can use `status` and
`report` without executing the app. Scheduling allowances use planned input
tokens, per-request output ceilings and a maximum number of requests. They
are distinct from provider billing limits. Guide-session costs are excluded.

## External driver contract (version 1)

The evaluator launches the exact executable specified in the manifest, in its
own directory, with a JSON object on standard input. It passes only PATH,
LANG and TMPDIR from the environment. The driver runs as the local user.
Supply any required staging access through the app's normal local login or
private configuration. Only the evaluator needs the provider key.

```json
{
  "protocol": 1,
  "target": {"url": "http://127.0.0.1:8000"},
  "model": "provider-model-name",
  "provider_url": "http://127.0.0.1:17476",
  "turns": ["First customer message", "Follow-up message"],
  "timeout_seconds": 240
}
```

The driver creates a fresh session or resets a disposable fixture, sends those
turns through the product's normal chat interface, collects the replies and
observes the resulting state. It cleans up the staging session before exiting.
Route the app's model calls to `provider_url/api/chat` or
`provider_url/v1/chat/completions`. The app requests the supplied model ID, or
the fixed alias `byo-candidate` when it cannot change the name per request.
A containerized staging service needs its own route to the host's loopback
meter. The framework counts all calls, including intermediate queries, and
checks the served model and usage. It accepts both streamed and ordinary chat
replies. For streaming it buffers each provider response to verify the receipt
before returning it to the app. Timings therefore measure end-to-end completion.

On success, write one JSON object to stdout and exit zero. Echo each original
question in order. Additional per-turn fields (e.g. ordered sources or
response time) and the evidence object are preserved verbatim. Keep only the
user-visible reply and evidence needed by the rubric. Put diagnostics outside
stdout. A nonzero exit signals an integration failure.

```json
{
  "protocol": 1,
  "turns": [
    {"question": "First customer message", "answer": "First app reply", "sources": []},
    {"question": "Follow-up message", "answer": "Second app reply"}
  ],
  "evidence": {"before": {}, "after": {}}
}
```

When a healthy app finishes handling a turn with an empty or truncated answer,
return the attempted turns in order, including the final question and however
much of its user-visible answer was received. End the case, clean up its session,
and exit zero with `outcome: "incomplete"` and a reason. Use `output_limit`
when the app or provider identifies the cutoff, `no_answer` for an empty
reply, or `partial_answer` for a known incomplete reply with an unknown cause.

```json
{
  "protocol": 1,
  "outcome": "incomplete",
  "reason": "output_limit",
  "turns": [{"question": "First customer message", "answer": ""}],
  "evidence": {}
}
```

The evaluator retains the transcript, receipts and cost, marks the attempt
incomplete, and continues the approved batch when metering is complete.
For a staging outage, driver crash or failed cleanup, exit nonzero. These
conditions and missing provider usage stop the batch. Exercise both paths
when testing a new driver with simulated replies.

The driver receives no rubric or answer key. With `grade --attempt PATH` the
guide gets the transcript, app evidence, private references and assessment
template. Use evidence from the designated turn for turn-specific checks.
Describe observed misses and give a cause only when the evidence establishes it.
Save one pass/fail/unclear verdict and a specific reason per
criterion using `grade --attempt PATH --file FILE`. `report` rebuilds the
HTML comparison and saved JSON without calling a model.

Use [repeated runs](commands.md#comparing-repeated-runs) to compare how often
each model passes the same conversation every time. The driver must start each
attempt from the same staged state. Select a conversation to inspect each repeat.

The overview compares runs passing all defined checks, individual graded checks
passed, incomplete attempts, estimated cost including setup, and median attempt
time excluding setup checks. Repeats count as separate runs. Use “passed all
defined checks” when summarizing the grades. The HTML and JSON reports use the
declared shareable titles or numbered conversations and export outcomes, model
labels and measured usage. Keep identifying information out of any written
summary as well. Saved attempts, app records, transcripts and free-text
assessments are private working files. Earlier reports may include these
fields. Regenerate older bot reports with the current version before sharing.

Open the report from its experiment folder and select a conversation. Each model
attempt has a run ID and an **Open local transcript** link. It opens the saved
user and assistant messages in a private page inside `attempts/`. For a graded
run, **View individual checks** takes you to each criterion, its verdict and the
guide’s reason on that page. Share the
`reports/` folder alone. Hosted summaries hide the local links.
