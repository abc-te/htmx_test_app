import pytest
from sqlalchemy import select

from app.create_admin import create_admin
from app.database import SessionLocal
from app.models.user import User
from app.services.security import verify_password


def test_create_admin_creates_active_admin():
    created = create_admin("initial-admin", "初期管理者", "secure-password-123")

    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.id == created.id))
        assert user is not None
        assert user.role == "admin"
        assert user.is_active is True
        assert verify_password("secure-password-123", user.password_hash)


def test_create_admin_rejects_short_password():
    with pytest.raises(ValueError, match="12文字以上"):
        create_admin("short-password", "初期管理者", "short")
