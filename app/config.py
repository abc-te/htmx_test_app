import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_env: str = "development"
    database_url: str = (
        "postgresql+psycopg://master_admin:master_admin@localhost:5432/master_admin"
    )
    secret_key: str = "dev-secret"
    cookie_secure: bool = False
    auto_create_tables: bool = False
    seed_admin: bool = False
    seed_admin_password: str = "admin"
    seed_viewer_password: str = "viewer"
    session_days: int = 1
    db_pool_size: int = 10
    db_max_overflow: int = 10
    rule_recheck_hours: int = 24
    utc_offset_hours: int = 9

    def validate(self) -> None:
        if self.app_env not in {"development", "test", "production"}:
            raise RuntimeError("APP_ENVはdevelopment、test、productionのいずれかを指定してください。")
        if self.app_env != "production":
            return

        errors = []
        if self.secret_key in {"dev-secret", "change-me-in-production"} or len(self.secret_key) < 32:
            errors.append("SECRET_KEYには32文字以上の推測困難な値を設定してください。")
        if self.seed_admin:
            errors.append("SEED_ADMINはfalseにしてください。")
        if self.auto_create_tables:
            errors.append("AUTO_CREATE_TABLESはfalseにしてください。")
        if not self.cookie_secure:
            errors.append("COOKIE_SECUREはtrueにしてください。")
        if errors:
            raise RuntimeError("本番設定が安全ではありません: " + " ".join(errors))


def load_settings() -> Settings:
    return Settings(
        app_env=os.getenv("APP_ENV", "development").lower(),
        database_url=os.getenv(
            "DATABASE_URL",
            "postgresql+psycopg://master_admin:master_admin@localhost:5432/master_admin",
        ),
        secret_key=os.getenv("SECRET_KEY", "dev-secret"),
        cookie_secure=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        auto_create_tables=os.getenv("AUTO_CREATE_TABLES", "false").lower() == "true",
        seed_admin=os.getenv("SEED_ADMIN", "false").lower() == "true",
        seed_admin_password=os.getenv("SEED_ADMIN_PASSWORD", "admin"),
        seed_viewer_password=os.getenv("SEED_VIEWER_PASSWORD", "viewer"),
        session_days=int(os.getenv("SESSION_DAYS", "1")),
        db_pool_size=int(os.getenv("DB_POOL_SIZE", "10")),
        db_max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "10")),
        rule_recheck_hours=int(os.getenv("RULE_RECHECK_HOURS", "24")),
        utc_offset_hours=int(os.getenv("UTC_OFFSET_HOURS", "9")),
    )


settings = load_settings()
