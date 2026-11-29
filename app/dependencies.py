from typing import Annotated, Any

from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.session import UserSession
from app.models.user import User
from app.services.auth_service import AuthService
from app.services.session_service import verify_csrf


def get_current_context(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    session_id: Annotated[str | None, Cookie()] = None,
) -> tuple[User, UserSession]:
    context = AuthService(db).current_user(session_id)
    if not context:
        if request.method == "GET" or "text/html" in request.headers.get("accept", ""):
            raise HTTPException(status_code=status.HTTP_303_SEE_OTHER, headers={"Location": "/login"})
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    return context


def get_current_user(context: Annotated[tuple[User, UserSession], Depends(get_current_context)]) -> User:
    return context[0]


async def require_csrf(
    request: Request,
    context: Annotated[tuple[User, UserSession], Depends(get_current_context)],
    csrf_header: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> None:
    token = csrf_header
    if not token:
        form = await request.form()
        token = form.get("csrf_token")
    verify_csrf(context[1], token)


async def form_values(request: Request) -> dict[str, Any]:
    """フォームの値。DBを使うルートを同期関数（def）にするため、読み取りだけを先に済ませる。

    async def のルートでDBの行ロックを待つと、イベントループが止まり、ロックを持つ側も進めなくなる。
    """
    return dict(await request.form())


def redirect_to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
