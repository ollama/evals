# Model selection research

The current task-specific recommendations and their sources are available
through `models --kind KIND`. This page records the public evidence behind
the code-review shortlist and the framework's default settings.

Research date: 2 December 2026; Kodus and CodePanel figures rechecked on
16 December 2026. These are candidates for your evaluation, not a claim of
parity, savings or superiority. Selection is based only on the public sources
cited below.

## Recommendation

Start PR review with **DeepSeek V4.1 Flash** and **GLM-5.3 Flash**.
**Kimi K3.1 Pro** is an optional third candidate. For security review of
changes, start with **GLM-5.3** and **DeepSeek V4.1 Flash**. To compare against
an existing workflow, include the supported Claude or OpenAI model you use.

This shortlist deliberately separates three hypotheses: lower cost at acceptable
quality, stronger detection at a higher price, and security-specific suitability.
No public source reviewed here establishes a universal open-model winner for
security review of customer PRs.

| Candidate | Evidence supporting inclusion | Main unresolved question |
|---|---|---|
| DeepSeek V4.1 Flash, October 17 snapshot | Competitive direct review results in two public evaluations; attractive task economics in IronBee's setup | Does the advantage survive repo exploration through Ollama? |
| GLM-5.3 Flash | Low-effort CodePanel results and inexpensive official Ollama rates | How much does its quality depend on the harness and findings filter? |
| Kimi K3.1 Pro | Strongest balanced-mode result in Kodus's current table | Replication, precision, and actual task cost; not automatically a savings candidate |
| GLM-5.3 | Review results and adjacent security capability signals | Whether those signals transfer to change-focused review and justify extra spend |
| GLM-5.4 (added 7 December) | New Ollama cloud candidate; vendor recommends maximum reasoning | Security-review detection, false positives and completion versus GLM-5.3; high versus maximum reasoning needs measurement |

GLM-5.4 is optional; the Flash starting pair is unchanged. Ollama's model metadata
reports `low`, `high` and `max` reasoning, with `max` as default. The candidate
uses `max`; comparisons may also include a separately named `high` configuration.
Prices are fetched live. Availability on Ollama Cloud does not itself establish
that downloadable weights have been released. Vendor coding/security results
are candidate-selection evidence, not proof of performance on this workflow.
[Ollama model](https://ollama.com/library/glm-5.4),
[vendor guidance](https://docs.z.ai/guides/llm/glm-5.4).

## Evidence from different angles

**1. Direct agentic PR review — Kodus.** As checked on 16 December 2026,
CodeReviewBench reports 30 PRs and 245 reference bugs. Balanced-mode recall is
51.8% for Kimi K3.1 Pro and 35.1% for GLM-5.3. DeepSeek V4.1 Flash scored
33.1% on the October 17 snapshot and 37.5% on the December 14 snapshot. The
shortlist uses `deepseek-v4.1-flash` (`:1017`). To [compare both revisions](commands.md),
include `deepseek-v4.1-flash-1214` (`:1214`) as a second candidate. GLM-5.3 Flash
no longer appears in the table. Kimi's reported cost per PR ($1.24) is about
nine times DeepSeek's ($0.13). Each entry is one pass in Kodus's own harness;
Kodus also labels the reference set. The table has changed since the original
research, so treat these figures as dated. This supports inclusion, not a general
rank. Costs include caching and are not transferable to this framework's uncached
estimates.
[Source and method](https://www.codereviewbench.com/).
The linked artifact repository was inspected at commit
`83d6087a1b06d9500517e62d723c75b25a605e8f`.

**2. Raw model review and effort sensitivity — IronBee.** Their published study
uses Martian's 50 PRs, repeated reviews and a cross-family judge panel. DeepSeek
V4.1 Flash at high effort reports F2 56.5 and $0.025 per PR; GLM-5.3 high reports
55.3 and $0.102. Sonnet 5.5 low reports 64.4 and $0.142. Those results do not
establish parity. Higher effort often changes recall and precision in opposite
directions. A manual check found real issues among unmatched findings.
The published configuration pins DeepSeek to its own provider through OpenRouter
with fallbacks disabled; GLM uses Z.ai. Neither is an Ollama measurement.
[Study](https://ironbee.ai/blog/the-honest-raw-llm-code-review-benchmark),
[configuration](https://github.com/ironbee-ai/code-review-benchmarks/blob/main/configs/models.yaml).

**3. Alternative review harness — CodePanel.** Its current methodology uses
real bug-introducing commits, later fixes, clean-change controls, semantic
root-cause matching and uncertainty intervals. Current results differ from its
October launch post: DeepSeek V4 Pro becomes unranked because too few reviews
complete, largely after hitting an earlier output limit. GLM-5.3 and Flash each
report 61% recall in the current table. The judge panel has not been validated
against humans for this run. This is a review vendor's own harness, and its
absence-of-later-fix definition cannot prove that every control is bug-free.
This framework therefore keeps failed attempts, size limits and uncertain
controls visible in results.
[Current method](https://codepanel.ai/benchmarks/methodology),
[older launch result](https://codepanel.ai/blog/open-models-benchmark-results).

**Independence caveat:** Kodus and IronBee both use Sentry, Grafana, Keycloak,
Cal.com and Discourse. They are different evaluation implementations, not
independent coverage of five new codebases each. CodePanel broadens languages
and cases but still uses public code susceptible to training contamination.
Do not pool these percentages or multiply repeats into a larger sample count.

**4. Security benchmark fit — CyberGym and RealVuln.** GLM's published CyberGym
result is a vendor-reported capability signal. CyberGym's core task is reproducing
a described vulnerability against an unpatched codebase. That differs from
spotting an unknown issue in a PR. It does not justify a security-review claim.
[Model card](https://ollama.com/library/glm-5.3),
[benchmark FAQ](https://github.com/sunblaze-ucb/cybergym/blob/main/FAQ.md).

RealVuln supplies repository-scale vulnerability and false-positive evidence,
but includes intentionally vulnerable and generated projects. Public matching
uses file, CWE and line proximity rather than full semantic equivalence; its
large-repository ground truth is private. Its authors also build a scanner that
participates. Use it to inform coverage and failure analysis, not to inherit a
model recommendation or treat every unmatched finding as wrong.
[Method](https://realvuln.com/methodology.html),
[disclosure](https://realvuln.com/).

**5. Academic counter-evidence.** A function-level vulnerability study reports
that provider choice, reasoning and prompt wording materially change results.
Three reasonable prompt variants produce three winners. Its older model versions
and short binary-verdict task do not transfer to the agentic PR reviews run here. The
lesson is to test prompt/effort configurations and avoid extrapolating a family
name across versions.
[Paper](https://www.mdpi.com/2073-431X/15/9/623).
Another review study reports much poorer results on real PRs than on synthetic
mutations. Treat synthetic examples as setup tests, never customer-performance
evidence. [Paper](https://arxiv.org/abs/2606.15689).

**6. Availability and economics.** The four shortlisted open models have Ollama
library entries with tool support. Rates are fetched at run time, not embedded
in the source. Official Ollama pricing distinguishes peak/off-peak pricing for
DeepSeek; a third-party catalog returned the off-peak rate as its single default.
Therefore Ollama pricing comes from its official page and the report explicitly
uses standard/peak uncached rates. This is a comparable reference estimate,
not the customer's invoice. Local model execution is a separate deployment
constraint: the listed large models are cloud candidates, not laptop-size models.
[Ollama pricing](https://ollama.com/pricing),
[Kimi](https://ollama.com/library/kimi-k3.1-pro),
[Flash](https://ollama.com/library/glm-5.3-flash),
[DeepSeek](https://ollama.com/library/deepseek-v4.1-flash).

## Default configuration

Code reviews request high reasoning effort for DeepSeek V4.1 Flash and GLM-5.3,
low for GLM-5.3 Flash and Kimi K3.1 Pro, and maximum for GLM-5.4. Providers
may interpret these settings differently.

By default, each review allows 16 exploration rounds, plans for 64,000 input
tokens per round and allows 15 minutes for exploration. The output ceiling per request
is 64,000 tokens for DeepSeek V4.1 Flash and 16,000 for other models. The
default is one attempt per case and model. The [runner settings](commands.md#advanced-configuration)
explain separate writing requests and how they count toward the allowance.
Failed attempts remain in the results. A rerun requires a separate decision.

Reviewers see the pinned change and source snapshots. The guide keeps later
fixes, review comments and reference findings separate for assessment.
Repeated runs measure consistency on the same changes. They do not increase
the number of distinct examples.

## Engine choice and findings from source inspection

The framework pins Harbor 0.27.0, OpenCode 1.19.6 and Claude Code 2.1.334.
Harbor handles local Docker trials and saved artifacts; either engine supplies the reviewer.
This avoids writing another model/tool loop. Model compatibility remains subject
to smoke validation; a shared harness is not proof of identical provider behavior.

Harbor's OpenCode launch includes a permission-bypass flag. A small subclass in
this package removes that flag and leaves explicit read-only permissions active. The wrapper
fails closed if Harbor changes its command shape. No customer repository is
mounted from the host: snapshots are copied from Git objects without running
checkout filters, hooks, builds or project configuration.

Claude Code uses an explicit read-tool list and restricted mode inside the same
snapshot container. Ollama documents direct cloud access through its Anthropic
endpoint. Anthropic does not support using Claude Code with non-Claude models;
that compatibility is provided by Ollama. Direct OpenAI access would need an
Anthropic-format gateway, so the framework uses OpenCode for that path.
[Ollama setup](https://docs.ollama.com/integrations/claude-code),
[Claude Code gateway scope](https://code.claude.com/docs/en/llm-gateway),
[Tool controls](https://code.claude.com/docs/en/cli-reference).

With Harbor's default OpenCode setup, read permissions can be denied and the
process can exit with EPIPE; a similar failure is reported upstream. The framework
therefore replaces Harbor's fake VCS with a real empty Git root and disables
unneeded snapshots, language servers and formatters. Failed attempts stay saved;
they are not silently counted as successful reviews.
[Upstream report](https://github.com/harbor-framework/harbor/issues/4019).

Token accounting needs special care. In OpenCode 1.19.6, `output` excludes
`reasoning`, and `input` excludes cache reads and writes. Harbor's current
OpenCode summary omits reasoning and cache-write totals. The report reads raw
step receipts and adds each category exactly once; unknown usage remains unknown.
Claude Code uses its final session-wide usage, without summing the same message
usage again. Its thinking-token subset is unavailable in that receipt; total
output remains separate from the unavailable breakdown. Provider receipts still
need validation; neither engine's built-in dollar total is used as Ollama pricing.
[Pinned OpenCode accounting](https://github.com/anomalyco/opencode/blob/v1.19.6/packages/opencode/src/session/session.ts),
[Harbor integration](https://github.com/harbor-framework/harbor/blob/main/src/harbor/agents/installed/opencode.py).
