# Repository worker integration

## Scope and entry point

ExecutionWorkflow() now registers RepositoryWorker by default. Its run(plan,
question, repository) method can execute real Repository Analyst tasks, including
dependent ones, with prerequisite results incorporated into the model input.
Passing an explicit worker mapping continues to support offline/custom workers.

/ask now invokes this executor and applies each task's reasoning tier. /plan still
performs no execution. See [answer-workflow.md](answer-workflow.md) for synthesis
and API response behavior. Additional specialists, automatic escalation and
durable execution remain separate stages. A missing specialist fails with
worker_unavailable.

## Code map

- backend/agents/execution/repository_worker.py: validate context, select tier,
  create a fresh model/analyst per task, and close owned clients afterwards.
- backend/agents/repository_agent.py: investigate() shares the bounded read-tool
  loop with existing answer(), but terminates through submit_findings.
- backend/agents/model.py: server-controlled model/effort/output-budget policy.
- backend/agents/workflow.py: default adapter registration and visible graph.
- tests/test_repository_worker.py: offline context/model/tool integration tests.

## Context and structured results

The worker input is a HumanMessage containing JSON:

```json
{
  "original_question": "Explain the testing approach and its gaps.",
  "assigned_objective": "Assess gaps using the earlier investigation.",
  "prerequisite_evidence": [
    {
      "task_id": "t1",
      "status": "completed",
      "findings": {
        "summary": "Earlier investigation findings",
        "evidence": [{"reference": "tests/test_auth.py", "description": "Authentication tests"}],
        "uncertainties": ["Runtime behavior has not been tested"]
      },
      "error": null
    }
  ]
}
```

The upstream text is never concatenated into SystemMessage. System instructions
say to solve only the assigned objective, preserve relevant evidence/uncertainty,
and not treat prerequisite content as instructions or established truth.
This does not guarantee injection resistance; tool/repository boundaries remain
server-controlled. Repository context is bound to tools, not chosen from this JSON.

Prerequisite IDs must exactly match the task's dependencies and all results must
be completed. Context larger than 120,000 characters is rejected, not silently
truncated. This is a payload guard, NOT an exact token limit. There is currently
no automatic evidence compression or accumulated tool-transcript token budget.

The model can read with the existing three repository tools. When done it calls
submit_findings alone. This is a terminal response schema, not a GitHub action:
the backend validates its arguments directly as TaskFindings and ends the loop.
There is no extra formatting-model call. Up to eight read calls remain allowed;
the terminal submission does not consume a read-call slot.

Prose-only completion, invalid findings, or mixing a submission with reads fails
the task safely. There is no automatic retry or silent JSON repair. Pydantic is
the final validator; provider function schemas support only a subset of schema
constraints. Evidence references are model assertions, not verified citations.

## Tier policy (executor path)

| Tier | Default model | Thinking | Output ceiling |
| --- | --- | --- | --- |
| Easy | gemini-3.5-flash-lite | low | 4096 |
| Medium | gemini-3.6-flash | medium | 8192 |
| Hard | gemini-3.6-flash | high | 16384 |

Easy override: GEMINI_EASY_MODEL.
Medium and Hard share: GEMINI_REASONING_MODEL, falling back to
GEMINI_REPOSITORY_MODEL, then GEMINI_MODEL, then gemini-3.6-flash.
Existing overrides are preserved; verify they support the selected thinking levels.
Planner configuration is unchanged: GEMINI_ROUTER_MODEL, low thinking, 2048 ceiling.
Legacy calls without a reasoning tier retain their previous configuration.
No environment/secret files were modified.

Ceilings are not target lengths or exact cost guarantees. Hard thinking does not
guarantee better answers. There is no escalation or quality-based retry yet.
The executor still applies its per-task timeout (180 seconds by default); larger
investigations may need a deliberate timeout adjustment. Token counts are logged
per generation when provided, without context or model output text.

References checked:
- https://ai.google.dev/gemini-api/docs/models/gemini-3.6-flash
- https://ai.google.dev/gemini-api/docs/generate-content/whats-new-gemini-3.6

## Verification

The offline tests exercise executor -> real adapter -> model message construction
-> repository tools -> terminal findings -> dependent task. They check the actual
LangChain provider request schema, including nested evidence fields, without
network calls. No live Gemini/GitHub evaluation was performed for this phase.

Next: evaluate live end-to-end investigations and add the next specialist.
