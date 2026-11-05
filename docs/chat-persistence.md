# Chat persistence schema

These are application-owned SQLAlchemy models in `backend/db/models.py`.
LangGraph checkpointer tables are separate and are **not** a replacement for
the visible chat transcript.

| Table | Purpose and important columns |
| --- | --- |
| `app_users` | Internal UUID identity and `created_at`. Authentication-provider mapping is not implemented yet. |
| `github_repositories` | Canonical GitHub `owner`, `name`, URL, and lowercased `full_name_key` (unique). Multiple chats can refer to one repository without sharing memory. |
| `chat_conversations` | Owner and repository foreign keys, optional title, `created_at`, `expires_at`. The repository does not change after creation. |
| `chat_messages` | Ordered (`conversation_id`, `position`) user questions and final assistant answers only. |
| `chat_memory_summaries` | Bounded derived context from older turns; the transcript remains authoritative. |
| `agent_runs` | One answer attempt for a user message, optional produced assistant message, lifecycle status, final answer status, timestamps, and sanitized error code. |
| `agent_run_steps` | Per-agent/model duration and token counts for performance analysis. No prompts or raw evidence. |
| `chat_feedback` | One current rating per user and assistant message, with an optional reason code. |
| `audit_events` | Minimal actor/conversation/run ID snapshots, event type, outcome, and time. No foreign keys to expiring chat rows, so events can follow a separate retention policy. |

## Integrity and lifecycle rules

- The owner must never come from a request-supplied user ID. For now, chat
  routes require an explicit local-mode flag, a server-configured user ID,
  and a shared local token. This is not production multi-user authentication.
- The chat service must normalize the GitHub repository key to lowercase and
  create `created_at` and `expires_at` from one UTC instant, exactly 15 days
  apart. Expiry is based on creation, never last activity. The database checks
  that expiry follows creation; the service enforces the exact 15-day interval.
- Chat reads/writes check owner and expiry. Cleanup runs on startup and hourly
  while local chat mode is active, or once with `python -m backend.chat_retention`.
  It deletes the checkpoint thread first, then the expired chat and its cascaded
  messages, runs, steps, feedback, and memory summary. Repository, user, and
  audit rows remain.
- Message positions are unique within a chat. One request may have multiple
  runs (retries), but an assistant answer belongs to at most one run.
- Composite foreign keys prevent a run or feedback row from attaching a
  message from another chat. Feedback ownership must match chat ownership.
  The service must also verify that run input is a `user` message and feedback
  targets an `assistant` message; the current schema does not enforce roles
  across rows.
- `audit_events` must never contain question text, answer text, secrets, or
  GitHub content. Audit retention and user-erasure behavior require an explicit
  product policy before production use.

## Local setup

1. Install `backend/requirements.txt`. Copy the variables shown in
   `.env.example` into your ignored `.env`. Set `DATABASE_URL` to a local
   `sqlite+aiosqlite:///...` file path, `CHAT_LOCAL_MODE=true`, a fixed
   `CHAT_LOCAL_USER_ID`, and a random `CHAT_LOCAL_TOKEN` of at least 32
   characters. SQLite has no username or password. Keep the live database
   file at `data/repopilot.sqlite3` inside the repository when running from
   the project root. The database is ignored by Git; do not commit `.env`.
   Generate a token with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
2. Run
   `.\.venv\Scripts\alembic.exe -c alembic.ini upgrade head` from the project
   root. SQLite creates the database file; Alembic creates the tables. The
   application does not auto-create or drop tables.
3. Start the FastAPI app with
   `.\.venv\Scripts\uvicorn.exe backend.main:app --reload`. With local chat
   mode enabled, startup checks the
   database connection. Chat requests require the `X-Local-Chat-Token` header.

## Chat API

| Request | Effect |
| --- | --- |
| `POST /api/v1/chats` with `repository_url` | Create a repository-bound chat. |
| `GET /api/v1/chats?limit=20&cursor=...` | List unexpired chats, newest first, using a keyset cursor. |
| `GET /api/v1/chats/{id}` | Reopen one chat's metadata. |
| `GET /api/v1/chats/{id}/messages?limit=50&cursor=...` | Read ordered user questions and final answers. |
| `POST /api/v1/chats/{id}/messages` with `question` | Save question, run the existing agent workflow, then save the final answer. |

The old `POST /api/v1/agent/ask` remains stateless. The new chat endpoint
persists history and records up to six completed-turn message-ID pairs in an
isolated LangGraph thread (`thread_id` = chat UUID). Before planning, it reads
up to four recent completed turns from this chat's SQL transcript, plus a
bounded older-memory summary and any un-compacted older turns. A small
context resolver turns an unambiguous follow-up such as "Which tests did it
add?" after PR #32 into "Which tests did PR #32 add?". If several references
are plausible, it asks one clarification question. The original user wording
is stored in `chat_messages`; the standalone wording is used only for this
execution. A question that fails during execution remains in history; its run is marked failed and
there is no fabricated assistant message. Only one active answer run is
allowed in each chat.
Prior answers help identify references; they are not treated as current GitHub
evidence. Workers fetch fresh evidence for the resolved question. Questions
with an explicit PR/issue/commit reference and no dependent wording skip the
extra resolver model call. Ambiguous follow-ups use a low-thinking resolver
model before the existing planner.

The current SQLite connection, request-scoped async sessions, Alembic migration,
thread-scoped checkpoint recording, follow-up context resolution, compaction,
and expiry cleanup are implemented. Assistant-answer feedback routes and UI are
also implemented; see [User feedback](user-feedback.md). Production authentication
and per-agent metrics collection are still pending.

The checkpoint storage lives in `backend/chat_checkpoints.py`. When local chat
mode is enabled, FastAPI keeps a separate `data/repopilot-checkpoints.sqlite3`
file open for the application lifespan. `backend/chat_memory.py` records only
message IDs, never raw questions, answers, prompts, or GitHub evidence. SQL
`chat_messages` remains the authoritative transcript. A failed workflow does
not add a completed turn. If a checkpoint write fails after the SQL answer is
committed, the API still returns that saved answer and logs the checkpoint
failure. Before the next question, completed SQL runs repair stale, missing,
or phantom checkpoint pointers. If repair itself fails, SQL still supplies
context and a warning is logged. LangGraph initializes its own checkpoint
tables when the checkpointer opens, outside the application's Alembic migration.

## Sequential live conversation check

With the app running and local chat mode configured, run from the project root:

```powershell
.\.venv\Scripts\python.exe -m evals.chat_sequence --live
```

The script reads `evals/chat_questions.example.json`, creates one chat for the
sample FastAPI repository, and awaits each answer before sending the next question.
Use `--questions-file path/to/questions.json` to supply a non-empty JSON array
of questions, or `--chat-id UUID` to resume a chat in the same repository.
`evals/chat_long_questions.example.json` contains twelve questions, including
a return to an earlier PR after enough turns to trigger compaction; pass it
with `--questions-file` when deliberately testing longer chats.
It prints each answer, status, duration, and request ID. The local token is
read from `.env`, never printed, and the base URL is restricted to localhost.
Each run may make billable Gemini calls and GitHub requests.
It also writes `evals/reports/chat-sequence-*.json` plus a matching Markdown
review document after every question. The report includes answers, agent routes,
durations, task errors, request IDs, and any failure; mark each answer's factual verdict and
evidence in the Markdown copy. A successful request is not an automatic correctness
grade. Reports are ignored by Git because answers may include repository content.
Use `--report-file path/to/report.json` to choose a different output path.

For longer live evaluations, set `GITHUB_TOKEN` in the ignored `.env` and restart
the API server. The backend sends it with GitHub requests; the script never sends
it directly. Without a token, GitHub's shared unauthenticated API quota can run
out during the sequence. Changing the repository does **not** reset that quota.
When GitHub reports a rate limit, the backend marks that task `rate_limited`
instead of treating the tool failure as answered findings. The sequence runner
saves the blocked step and stops before the next question; restart with a new
chat after the quota is available. A 200 response with `not_available` is not a
factually answered question.
Repository investigations retain an eight-read cap. Each tool result tells the
agent how many reads remain; an over-budget read is rejected without calling
GitHub and the agent gets one final turn to submit evidence-backed findings. If
it still cannot finish, the task reports `tool_budget_exhausted` and the answer
is `not_available`, not a fabricated answer.
