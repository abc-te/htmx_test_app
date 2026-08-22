from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.services.data_permission_service import DataPermissionService

router = APIRouter(prefix="/admin/permissions")
templates = Jinja2Templates(directory="app/templates")


@router.get("")
def permissions_page(
    request: Request,
    user_id: int | None = None,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    data = DataPermissionService(db).page_data(user, user_id)
    return templates.TemplateResponse(
        request,
        "admin/permissions.html",
        data | {"user": user, "csrf_token": session.csrf_token},
    )


@router.post("/{user_id}/{table_id}", dependencies=[Depends(require_csrf)])
def save_permission(
    user_id: int,
    table_id: int,
    can_view: bool = Form(False),
    can_edit: bool = Form(False),
    visible_columns: list[str] = Form(default=[]),
    editable_columns: list[str] = Form(default=[]),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    DataPermissionService(db).save(
        context[0], user_id, table_id, can_view, can_edit, visible_columns, editable_columns
    )
    return RedirectResponse(f"/admin/permissions?user_id={user_id}", status_code=303)
