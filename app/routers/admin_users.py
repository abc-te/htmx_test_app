from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.services.security import hash_password

router = APIRouter(prefix="/admin/users")
templates = Jinja2Templates(directory="app/templates")


def require_admin(user: User) -> None:
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="権限がありません。")


@router.get("")
def users_page(request: Request, context=Depends(get_current_context), db: Session = Depends(get_db)):
    user, session = context
    require_admin(user)
    return templates.TemplateResponse(
        request,
        "admin/users.html",
        {
            "users": UserRepository(db).list(),
            "user": user,
            "csrf_token": session.csrf_token,
            "errors": {},
        },
    )


@router.post("", dependencies=[Depends(require_csrf)])
def create_user(
    login_id: str = Form(...),
    display_name: str = Form(...),
    password: str = Form(...),
    role: str = Form(...),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    require_admin(context[0])
    repo = UserRepository(db)
    repo.add(
        User(
            login_id=login_id,
            display_name=display_name,
            password_hash=hash_password(password),
            role=role,
            is_active=True,
        )
    )
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)


@router.put("/{user_id}", dependencies=[Depends(require_csrf)])
def update_user(
    user_id: int,
    display_name: str = Form(...),
    role: str = Form(...),
    is_active: bool = Form(False),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    require_admin(context[0])
    user = UserRepository(db).get(user_id)
    if not user:
        raise HTTPException(status_code=404)
    user.display_name = display_name
    user.role = role
    user.is_active = is_active
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/{user_id}/disable", dependencies=[Depends(require_csrf)])
def disable_user(user_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)):
    require_admin(context[0])
    user = UserRepository(db).get(user_id)
    if not user:
        raise HTTPException(status_code=404)
    user.is_active = False
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)
