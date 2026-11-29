from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}
pool_args = {} if connect_args else {
    "pool_size": settings.db_pool_size,
    "max_overflow": settings.db_max_overflow,
    "pool_timeout": 10,
    # DBの再起動などで切れた接続を使い続けない。
    "pool_pre_ping": True,
}
engine = create_engine(settings.database_url, connect_args=connect_args, future=True, **pool_args)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False, future=True)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

