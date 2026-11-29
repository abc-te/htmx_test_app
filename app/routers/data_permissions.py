import json

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.services.data_permission_service import DataPermissionService, PermissionState

router = APIRouter(prefix="/admin/permissions")
templates = Jinja2Templates(directory="app/templates")
# 列の多いテーブルでもフォームを受け取れるようにする（既定は1000項目）。
MAX_FORM_FIELDS = 50_000


def render_page(request, context, data, *, message=None, toast_type="success", status_code=200):
    user, session = context
    headers = None
    if message:
        headers = {"HX-Trigger": json.dumps({"showToast": {"message": message, "type": toast_type}})}
    return templates.TemplateResponse(
        request,
        "admin/permissions.html",
        data | {"user": user, "csrf_token": session.csrf_token},
        status_code=status_code,
        headers=headers,
    )


@router.get("")
def permissions_page(
    request: Request,
    user_id: int | None = None,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    return render_page(request, context, DataPermissionService(db).page_data(context[0], user_id))


async def permission_form(request: Request):
    return await request.form(max_fields=MAX_FORM_FIELDS)


@router.post("/{user_id}", dependencies=[Depends(require_csrf)])
def save_permissions(
    request: Request,
    user_id: int,
    context=Depends(get_current_context),
    form=Depends(permission_form),
    db: Session = Depends(get_db),
):
    submitted = {
        int(table_id): (
            PermissionState.build(
                str(form.get(f"level_{table_id}") or "none"),
                form.getlist(f"visible_{table_id}"),
                form.getlist(f"editable_{table_id}"),
            ),
            str(form.get(f"original_{table_id}") or ""),
        )
        for table_id in form.getlist("table_id")
        if str(table_id).isdigit()
    }
    service = DataPermissionService(db)
    count, errors = service.save_all(context[0], user_id, submitted)
    if errors:
        data = service.page_data(context[0], user_id, submitted, errors)
        return render_page(
            request, context, data, message="保存できませんでした。内容を確認してください。",
            toast_type="error", status_code=400,
        )
    if request.headers.get("HX-Request"):
        message = f"{count}件のテーブルの権限を保存しました。" if count else "変更はありませんでした。"
        return render_page(request, context, service.page_data(context[0], user_id), message=message)
    return RedirectResponse(f"/admin/permissions?user_id={user_id}", status_code=303)
