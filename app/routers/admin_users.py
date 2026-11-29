import json

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.services.user_service import UserService

router = APIRouter(prefix="/admin/users")
templates = Jinja2Templates(directory="app/templates")


def render_users(request, context, db, *, form=None, errors=None, message=None, toast_type="success", status_code=200):
    user, session = context
    headers = None
    if message:
        headers = {"HX-Trigger": json.dumps({"showToast": {"message": message, "type": toast_type}})}
    return templates.TemplateResponse(
        request,
        "admin/users.html",
        {
            "users": UserRepository(db).list(),
            "user": user,
            "csrf_token": session.csrf_token,
            "form": form or {},
            "errors": errors or {},
        },
        status_code=status_code,
        headers=headers,
    )


def finish(request, context, db, error: str | None, message: str):
    if error:
        return render_users(
            request, context, db, errors={"_global": error}, message=error, toast_type="error", status_code=400
        )
    if request.headers.get("HX-Request"):
        return render_users(request, context, db, message=message)
    return RedirectResponse("/admin/users", status_code=303)


def get_user(db: Session, user_id: int) -> User:
    row = UserRepository(db).get(user_id)
    if not row:
        raise HTTPException(status_code=404)
    return row


@router.get("")
def users_page(request: Request, context=Depends(get_current_context), db: Session = Depends(get_db)):
    UserService.ensure_admin(context[0])
    return render_users(request, context, db)


@router.post("", dependencies=[Depends(require_csrf)])
def create_user(
    request: Request,
    login_id: str = Form(""),
    display_name: str = Form(""),
    password: str = Form(""),
    role: str = Form(""),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    row, errors = UserService(db).create(context[0], login_id, display_name, password, role)
    if errors:
        return render_users(
            request, context, db,
            form={"login_id": login_id, "display_name": display_name, "role": role},
            errors=errors, status_code=400,
        )
    return finish(request, context, db, None, f"{row.display_name} を追加しました。")


@router.put("/{user_id}", dependencies=[Depends(require_csrf)])
def update_user(
    request: Request,
    user_id: int,
    display_name: str = Form(...),
    role: str = Form(...),
    is_active: bool = Form(False),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    UserService.ensure_admin(context[0])
    row = get_user(db, user_id)
    error = UserService(db).update(context[0], row, display_name, role, is_active)
    return finish(request, context, db, error, "ユーザーを更新しました。")


@router.post("/{user_id}/disable", dependencies=[Depends(require_csrf)])
def disable_user(
    request: Request, user_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)
):
    UserService.ensure_admin(context[0])
    row = get_user(db, user_id)
    error = UserService(db).set_active(context[0], row, False)
    return finish(request, context, db, error, f"{row.display_name} を無効にしました。")


@router.post("/{user_id}/enable", dependencies=[Depends(require_csrf)])
def enable_user(
    request: Request, user_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)
):
    UserService.ensure_admin(context[0])
    row = get_user(db, user_id)
    error = UserService(db).set_active(context[0], row, True)
    return finish(request, context, db, error, f"{row.display_name} を有効に戻しました。")
