# Planning evaluation

The runner calls the actual PlanningAgent and configured Gemini model directly.
It does not require a running FastAPI server, access GitHub, or execute specialists.
API request/schema wiring is covered separately by offline tests.

## Commands (from the project root)

Preview questions with no API calls:

```powershell
.\.venv\Scripts\python.exe -m evals.planning --limit 14
```

Run a small live smoke test (three billable requests):

```powershell
.\.venv\Scripts\python.exe -m evals.planning --live --limit 3 --output planning-smoke-next.json
```

Run all 14 cases three times (42 billable requests):

```powershell
.\.venv\Scripts\python.exe -m evals.planning --live --limit 14 --repeats 3 --output planning-full-report.json
```

Uses existing GEMINI_API_KEY and GEMINI_ROUTER_MODEL configuration. Never paste a
key into commands or reports. Choose a new report filename each run; overwriting
existing reports is intentionally refused. Calls are sequential, with no retries.
The runner stops at the first service/schema error; remaining cases are not run.
A nonzero exit code means a check failed or the run was incomplete.

## What is measured

Each result records expected properties, validated model decision, outcome/agent/
dependency checks, latency, available token counts and manual-review status.
Reports include model settings, prompt version and prompt hash for reproducibility.
Some examples overlap the prompt's demonstrations; the final two are held-out
paraphrases. This small dataset is not representative production coverage.

Automatic scoring deliberately ignores task IDs, list order and exact wording.
The selected cases have explicit expected graph shapes. Legitimate alternative
decompositions can still fail those expectations: inspect failures, don't blindly
edit the prompt until every assertion passes. Schema/provider failures are counted
as failed attempts, not silently excluded from the run.

Automatic PASS does not validate objective coverage, preservation of references,
reasoning-tier suitability or security. For each result, manually check:

1. Does the plan cover every requested objective without inventing extra work?
2. Are identifiers preserved and no unsupported facts asserted?
3. Do dependencies represent necessary findings rather than arbitrary ordering?
4. Is clarification genuinely needed, and does its message ask the right question?
5. Are easy/medium/hard assignments reasonable for the work, not just keywords?

Reasoning tiers are recorded, not assigned rigid automatic grades: the question
alone often cannot establish actual investigation complexity.
Report files contain synthetic question/response text, unlike production logs.
If replacing cases with real customer questions, treat reports as sensitive data.

## Initial smoke-test result

Three live requests completed using gemini-3.5-flash-lite, low thinking,
planning-v1 and the 2048-token output ceiling. All three automatic checks passed.
See ../planning-smoke-network-report.json for the original outputs.

| Case | Latency | Input tokens | Output tokens |
| --- | --- | --- | --- |
| Source method, not Git history | 1513 ms | 704 | 92 |
| Independent PR and repository work | 1994 ms | 713 | 161 |
| Assessment depending on both findings | 1909 ms | 725 | 232 |

Total reported usage: 2627 tokens. These are observations, not latency or cost
guarantees. Initial restricted-network attempt failed with ConnectError; its
separate report is planning-smoke-report.json. The successful retry used approved
network access. Do not interpret that connection failure as an intent failure.

Assistant review: objectives and references are preserved, parallel work stays
independent, and the dependent assessment consumes both findings. One summary
objective expands to reviews and impact; monitor scope expansion. Testing-setup
tasks were assigned easy, which may underestimate work in a complex repository.
No prompt changes were made from this small sample. The report's manual_review
fields remain pending for developer review.

Next: run the complete suite, review every decision, repeat to check consistency,
and add real paraphrases and mixed-dependency cases before tuning the prompt.
