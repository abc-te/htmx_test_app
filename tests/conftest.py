import os

os.environ["DATABASE_URL"] = "sqlite+pysqlite:////tmp/htmx_master_test.db"
os.environ["AUTO_CREATE_TABLES"] = "false"
os.environ["SEED_ADMIN"] = "false"

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import Base, SessionLocal, engine
from app.main import app
from app.models.session import UserSession
from app.models.user import User
from app.services.security import hash_password


@pytest.fixture(autouse=True)
def reset_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        db.add_all(
            [
                User(
                    login_id="admin",
                    display_name="Admin",
                    password_hash=hash_password("password"),
                    role="admin",
                    is_active=True,
                ),
                User(
                    login_id="viewer",
                    display_name="Viewer",
                    password_hash=hash_password("password"),
                    role="readonly",
                    is_active=True,
                ),
                User(
                    login_id="disabled",
                    display_name="Disabled",
                    password_hash=hash_password("password"),
                    role="readonly",
                    is_active=False,
                ),
            ]
        )
        db.commit()
    yield


@pytest.fixture
def client():
    return TestClient(app)


def login(client: TestClient, login_id: str = "admin") -> tuple[dict[str, str], str]:
    response = client.post("/login", data={"login_id": login_id, "password": "password"})
    assert response.status_code == 200
    session_id = client.cookies.get("session_id")
    with SessionLocal() as db:
        session = db.scalar(select(UserSession).where(UserSession.session_id == session_id))
        assert session is not None
        return {"X-CSRF-Token": session.csrf_token}, session_id
