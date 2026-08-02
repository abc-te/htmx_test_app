import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg://master_admin:master_admin@localhost:5432/master_admin",
    )
    secret_key: str = os.getenv("SECRET_KEY", "dev-secret")
    cookie_secure: bool = os.getenv("COOKIE_SECURE", "false").lower() == "true"
    auto_create_tables: bool = os.getenv("AUTO_CREATE_TABLES", "false").lower() == "true"
    seed_admin: bool = os.getenv("SEED_ADMIN", "false").lower() == "true"
    session_days: int = int(os.getenv("SESSION_DAYS", "1"))


settings = Settings()

