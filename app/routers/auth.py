from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.services.auth_service import AuthError, AuthService

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


@router.get("/login")
def login_page(request: Request):
    return templates.TemplateResponse(request, "login.html", {"error": None})


@router.post("/login")
def login(
    request: Request,
    login_id: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    try:
        session = AuthService(db).login(
            login_id,
            password,
            request.headers.get("user-agent"),
            request.client.host if request.client else None,
        )
    except AuthError as exc:
        return templates.TemplateResponse(
            request, "login.html", {"error": str(exc)}, status_code=400
        )
    response = RedirectResponse("/data-editor", status_code=status.HTTP_303_SEE_OTHER)
    response.set_cookie(
        "session_id",
        session.session_id,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )
    return response


@router.post("/logout", dependencies=[Depends(require_csrf)])
def logout(context=Depends(get_current_context), db: Session = Depends(get_db)):
    AuthService(db).logout(context[1])
    response = RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie("session_id", path="/")
    return response
