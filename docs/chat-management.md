# Naming, pinning, and deleting chats

Hover a sidebar chat, or focus it with the keyboard, to reveal its three-dot options button. On touch screens the button is always visible. Its popover offers **Pin chat** (or **Unpin chat**), **Rename chat**, and **Delete chat**. Clicking outside or pressing Escape dismisses it.

Chats display their repository name by default. Rename opens a dialog prefilled with the current name; Save persists a trimmed name of 1–160 characters. Cancel sends no request. A failed save keeps the dialog open with the input intact and an error. Renaming does not change the chat's repository, transcript, pin state, or expiry.

The sidebar opens by default on desktop and starts closed on mobile. The header toggle and sidebar close button work at both sizes; hiding the sidebar on desktop gives the conversation the full width. Hidden sidebar controls are inert and excluded from keyboard navigation. Selecting a chat closes the mobile drawer while leaving the desktop sidebar open. Escape closes the sidebar when no dialog or popover is active.

Pinning persists in SQLite and moves the chat ahead of unpinned chats. Within each group, chats remain newest first. Pins do not change the existing 15-day expiry from creation. Chat listing cursors include the pin state; the client refreshes pagination after changing a pin.

Deleting opens the browser's confirmation dialog. Cancel sends no request and changes no chat data. Confirm calls the delete API. Only a successful response removes the sidebar entry; deleting the open chat also clears its conversation. A failed request leaves the chat visible and displays the API error.

| Endpoint | Request / response |
|---|---|
| `PATCH /api/v1/chats/{chat_id}` | JSON `{"is_pinned": true}` or `{"title": "Bug investigation"}` (or both); returns the updated `ChatSummary` |
| `DELETE /api/v1/chats/{chat_id}` | No body; success is `204 No Content` |

Both endpoints use the existing local chat token and ownership checks. Unknown, expired, or another user's chat returns 404. Deletion of a chat with a recent active answer returns 409. Abandoned runs older than the existing 30-minute stale-run threshold do not prevent deletion.

Deletion removes its checkpoint thread first, then SQL conversation records. Foreign-key cascades remove messages, runs, progress, run steps, feedback, and compacted memory. Minimal audit events remain, with no transcript copied into the deletion event. If checkpoint deletion fails, SQL data stays available for retry and the API returns 503. The two SQLite databases do not share one transaction; SQL failure after checkpoint removal can be retried. Final answer checkpoint recording rechecks the SQL conversation under the writer lock to prevent recreating a deleted thread.

Audit events include `chat_pinned`, `chat_unpinned`, `chat_renamed`, and `chat_deleted`. Repeating the same pin state or name does not add another audit event. Chat names are not copied into log or audit payloads. Empty updates, null values, unknown fields, and invalid types return 422.

Apply the additive schema migration from the repository root, then restart the backend:

```powershell
.\.venv\Scripts\python.exe -m alembic -c alembic.ini upgrade head
```

Revision `20261101_01` adds `chat_conversations.is_pinned` with a false default for existing chats and an index for listing. No transcript rows are modified by this migration.
