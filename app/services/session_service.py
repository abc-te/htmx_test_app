from app.models.session import UserSession


def verify_csrf(session: UserSession, token: str | None) -> None:
    if not token or token != session.csrf_token:
        raise PermissionError("CSRFトークンが不正です。")

