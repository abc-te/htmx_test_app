from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.config import settings
from app.models.session import UserSession
from app.models.user import User
from app.repositories.session_repository import SessionRepository
from app.repositories.user_repository import UserRepository
from app.services.security import token_urlsafe, verify_password

TOUCH_INTERVAL = timedelta(minutes=1)


class AuthError(Exception):
    pass


class AuthService:
    def __init__(self, db: Session):
        self.db = db
        self.users = UserRepository(db)
        self.sessions = SessionRepository(db)

    def login(self, login_id: str, password: str, user_agent: str | None, ip_address: str | None) -> UserSession:
        user = self.users.get_by_login_id(login_id)
        if not user or not user.is_active or not verify_password(password, user.password_hash):
            raise AuthError("ログインIDまたはパスワードが正しくありません。")
        session = UserSession(
            session_id=token_urlsafe(),
            csrf_token=token_urlsafe(),
            user_id=user.id,
            expires_at=datetime.now(timezone.utc) + timedelta(days=settings.session_days),
            user_agent=user_agent,
            ip_address=ip_address,
        )
        self.sessions.add(session)
        self.db.commit()
        return session

    def logout(self, session: UserSession) -> None:
        session.revoked_at = datetime.now(timezone.utc)
        self.db.commit()

    def current_user(self, session_id: str | None) -> tuple[User, UserSession] | None:
        if not session_id:
            return None
        session = self.sessions.get_active(session_id)
        if not session:
            return None
        user = self.users.get(session.user_id)
        if not user or not user.is_active:
            return None
        self._touch(session)
        return user, session

    def _touch(self, session: UserSession) -> None:
        # すべての取得で書き込むと、同じ利用者の同時リクエストが互いに待たされる。
        now = datetime.now(timezone.utc)
        last = session.last_accessed_at
        if last is not None and last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        if last is None or now - last >= TOUCH_INTERVAL:
            session.last_accessed_at = now
            self.db.commit()

