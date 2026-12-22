# Guide-led assessment

The customer's guiding agent handles this step. Do not ask the customer to fill
out JSON or approve grading retries. No separate inference calls
are made by these commands. Your guiding-session usage is excluded from measured
evaluation costs; it is not free or independent benchmark certification.

## Assess and save

1. Read each saved review and its pinned source. Get paths and a starter object:

   ```sh
   uv run review-eval --state .eval/pilot grade --attempt ATTEMPT_PATH
   ```

2. Inspect relevant callers, guards and tests yourself. Read additional code from
   the pinned revision through repository/connector access when needed, without
   running customer builds or scripts. Judge the behavior, not model identity or
   writing style. Do not invent a scored review yourself: you may know the answer.
3. Fill the returned template and save it to an ignored experiment file. For each
   finding use **supported / unsupported / unclear**, explain the concrete trigger
   and behavior, and cite the pinned code. For each known issue use **found /
   missed / unclear**, linking matching finding IDs. Matching requires the actual
   failure mechanism, not merely mentioning a related function. Additional valid
   findings are allowed; absence from the reference does not make them false.
4. Persist the assessment and rebuild HTML:

   ```sh
   uv run review-eval --state .eval/pilot grade --attempt ATTEMPT_PATH --file GRADE_JSON
   ```

The template's identifiers must stay unchanged. `assessed_by` names the guiding
agent/model if known (otherwise say the model was not exposed). `summary` gives
the short conclusion. Each finding has `id`, `verdict`, `reason`, and `citations`:

```json
{"side":"head","file":"path/in/repo.go","line":12,"end_line":18}
```

Supported/unsupported findings require code citations. There is no exact-quote
matching requirement: explain the evidence in your own words. Unclear findings
can have no citation if context is unavailable, with the missing evidence stated
in `reason`. If supplementary sources matter, include their links, revision and
scope in the reason. The CLI validates identity, coverage and code locations; it
does not validate your judgment. Fix local schema mistakes yourself without new
model runs. Mark genuine unresolved judgments unclear and surface them in the final report,
while finishing the other assessments. Do not interrupt the batch or repeatedly
investigate an irreducible gap.

## Security review

For security reviews, verify the protection the change is meant to provide.
Check the claimed condition and its impact on the protected party, data or
action. Explain any overstatement of severity in the finding reason. Mark an
ordinary bug without security impact or a claim contradicted by the source
unsupported. Use unclear when the necessary evidence is missing.

Credit a known security issue only when a supported finding explains the same
failure mechanism. A correct location alone earns no credit. The security
overview counts each verified issue once per review and shows unsupported
findings out of all assessed findings. No findings means the reviewer raised
no alerts. A dash means the result is incomplete or unresolved.

## Known issues

For verified fixes, prepare one common reference set before grading the models:
`.eval/pilot/references/<case-id>.json`. Convert existing reference notes into
this form; preserve their original evidence. Never infer a known bug from a title.

```json
{
  "case_fingerprint": "COPY_FROM_CASE_JSON",
  "issues": [{
    "id": "R1",
    "title": "Short description of verified issue",
    "reason": "Trigger, observed failure, and how the fix establishes the issue at the selected head",
    "sources": ["https://github.com/owner/repo/pull/FIX", "references/saved-evidence.md"]
  }]
}
```

Use the same set for every model. `grade --attempt` populates `known_issues` and
the reference digest. Every issue needs an outcome, matching `finding_ids` (empty
for missed) and a reason. Empty reviews can miss known issues; they cannot count
as finding them. Report coverage only of these specified issues, not all bugs.
For unverified cases, omit this file and leave `known_issues` empty.

Reference files never enter reviewer inputs. A changed reference set invalidates
old grades for that case, not the reviews. Revisions are retained under
`guide-assessments/`.

Assess the approved batch and present one final report without an intermediate
approval request. The pilot returning assessment tasks is not a reason to stop
the guiding session. Only execution issues should pause it. Changes or expansion
beyond the approved experiment require a new decision.
