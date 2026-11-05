## Workflow detail A — Request intake and retained context

```mermaid
sequenceDiagram
    actor User
    participant UI as React App
    participant API as ChatService
    participant DB as App SQLite
    participant CP as Checkpointer
    participant Context as Memory / Resolver
    participant LLM as Gemini
    User->>UI: Submit repository-bound question
    UI->>API: POST messages; token via proxy
    API->>DB: Check owner/expiry<br/>Save user and running run
    DB-->>API: Commit initial transaction
    Note over UI,API: Progress polling spans the pending POST
    API->>DB: Load completed turns and summary
    API->>CP: Reconcile recent message IDs
    API->>Context: Prepare retained context
    opt Older turns need compaction
        Context->>LLM: Request memory summary
        LLM-->>Context: Summary or failure
        Context->>DB: Conditional summary update
    end
    opt Follow-up needs resolution
        Context->>LLM: Question and bounded history
        LLM-->>Context: Standalone / resolved / clarify
    end
    Context-->>API: Effective question or clarification
    Note over API,Context: Continue to detail B
```

## Workflow detail B — Planning and scheduling

```mermaid
sequenceDiagram
    participant API as ChatService
    participant Plan as PlanningAgent
    participant LLM as Gemini
    participant Exec as Scheduler
    participant Worker as Workers
    Note over API,Worker: Continues from detail A
    alt Context clarification
        API->>API: Build clarification; skip investigation
        Note over API: Save answer using detail D
    else Proceed
        API->>Plan: Effective question
        Plan->>LLM: Typed execution-plan request
        LLM-->>Plan: Plan / clarify / out of scope
        Plan->>Plan: Validate DAG and contracts
        alt Valid plan
            Plan-->>API: Validated tasks
            API->>Exec: Execute plan
            loop Until all tasks are terminal
                Exec->>Exec: Select ready tasks; record progress
                Exec->>Worker: Task and direct prerequisite findings
                Note over Exec,Worker: Independent tasks may overlap<br/>Worker internals: detail C
                Worker-->>Exec: Findings or safe error
                Exec->>Exec: Release ready dependents<br/>Block dependents of failures
            end
            Exec-->>API: Results in plan order
        else Clarify / out of scope
            Plan-->>API: Direct response; no workers
        end
    end
    Note over API,Worker: Continue to detail D
```

## Workflow detail C — Worker investigation

```mermaid
sequenceDiagram
    participant Exec as Scheduler
    participant Worker as Worker
    participant GitHub as GitHub REST
    participant LLM as Gemini
    Exec->>Worker: Task and prerequisite findings
    opt Preflight or deterministic path
        Worker->>GitHub: Requested resource reads
        GitHub-->>Worker: Data or safe error
    end
    opt Model investigation needed
        loop Within read and task budgets
            Worker->>LLM: Objective, evidence, tool results
            LLM-->>Worker: Read calls or submit_findings
            alt Read calls
                Worker->>GitHub: Bounded independent read batches
                GitHub-->>Worker: Evidence / coverage / safe error
            else submit_findings
                Worker->>Worker: Validate schema and evidence
                Note over Worker,LLM: Valid findings end loop<br/>Missing evidence returns correction
            end
        end
    end
    Worker-->>Exec: Findings or safe task error
    Note over Exec,Worker: Return to scheduling in detail B
```

## Workflow detail D — Final response, progress, and persistence

```mermaid
sequenceDiagram
    participant UI as React App
    participant API as ChatService
    participant Final as SynthesisAgent
    participant LLM as Gemini
    participant DB as App SQLite
    participant CP as Checkpointer
    par Request processing
        alt Execution report available
            API->>Final: Question, plan, terminal results
            alt Findings need curation
                Final->>LLM: Sources, findings, required headings
                LLM-->>Final: Draft or error
                Final->>Final: Validate/render; fallback if invalid
            else No findings / sole not-found
                Final->>Final: Deterministic response
            end
            Final-->>API: Outcome wrapped by workflow
        else Direct clarification / out-of-scope
            API->>API: Use direct response
        end
    and Throughout the pending POST
        loop About 1.2s after each poll
            UI->>API: GET progress after displayed position
            API->>DB: Running run and events
            DB-->>API: Events or none
            API-->>UI: Progress / null
        end
    end
    API->>DB: Save answer, run outcome, audit
    DB-->>API: Commit
    API->>CP: Append message-ID pair
    Note over API,CP: Checkpoint failure cannot undo SQL answer
    API-->>UI: Saved messages + result
    UI->>UI: Render answer; stop polling
```
