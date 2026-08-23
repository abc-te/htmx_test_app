import pytest

from app.config import Settings


def test_development_settings_allow_local_defaults():
    Settings(
        app_env="development",
        secret_key="dev-secret",
        auto_create_tables=True,
        seed_admin=True,
    ).validate()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"secret_key": "change-me-in-production"}, "SECRET_KEY"),
        ({"seed_admin": True}, "SEED_ADMIN"),
        ({"auto_create_tables": True}, "AUTO_CREATE_TABLES"),
        ({"cookie_secure": False}, "COOKIE_SECURE"),
    ],
)
def test_production_settings_reject_unsafe_values(overrides, message):
    values = {
        "app_env": "production",
        "secret_key": "a-secure-random-secret-key-with-32-characters",
        "seed_admin": False,
        "auto_create_tables": False,
        "cookie_secure": True,
    }
    values.update(overrides)

    with pytest.raises(RuntimeError, match=message):
        Settings(**values).validate()


def test_production_settings_accept_safe_values():
    Settings(
        app_env="production",
        secret_key="a-secure-random-secret-key-with-32-characters",
        seed_admin=False,
        auto_create_tables=False,
        cookie_secure=True,
    ).validate()
