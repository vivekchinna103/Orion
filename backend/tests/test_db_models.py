import unittest
from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.db import (
    AgentRun,
    AgentRunStep,
    AppUser,
    AuditEvent,
    ChatConversation,
    ChatFeedback,
    ChatMessage,
    DatabaseBase,
    GitHubRepository,
)


class DatabaseModelTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        DatabaseBase.metadata.create_all(self.engine)

    def tearDown(self):
        self.engine.dispose()

    def _create_conversation(self, session):
        now = datetime.now(timezone.utc)
        user = AppUser()
        repository = GitHubRepository(
            owner="FastAPI", name="fastapi", full_name_key="fastapi/fastapi",
            url="https://github.com/FastAPI/fastapi",
        )
        conversation = ChatConversation(
            user=user, repository=repository, created_at=now,
            expires_at=now + timedelta(days=15),
        )
        session.add(conversation)
        session.flush()
        return user, repository, conversation

    def test_chat_deletion_cascades_operational_rows_but_not_audit_event(self):
        with Session(self.engine) as session:
            user, repository, conversation = self._create_conversation(session)
            question = ChatMessage(
                conversation=conversation, position=1, role="user", content="Summarize PR #32"
            )
            answer = ChatMessage(
                conversation=conversation, position=2, role="assistant", content="PR #32 changes..."
            )
            session.add_all([question, answer])
            session.flush()
            run = AgentRun(
                conversation=conversation, user_message_id=question.id,
                assistant_message_id=answer.id, status="completed",
            )
            run.steps.append(AgentRunStep(
                agent_name="code_changes", model_name="example-model", status="completed",
                duration_ms=42, input_tokens=50, output_tokens=20,
            ))
            feedback = ChatFeedback(
                conversation=conversation, user_id=user.id,
                assistant_message_id=answer.id, rating=1,
            )
            audit = AuditEvent(
                actor_user_id=user.id, conversation_id=conversation.id,
                event_type="chat_created", outcome="success",
            )
            session.add_all([run, feedback, audit])
            session.commit()
            conversation_id = conversation.id

            session.delete(conversation)
            session.commit()

            self.assertIsNone(session.get(ChatConversation, conversation_id))
            for model in (ChatMessage, AgentRun, AgentRunStep, ChatFeedback):
                self.assertEqual(session.scalars(select(model)).all(), [])
            self.assertEqual(len(session.scalars(select(AuditEvent)).all()), 1)
            self.assertIsNotNone(session.get(AppUser, user.id))
            self.assertIsNotNone(session.get(GitHubRepository, repository.id))

    def test_run_cannot_reference_message_from_another_chat(self):
        with Session(self.engine) as session:
            _, repository, first = self._create_conversation(session)
            now = datetime.now(timezone.utc)
            second = ChatConversation(
                user=first.user, repository=repository, created_at=now,
                expires_at=now + timedelta(days=15),
            )
            message = ChatMessage(conversation=first, position=1, role="user", content="Question")
            session.add_all([second, message])
            session.flush()
            session.add(AgentRun(
                conversation_id=second.id, user_message_id=message.id, status="running"
            ))
            with self.assertRaises(IntegrityError):
                session.commit()

    def test_feedback_owner_must_match_chat_owner(self):
        with Session(self.engine) as session:
            _, _, conversation = self._create_conversation(session)
            other_user = AppUser()
            answer = ChatMessage(
                conversation=conversation, position=1, role="assistant", content="An answer"
            )
            session.add_all([other_user, answer])
            session.flush()
            session.add(ChatFeedback(
                conversation_id=conversation.id, user_id=other_user.id,
                assistant_message_id=answer.id, rating=1,
            ))
            with self.assertRaises(IntegrityError):
                session.commit()


if __name__ == "__main__":
    unittest.main()
