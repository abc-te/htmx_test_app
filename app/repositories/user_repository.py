from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.user import User


class UserRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_by_login_id(self, login_id: str) -> User | None:
        return self.db.scalar(select(User).where(User.login_id == login_id))

    def get(self, user_id: int) -> User | None:
        return self.db.get(User, user_id)

    def list(self) -> list[User]:
        return list(self.db.scalars(select(User).order_by(User.login_id)))

    def add(self, user: User) -> User:
        self.db.add(user)
        self.db.flush()
        return user


def user_names(db: Session) -> dict[int, str]:
    """IDの代わりに表示する、ユーザーの表示名。"""
    return {row.id: row.display_name for row in db.execute(select(User.id, User.display_name))}
