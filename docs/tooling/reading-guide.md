# Start here: understanding RepoPilot

RepoPilot helps users understand a GitHub repository and propose high-level implementation plans. It reads repository files, pull requests, commits, and issues through GitHub APIs. It does not modify the repository, create pull requests, or execute its tests.

This knowledge base describes inspected source as of 30 October 2026. Use it to navigate the implementation; the source remains authoritative. Documented defaults, diagrams, and successful requests are not proof of production readiness or verified model availability.

## Choose a reading path

| Your goal | Read first |
|---|---|
| Join the project | Sections 1–3 for scope and the request lifecycle, then Section 13 for setup |
| Build backend or agent capabilities | Sections 4–7 for planning, worker contracts, evidence, and synthesis; Section 2.4 maps the files |
| Work on the frontend or API | Sections 9–10 for contracts and progress; Section 8 explains persistence |
| Diagnose a failure | Sections 11 and 13.4, then Section 15 for known gaps |
| Change the architecture | Sections 12, 14, and 15 for limits, decisions, and extension guidance |

## The mental model

Think of each question as an evidence-gathering job. Conversation memory helps identify what the user means. One Planning Agent divides the question into tasks. A deterministic scheduler runs independent tasks concurrently and releases dependent tasks when their prerequisites complete. Workers retrieve evidence and return structured findings. One Synthesis Agent turns those findings into the final response.

The four worker responsibilities are repository understanding, code-change analysis, issue investigation, and implementation planning. Workers do not call each other directly. The scheduler passes declared direct prerequisite results. Final synthesis sees all terminal task results but cannot fetch missing evidence.

## A question through the system

Suppose an earlier exchange discussed issue #42 and PR #212. The user asks: “How do they relate, and what should we change next?” These identifiers are illustrative.

1. **Restore context.** SQL supplies saved turns; checkpoints supply recent message references. The resolver can make the question explicit or ask for clarification. Old answers help resolve references, not establish current GitHub facts.
2. **Make a plan.** A suitable plan could investigate the issue and PR independently, then send both findings to the implementation planner. Validation checks the task structure, not whether the model chose sufficient evidence.
3. **Gather evidence.** The issue worker checks status and relevant discussion. The code-change worker inspects PR changes. Linked-PR metadata alone does not prove what the code fixes.
4. **Propose changes.** After prerequisites complete, the implementation worker inspects current source. Existing-file claims require a file read in that task; otherwise the plan must disclose limited grounding.
5. **Deliver the answer.** Synthesis organizes findings and limitations. Python checks selected output rules and renders Markdown, with a findings fallback if needed. SQL saves the answer; checkpoint references are updated afterward.

Progress is polled while the request runs. The final answer arrives as a complete response, not a token stream.

## Six distinctions that prevent confusion

| Term | Meaning here |
|---|---|
| Agent / worker | A model-backed responsibility / its scheduled adapter, which may take a deterministic path |
| Execution / implementation plan | A schedule of investigations / advice about changes to the user's repository |
| Finding | A summary, evidence references, and uncertainties |
| Curator / final-answer agent | Two names for one SynthesisAgent, not two successive editors |
| Checkpoint / compaction | Recent message-ID references / summary of older context; neither deletes the full transcript |
| Completed / answered | An operation finished / a question was addressed; HTTP 200 may still contain a partial or failed investigation |

The current system is a local application with shared-user authentication, SQLite persistence, and in-process execution. Public multi-user deployment requires additional architecture. Read the known gaps before treating a capability as a production guarantee.
