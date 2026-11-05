# Assistant-answer feedback

Every saved assistant answer has thumbs-up and thumbs-down buttons. Clicking a thumb saves the rating. Selecting the opposite thumb replaces it; selecting the same thumb again removes it. Both buttons are disabled while that message's request is pending. The selected state changes only after the API succeeds. On failure, the previous selection remains and an inline error lets the user retry.

Ratings return with message history, so reopening or refreshing a chat restores them. User messages and loading indicators have no rating controls.

| Endpoint | Request / response |
|---|---|
| `PUT /api/v1/chats/{chat_id}/messages/{message_id}/feedback` | JSON `{"rating": 1}` for thumbs up or `{"rating": -1}` for thumbs down; returns `assistant_message_id`, `rating`, `created_at`, `updated_at` |
| `DELETE /api/v1/chats/{chat_id}/messages/{message_id}/feedback` | Removes the current rating; returns `204 No Content`, including when already unrated |
| `GET /api/v1/chats/{chat_id}/messages` | Each message includes `feedback_rating`: `1`, `-1`, or `null` |

Both mutation endpoints use the existing local chat authentication. The chat must belong to the current user and be unexpired. The message must belong to that chat and have role `assistant`. Missing, deleted, expired, and inaccessible resources return 404; a user-message target or invalid rating returns 422. Booleans, strings, floats, zero, and additional request fields are rejected.

The existing `chat_feedback` table stores one current rating per user and assistant message. Repeated identical PUT requests keep the same row and timestamps. Changing a rating keeps `created_at` and advances `updated_at`. Short SQLite writer transactions serialize feedback updates with chat deletion and simultaneous submissions. No database migration is required.

Minimal `chat_feedback_saved` / `chat_feedback_removed` audit events and structured logs record changed actions without copying questions, answers, or credentials. Deleting or expiring a chat cascades its feedback; existing minimal audits follow their separate retention policy. Ratings are stored for review/analytics and are not injected into agent prompts or used for automatic model training.

Implementation: `backend/chat_feedback.py`, `backend/chat_api.py`, `backend/chat_schemas.py`, `backend/chat_service.py`, `frontend/src/components/MessageFeedback.tsx`, and `frontend/src/api/chatType.ts`.
