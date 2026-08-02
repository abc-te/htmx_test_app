from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.session import UserSession


class SessionRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_active(self, session_id: str) -> UserSession | None:
        now = datetime.now(timezone.utc)
        return self.db.scalar(
            select(UserSession).where(
                UserSession.session_id == session_id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
            )
        )

    def add(self, session: UserSession) -> UserSession:
        self.db.add(session)
        self.db.flush()
        return session

