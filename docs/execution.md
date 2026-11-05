# Execution foundation

The injectable, in-memory executor has a real RepositoryWorker adapter and
tier-based model selection. /ask now invokes it and synthesizes completed work.
The existing RepositoryWorkflow and the new ExecutionWorkflow both live in
backend/agents/workflow.py so developers can see their node/edge definitions.

## Architecture

```text
ExecutionWorkflow.run(validated plan, original question, repository)
  START
    |
  schedule <------------------+
    |                         |
    | running tasks?          |
    +-- yes --> collect ------+
    |           wait for ANY completed worker
    +-- no --> END --> ExecutionReport (terminal results, in plan order)

schedule dispatches ready tasks through execute_task(worker, TaskInput):
  ready A ----> worker A --+
  ready B ----> worker B --+--> collect records completed results
```

The graph has two execution nodes: schedule and collect. Workers are concurrent
Python async calls launched by schedule, not individual LangGraph worker nodes.
This is intentional: it enables rolling dispatch without a parallel-batch barrier.
A completed prerequisite can unlock its dependent while unrelated work continues.
LangGraph state records statuses/results; live asyncio handles belong only to the
per-invocation scheduler, never to serialized state.

Graph API reference: https://reference.langchain.com/python/langgraph/graph/state/StateGraph

## Files and responsibilities

| File under backend/agents | Responsibility |
| --- | --- |
| workflow.py | Visible graph wiring, input snapshot/validation, invocation cleanup |
| execution/state.py | Evidence, TaskFindings, TaskInput, TaskResult, TaskRecord, state/report |
| execution/scheduler.py | Readiness, failure propagation, bounded dispatch, result collection |
| execution/worker.py | Injectable worker protocol, timeout, safe failure boundary |
| execution/repository_worker.py | Repository adapter, prerequisite model context and tier selection |

## Dependency context

Each worker receives TaskInput:
- question: original user question.
- repository: server-provided ParsedRepositoryUrl, not model-chosen access context.
- task: ID, specialist, objective, reasoning tier, and prerequisite IDs.
- dependency_results: completed results from ONLY declared direct prerequisites.

Each completed result includes its task ID and TaskFindings: summary, evidence
(reference + description), and uncertainties. No unrelated conversations, raw
tool transcripts, or automatic transitive-history accumulation are passed.

Example: PR analysis (t1) and test-setup analysis (t2) both feed test-gap assessment
(t3). t3 receives both complete structured results. If t4 depends only on t3,
t4 receives t3's result, not every earlier transcript. The t3 worker must preserve
relevant upstream evidence/uncertainties in its own findings; it should not erase
them when summarizing. Plans can name an earlier task directly if its findings
are independently required.

The executor copies task/context objects before handing them to workers.
Result payloads are revalidated before admission. Evidence strings are bounded,
but citation truth and semantic correctness are not established by schema checks.
There is no automatic summarization or silent truncation at this layer.

The RepositoryWorker now renders these findings in a separate HumanMessage JSON
field named prerequisite_evidence, not as system instructions. System instructions
explicitly classify them as untrusted evidence and require preserving references,
uncertainty and contradictions. This is an instruction boundary, not proof of
prompt-injection resistance or correctness. See [repository-worker.md](repository-worker.md).

## Scheduling and failure policy

- pending -> running -> completed / failed.
- pending -> blocked when any prerequisite fails or is blocked.
- Missing registered worker: failed with worker_unavailable; no fallback to a
  different specialist. Unrelated implemented workers can still execute.
- Dependencies must all be completed before dispatch.
- Default concurrency: three per invocation, configurable from one to six.
- Default timeout: 180 seconds per task, including worker output validation.
- Safe errors: worker_unavailable, worker_failed, timeout, dependency_failed.
- No retries. At most once dispatch within this in-memory invocation only.
- Cancellation propagates; outstanding cooperative async workers are cancelled
  and awaited. Synchronous blocking or cancellation-suppressing workers cannot be
  forcibly stopped by asyncio; real adapters must use cancellable I/O/timeouts.
- Results retain original plan order, regardless of completion order.
- Runs have separate schedulers/state, even on the same ExecutionWorkflow instance.

Safe logs record task IDs, specialist, status and error code, never questions,
findings, references or raw exception messages. /ask gives these logs the request ID
set by HTTP middleware.

## Using it with a simulated worker

```python
from backend.agents.execution.state import TaskFindings
from backend.agents.workflow import ExecutionWorkflow

async def repository_worker(request):
    prior_findings = request.dependency_results
    return TaskFindings(summary="Synthetic findings; not a real investigation.")

executor = ExecutionWorkflow({"repository_analyst": repository_worker}, concurrency=3)
# Inside an async function, with a PlanningDecision and ParsedRepositoryUrl:
report = await executor.run(plan, original_question, parsed_repository)
```

Workers return findings, not lifecycle decisions; the executor owns task IDs and
completion/failure status. The real RepositoryWorker applies the reasoning tier.
ExecutionWorkflow() with no worker mapping registers that real adapter. An explicit
mapping still allows simulated/custom workers; an empty mapping registers none.

## Tests and boundaries

tests/test_execution.py covers direct prerequisite context, evidence/uncertainty
preservation, parallel roots, no unrelated-work barrier, joins, concurrency limits,
one dispatch per task, timeout, blocked descendants, unavailable workers, malformed
results, cancellation cleanup, state isolation, mutations and invalid inputs.

Run: .\.venv\Scripts\python.exe -m unittest discover -s tests -p test_execution.py -v

This is not a durable job scheduler: no checkpoints, crash recovery, global
rate limiting, cross-request budget, database or exactly-once external effects.
Current graph handles live tasks outside state and must not be presented as
restartable by simply attaching a checkpointer. Durable execution needs a separate
worker/job lifecycle design before public deployment or approved write actions.

Synthesis and /ask integration are described in [answer-workflow.md](answer-workflow.md).
Only Repository Analyst is registered. Additional specialists and durable execution
remain separate stages.
