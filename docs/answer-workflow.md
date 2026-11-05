# Answer workflow

POST /api/v1/agent/ask now runs the visible graph in backend/agents/workflow.py:

```text
START → planner ── clarify/out_of_scope → respond → END
                 └─ plan → execute → synthesize → END
                            │
                            └─ ExecutionWorkflow: schedule ↔ collect
```

The plan is validated before execution. The executor runs available workers in
dependency order and returns a terminal result for each task. The Repository
Analyst is the only real registered worker today. PR, issue and implementation
planning tasks fail with worker_unavailable; dependents are blocked. Independent
repository tasks can still finish.

backend/agents/execution/synthesis.py combines completed findings. For one
completed task it renders the structured summary, evidence and uncertainties
directly, avoiding a second model call. With two or more completed tasks it
invokes a medium-thinking Gemini model once to reconcile their findings. It
receives task objectives and results as untrusted user-message data, and its
system instructions forbid inventing evidence. If this call fails or returns
empty text, a deterministic grouped presentation preserves the completed work
and the response is marked partially_answered. The backend always appends the
unanswered task objectives and safe error codes. No completed tasks produce a
failed or not_available response without another model call.

The synthesis model uses GEMINI_SYNTHESIS_MODEL if configured, otherwise
GEMINI_REASONING_MODEL, GEMINI_REPOSITORY_MODEL, GEMINI_MODEL, then the default
gemini-3.6-flash. It has medium thinking and a 4096-token output ceiling.
The planner and specialist tier policy are unchanged.

Response fields:

- answer: synthesized or direct user-facing text.
- planning: original validated plan.
- execution: terminal task results, or null for clarification/out-of-scope.
- status: answered, partially_answered, failed, not_available,
  clarification_required, or out_of_scope.
- tool_calls: empty in the execution path. Task evidence is in execution.results.

All statuses currently use HTTP 200 for a successfully handled request. A task
failure is represented in execution.results and status; provider/plan failure
before execution still uses a sanitized HTTP error. This lets clients distinguish
workflow outcome from an HTTP transport failure.

Offline HTTP tests cover single, multiple, dependent, partial, synthesis-failure
and clarification branches. Two live calls against psf/requests also succeeded:
one metadata-only repository task and two independent repository tasks followed
by synthesis. The latter completed in about 20 seconds. The model's final claims
are not independently fact-checked by the backend.

Future work: live evaluation, specialist coverage, persistent chat and durable
execution across process restarts.
