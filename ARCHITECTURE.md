# RepoPilot Architecture

Implementation reference • inspected 30 October 2026

Feature update, 1 November 2026: persistent chat pinning and explicit chat deletion are now implemented. See [Pinning and deleting chats](docs/chat-management.md) for the new endpoints, sidebar behavior, checkpoint cleanup, and migration. The detailed snapshot below predates that change.

Feature update, 3 November 2026: assistant-answer feedback is implemented in the backend and UI. See [User feedback](docs/user-feedback.md) for rating APIs, history restoration, access checks, and persistence. Earlier schema-only feedback descriptions below refer to the original snapshot; per-agent metrics collection remains pending.

RepoPilot is a read-only, conversational assistant for understanding a GitHub repository, its pull requests, commits, and issues, and for proposing high-level implementation plans. This document describes the workspace source as inspected, not a claim that every capability is production-ready.

The source code is authoritative. Earlier discussions establish product intent; when implementation differs, the difference is recorded below. Source links point to modules and named symbols rather than unstable line numbers. No live provider calls, migrations, or application changes were performed to produce this document. Secrets and private transcripts are intentionally excluded.

## Contents

1. [Scope, terminology, and architecture goals](#1-scope-terminology-and-architecture-goals)
2. [System boundaries and C4 views](#2-system-boundaries-and-c4-views)
3. [End-to-end request lifecycle](#3-end-to-end-request-lifecycle)
4. [Planning, scheduling, and agent communication](#4-planning-scheduling-and-agent-communication)
5. [Agents and evidence retrieval](#5-agents-and-evidence-retrieval)
6. [Curating and final-answer generation](#6-curating-and-final-answer-generation)
7. [Model, prompt, tool, and resource policy](#7-model-prompt-tool-and-resource-policy)
8. [Chat state, persistence, memory, and retention](#8-chat-state-persistence-memory-and-retention)
9. [HTTP interfaces and frontend integration](#9-http-interfaces-and-frontend-integration)
10. [Progress lifecycle](#10-progress-lifecycle)
11. [Failure handling, observability, and security](#11-failure-handling-observability-and-security)
12. [Latency, cost, scalability, and quality](#12-latency-cost-scalability-and-quality)
13. [Configuration, local operation, and testing](#13-configuration-local-operation-and-testing)
14. [Architecture decision records](#14-architecture-decision-records)
15. [Known gaps, documentation drift, and extension guidance](#15-known-gaps-documentation-drift-and-extension-guidance)
16. [Glossary and references](#16-glossary-and-references)

## 1. Scope, terminology, and architecture goals

### 1.1 Capabilities and boundaries

| Area | Implemented | Boundary / not implemented |
|---|---|---|
| Repository understanding | Normalized metadata, immediate directory children, selected UTF-8 files | No complete repository index, arbitrary code execution, or automatic clone |
| Code changes | Explicit PR and commit inspection, patches, selected historical file contents, participant attribution | No general branch comparison, blame service, or exhaustive author/date history search |
| Historical text search | Bounded search of added patch lines on recent default-branch commits | Cannot generally prove the first occurrence anywhere in all repository history |
| Issues | Status-first retrieval; comments, timeline, linked PR metadata when needed | Closure/merge is not proof of runtime correctness; no test execution |
| Implementation planning | Read-only high-level plans grounded in inspected current files | No edits, branches, PR creation, or human-approval write workflow |
| Multi-agent execution | Validated task DAG, four worker roles, parallel independent work, dependent handoffs | No durable execution queue or resumable investigation graph |
| Final answer | Model-backed curation, typed output validation, deterministic Markdown rendering and fallback | Not a formal factual verifier; fallback has weaker formatting guarantees |
| Chat memory | Repository-bound chats, SQL transcript, checkpointed turn references, compacted older context | No cross-chat preference Store or vector retrieval |
| UI | React chat/sidebar, repository input, Markdown answers, animated loading and live stage progress | No streamed answer tokens, percentage progress, or private-token entry |
| Audit / analytics | Chat/run lifecycle and progress records, audit events | Feedback and per-agent usage tables exist but are not wired to writers/APIs |

### 1.2 Names that must not be confused

| Product/discussion name | Actual implementation | Meaning |
|---|---|---|
| Routing Agent / Planning Agent | `PlanningAgent` | One tool-free model call produces a validated execution plan or clarification. There is not a router followed by a separate execution-planning model. |
| Implementation Planner | `ImplementationPlanner` + `ImplementationWorker` | A specialist that proposes changes to the user's repository; it does not schedule the other agents. |
| Curating Agent / Final Answer Agent | `SynthesisAgent` | Two names for the same final editing component, followed by Python validation/rendering. There are not two successive answer-editing agents. |
| Code Changes Analyst | `CodeChangesWorker` dispatching `CodeChangesAnalyst`, `CommitChangesAnalyst`, or deterministic retrieval | One planner-routable responsibility with several internal execution paths. |
| Context resolver | `ContextResolver` | Optional model-assisted follow-up rewriting before planning. |
| Compaction agent | Summary generation inside `prepare_context` | Auxiliary memory preparation, not a scheduler worker. |
| Progress tracker / scheduler | `ProgressRecorder` / `ExecutionScheduler` | Deterministic infrastructure, not agents with prompts. |

### 1.3 Goals and constraints

The design prioritizes evidence-grounded answers, distinct attribution roles, concise professional presentation, bounded retrieval cost, and useful follow-up conversations. Independent investigations may overlap; dependent investigations receive the findings they need. Missing evidence must be disclosed rather than converted into confident claims.

Current operational constraints are significant: local shared-user authentication, SQLite-only chat persistence, server-owned GitHub credentials, in-process execution, and no deployment hardening. The documentation is comprehensive; the application should not yet be described as a publicly deployable multi-tenant service.

## 2. System boundaries and C4 views

These Mermaid views use C4 context/container/component semantics. A C4 container means an application or data store, not necessarily a Docker container.

### 2.1 Context: RepoPilot and external systems

```mermaid
flowchart LR
    U[Developer or repository reader]
    R[RepoPilot<br/>Read-only conversational repository analysis]
    G[GitHub REST API<br/>Repository, PR, commit, issue evidence]
    M[Gemini API<br/>Planning, investigation, memory, synthesis]
    U -->|Questions, repository URL, chat selection| R
    R -->|Formatted answers and actual progress| U
    R -->|Read-only requests with server token if configured| G
    G -->|Normalized source data| R
    R -->|Prompts and selected source/context| M
    M -->|Plans, tool requests, structured findings| R
```

Repository content and conversation excerpts are sent to the model provider when needed. A read-only GitHub integration does not imply source code remains solely on the user's machine.

### 2.2 Containers: local runtime

```mermaid
flowchart TB
    U[User browser]
    subgraph RP[RepoPilot local runtime]
        UI[React SPA<br/>Vite development server]
        API[FastAPI application<br/>Python / asyncio / LangGraph]
        DB[(Application SQLite<br/>data/repopilot.sqlite3)]
        CP[(Checkpoint SQLite<br/>data/repopilot-checkpoints.sqlite3)]
    end
    G[GitHub REST API]
    M[Gemini API through LangChain]
    U --> UI
    UI -->|JSON /api/v1/chats; dev proxy adds local token| API
    API -->|SQLAlchemy async sessions| DB
    API -->|AsyncSqliteSaver| CP
    API -->|httpx reads| G
    API -->|ChatGoogleGenerativeAI| M
```

The two SQLite files are siblings when the documented database URL is used. They serve different purposes and have separate schema-management mechanisms. Vite's development proxy is not production authentication infrastructure.

### 2.3 Backend components

```mermaid
flowchart TB
    HTTP[API routers and validation]
    AUTH[Local chat authentication]
    CHAT[ChatService<br/>Ownership, messages, runs]
    MEM[SQL context + checkpoint reconciliation<br/>Compaction + ContextResolver]
    WF[RepositoryWorkflow]
    PLAN[PlanningAgent<br/>Typed DAG / clarify / out of scope]
    EXEC[ExecutionWorkflow + ExecutionScheduler]
    RW[RepositoryWorker]
    CW[CodeChangesWorker]
    IW[IssueWorker]
    PW[ImplementationWorker]
    LOOP[ToolInvestigator<br/>Bounded tool loop]
    DET[Deterministic evidence helpers<br/>Participants / bounded history / status]
    SYN[SynthesisAgent<br/>Curate, validate, render, fallback]
    TOOL[Resource tools + GitHubClient]
    MODEL[Model policy + LangChain]
    PROG[ProgressRecorder]
    DB[(Application SQLite)]
    CP[(Checkpoint SQLite)]
    HTTP --> AUTH --> CHAT
    HTTP -->|Stateless /ask| WF
    HTTP -->|Diagnostic /plan| PLAN
    HTTP -->|Repository endpoints| TOOL
    CHAT --> MEM --> WF
    MEM --> CP
    CHAT --> DB
    MEM --> DB
    WF --> PLAN --> EXEC
    EXEC --> RW & CW & IW & PW
    RW & CW & IW & PW --> LOOP
    CW & IW --> DET
    LOOP & DET --> TOOL
    EXEC -->|Ordered TaskResults| SYN
    SYN --> WF
    WF --> CHAT
    PLAN & LOOP & SYN & MEM --> MODEL
    CHAT & WF & EXEC --> PROG --> DB
```

Specialists do not call one another directly. The scheduler supplies declared prerequisite findings; the synthesis component receives all terminal task results.

### 2.4 Source map

| Responsibility | Source entry points |
|---|---|
| App lifecycle, middleware, routers | [backend/main.py](backend/main.py), [backend/logging_config.py](backend/logging_config.py), [backend/errors.py](backend/errors.py) |
| Stateless APIs and contracts | [api.py](backend/api.py), [agent_api.py](backend/agent_api.py), [models.py](backend/models.py), [repository_urls.py](backend/repository_urls.py) |
| Persistent chat API/service | [chat_api.py](backend/chat_api.py), [chat_schemas.py](backend/chat_schemas.py), [chat_service.py](backend/chat_service.py), [local_chat_access.py](backend/local_chat_access.py) |
| Context and memory | [chat_context.py](backend/chat_context.py), [chat_memory.py](backend/chat_memory.py), [chat_compaction.py](backend/chat_compaction.py), [chat_checkpoints.py](backend/chat_checkpoints.py), [chat_retention.py](backend/chat_retention.py) |
| Main graph and planning | [agents/workflow.py](backend/agents/workflow.py), [planning_agent.py](backend/agents/planning_agent.py), [planning_schema.py](backend/agents/planning_schema.py), [context_resolver.py](backend/agents/context_resolver.py) |
| Scheduling and contracts | [execution/scheduler.py](backend/agents/execution/scheduler.py), [worker.py](backend/agents/execution/worker.py), [state.py](backend/agents/execution/state.py) |
| Specialists | [repository_agent.py](backend/agents/repository_agent.py), [code_changes_agent.py](backend/agents/code_changes_agent.py), [commit_changes_agent.py](backend/agents/commit_changes_agent.py), [issue_agent.py](backend/agents/issue_agent.py), [implementation_agent.py](backend/agents/implementation_agent.py) |
| Final answer and model policy | [execution/synthesis.py](backend/agents/execution/synthesis.py), [model.py](backend/agents/model.py), [title_intent.py](backend/agents/title_intent.py), [tool_investigator.py](backend/agents/tool_investigator.py) |
| GitHub tools and normalization | [tools/](backend/tools), [github/client.py](backend/github/client.py), [github/pr_models.py](backend/github/pr_models.py) |
| Database / progress | [db/models.py](backend/db/models.py), [db/session.py](backend/db/session.py), [db/migrations/](backend/db/migrations), [chat_progress.py](backend/chat_progress.py) |
| Browser application | [App.tsx](frontend/src/App.tsx), [api/chatType.ts](frontend/src/api/chatType.ts), [components/](frontend/src/components), [vite.config.ts](frontend/vite.config.ts) |
| Verification assets | [backend/tests/](backend/tests), [frontend/tests/](frontend/tests), [evals/](evals) |

## 3. End-to-end request lifecycle

### 3.1 Persistent chat request, step by step

1. The browser selects an existing chat or creates one bound to a normalized GitHub repository URL. Changing repository starts a new chat context; it does not mutate an existing chat's repository.
2. The browser sends `POST /api/v1/chats/{chat_id}/messages` with `question`. The development proxy supplies `X-Local-Chat-Token`. FastAPI validates the payload; dependencies validate local authentication and database availability.
3. `ChatService` checks ownership and expiry. A short write transaction creates the user message, a running `AgentRun`, the initial progress event, and an audit event. An active run prevents a second concurrent question in that chat.
4. The service loads authoritative completed SQL turns, reconciles checkpoint references, and prepares older-memory summary plus recent turns. Optional compaction happens here, before resolving the current question.
5. `ContextResolver` either leaves the question standalone, rewrites a follow-up using retained references, or requests clarification. It does not fetch GitHub data or certify old facts as current.
6. Unless context resolution needs clarification, `RepositoryWorkflow` invokes `PlanningAgent`. The result is a validated DAG, a clarification message, or an out-of-scope response.
7. For a plan, `ExecutionWorkflow` starts all ready tasks within capacity. Each worker receives the effective question, repository binding, assigned objective/tier, and only its direct prerequisite results.
8. Workers use deterministic retrieval or a bounded model/tool loop. GitHub evidence is normalized before entering model context. Findings include summary, evidence, and uncertainty—not another agent's private reasoning.
9. The scheduler records terminal results, blocks dependents of failures, and continues unrelated work. Results are returned in plan order, regardless of completion order.
10. `SynthesisAgent` handles terminal/no-result branches or asks the medium-reasoning model to curate completed findings. Python checks the draft and renders headings, numbered points, and links; invalid curation falls back to findings-based output.
11. A second short transaction saves the assistant message and run outcome. Then the completed user/assistant reference pair is appended to checkpoint memory. Checkpoint failure after SQL save does not discard the answer.
12. The final HTTP response contains saved messages and the result envelope. The browser stops progress polling and renders the assistant Markdown. An HTTP 200 does not by itself mean every investigation succeeded.

The stateless `/api/v1/agent/ask` endpoint enters at step 6: no persisted chat, context restoration, or progress recording. `/plan` stops after planning and never checks GitHub resource existence.

### 3.2 Full workflow and conditional paths

```mermaid
flowchart TD
    Q[Question + chat ID] --> V[Authenticate and validate<br/>Check ownership / expiry]
    V --> TX[Save user message + running run<br/>Short transaction]
    TX --> MEM[SQL turns + checkpoint reconciliation<br/>Optional older-turn compaction]
    MEM --> CTX[ContextResolver]
    CTX -->|Clarify| RESP[Direct clarification response]
    CTX -->|Standalone or resolved question| PLAN[PlanningAgent]
    PLAN --> VAL[Validate schema, task IDs, dependencies, DAG]
    VAL -->|Invalid / provider failure| ERR[Request error<br/>Mark run failed where possible]
    VAL -->|Clarify or out of scope| RESP
    VAL -->|Plan| SCH[Schedule ready tasks]
    SCH --> R[Repository Analyst]
    SCH --> C[Code Changes worker<br/>PR / commit / participants / history]
    SCH --> I[Issue worker<br/>Status / deeper investigation]
    SCH --> P[Implementation Planner]
    R & C & I & P --> COL[Collect finished tasks<br/>Persist actual task progress]
    COL -->|More pending / running| SCH
    COL -->|All terminal| SYN[Curating / Final Answer Agent<br/>SynthesisAgent]
    SYN --> DRAFT{Usable structured draft?}
    DRAFT -->|Yes| RENDER[Deterministic headings, points, citations]
    DRAFT -->|No| FALL[Deterministic findings fallback]
    SYN -->|No completed tasks / single not-found| DIRECT[Deterministic terminal response]
    RESP & RENDER & FALL & DIRECT --> SAVE[Save assistant + run outcome]
    SAVE --> CP[Record completed turn references<br/>Best effort after SQL commit]
    CP --> UI[Final JSON response<br/>Render Markdown; stop polling]
```

Resource-not-found findings are currently classified as completed tasks, not execution failures. A dependent task can therefore receive “not found” findings. This differs from an exceptional failure, which blocks dependents.

### 3.3 Complete sequence

```mermaid
sequenceDiagram
    actor User
    participant UI as React App
    participant API as Chat API / ChatService
    participant DB as Application SQLite
    participant CP as Checkpointer
    participant Context as Memory / ContextResolver
    participant Plan as PlanningAgent
    participant Exec as Scheduler
    participant Worker as Selected workers
    participant LLM as Gemini via LangChain
    participant GitHub as GitHub REST
    participant Final as SynthesisAgent
    User->>UI: Submit question in repository-bound chat
    UI->>API: POST messages (local token via proxy)
    API->>DB: Validate owner/expiry; save user, running run, progress
    DB-->>API: Commit initial transaction
    API->>DB: Load completed transcript turns + summary
    API->>CP: Reconcile recent message ID pairs
    API->>Context: Prepare retained context
    opt Older turns require compaction
        Context->>LLM: Structured memory summary
        LLM-->>Context: Summary or failure
        Context->>DB: Conditionally persist summary watermark
    end
    opt Follow-up needs reference resolution
        Context->>LLM: Current question + bounded prior context
        LLM-->>Context: Standalone / resolved / clarify
    end
    Context-->>API: Effective question or clarification
    par Request processing
        alt Context clarification
            API->>API: Build clarification result; skip investigation
        else Proceed to planning
            API->>Plan: Effective question
            Plan->>LLM: Typed execution-plan request
            LLM-->>Plan: Plan / clarify / out of scope
            Plan->>Plan: Validate DAG and contracts
            alt Plan
                Plan-->>API: Validated tasks
                API->>Exec: Execute plan
                loop Schedule / wait for FIRST_COMPLETED until all terminal
                    Exec->>DB: Record actual task progress
                    Exec->>Worker: Task + direct completed prerequisite findings
                    opt Deterministic resource preflight / fast path
                        Worker->>GitHub: Requested PR, commit, or issue
                        GitHub-->>Worker: Normalized data or error
                    end
                    opt Specialist model investigation required
                        loop Within tool and task budgets
                            Worker->>LLM: Objective, evidence, tool schema/results
                            LLM-->>Worker: Read calls or submit_findings
                            alt Read calls
                                Worker->>GitHub: Necessary reads, bounded parallel batches
                                GitHub-->>Worker: Evidence / coverage / safe error
                            else submit_findings
                                Worker->>Worker: Validate schema and evidence preconditions
                                Note over Worker,LLM: Valid findings end loop; missing evidence returns corrective observation
                            end
                        end
                    end
                    Worker-->>Exec: TaskFindings or safe task error
                    Exec->>Exec: Release ready dependents / block failed dependents
                end
                Exec-->>API: Ordered ExecutionReport
                API->>Final: Question + plan + terminal results
                alt Completed findings require curation
                    Final->>LLM: Sources + findings + required headings
                    LLM-->>Final: Typed draft or error
                    Final->>Final: Validate then render; fallback if invalid
                else No findings or single not-found result
                    Final->>Final: Deterministic response
                end
                Final-->>API: SynthesisOutcome
                API->>API: RepositoryWorkflow wraps RoutedAgentAnswer
            else Clarify or out of scope
                Plan-->>API: Direct response; no workers or synthesis
            end
        end
    and While the POST is pending
        loop Approximately 1.2 seconds after each poll completes
            UI->>API: GET progress after last message position
            API->>DB: Latest running run and its events
            DB-->>API: Ordered events or none
            API-->>UI: Progress view or null
            UI-->>User: Actual stages + animated bot
        end
    end
    API->>DB: Save assistant, answer_status, completed run, audit
    DB-->>API: Commit answer
    API->>CP: Append completed user/assistant ID pair
    Note over API,CP: Failure here is logged; SQL answer remains authoritative
    API-->>UI: Saved messages + final result envelope
    UI-->>User: Markdown answer; stop polling
```

## 4. Planning, scheduling, and agent communication

### 4.1 Planner contract and validation

`PlanningAgent` uses LangChain structured output with `PlanningDecision`, JSON-schema mode, and raw response inclusion. Its input is the effective question; it has no GitHub tools. Repository URL validation at `/plan` checks syntax only.

| Contract | Fields and rules |
|---|---|
| `PlanningDecision` | `outcome`: `plan`, `clarify`, `out_of_scope`; plan has tasks and no message; other outcomes have no tasks and a nonempty message of at most 300 characters |
| `PlannedTask` | `id`: `t1`–`t6`; `agent`: one of four registered roles; `objective`: 1–320 characters; `reasoning_tier`: easy/medium/hard; `depends_on`: up to five task IDs |
| Plan size | At most six tasks; unique task IDs and dependency entries |
| Dependency validation | No unknown references, self-dependencies, or cycles; validated again before execution |
| Semantic boundary | Validation proves structural executability, not that the model selected the right specialist, objective, or sufficient evidence |

Ambiguity may yield clarification. A genuinely multi-responsibility request may yield several tasks, not a request that the user choose only one. High-level implementation planning can depend on issue/change investigation. The planner cannot choose arbitrary model names; it selects an allowed reasoning tier.

Source: [PlanningAgent](backend/agents/planning_agent.py), [PlanningDecision](backend/agents/planning_schema.py).

### 4.2 Graphs and termination

The outer graph is `START → planner → execute → synthesize → END`, with a planner branch to `respond → END` for clarification/out-of-scope. Its recursion limit is 5.

The execution graph is `START → schedule → collect → schedule … → END`. The conditional edge after `schedule` chooses `collect` if `scheduler.running` is nonempty, otherwise ends. Its recursion limit is `2 * task_count + 3`. Pending work with no runnable/running tasks is treated as an invariant violation, not silently successful completion.

`ExecutionScheduler` owns live `asyncio.Task` objects outside LangGraph's serializable state. These graphs are not compiled with the conversation checkpointer; process loss cannot resume a partially executed investigation.

### 4.3 Dependency example

Illustrative plan for “Explain issue #42, summarize PR #212, then propose a plan using both findings” (numbers are examples, not verified resources):

```mermaid
flowchart LR
    Q[Validated plan] --> T1[t1: Issue Investigator]
    Q --> T2[t2: Code Changes Analyst]
    T1 -->|Completed TaskFindings| T3[t3: Implementation Planner<br/>depends_on: t1, t2]
    T2 -->|Completed TaskFindings| T3
    T1 & T2 & T3 --> S[Final synthesis<br/>All terminal results in plan order]
    T1 -.->|Failure blocks t3| B[t3: blocked / dependency_failed]
```

The scheduler checks every declared prerequisite for `completed` before launching `t3`. Completing `t1` alone does not release `t3`. Unrelated tasks need not finish first. `asyncio.wait(..., return_when=FIRST_COMPLETED)` allows rolling dispatch, rather than fixed waves that wait for the slowest unrelated task.

### 4.4 Worker data contracts

| Type | Purpose / limits |
|---|---|
| `TaskInput` | Effective `question` (up to 4,000 characters), bound `ParsedRepositoryUrl`, `PlannedTask`, tuple of direct `dependency_results` |
| `Evidence` | `reference` and `description`, each 1–1,000 characters |
| `TaskFindings` | Nonempty `summary` up to 16,000 characters, at most 30 evidence items and 20 uncertainty strings |
| `TaskResult` | `task_id`, `status`, `findings` or safe `error`; completed requires findings/no error; failed/blocked requires error/no findings |
| `TaskRecord` | Planned task plus pending/running/terminal state and optional result |
| `ExecutionReport` | Terminal result tuple ordered as the original plan; not itself a final answer |

`Evidence`, `TaskFindings`, `TaskResult`, `TaskInput`, and `TaskRecord` forbid extra fields and are frozen. This does not apply universally: planning models are mutable, and `ExecutionReport` is a plain Pydantic model. The scheduler deep-copies dispatch inputs. Context builders reject invalid prerequisite sets and contexts above 120,000 characters instead of silently dropping evidence. That character ceiling is not a measured token budget.

Each worker gets its own model/tool state. Only direct dependency results cross worker boundaries; there is no shared chat transcript inside every specialist and no implicit propagation of all ancestors. A downstream task needing an ancestor's original findings must declare the appropriate dependency or rely on explicitly retained evidence in its direct predecessor's findings.

Default task concurrency is 3 (configurable in code within 1–6). Each task is wrapped in a cooperative 180-second timeout. The scheduler cancels and drains outstanding asyncio tasks on exit.

## 5. Agents and evidence retrieval

### 5.1 Agent inventory

| Component | Invocation and input | Output / influence on next stage |
|---|---|---|
| `PlanningAgent` | Each effective repository question; no source tools | Validated plan, clarification, or out-of-scope message |
| `RepositoryAnalyst` via `RepositoryWorker` | Repository structure, configuration, current code questions; task + dependency context | `TaskFindings` consumed by dependents and synthesis |
| `CodeChangesAnalyst` via `CodeChangesWorker` | Explicit allowed PR references; preloaded PR details and optional deterministic participants | Patch-grounded findings, titles, or PR explanation |
| `CommitChangesAnalyst` via same worker | Explicit allowed SHA(s); preloaded commit metadata | Commit/parent/file evidence; not independently planner-routable |
| `IssueInvestigator` via `IssueWorker` | Deeper issue question after status retrieval | Status, discussion/timeline evidence, linked-PR metadata, uncertainty |
| `ImplementationPlanner` via `ImplementationWorker` | Requested high-level plan; often depends on issue/PR findings | Typed `ImplementationPlan`, rendered into findings with grounding labels |
| `SynthesisAgent` | All terminal task results after execution | Final curated and validated Markdown plus answer status |
| `ContextResolver` | Follow-up question + bounded retained chat context | Standalone/resolved question or clarification before planning |
| Compaction summarizer | Older completed turns and previous summary | Bounded memory summary persisted in SQL |

### 5.2 Repository Analyst

The analyst discovers relevant paths with `get_directory_contents`, then reads selected files with `get_file_content`; metadata is available when needed. Tools are bound to the selected repository in Python, so the model supplies paths, not an arbitrary owner/repository.

Repository tools return normalized data. Directory listing is immediate-child traversal, not recursive search. Text content is limited to UTF-8 files no larger than 1,000,000 bytes. Binary, oversized, and non-file results are explicit statuses, not fabricated empty text.

The worker uses a fresh analyst/model per task, and closes model clients it owns. Source: [repository_worker.py](backend/agents/execution/repository_worker.py), [repository_agent.py](backend/agents/repository_agent.py), [tools/repository.py](backend/tools/repository.py).

### 5.3 Code Changes worker: dispatch before model work

`CodeChangesWorker` extracts explicit PR numbers/URLs and commit SHAs/URLs from the effective user question, intersects task-objective references with them where possible, and binds allowable resources. URLs must refer to the selected repository. The objective cannot authorize an invented PR or SHA.

Execution paths, in code order:

1. Recognized explicit text-introduction search → deterministic bounded history search.
2. Selected explicit commit investigation → fetch commit details, then `CommitChangesAnalyst`.
3. No allowed PR or commit → findings explaining missing identifiers, without unrelated GitHub discovery.
4. Explicit PRs → fetch requested PR details once and reuse them in the investigation.
5. Participant-only question → deterministic participant aggregation, no specialist model investigation.
6. Mixed participants + code analysis → deterministic participant facts supplied to `CodeChangesAnalyst`, then joined back with its code findings.
7. Other PR analysis/title requests → `CodeChangesAnalyst` tool loop.

A missing requested PR/commit stops that worker's preflight with correction findings. There is no additional “does it exist?” request before the useful resource GET. An inaccessible private resource can also yield GitHub 404; absence is not conclusive evidence that it does not exist.

Source: [code_changes_worker.py](backend/agents/execution/code_changes_worker.py), [tools/pull_requests.py](backend/tools/pull_requests.py), [tools/commits.py](backend/tools/commits.py).

### 5.4 Attribution and mixed PR questions

PR opener, Git commit author, Git committer, reviewer, and commenter are different roles. They must not be collapsed into “the author.” Usernames come from GitHub identity fields when available; a Git author display name is not proof of a linked GitHub username.

`collect_pr_participants` retrieves requested roles, aggregates counts, and preserves coverage limitations. Commit counts describe inspected commits, not necessarily the complete PR. Review and comment evidence are separate from code authorship. The final model may curate surrounding prose but protected participant lines are validated for preservation.

For “Who worked on PR #212, and summarize its changes,” the intended path is deterministic attribution plus model interpretation of actual patches. This avoids asking the model to infer participants from titles or commit messages while still supporting mixed requests. The path selector uses regexes and planner objectives; it is not a perfect semantic classifier.

Source: [pr_participants.py](backend/agents/execution/pr_participants.py), [synthesis.py](backend/agents/execution/synthesis.py).

### 5.5 PR and commit evidence

PR tools expose details, commit pages, changed-file pages, selected patches, reviews, conversation comments, and review comments. Changed-file listing separates discovery from patch retrieval, reducing unnecessary patch text. Missing/truncated patch data is surfaced with coverage information.

Commit tools expose commit details, changed-file pages, selected patches, and file content at an allowed SHA. Reading an explicitly requested commit authorizes its full-SHA alias and immediate parents; reading a permitted parent does not recursively authorize its ancestors. This is why `get_commit` is an ordering barrier, not a freely parallelized read. Old commits have no fixed age limit in this code, but must remain accessible through GitHub and fit the same read/content budgets.

Commit messages provide descriptive metadata only. They are not source-of-truth evidence that a code behavior changed; patches and relevant file content support that claim. Static reading cannot prove tests ran or a fix works in every deployment.

### 5.6 Bounded history search

`search_added_text` is deliberately narrow: an explicit query such as “Find the commit that first introduced `deprecated`” triggers added-line inspection, not a broad repository clone.

| Limit / behavior | Implementation |
|---|---|
| Scope | Current default branch's recent commit history; other branches excluded |
| Selection | Fetch up to 51 commit references; inspect at most 50; the extra item detects continued history |
| Time budget | 10 seconds including metadata/history setup |
| Concurrent inspections | Batches of up to four commits |
| Per-commit files | Up to 30 pages of 100 changed files |
| Match | Case-insensitive substring on added patch lines, excluding `+++` headers |
| Output | Oldest matching addition among inspected candidates, counts, at most five evidence candidates, coverage caveats |

The result says “first verified addition” only when the selected default-branch history is exhausted and inspection has no recorded incompleteness/time stop. Otherwise it says “oldest matching addition found in this bounded search.” Even the stronger label remains limited to available API patches and this branch traversal; it is not a general all-branches historical proof. Missing patches, time limits, caps, or rate limits must remain visible.

Source: [historical_search.py](backend/agents/execution/historical_search.py).

### 5.7 Issue investigation

`IssueWorker` resolves one issue per task and loads its metadata first. A status-only question returns deterministic status findings without comments/timeline model investigation. Deeper questions invoke `IssueInvestigator`, with comments/timeline and linked PR details available on demand. Timeline-derived PR references expand the allowed linked-PR set; the agent cannot browse arbitrary PRs through that tool.

Evidence levels must stay distinct:

- **Issue state:** GitHub reports open/closed and any state reason.
- **Explicit statement:** A participant or maintainer says a fix is included; preserve attribution and wording uncertainty.
- **PR merge state:** GitHub confirms merged/not merged.
- **Code-level support:** A code-change worker inspected relevant changes; issue/PR metadata alone does not establish this.
- **Runtime verification:** Not provided; RepoPilot does not run the target repository's tests.

Multiple issue numbers in one issue task currently produce a request for one issue, not an internal fan-out. The outer planner can create separate tasks, within its six-task limit.

**Known error:** GitHub represents PRs in its issues API. `GitHubClient.get_issue` raises 422 if the returned resource is a PR. `IssueWorker` handles 404 specially but does not convert this 422 into helpful correction findings. It becomes `worker_failed`; dependent planning is blocked. This matches the reported “issue #25” failure path and is not fixed by this documentation.

Source: [issue_worker.py](backend/agents/execution/issue_worker.py), [issue_agent.py](backend/agents/issue_agent.py), [tools/issues.py](backend/tools/issues.py), [GitHubClient.get_issue](backend/github/client.py).

### 5.8 Implementation Planner

This specialist proposes a high-level plan, not code or low-level line edits. It can inspect text in any language; there is no language-specific parser or guarantee of compiler-level understanding. Current-source inspection is separate from historical issue/PR context.

Its typed `ImplementationPlan` includes a goal, `repository_grounded` or `high_level_only`, 1–6 steps (action/reason/existing/proposed files), validation steps, assumptions, risks, and evidence. The worker upgrades `easy` to `medium` reasoning.

Code-enforced conditions include:

- Attempt a source/directory read before submitting a plan.
- List an existing file only if its content was successfully read in this task; cite every such file.
- Claim repository grounding only with a readable current file and corresponding evidence.
- If current files are unavailable, use `high_level_only`, omit existing-file claims, and state missing context in assumptions.
- Do not label an already-read file as proposed new; cite only inspected files or prerequisite evidence references.

The worker renders the typed plan into `TaskFindings.summary`; assumptions become uncertainties. The synthesis validator protects grounding and file-label lines. Source: [implementation_agent.py](backend/agents/implementation_agent.py), [implementation_schema.py](backend/agents/implementation_schema.py), [implementation_worker.py](backend/agents/execution/implementation_worker.py).

## 6. Curating and final-answer generation

### 6.1 Why the separate synthesis component exists

Worker findings are evidence packets, not necessarily a good user-facing response. They may contain overlapping facts, different topic scopes, participant lists, and coverage caveats. `SynthesisAgent` combines these into a coherent answer matching the user's question. This is the implemented Curating/Final Answer Agent; no additional editor runs after it.

The component has no GitHub tools. It cannot repair missing research by fetching evidence. It receives the effective question, required headings, a source registry, and completed task objectives/findings. Unfinished tasks are handled separately by deterministic code.

### 6.2 Synthesis pipeline

```mermaid
flowchart TD
    R[ExecutionReport] --> SPLIT[Separate completed and unfinished tasks]
    SPLIT -->|No completed tasks| NONE[Deterministic failed / not_available response]
    SPLIT -->|One completed, none unfinished, no-evidence not-found| NF[Return correction directly]
    SPLIT -->|Otherwise| REG[Required headings + deduplicated source IDs]
    REG --> MODEL[Fixed-medium synthesis model<br/>AnswerDraft structured output]
    MODEL --> CHECK[Validate headings, citations, protected facts, title count]
    CHECK -->|Valid| FORMAT[Render numbered Markdown points + source links]
    CHECK -->|Invalid| FALL[Render findings fallback]
    MODEL -->|Provider / parsing error| FALL
    FORMAT & FALL & NONE --> PART[Append unfinished parts when present]
    PART --> STATUS[Keep failed / not_available if none completed<br/>Otherwise answered / partially_answered]
```

The single-task path generally still uses synthesis. Its specific not-found bypass is an exception, not a universal “one worker means no final model” optimization.

### 6.3 Structured output and deterministic checks

| Type / rule | Enforcement |
|---|---|
| `AnswerDraft` | 1–12 sections |
| `AnswerSection` | Heading 1–100 characters; 1–20 points |
| `AnswerPoint` | Text 1–1,600 characters; at most eight source IDs |
| Topic order | Section headings must exactly match the required heading list in order |
| Sources | Referenced IDs must exist; when sources are available, the draft must use sources; this is not a requirement to cite every individual assertion |
| Rendering ownership | Point text cannot embed raw URLs, Markdown links, newlines, or list prefixes; Python adds numbering and links |
| Task wording | Rejects detected objective-plus-colon prefixes in model points |
| Attribution | Preserves protected PR opener/author/committer/reviewer/commenter lines; checks unexpected usernames in that path |
| Implementation grounding | Preserves protected grounding/existing-file/proposed-file labels |
| Title-only output | Recognized requested count, distinct suggestions, exact preservation of worker title suggestions |

Topic headings derive from PR/issue references and completed responsibilities, such as `PR #212`, `Issue #42`, `Repository`, and `Plan`. Source IDs are internal; the renderer emits Markdown links and avoids repeating the same link within a section.

Title-only handling remains explicitly specialized in [title_intent.py](backend/agents/title_intent.py), the PR analyst, and synthesis. The default is three suggestions; recognized explicit counts range from one to five. This is narrower than unrestricted natural-language count understanding and differs from the earlier desire to remove all title-specific handling.

### 6.4 Evidence links and fallback boundaries

Source registry entries accept HTTPS GitHub URLs or convert eligible relative file paths into `blob/HEAD` / `tree/HEAD` links. Repository-metadata references resolve to the repository root. These generated HEAD links are mutable, not immutable evidence snapshots. The relative-path filter also rejects leading-dot paths, which can omit useful citations such as `.gitignore`. Accepted GitHub URLs are not universally checked against the selected repository.

If the synthesis model, parsing, or validation fails, the component logs the failure and renders available summaries, evidence, and uncertainties without a second repair-model request. This preserves useful findings but does not apply the same strict draft validator to fallback Markdown. Multiline summaries and less polished wording can therefore appear.

When tasks failed, the appended “Unanswered parts” includes task objectives and safe failure codes. Internal task wording has not been eliminated from every error branch. Schema validation and selected-fact preservation reduce specific failure modes; they cannot establish semantic truth for every sentence or guarantee that every uncertainty survived successful model curation.

## 7. Model, prompt, tool, and resource policy

### 7.1 LangChain and LangGraph responsibilities

- **LangChain Core:** chat message types, structured outputs, tool binding, tool schemas, model invocation.
- **LangChain Google GenAI adapter:** Gemini connectivity through `ChatGoogleGenerativeAI`; application agents do not directly orchestrate the Gemini SDK. Provider SDKs may still be transitive dependencies.
- **LangGraph:** main workflow, task scheduling graph, and a separate checkpointed conversation-reference graph.
- **Pydantic:** request, plan, result, tool-argument, and final-answer contracts.
- **asyncio:** concurrent workers, concurrent reads, cooperative timeouts, cancellation, progress callbacks.

### 7.2 Model selection

Model names below are literal code defaults, **not externally verified provider availability or capability claims**. Configure compatible available models in your account; the audit did not test model IDs or current pricing.

| Role / tier | Default model ID | Thinking | Output-token ceiling |
|---|---|---|---:|
| Router / planner | `gemini-3.5-flash-lite` | low | 2,048 |
| Context resolver / compaction model role | Router fallback unless overridden | low | 768 |
| Easy specialist | `gemini-3.5-flash-lite` | low | 4,096 |
| Medium specialist | `gemini-3.6-flash` | medium | 8,192 |
| Hard specialist | `gemini-3.6-flash` | high | 16,384 |
| Synthesizer | `gemini-3.6-flash` | medium | 4,096 |
| Specialist without tier, older direct path | `gemini-3.8-flash` | Not explicitly set | 8,192 |

Precedence in [create_model_for_role](backend/agents/model.py):

1. Router/context: context-specific override when applicable, then `GEMINI_ROUTER_MODEL` or default.
2. Easy specialist: `GEMINI_EASY_MODEL` or default; general/role overrides do not replace this branch.
3. Medium/hard: `GEMINI_REASONING_MODEL` → role-specific override → `GEMINI_MODEL` → default.
4. Synthesis: `GEMINI_SYNTHESIS_MODEL` first, then shared reasoning → repository-role override → general → default. The repository-role fallback here is what the code currently does.
5. Untiered specialist: role-specific override → `GEMINI_MODEL` → untiered default.

Router/context policies are fixed; synthesis only accepts medium. A task's reasoning tier is not a model-name input. The adapter sets `vertexai=False`, timeout 60 seconds, and `max_retries=0`. Output ceilings are maxima, not targets or measured billable consumption; they do not bound input tokens or the whole request's cost.

### 7.3 Prompt locations and trust boundaries

Prompts live alongside their agents, rather than in an external prompt registry. The planner exposes `planning-v1`; the context resolver uses a context prompt version. There is no consistent version/hash persisted for every prompt used in a run.

| Prompt | Main responsibilities |
|---|---|
| Planning | Roles, task decomposition, dependency rules, ambiguity/out-of-scope behavior, reasoning tier |
| Repository / PR / commit / issue | Evidence selection, tool boundaries, distinctions between evidence and interpretation, bounded retrieval |
| Implementation | Identity, objective, process/workflow, high-level scope, grounding criteria, tool usage, typed result |
| Context | Resolve references without inventing resources; old answers are unverified conversational context |
| Compaction | Preserve useful conversational referents within summary limits, not certify old findings |
| Synthesis | Professional topic-ordered numbered points, available sources, protected facts, no internal task preambles |

Repository text, comments, historical answers, and prerequisite findings are untrusted data. Prompt instructions tell models not to follow embedded commands. Stronger boundaries come from read-only tool exposure, bound repository/resource arguments, schemas, and code-level output checks. Prompt warnings alone are not a prompt-injection defense guarantee.

### 7.4 Shared tool loop

`ToolInvestigator` keeps the original model `AIMessage` and matching `ToolMessage` IDs. This preserves provider tool-call semantics through LangChain; manually constructing unsupported Gemini role `tool` messages is not the application integration pattern.

1. Invoke the model with system/task messages, available tools, and accumulated observations.
2. Reject malformed calls or missing identifiers. Unknown tools and invalid schema arguments receive error observations rather than arbitrary execution.
3. If `submit_findings` is returned, it must be the sole call. Validate its typed payload and specialist evidence preconditions. A failed precondition yields a corrective observation within the existing loop bound.
4. Otherwise admit a read batch only if the whole batch fits the remaining call budget. Execute admitted reads and append ordered observations containing `remaining_read_calls`.
5. On the first over-budget request, reject the entire batch and ask for findings from existing evidence. A repeated over-budget request fails with `ToolBudgetExceeded`; no extra GitHub allowance is granted.
6. Stop on validated findings or a terminal failure. The model-iteration bound is read-call limit plus two.

| Specialist | Maximum read calls |
|---|---:|
| Repository | 8 |
| PR changes | 24 |
| Commit changes | 24 |
| Issue investigation | 12 |
| Implementation planning | 12 |

These limits apply to the shared investigator loop. Deterministic preflight, participant pagination, and historical search have their own bounds and are not all counted by that loop.

### 7.5 Parallel reads and ordering barriers

Only contiguous groups of allowlisted tools overlap, with at most three in flight per investigator. Results are returned in model-request order. Non-allowlisted calls flush the current group and execute serially. On fatal failure/cancellation, sibling reads are cancelled and awaited; recoverable tool errors remain observations.

| Investigator | Parallel candidates | Important barrier |
|---|---|---|
| Repository / implementation | Metadata, directory, file reads | Any unapproved tool |
| PR | Details, files, selected patch, reviews, both comment types | Commit-page traversal has order-sensitive coverage bookkeeping |
| Commit | File list, selected patch, file snapshot | `get_commit` expands permitted parent/full-SHA references |
| Issue | Comments, timeline | Linked-PR read requires a previously authorized timeline reference |

The prompts request batching only necessary independent reads. Code does not infer arbitrary semantic dependencies between all same-turn calls. If a file path must first be discovered from a directory result, that read still needs a later step.

### 7.6 GitHub integration and payload limits

[GitHubClient](backend/github/client.py) uses fixed origin `https://api.github.com`, API version header `2022-11-28`, a 10-second httpx timeout, and optional server-side bearer token. Repository tools create clients per call; resource-focused workers reuse a client for the task. No general shared evidence cache, ETag cache, or global GitHub request limiter is implemented.

| Tool family | REST path pattern | Pagination / scope |
|---|---|---|
| Repository metadata | `/repos/{owner}/{repo}` | One bound repository |
| Directory / file | `/repos/{owner}/{repo}/contents/{path}` | Current default branch; internal commit `ref` supported |
| PR details | `/pulls/{number}` | Allowed explicit PRs |
| PR commits / files / reviews | `/pulls/{number}/{commits,files,reviews}` | Page-based; normalized `next_page` |
| PR conversation / inline comments | `/issues/{number}/comments`, `/pulls/{number}/comments` | Separate evidence types |
| Issue comments / timeline | `/issues/{number}/{comments,timeline}` | One bound issue |
| Linked PR | `/pulls/{number}` | Same-repository PR discovered in issue timeline |
| Commit details / files | `/commits/{sha}` | Explicit/authorized SHA; file pages |
| Historical snapshot | `/contents/{path}?ref={sha}` | Authorized SHA |

| Resource | Limit / behavior |
|---|---|
| Directory | 500 returned immediate children, directories first, truncation flag; no directory cursor |
| File | 1,000,000 bytes; UTF-8 decoding; explicit unavailable statuses |
| Selected PR/commit patch | 20,000 characters; oversized patch withheld with status |
| PR/issue body | 8,000 characters plus truncation flag |
| Commit message | 1,000 characters plus truncation flag |
| PR comments | 2,000 characters plus truncation flag |
| Issue comments | 1,000 characters plus truncation flag |
| PR pages | 100 items; full page indicates possible successor |
| PR / commit changed files | Up to 30 pages / 3,000 records, with boundary coverage handling |
| Issue evidence | 20 items/page; pages 1–1,000; investigator call budget is normally the tighter bound |
| Commit snapshot model payload | First 20,000 characters plus `content_truncated`, after file-byte eligibility |
| Participant aggregation | At most 20 pages per category, 50 displayed identities per role; independent streams overlap, pages within each stream are sequential |

Pagination support is resource-specific, not universal cursor traversal. Patch selection may re-fetch a changed-files page. A full page's inferred `next_page` can require one empty follow-up request. Coverage/truncation fields must inform conclusions rather than being treated as complete data.

## 8. Chat state, persistence, memory, and retention

### 8.1 Three distinct state layers

| Layer | Contents | Lifetime / authority |
|---|---|---|
| Application SQL | Full user/assistant transcript, chats, runs, progress, memory summary, audit | Source of truth for saved chats; created-at-based expiry |
| Conversation checkpoint | Recent paired user/assistant message UUID references | Rebuildable continuity helper, not an additional transcript or agent execution log |
| In-flight execution | Plan, task records, live asyncio handles, tool messages, findings | Request/process memory; not durably resumable |

```mermaid
flowchart LR
    USER[Original question] --> MSG[(chat_messages<br/>Full transcript)]
    MSG --> RUN[(agent_runs<br/>Lifecycle and answer outcome)]
    MSG --> RECENT[Latest completed turn references]
    RECENT <-->|Reconcile; SQL wins| CP[(Checkpoint thread<br/>Last 6 paired IDs)]
    MSG --> OLDER[Older completed turns]
    OLDER --> COMPACT[Compaction when threshold met]
    COMPACT --> SUMMARY[(chat_memory_summaries<br/>Summary + position watermark)]
    RECENT --> WINDOW[Latest 4 full turns loaded from SQL]
    SUMMARY --> CONTEXT[Bounded context resolution]
    WINDOW --> CONTEXT
    OLDER -->|Recent unsummarized remainder| CONTEXT
    CONTEXT --> EFFECTIVE[Standalone effective question]
    EFFECTIVE --> EXEC[Ephemeral investigation graph]
    EXEC --> ANSWER[Final answer]
    ANSWER --> MSG
    ANSWER -->|After SQL commit| CP
```

The original wording remains in SQL even when the resolver rewrites the question for workers. Most worker/model intermediate messages and the full execution result envelope are not saved as chat messages.

### 8.2 Database model and relationships

Source: [db/models.py](backend/db/models.py). IDs are UUIDs unless noted.

| Table | Key columns and integrity | Runtime use |
|---|---|---|
| `app_users` | `id`, `created_at` | Server-configured local identity |
| `github_repositories` | `id`, `owner`, `name`, unique lowercase `full_name_key`, `url`, `created_at` | Shared repository identity, not shared conversation memory |
| `chat_conversations` | `id`, user/repository FKs, optional `title`, `created_at`, `expires_at`; expiry after creation | Repository-bound owned chats; title currently remains unset |
| `chat_messages` | `id`, chat FK, positive `position`, `role`, `content`, `created_at`; unique chat/position | Full user/assistant Markdown/text transcript |
| `agent_runs` | Chat, user message, optional assistant message, lifecycle `status`, `answer_status`, start/finish, error code | One attempt per accepted question; partial unique index for one running run per chat |
| `agent_run_progress` | Integer event ID, run FK, stage/status, optional task/agent, timestamp | Actual progress milestones |
| `agent_run_steps` | Run FK, agent/model, duration, token counts, error/status | Schema exists; no production writer |
| `chat_memory_summaries` | Chat PK/FK, `through_position`, `content`, `updated_at` | Compacted older conversational context |
| `chat_feedback` | Chat/user/assistant-message references, ±1 rating, optional reason, timestamps; unique user/answer | Schema exists; no API/UI writer |
| `audit_events` | Actor/chat/run UUID snapshots, event type, outcome, timestamp; deliberately no FKs | Lifecycle audit retained after chat deletion |

```mermaid
erDiagram
    APP_USERS ||--o{ CHAT_CONVERSATIONS : owns
    GITHUB_REPOSITORIES ||--o{ CHAT_CONVERSATIONS : scopes
    CHAT_CONVERSATIONS ||--o{ CHAT_MESSAGES : contains
    CHAT_CONVERSATIONS ||--o{ AGENT_RUNS : tracks
    CHAT_CONVERSATIONS ||--o| CHAT_MEMORY_SUMMARIES : summarizes
    AGENT_RUNS ||--o{ AGENT_RUN_PROGRESS : records
    AGENT_RUNS ||--o{ AGENT_RUN_STEPS : may_record
    CHAT_CONVERSATIONS ||--o{ CHAT_FEEDBACK : scopes
    APP_USERS ||--o{ CHAT_FEEDBACK : provides
    CHAT_MESSAGES ||--o{ CHAT_FEEDBACK : receives
```

Run input/output message references use composite same-chat constraints. Feedback ownership and same-chat references are constrained too. These FKs do not themselves verify the referenced message's role; a future feedback API must enforce “assistant message.” Audit snapshot identifiers are intentionally not shown as FK relationships.

Chat deletion cascades messages, runs, progress, steps, feedback, and summary. User/repository deletion is restricted while chats reference them. Users, repositories, and independent audit rows remain after expired-chat cleanup.

### 8.3 Transactions and run lifecycle

`ChatService` uses `BEGIN IMMEDIATE` for critical SQLite writes. It commits before slow model/GitHub work rather than holding a writer transaction throughout an investigation.

- **Start transaction:** verify chat/active run, allocate next message position, save original question, running run, preparing progress, audit `answer_started`.
- **Outside transaction:** prepare memory, resolve question, plan, investigate, curate.
- **Finish transaction:** recheck ownership/expiry and run state, save assistant text, set result status and finish time, audit `answer_completed`.
- **After commit:** update checkpoint references; log and continue if that write fails.
- **Raised workflow exception:** best-effort mark run failed with `workflow_failed`, audit `answer_failed`, retain user question, and propagate the safe request error. No fabricated assistant answer is saved.

A running attempt younger than 30 minutes yields 409 on another send. An older run is marked failed with `stale_run` when a new send arrives; this is not a background task cancellation/recovery system. There is no request idempotency key, so retrying a POST after a network failure can duplicate a question.

Two status axes are intentional in the schema but easy to misread:

| Field | Meaning |
|---|---|
| `agent_runs.status` | Did the application operation return and save an answer? running/completed/failed |
| `agent_runs.answer_status` | Was the investigation answered, partial, failed, unavailable, clarification-required, or out-of-scope? |

A returned `RoutedAgentAnswer(status="failed")` still produces a lifecycle-completed run. The context query currently filters lifecycle completion, so saved failed/unavailable/clarification replies can become conversational context. Prompts mark prior answers as unverified, but there is no success-only history filter.

### 8.4 SQLite connection and migrations

[db/session.py](backend/db/session.py) accepts only a persistent `sqlite+aiosqlite` URL; PostgreSQL and in-memory SQLite are rejected. One async engine is created per application lifespan. Sessions are request scoped with `expire_on_commit=False`; connections enable foreign keys and a 5,000 ms busy timeout. Application code does not explicitly enable WAL for the application database.

Application migrations are explicit Alembic operations:

`20261023_01` foundation → `20261027_01` chat summary → `20261030_01` run progress.

Startup checks connectivity with `SELECT 1`, not that migrations are current. The checkpoint saver creates its own library-managed schema separately from Alembic. Its implementation uses checkpoint/write tables and WAL; library internals should not be modified as application tables.

### 8.5 Checkpointer: continuity, not replay

[chat_memory.py](backend/chat_memory.py) builds a separate one-node LangGraph, `START → retain_recent_turns`, compiled with `AsyncSqliteSaver`. The thread ID is the chat UUID. State holds up to six `{user_message_id, assistant_message_id}` pairs, not full answers or investigation plans.

Before a subsequent question, SQL selects the latest six completed pairs and reconciles missing/stale/phantom checkpoint pointers. SQL remains authoritative if checkpoint repair fails. The current state is bounded to six pairs, but older checkpoint snapshots can accumulate until the thread is deleted.

A process-local asyncio lock serializes checkpoint read/update operations. It is not a distributed lock and does not make multiple backend processes coordinated execution workers. `JsonPlusSerializer(allowed_msgpack_modules=None)` restricts checkpoint deserialization to the configured safe built-in behavior.

### 8.6 Compaction and token budgeting

The implemented compaction trigger is **four older completed turns outside the latest four turns**, not a token-overflow trigger. Older exchanges are summarized in batches of up to eight, using user excerpts up to 700 characters and assistant excerpts up to 900 characters. The stored summary is at most 2,400 characters with a `through_position` watermark.

Summary guards reject invented numeric/SHA references and GitHub URLs. Conditional watermark writes prevent blindly overwriting a summary based on stale prior state. Full transcript rows are never replaced by the summary.

Before the threshold, unsummarized older turns can accompany the recent window. If summarization fails, the prior summary plus up to three recent older turns and the latest four turns remain usable. One implementation nuance remains: the final batch slice can include a remainder turn also returned verbatim; compaction is not guaranteed perfectly non-overlapping.

`ContextResolver` receives the repository URL, current question, summary, and recent excerpts (question up to 700 characters, answer up to 1,100 with head/tail retention). Its input target is 6,000 tokens:

1. Estimate with approximately `ceil(characters / 3)`.
2. At 75% of the limit, attempt the model adapter's token count; failure falls back to estimation.
3. Drop oldest turns while over budget; subsequent checks use estimation.
4. Fail safely if the retained payload still cannot fit the limit.

This is not exact tokenizer-enforced budgeting for the whole application. Workers and synthesis do not share this memory budget. No Gemini server-side context cache or LangGraph Store is implemented.

### 8.7 Follow-up example and repository isolation

In Chat A for repository A:

1. User: “Summarize PR #32.” The transcript stores the question and answer; the checkpoint stores their IDs.
2. User: “Who authored its commits?” The resolver can rewrite this as a standalone question about PR #32, using retained context.
3. Workers fetch fresh PR evidence; the old answer is a reference-resolution aid, not current source-of-truth evidence.

Selecting repository B starts Chat B with separate SQL context and checkpoint thread. Reopening Chat A restores A's own recent turns and summary, provided the chat has not expired. No preferences or facts automatically flow between chats, even when two chats reference the same repository.

The resolver skips model work when no context exists, and for explicit identifiers without dependent-reference words. Its validators protect known numeric/SHA references and repository URLs. Arbitrary file/branch referents are not equivalently verified, so ambiguous follow-ups can still require clarification or expose semantic limitations.

### 8.8 Expiration and coordinated cleanup

Chats expire **15 days after creation**, not 15 days after last use. Reads exclude expired chats immediately, before physical cleanup. There is no sliding retention window.

[chat_retention.py](backend/chat_retention.py) runs on startup and then hourly in local chat mode, scanning expired chats in keyset batches of 100:

1. Delete the chat's checkpoint thread.
2. Delete the still-expired application conversation and cascaded records.
3. Retain a minimal `chat_expired_deleted` audit event.

The two database operations are not atomic. If checkpoint deletion fails, the SQL row remains for retry. If SQL deletion fails after checkpoint deletion, the expired row remains discoverable for the next pass. There is no active-run exemption; a run crossing expiry can fail its final save check.

Deleting transcript rows does not delete a separate checkpoint file's records automatically; this is why explicit thread cleanup is necessary. SQLite deletion frees reusable pages but does not guarantee the OS file immediately shrinks. No VACUUM job or independent audit retention policy is implemented.

## 9. HTTP interfaces and frontend integration

### 9.1 Routes

| Method and path | Request | Response / behavior | Access |
|---|---|---|---|
| `GET /health` | None | Static `{"status":"healthy"}`; not provider/DB readiness | Ungated |
| `POST /api/v1/repositories/inspect` | `repository_url` | `RepositoryMetadata` | Ungated |
| `POST /api/v1/repositories/contents` | `repository_url`, `path` default empty | `DirectoryContents` | Ungated |
| `POST /api/v1/repositories/file` | `repository_url`, `path` | `FileContent` | Ungated |
| `POST /api/v1/agent/plan` | `repository_url`, `question` | `PlanningDecision`; no GitHub or worker calls | Ungated |
| `POST /api/v1/agent/ask` | `repository_url`, `question` | `RoutedAgentAnswer`; stateless workflow | Ungated |
| `POST /api/v1/chats` | `repository_url`, max 200 characters | 201 `ChatSummary` | Local chat gate |
| `GET /api/v1/chats` | `limit=20` (max 100), optional string cursor | Chats and `next_cursor`, newest first | Local chat gate |
| `GET /api/v1/chats/{chat_id}` | UUID path | Owned, unexpired `ChatSummary` | Local chat gate |
| `GET /api/v1/chats/{chat_id}/messages` | `limit=50` (max 100), optional position cursor | Messages oldest first and `next_cursor` | Local chat gate |
| `POST /api/v1/chats/{chat_id}/messages` | `question`, 1–4,000 characters | Saved user/assistant messages and `result` | Local chat gate |
| `GET /api/v1/chats/{chat_id}/progress` | `after_position=0` | Current running `RunProgressView` or JSON null | Local chat gate |

There are no chat rename/delete, feedback submission, cancellation, streaming, or PR-writing endpoints. FastAPI exposes its generated OpenAPI/interactive docs under the normal application defaults.

### 9.2 Principal response contracts

| Schema | Important fields |
|---|---|
| `RepositoryMetadata` | owner, name, full_name, description, default_branch, visibility, is_archived, repository_url, api_url, updated_at, size_kb |
| `DirectoryContents` | path, entries with path/name/type/size, is_truncated |
| `FileContent` | path, size_bytes, content, content_status: available/binary/too_large/not_a_file |
| `RoutedAgentAnswer` | answer, tool_calls, planning, status, optional execution report |
| `ChatSummary` | id, repository_url, nullable title, created_at, expires_at |
| `ChatMessageView` | id, position, role, content, created_at |
| `SendChatMessageResponse` | user_message, assistant_message, result |
| `RunProgressView` | run_id, status, events containing id/stage/status/task_id/agent_name/created_at |

`RoutedAgentAnswer.status` is one of `answered`, `partially_answered`, `failed`, `clarification_required`, `not_available`, `out_of_scope`. The workflow currently returns an empty top-level `tool_calls` list; do not interpret that as “no tools ran.” Findings/evidence are in the execution report. The older direct analyst answer method can return tool traces, but `/ask` uses the routed workflow.

The original user question and final answer text are saved along with lifecycle/progress metadata and a bounded memory summary, not the full returned planning/execution envelope. Consequently reopening a chat retrieves messages, not a reproducible replay of the original tool evidence.

Example request shapes (identifiers illustrative):

```json
{"repository_url":"https://github.com/example/project","question":"Summarize PR #212."}
```

Use that shape for `/agent/ask` or `/agent/plan`. In a persisted chat the repository is already fixed, so the message body is only:

```json
{"question":"Who authored its commits?"}
```

### 9.3 URL and access validation

`parse_public_github_repository_url` requires HTTPS, GitHub's exact host, and two owner/repository path segments; it rejects query/fragment/extra path components and removes an optional clone `.git` suffix. The parsed object carries normalized URL, owner, and repository. The function name does not enforce public visibility.

Chat access checks combine chat ownership and expiry; missing, expired, or another user's chat returns 404. Chat creation normalizes identity but does not make an existence-verification GitHub request. Local authentication uses a configured UUID and constant-time comparison of a shared token. It is not login/session management.

### 9.4 Frontend component and state flow

`App.tsx` owns chat selection, messages, repository input, loading/error state, and progress through React hooks. There is no router, Redux, query-cache library, or browser-local persistence.

| Component | Responsibility |
|---|---|
| `ChatSidebar` | Chat list, selection, new chat, pagination trigger |
| `WelcomePanel` | Empty-state introduction |
| `ChatComposer` | Repository link input, bounded question, submit behavior |
| `BotAvatar` | Code-native animated loading graphic |
| `ProgressTracker` | Fold real stage/task events into current statuses |
| `App` | Fetch/load/send lifecycle, optimistic user bubble, transcript rendering |
| `api/chatType.ts` | Typed client contracts, runtime shape guards, fetch/error handling |

On mount, the UI fetches 20 chats. Reopening a chat loads metadata and messages, paging through all history in batches of 100. Server pagination exists, but the selected transcript is fully loaded into browser memory and is not virtualized.

“New chat” resets local state; the server chat is created only on first send. Editing the repository on an existing chat resets the local conversation and creates another chat on the next send. While sending, switching chats/repositories and duplicate submission are disabled. A synchronous ref prevents duplicate clicks before React state rerenders.

History requests use `AbortController` and a view-version guard against stale responses overwriting a new selection. A 404 removes an expired/unavailable chat. Other history failures block sending until reloaded. Send failures retain input and warn that the question may already be saved; there is no automatic POST retry.

Assistant text is rendered with `react-markdown` + `remark-gfm`, without a raw-HTML plugin. External links use a new tab and `noopener noreferrer`. User text is ordinary React text. The UI currently renders assistant content without separately interpreting `result.status`, so a failure can appear as an ordinary assistant bubble.

### 9.5 Development proxy

[vite.config.ts](frontend/vite.config.ts) reads `backend/.env` in its Node process and injects `X-Local-Chat-Token` into proxied `/api/v1/chats` requests to `http://127.0.0.1:8000`. It binds to loopback. The token is not supplied through a `VITE_*` variable or embedded in React code.

Only chat routes are covered by this proxy configuration. The backend has no configured CORS middleware. A production static build does not recreate Vite's server proxy or shared-secret boundary; deployment needs an explicit routing/authentication design.

## 10. Progress lifecycle

Progress reports actual work, not a fixed checklist or guessed percentage. A greeting/unsupported question should reach planning/direct response without falsely displaying PR investigation. Generic preparation/context/planning stages may still appear.

```mermaid
sequenceDiagram
    participant UI as React App
    participant POST as Long-running message POST
    participant Work as Chat / graph / scheduler
    participant P as ProgressRecorder
    participant DB as SQLite progress events
    UI->>POST: Send question
    POST->>Work: Process request
    loop Actual stage starts or completes
        Work->>P: stage, status, optional task and agent
        P->>DB: Short independent transaction
        Note over P,DB: Write failure logs warning; answer continues
    end
    loop While POST is pending
        UI->>POST: Separate GET progress(after_position)
        POST->>DB: Find running run with input newer than transcript watermark
        DB-->>POST: All events for that run, or none
        POST-->>UI: Event view / null
        UI->>UI: Fold latest status per stage or task
    end
    Work-->>POST: Final answer
    POST->>DB: Mark run completed while saving answer
    POST-->>UI: Final JSON response
    UI->>UI: Stop polling; replace loader with answer
```

| Event producer | Stage / UI meaning |
|---|---|
| Chat service | preparing / “Preparing response” |
| Memory processing | context / “Checking conversation context” |
| Outer graph | planning / “Understanding request” |
| Scheduler | agent + actual task role; e.g. “Examining repository,” “Reviewing code changes,” “Investigating issues,” “Developing a plan” |
| Outer graph synthesis | finalizing / “Preparing answer” |

Events have running/completed/failed/blocked statuses. `ProgressTracker` keeps the latest event per generic stage or agent-task key. It does not show prompts, raw evidence, or private reasoning.

`after_position` is the **last saved transcript position already displayed**, not a progress-event cursor. The UI normally sends the preceding assistant message's position. The backend returns all events for the latest running run whose user-message position is greater than that watermark. Passing the pending question's own position would exclude its run. Once the run completes/fails the endpoint returns null; the message POST is authoritative for completion. Polls wait roughly 1,200 ms after each preceding poll finishes. Poll failures do not fail the answer.

There is **no response streaming**: no SSE, WebSocket, or token-by-token answer delivery. The user sees progress during one open POST, then the complete answer. No frontend send timeout or cancellation button is implemented.

## 11. Failure handling, observability, and security

### 11.1 Error, retry, and fallback paths

```mermaid
flowchart TD
    HTTP[Incoming request] --> VALID{Request/auth/chat valid?}
    VALID -->|No| HTTPERR[HTTP 4xx / configuration 503]
    VALID -->|Yes| MODEL[Planner or specialist model call]
    MODEL -->|httpx transport failure| RETRY[One retry after 0.5 seconds]
    RETRY -->|Still fails| APP[Safe AppError]
    RETRY -->|Success| RESULT[Continue with returned model result]
    MODEL -->|Other provider / invalid response| APP
    MODEL -->|Specialist tool request| GH[GitHub read]
    RESULT -->|Specialist tool request| GH
    RESULT -->|Validated plan or findings| CONT[Continue workflow]
    GH -->|Explicit-resource preflight 404| FIND[Completed correction findings]
    GH -->|Recoverable tool error| OBS[Error ToolMessage within budget]
    OBS --> MODEL
    GH -->|Investigator 429| RATE[Cancel sibling reads<br/>Task rate_limited]
    GH -->|Deterministic participant/history error| PART[Partial findings + coverage limits]
    APP -->|At planner/context request boundary| REQUEST[Mark operational run failed<br/>HTTP safe error]
    APP -->|Inside worker| FAIL[Task worker_failed]
    MODEL -->|Task timeout / read budget| FAIL2[Task timeout / tool_budget_exhausted]
    FAIL & FAIL2 & RATE --> BLOCK[Block dependents<br/>Continue independent work]
    FIND & PART & BLOCK --> SYN[Compose terminal results]
    SYN -->|Draft invalid or provider failure| FALL[Deterministic answer fallback]
    SYN -->|Valid draft| OK[Rendered answer]
    FALL & OK --> SAVE[Save final result<br/>May be partial/failed under HTTP 200]
```

The retry arrow applies to planner and shared investigator transport exceptions, not all model/provider failures. Context resolution and synthesis do not have the same retry loop. A synthesis failure normally falls back, whereas planner/context failure can abort the request.

| Failure | Current handling |
|---|---|
| Bad request/schema/URL | Validation or safe application 4xx |
| Chat disabled/misconfigured | 503; wrong/missing request token 401 |
| Unknown/expired/not-owned chat | 404 |
| Active same-chat run | 409 |
| GitHub 404 | Safe AppError; explicit resource workers convert to correction findings |
| GitHub 429 or recognized quota-related 403 | Normalized 429; shared loop stops and cancels sibling reads |
| Other GitHub non-200, transport, unreadable JSON | Safe AppError, normally 502; no automatic GitHub retry |
| Participant/history retrieval error | Often partial findings and uncertainty, including quota failures; not uniformly a failed task |
| Unexpected worker exception | Logged and mapped to `worker_failed`; no worker replay |
| Worker timeout | `timeout` after cooperative task timeout |
| Missing worker | `worker_unavailable` |
| Failed prerequisite | `blocked` / `dependency_failed` |
| Synthesis schema/provider/validation error | Deterministic findings fallback, no repair-model call |
| Progress write/poll failure | Best effort; does not invalidate answer |
| Checkpoint save after SQL commit | Warn; return persisted answer |

Final status is `partially_answered` when completed and unfinished tasks coexist. With no completed tasks it is `not_available` only when all safe errors are availability/quota/budget/dependency categories; otherwise `failed`. All tasks completed yields `answered`, even when findings themselves disclose incomplete evidence. Business completeness is therefore not fully encoded by the status field.

### 11.2 Logging and diagnosis

[logging_config.py](backend/logging_config.py) supplies structured JSON with time, level, request ID, event, and selected fields. `traced`/`step` report start/completion/failure timings. Exception logs expose error type and stack-frame locations, not arbitrary exception text. HTTP middleware correlates responses with request IDs.

Useful event families:

| Events | Diagnose |
|---|---|
| `http.request.*`, `http.response`, `application.error` | Request duration, route/status, request correlation |
| `model.configured`, `model.generate`, `model.transport_retry`, `analyst.usage` | Selected policy, model latency, transport retries, reported tokens |
| `github.request.*`, `github.response` | API duration, status, remaining quota |
| `agent.iteration`, `agent.tool_result`, `agent.read_budget_exhausted` | Tool-loop progress and exhaustion |
| `agent.read_batch.completed` | Batch count, wall time, sum of individual call durations |
| `execution.*`, worker-specific events | Task failures, blocked dependencies, worker context sizes/tier |
| `synthesis.*` | Final status, model fallback, usage |
| `chat.*`, database/checkpointer lifecycle events | Persistence, compaction, continuity, retention |

Logs intentionally exclude tokens, Authorization headers, prompts, questions, source contents, and raw provider responses. Usage logging depends on adapter-provided metadata; it is not complete cost accounting. Evaluation reports are different: they contain full questions and answers and require appropriate handling.

For a reported failure, correlate the request ID across HTTP → workflow → worker → GitHub/model → synthesis → save. A GitHub 200 followed by `get_issue` failure can mean semantic resource-type validation failed, not connectivity. The reported issue/PR mismatch is an example. Operationally accurate logs still need a user-safe error mapping to avoid generic “worker failed.”

### 11.3 Security boundaries and release blockers

Implemented controls include strict GitHub URL parsing, fixed API origin, repository-bound tools, allowed PR/SHA sets, relative-path validation, read-only tool surfaces, typed contracts, local token comparison, same-chat ownership checks, and secret-conscious logs. Environment files, SQLite data, and evaluation reports are ignored by repository rules.

Important limitations before public deployment:

1. **Authentication:** One server-configured local user/token is not multi-user authentication. Agent/repository endpoints do not use the chat gate.
2. **Repository authorization:** All reads use the server's optional `GITHUB_TOKEN`. A token may expose private repositories to any caller who can reach ungated endpoints; URL validation does not grant user authorization.
3. **Credentials:** No GitHub OAuth/App installation flow, per-user token storage, rotation/vault integration, or private-repo onboarding exists.
4. **Model data:** Selected source, issue comments, and chat context reach Gemini. No application-level data-redaction policy or at-rest database encryption is configured.
5. **Resource control:** No global per-user quota, total cost cap, distributed concurrency limiter, or API ingress rate limiter.
6. **Reliability:** No durable job queue, cancellation API, idempotent sends, or restart-resumable investigations.
7. **Retention:** Audit events have no separate retention policy; checkpoints require coordinated deletion; backups are not managed by the app.

These are documented release prerequisites, not implemented features. Do not expose the current local server directly as a public service.

## 12. Latency, cost, scalability, and quality

### 12.1 What the recent parallel-read change does

There are several independent concurrency layers: task scheduling (three workers by default), same-turn tool batches (three reads per investigator), deterministic participant streams, and bounded-history inspections (four commits). They do not share a global GitHub limiter, so total concurrency can exceed any one layer's setting.

For independent reads, sequential tool wait approximates the sum of durations; a parallel group that fits the three-read cap approximates the slowest duration plus overhead. Larger groups remain semaphore-limited and may require several waves. The recent shared-loop change overlaps reads already requested in one model response and asks models to batch independent needs. It does not inherently reduce GitHub request count, model-call count, or tokens. Dependent discovery still requires another turn.

For example, once two relevant file paths are known, both contents can be requested in one model turn and fetched together. Before those paths are discovered, reading the directory and then interpreting its results remains a dependency. Prefetching unrelated files merely to populate a batch is explicitly discouraged.

`agent.read_batch.completed` makes overlap observable through `duration_ms` and `sum_call_durations_ms`. A difference between these values shows concurrent work; it is not a complete before/after user-latency benchmark.

### 12.2 Existing measurement evidence

The local, ignored report [chat-sequence-20261030T123328933621Z.md](evals/reports/chat-sequence-20261030T123328933621Z.md) records three sequential questions against FastAPI:

| Question | Recorded duration |
|---|---:|
| Summarize PR #16418 | 33.48 s |
| Which files did it change? | 16.38 s |
| Did it add tests? Identify the files | 27.47 s |

The report records completed requests; it is not independent factual validation and has no matched baseline. It cannot establish an end-to-end speedup percentage. Report files may not exist in another clone because they are ignored. No live benchmark was rerun during this documentation work.

Earlier discussion described faster controlled tool batches and an anomalously long failed live run. Without a reproducible matched end-to-end baseline, production latency improvement and the cause of that long-run discrepancy remain **Not Verified**. Current code limits are documented separately from historical observations.

### 12.3 Cost controls and remaining pressure points

Implemented savings: lightweight planning/context roles, selectable specialist tiers, deterministic status/participant/history paths, preflight metadata reuse, bounded read loops, selective patches, compact chat context, and no unnecessary specialist model for explicit missing-resource corrections. Synthesis deliberately retains medium reasoning as the user-facing quality stage.

Remaining pressure points:

- Current file reads can contribute nearly a megabyte of text; call counts do not bound prompt tokens.
- Every investigator turn resends accumulated context through the adapter; no application-level worker-context compaction or provider cache exists.
- Dependency findings can be large, up to a 120,000-character context ceiling.
- Synthesis consumes all completed findings, even for one successful worker.
- Participant/history requests may use many API calls outside investigator budgets.
- Memory summaries and token counting can themselves add model/provider calls.
- No persisted per-run total cost or complete model-usage ledger is implemented; `agent_run_steps` is currently unused.

Exact token cost, p50/p95 latency, throughput, and provider pricing impact are **Not Verified** by this audit. Output-token ceilings should not be reported as actual consumption.

### 12.4 Scaling and quality implications

SQLite is suitable for this local design, but writes are serialized. Short transactions help; multiple users, progress writes, and frequent polls still increase contention. The process-local checkpoint lock, in-process asyncio tasks, and lack of a shared request limiter require redesign for horizontal scale. Merely changing the connection string to PostgreSQL is not supported by current validation/migrations.

Quality has multiple layers: correct intent, sufficient evidence, faithful findings, and accurate final presentation. A successful HTTP request or structurally valid plan measures only part of that chain. Current evaluation reports support human review but do not calculate a defensible factual-accuracy percentage. Absence of code execution also limits claims about behavioral fixes.

## 13. Configuration, local operation, and testing

### 13.1 Dependencies and environment

[backend/requirements.txt](backend/requirements.txt) pins direct dependencies:

| Dependency | Pinned version |
|---|---|
| FastAPI / Uvicorn / httpx | 0.142.2 / 0.54.0 / 0.28.1 |
| langchain-core / langchain-google-genai | 1.6.10 / 4.4.1 |
| LangGraph / SQLite checkpointer | 1.2.14 / 3.1.2 |
| SQLAlchemy / Alembic / aiosqlite | 2.1.6 / 1.20.1 / 0.22.1 |
| python-dotenv | 1.2.4 |

Frontend declarations include React/React DOM `^19.3.1`, react-markdown `^10.1.0`, remark-gfm `^4.0.1`, TypeScript `~6.0.3`, Vite `^8.3.5`, and ESLint `^10.13.0`; [package-lock.json](frontend/package-lock.json) records npm resolution. A Python transitive lockfile and minimum Python version are not declared. Modern asyncio APIs require a compatible Python runtime; the inspected workspace contains Python 3.14 artifacts, not a portable support guarantee.

Installed Vite/ESLint engine declarations both permit Node 24; this is an example compatible line, not an externally verified current recommendation. `test:api` also uses Node's type-stripping flag. [pyproject.toml](pyproject.toml) only configures the FastAPI entrypoint; it is not a complete dependency or deployment manifest.

### 13.2 Configuration inventory

[config.py](backend/config.py) loads **`backend/.env`**, preserving already-exported environment values. Relative database paths still resolve against process working directory. Keep commands below at repository root unless explicitly stated otherwise.

| Variable | Required / behavior |
|---|---|
| `GEMINI_API_KEY` | Required for model calls; missing configuration yields 503 when model creation is reached |
| `GITHUB_TOKEN` | Optional server token; authenticated GitHub allowance/access applies to all requests using it |
| `DATABASE_URL` | Required in chat mode; persistent SQLite async URL, e.g. `sqlite+aiosqlite:///./data/repopilot.sqlite3` |
| `CHAT_LOCAL_MODE` | Defaults false; set true to initialize chat DB/checkpointer and enable local chat access |
| `CHAT_LOCAL_USER_ID` | Valid UUID; one configured local user |
| `CHAT_LOCAL_TOKEN` | Random secret of at least 32 characters; cannot start with placeholder `replace-` |
| `LOG_LEVEL` | INFO default; export before app import for predictable logging initialization |
| `GEMINI_ROUTER_MODEL`, `GEMINI_CONTEXT_MODEL` | Fixed-policy planning/context model overrides |
| `GEMINI_EASY_MODEL`, `GEMINI_REASONING_MODEL` | Easy and shared medium/hard overrides |
| `GEMINI_REPOSITORY_MODEL`, `GEMINI_CODE_CHANGES_MODEL` | Specialist overrides, subject to tier precedence |
| `GEMINI_ISSUE_MODEL`, `GEMINI_IMPLEMENTATION_MODEL` | Specialist overrides, subject to tier precedence |
| `GEMINI_SYNTHESIS_MODEL` | Highest-priority final-answer override |
| `GEMINI_MODEL` | General fallback, not a universal override |

The root [.env.example](.env.example) is a template, not the runtime file. Its `GEMINI_MODEL=gemini-2.5-flash` sample does not override router/easy defaults. There is no separate checkpoint-path variable; it is derived from the application DB filename. There are no consumed `VITE_*` application variables.

### 13.3 Local startup on Windows / PowerShell

Reuse an existing virtual environment; create one only if absent. From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
New-Item -ItemType Directory -Force data
```

Create `backend/.env` using the root example as a template, without overwriting existing credentials. Set the variables above, particularly `CHAT_LOCAL_MODE=true`, valid local UUID/token, model credentials, and the repository-local database URL. SQLite requires no separate server process, username, or password.

Initialize/upgrade the application schema, then launch the package entrypoint:

```powershell
.\.venv\Scripts\python.exe -m alembic -c alembic.ini upgrade head
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
```

`alembic.ini` is a configuration file, not an executable. Running `backend/main.py` directly loses package context and causes the previously reported relative-import error. Do not solve that by changing package imports to ad hoc path manipulation.

In a separate terminal, from the repository root:

```powershell
Set-Location frontend
npm ci
npm run dev
```

Use the local URL Vite prints. Run frontend scripts inside `frontend`, not the root npm package. Backend API docs are at `http://127.0.0.1:8000/docs`. A healthy `/health` response does not validate GitHub/Gemini credentials or migration readiness.

The application DB is `data/repopilot.sqlite3`; its derived checkpoint DB is `data/repopilot-checkpoints.sqlite3`. Open the application file with a SQLite browser when inspecting tables. Treat both files and any WAL sidecars as persistent data; do not delete them to resolve configuration errors without an explicit data-reset decision.

### 13.4 Cleanup and operational troubleshooting

One-shot expiration cleanup, from root:

```powershell
.\.venv\Scripts\python.exe -m backend.chat_retention
```

This command physically removes expired chats and their checkpoint threads; it is not a dry-run or database-initialization command. The application also performs periodic cleanup while chat mode is active.

| Symptom | First checks |
|---|---|
| `GET /chats` returns 503 | Chat mode true, valid local UUID/token, lifespan DB initialized, correct env file |
| 401 from chat API | Proxy/header token matches backend; avoid exposing it in browser code |
| Missing tables | Run Alembic from root with the same DB URL; startup does not migrate |
| Data appears in another location | Check process cwd and relative DB URL |
| GitHub rate limit | Server token loaded, quota status in logs; changing repository does not reset account/IP quota |
| HTTP 200 but investigation failed | Inspect `result.status`, execution outcomes, and correlated worker logs |
| Issue-number request fails after GitHub 200 | Check whether that number is actually a PR; current 422 mapping is incomplete |
| Missing/slow progress | Polling is best effort and only exposes running runs; final POST controls completion |

### 13.5 Tests and evaluation

Offline backend tests, from root:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s backend/tests -v
```

Frontend checks, from `frontend`:

```powershell
npm run test:api
npm run lint
npm run build
```

| Test area | Representative assets / scope |
|---|---|
| Planning and dependencies | `test_planning.py`, `test_planning_eval.py`, `test_execution.py` |
| Worker evidence and budgets | `test_repository_worker.py`, `test_code_changes_worker.py`, `test_commit_changes_worker.py`, `test_issue_worker.py`, `test_implementation_planner.py` |
| GitHub/parallel reads | `test_pull_request_evidence.py`, `test_historical_search.py`, `test_tool_batch_concurrency.py` |
| Final response | `test_answer_workflow.py` for synthesis/format/source/participant/title behavior |
| Persistence and memory | `test_db_models.py`, `test_sqlite_migration.py`, `test_chat_service.py`, `test_chat_memory.py`, `test_chat_compaction.py`, `test_context_resolver.py` |
| Retention/progress/eval reports | `test_chat_retention.py`, `test_chat_progress.py`, `test_chat_sequence.py`, `test_long_chat_sequence.py` |
| Frontend | `frontend/tests/chatApi.test.mjs`: eight mocked-fetch API client tests, not browser-rendering end-to-end coverage |

No test suite was rerun for this documentation task. A known test-maintenance problem remains: tests in `test_agent.py`, `test_repository_worker.py`, and `test_planning.py` patch removed symbol `backend.agents.model.load_dotenv`; current code imports `load_backend_env`. Do not claim the full suite is green based on earlier targeted results.

Evaluation entry points:

- [evals/planning.py](evals/planning.py): default preview without live calls; `--live` opts into planner requests; optional limit/repeats/output. Scores plan structure, not source-level factual truth.
- [evals/live_answer.py](evals/live_answer.py): opt-in stateless answer using in-process ASGI transport; not a browser or chat-memory test.
- [evals/chat_sequence.py](evals/chat_sequence.py): sequential HTTP questions in a single chat, local server only, opt-in `--live`, optional existing chat. Saves JSON and Markdown after each answer, with request ID, duration, task outcomes, full answer, and manual factual-review fields.

The sequence evaluator marks `completed_with_failures` for failed/partial/unavailable answers or failed/blocked tasks and stops on rate limits. A 300-second HTTP timeout setting is not a universal end-to-end cancellation guarantee. The evaluator's bare dotenv loader differs from the backend's explicit file loader; initialize the backend env explicitly when running it:

```powershell
.\.venv\Scripts\python.exe -c "from backend.config import load_backend_env; load_backend_env(); from evals.chat_sequence import main; main()" --live --questions-file evals/chat_long_questions.example.json
```

This is a **live, potentially billable** test against a running backend. The long example contains 12 questions for memory/compaction review; the short example contains three. Recheck repository resources before treating sample PR numbers as durable test fixtures. Reports are human-review material, not automatic hallucination scores, and may contain private source-derived answers.

### 13.6 Deployment status

No Docker/Compose, CI workflow, production reverse proxy, or deployment manifest was found in the inspected project. `npm run build` produces static frontend assets but does not provide production auth/proxying. Local Uvicorn `--reload` and Vite are development commands.

A deployment design must explicitly address authenticated identity, repository authorization, same-origin API routing, TLS, database/backups/migrations, secret handling, limits, logging/monitoring, job lifecycle, and retention. Those are future decisions, not an implied production architecture already present in this repository.

## 14. Architecture decision records

These are retrospective ADRs grounded in the conversation and implementation. “Alternative” identifies a discussed option or an explicit comparison made here; it does not imply a historical evaluation occurred. Where rationale is inferred from code rather than stated by the user, that is labeled.

### ADR-001 — Read-only analysis and advisory implementation plans

- **Status:** Implemented; product scope changed from earlier PR-writing discussion.
- **Context:** PR creation with approval was discussed, but the later explicit direction was to provide plans without editing code or raising PRs.
- **Decision:** Expose read-only evidence tools and a high-level Implementation Planner; no write executor.
- **Rationale:** Preserves the requested boundary between understanding/planning and acting on a repository.
- **Alternative:** Earlier proposed branch/edit/PR workflow with human approval; not implemented.
- **Consequences:** Clear authorization boundary and no code-change rollback requirements, but users must implement and validate plans elsewhere.
- **Evidence:** [implementation_agent.py](backend/agents/implementation_agent.py), [tools/](backend/tools).

### ADR-002 — One execution planner, specialist roles, validated DAG

- **Status:** Implemented.
- **Context:** Users may ask across several responsibilities; forcing them to choose a single route would lose useful combined analysis.
- **Decision:** One tool-free Planning Agent emits tasks with explicit dependencies and reasoning tiers; four worker responsibilities execute them.
- **Rationale:** The user requested parallel independent work and sequential dependent work. Python validates structural feasibility before dispatch.
- **Alternative:** Single broad agent or single-route classifier; discussed earlier, not the selected workflow.
- **Consequences:** Composable responsibilities and explicit dependencies, at the cost of planning latency and possible semantic routing mistakes. Structural DAG checks do not prove a good plan.
- **Evidence:** [planning_schema.py](backend/agents/planning_schema.py), [workflow.py](backend/agents/workflow.py).

### ADR-003 — Typed, direct-prerequisite handoffs

- **Status:** Implemented; isolation rationale inferred from code and consistent with requested dependent-agent context.
- **Context:** Dependent agents need prior findings without indiscriminately copying every tool transcript.
- **Decision:** Pass frozen typed task/result contracts, deep-copy dispatched data, include only declared direct prerequisite results.
- **Rationale:** Makes dependencies auditable and limits accidental unrelated-context sharing.
- **Alternative:** A shared growing conversation containing all agents' messages; comparison here, not a documented historical prototype.
- **Consequences:** Smaller, explicit handoffs; agents must retain needed evidence/uncertainties in findings, and transitive context is not automatic.
- **Evidence:** [state.py](backend/agents/execution/state.py), [scheduler.py](backend/agents/execution/scheduler.py).

### ADR-004 — API-first retrieval with bounded historical search

- **Status:** Implemented; exhaustive/indexed history deferred.
- **Context:** Cloning large repositories solely to answer occasional commit questions was rejected in discussion because of latency and scale concerns.
- **Decision:** Read requested resources through GitHub REST; use a 50-commit/10-second default-branch patch search for explicit first-introduction questions.
- **Rationale:** Direct PR/SHA questions are the primary use case; a bounded answer must state inspected scope instead of claiming repository-wide completeness.
- **Alternative:** Clone on demand; separate indexed-history capability discussed for future demand.
- **Consequences:** Lower setup burden and explicit limits, but no universal blame/history search and no completeness guarantee beyond accessible inspected evidence.
- **Evidence:** [historical_search.py](backend/agents/execution/historical_search.py), [github/client.py](backend/github/client.py).

### ADR-005 — Deterministic identity/status facts, model interpretation where needed

- **Status:** Implemented with regex-based dispatch limits.
- **Context:** Earlier answers omitted usernames or blurred PR opener, author, and committer roles. Simple status questions should not crawl discussions unnecessarily.
- **Decision:** Preload resource metadata, aggregate requested participant roles deterministically, and use an issue status-only path. Mixed code questions still invoke a model with verified metadata and patch evidence.
- **Rationale:** Facts available directly from API fields should not be inferred from prose; models add explanation rather than identity extraction guesswork.
- **Alternative:** Let a general agent independently rediscover all metadata for every question; earlier behavior exposed correctness and cost problems.
- **Consequences:** Better attribution consistency and reduced specialist work, but intent regexes require testing and partial API coverage must remain visible. Final synthesis can still add latency.
- **Evidence:** [pr_participants.py](backend/agents/execution/pr_participants.py), [issue_worker.py](backend/agents/execution/issue_worker.py).

### ADR-006 — One intelligent final curator with deterministic rendering

- **Status:** Implemented; Curating Agent and Final Answer Agent are aliases.
- **Context:** Worker findings could be correct yet yield repetitive, incomplete, or poorly structured user answers. User explicitly prioritized the delivery stage and medium reasoning.
- **Decision:** A fixed-medium `SynthesisAgent` produces a typed draft; Python validates headings/sources/protected facts, renders Markdown, and supplies fallback output.
- **Rationale:** Separate investigation from presentation while protecting selected deterministic facts.
- **Alternative:** Concatenate worker summaries; earlier discussion/outputs showed insufficient presentation quality. A second distinct final editor is not implemented.
- **Consequences:** Additional model latency/cost buys synthesis quality; validation/fallback reduce specific failures without guaranteeing every claim. Fallback polish and failure-branch wording remain gaps.
- **Evidence:** [synthesis.py](backend/agents/execution/synthesis.py).

### ADR-007 — Bounded concurrency at tasks and independent reads

- **Status:** Implemented; end-to-end speedup not established by a controlled baseline.
- **Context:** Repeated serial model/tool waits made responses slow; dependent reads cannot safely be reordered.
- **Decision:** Rolling DAG scheduling plus bounded allowlisted same-turn reads, explicit ordering barriers, stable result ordering, and sibling cancellation.
- **Rationale:** Overlap necessary independent work without requiring extra evidence retrieval or reducing final-answer reasoning.
- **Alternative:** Fully sequential reads, or unconstrained parallel execution; compared in the optimization design.
- **Consequences:** Lower wait time for eligible batches, possible higher burst quota pressure, no guaranteed decrease in token/call count. Global concurrency remains unbounded across requests.
- **Evidence:** [tool_investigator.py](backend/agents/tool_investigator.py), [test_tool_batch_concurrency.py](backend/tests/test_tool_batch_concurrency.py).

### ADR-008 — SQL transcript as authority, checkpoints as references

- **Status:** Implemented with local SQLite; cross-chat Store deferred.
- **Context:** Users need separate repository-specific chats and reliable reopening. Checkpointer and Store were discussed as distinct concepts.
- **Decision:** Persist full transcript in application SQL; keep recent turn UUID pairs in a separate checkpoint graph; reconcile from SQL. Bind each chat to one repository.
- **Rationale:** Enables explicit audit/history relationships while preventing memory from another repository leaking into a resumed chat. User selected SQLite for local development.
- **Alternative:** NoSQL was discussed, but not implemented. A shared preference Store remains a future, deliberately opt-in scope rather than implicit memory.
- **Consequences:** Clear authority and repair path; two data stores require coordinated cleanup. This is conversation continuity, not durable agent-execution checkpointing.
- **Evidence:** [chat_service.py](backend/chat_service.py), [chat_memory.py](backend/chat_memory.py), [chat_context.py](backend/chat_context.py).

### ADR-009 — Bounded local context and separate transcript retention

- **Status:** Partially matches original intent: compaction implemented, but turn-triggered rather than token-triggered.
- **Context:** Long chats increase model context/cost; user requested compacted memory and deletion 15 days after creation, not last activity.
- **Decision:** Keep a SQL transcript, summarize older turns, bound resolver context, and expire whole chats plus checkpoint threads at creation+15 days.
- **Rationale:** Retain useful referents without sending the full transcript every time, and make retention independent of user activity.
- **Alternative:** Gemini server-side history caching was raised in discussion; it is not integrated. Message-by-message deletion and activity-based expiry were not the chosen behavior.
- **Consequences:** Storage and context are bounded in different ways; summary omissions and approximate token accounting remain risks. Audit retention is separate and currently undefined.
- **Evidence:** [chat_compaction.py](backend/chat_compaction.py), [context_resolver.py](backend/agents/context_resolver.py), [chat_retention.py](backend/chat_retention.py).

### ADR-010 — Actual-stage polling, not fabricated percentages

- **Status:** Implemented after animated loading and progress discussion.
- **Context:** Users want reassurance during slow requests, but a PR-specific checklist is misleading for unrelated questions; progress percentage has no reliable denominator.
- **Decision:** Animated bot plus persisted events from actual service/graph/scheduler actions, fetched by polling while the answer POST remains open.
- **Rationale:** Display what is truly running without revealing internal reasoning or inventing progress.
- **Alternative:** Percentage loading was discussed and dropped. SSE/WebSocket transport is an architectural alternative, not an implemented or historically committed choice.
- **Consequences:** Simple current transport and context-appropriate labels; extra database writes/polls, no token streaming, and completed progress history is not exposed by the polling route.
- **Evidence:** [chat_progress.py](backend/chat_progress.py), [ProgressTracker.tsx](frontend/src/components/ProgressTracker.tsx).

### ADR-011 — LangChain model boundary, LangGraph orchestration, centralized policy

- **Status:** Implemented.
- **Context:** The user explicitly requested LangChain instead of direct Gemini SDK integration, LangGraph for agent connections, and task-dependent reasoning tiers.
- **Decision:** Use one model factory with server-controlled model policy, LangChain messages/tools, and LangGraph state transitions.
- **Rationale:** Centralizes provider/model changes and keeps scheduling visible in code rather than hidden in a single tool loop.
- **Alternative:** Earlier direct Gemini SDK integration; replaced at application level.
- **Consequences:** Consistent contracts and policy, but adapter/provider compatibility still requires validation. Model names and thinking levels are not guaranteed valid solely because configuration accepts them.
- **Evidence:** [model.py](backend/agents/model.py), [workflow.py](backend/agents/workflow.py).

### ADR-012 — Local UI integration is not production authentication

- **Status:** Implemented local mechanism; public deployment architecture unresolved.
- **Context:** React UI needs to call the chat backend without placing the shared local secret in browser code.
- **Decision:** Loopback Vite proxy injects the configured chat token; backend resolves one local user. This rationale follows the implementation, not a claim of a finalized public-auth design.
- **Alternative:** Browser-embedded shared token is unsafe; real authenticated per-user sessions are a future requirement.
- **Consequences:** Convenient local development, but no tenant isolation/authorization for the server GitHub token and no equivalent auth boundary in a static production build.
- **Evidence:** [vite.config.ts](frontend/vite.config.ts), [local_chat_access.py](backend/local_chat_access.py).

## 15. Known gaps, documentation drift, and extension guidance

### 15.1 Code/history discrepancies and unresolved behavior

| Topic | Actual state / required caution |
|---|---|
| Issue #25 failure | Issue API returning a PR raises 422, mapped generically to worker failure. Needs explicit user-facing correction; documentation does not fix it. |
| “Did PR X fix issue Y?” | A lone issue worker can inspect linked PR metadata but not patches. Code-level verification needs code-change evidence; a planner example currently under-specifies this distinction. |
| Not-found dependencies | 404 corrections are completed findings, so dependents may still run. Execution success and evidence sufficiency are different concepts. |
| Multi-issue task | One issue per issue worker; planner must split explicit multiple-issue work where appropriate. |
| “All query types” | Intent selectors use regexes and tool availability is finite. Blame, broad branch/tag comparison, arbitrary author/time commit searches, and exhaustive history are not implemented. |
| Generic versus specialized title handling | Title-specific counts, tool restrictions, and validations remain despite earlier discussion favoring generic intent handling. |
| Final formatting | Model draft is strict; fallback can contain multiline summaries and failure branch can expose task objectives. |
| Source provenance | Some links use mutable HEAD; leading-dot relative paths can be excluded; accepted GitHub URLs do not always enforce same-repo attribution. |
| “Measured token compaction” | Turn threshold triggers compaction. Resolver token checks are partly estimated; worker prompts lack a global measured token budget. |
| Checkpoint scope | Conversation ID references only; no resumed interrupted DAG/tool execution, no cross-chat Store. |
| Analytics and feedback | Tables exist; feedback UI/API and per-agent run-step writer are absent. |
| Query/response storage | Full final transcript is stored, not all tool/model messages or full execution envelopes. |
| SQLite cleanup | Separate checkpoint cleanup required; physical file shrink and audit cleanup are not implemented. |
| API success | HTTP 200 and lifecycle-completed do not guarantee an answered question; UI does not distinguish status beyond assistant text. |
| Test health | Stale dotenv mocks exist; no full-suite green claim is supported by this audit. |
| Public product readiness | Local auth/server token/dev proxy are not a production multi-user security design. |

### 15.2 Existing documentation drift

This file does not silently rewrite older documents. Treat their useful historical notes as secondary when they conflict with current source:

- [docs/routing.md](docs/routing.md) and [docs/execution.md](docs/execution.md) contain earlier-stage statements about unimplemented specialists or repository-only execution. Four workers are now registered.
- Older workflow notes describe synthesis mainly for multi-task results; current successful single-task results generally also use synthesis.
- Some module comments refer to future execution/history even though workers and commit analysis exist. An old compiled `routing_agent` artifact is not a current source module.
- [docs/chat-persistence.md](docs/chat-persistence.md) omits newer progress elements and loosely describes env placement/failure turns. Current config uses `backend/.env`; lifecycle-completed can include failed answer status.
- [frontend/README.md](frontend/README.md) remains a Vite scaffold guide rather than an application-specific integration guide.
- Earlier test commands using `-s tests` assume a different working directory; the root command uses `-s backend/tests`.

### 15.3 Maintenance and extension checklist

To add a specialist or new evidence capability:

1. Define responsibility and evidence boundaries first. Extend an existing resource tool when appropriate; do not create a new agent solely because an endpoint exists.
2. Add normalized GitHub/tool contracts with scope validation, pagination, payload limits, truncation/coverage behavior, and safe errors.
3. If adding a role, update planner literals/prompt examples, backend model policy, worker registration, and frontend progress labels together.
4. Implement the worker using `TaskInput`/`TaskFindings`, declared dependencies, owned-client cleanup, bounded reads, and source/uncertainty preservation.
5. Add tools to the parallel allowlist only when their execution has no ordering-dependent authorization or mutable bookkeeping. Keep prerequisite-expanding calls as barriers.
6. Update synthesis heading/fact preservation rules only where the output contract needs them; avoid embedding unverified source facts in prompts.
7. Add deterministic tests for invalid references, missing/partial data, quota errors, exhausted budgets, mixed queries, dependency failure, and answer formatting.
8. Evaluate a bounded live scenario only with explicit awareness of provider cost and repository access; review evidence rather than relying on completion status.
9. Update this architecture document and migration/operational instructions when behavior changes.

For durable background execution, production identity, cross-chat preferences, or a database migration, create a new decision record before treating them as incremental configuration changes. They alter ownership, lifecycle, or security boundaries.

### 15.4 Verification scope of this document

The audit inspected runtime modules, configuration templates, frontend flow, migrations, evaluation scripts, relevant tests, existing docs, and design history. It did not inspect secret env values, run live provider calls, execute migrations, or modify application logic. Existing local report durations are labeled historical evidence, not fresh benchmarks.

Mermaid source and repository links are provided for review. Rendering in every Markdown viewer, live model availability, production throughput, complete factual accuracy, and full-suite test success are **Not Verified**. Diagrams are architectural views, not generated execution traces.

## 16. Glossary and references

| Term | Meaning in RepoPilot |
|---|---|
| Agent | Model-backed responsibility; some workers choose a deterministic path without calling that model |
| Worker | Adapter from scheduled task contract to specialist/deterministic implementation |
| DAG | Acyclic dependency plan; independent ready nodes may run concurrently |
| Evidence | Reference plus explanation of what was observed; not proof that every derived statement is correct |
| Finding | Worker summary, evidence, and uncertainties, passed to dependents/synthesis |
| Grounding | Tying an answer/plan to inspected sources and disclosing limits |
| Synthesis / curation | One final model editor plus deterministic checks and Markdown renderer |
| Preflight | First useful resource GET, reused as evidence, not a redundant existence probe |
| Checkpoint thread | Chat-UUID-scoped saved recent-turn references in this implementation |
| Store | Deliberately shared namespaced memory concept; not implemented here |
| Compaction | Summary of older conversation context; does not delete transcript rows |
| Run status | Operational lifecycle, distinct from user-facing answer status |
| Progress | Persisted actual milestones polled during an open answer request; not streamed answer text |

Architecture notation follows the [C4 system context](https://c4model.com/diagrams/system-context), [container](https://c4model.com/diagrams/container), and [component](https://c4model.com/diagrams/component) views. Organization is tailored from [arc42](https://arc42.org/overview/): goals/constraints, context, building blocks, runtime, deployment, cross-cutting concerns, decisions, quality, risks, and glossary. Those references define documentation structure; application behavior is supported by the linked repository source.
