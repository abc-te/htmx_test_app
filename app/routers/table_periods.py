from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.services.table_period_service import COLUMN_NAMES, PERIOD_FIELDS, TablePeriodService

router = APIRouter(prefix="/tables/{table_id}/period")
templates = Jinja2Templates(directory="app/templates")


async def period_form(request: Request):
    """同じ名前の欄が複数あるため、辞書にせずに受け取る。"""
    return await request.form()


def render(request, context, service, table_id, values, saved, errors=None, status_code=200):
    user, session = context
    managed = service.table(table_id)
    return templates.TemplateResponse(
        request,
        "tables/period_form.html",
        {
            "user": user, "csrf_token": session.csrf_token, "table": managed, "values": values, "saved": saved,
            "errors": errors or {}, "options": service.options(managed),
            "labels": {field.name: field.label for field in PERIOD_FIELDS},
        },
        status_code=status_code,
    )


@router.get("")
def period_page(
    request: Request, table_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)
):
    service = TablePeriodService(db)
    service.ensure_can_edit(context[0])
    row = service.get(table_id)
    # 新しく設定するときは、初めから守る。
    values = {"protected": True}
    if row:
        values = {name: getattr(row, name) for name in COLUMN_NAMES}
        values |= {"version": row.version, "protected": service.protected(table_id)}
    return render(request, context, service, table_id, values, row is not None)


@router.post("", dependencies=[Depends(require_csrf)])
def save_period(
    request: Request, table_id: int, context=Depends(get_current_context),
    form=Depends(period_form), db: Session = Depends(get_db),
):
    service = TablePeriodService(db)
    _, errors = service.save(context[0], table_id, dict(form), form.getlist("key_columns"))
    if errors:
        # 送信されたversionのまま返す（再保存による上書きを防ぐ）。
        values = dict(form) | {"key_columns": form.getlist("key_columns")}
        return render(request, context, service, table_id, values, bool(form.get("version")), errors, 400)
    return RedirectResponse(f"/tables/{table_id}", status_code=303)


@router.post("/delete", dependencies=[Depends(require_csrf)])
def delete_period(
    request: Request, table_id: int, context=Depends(get_current_context),
    form=Depends(period_form), db: Session = Depends(get_db),
):
    service = TablePeriodService(db)
    error = service.delete(context[0], table_id, str(form.get("version") or ""))
    if error:
        raise HTTPException(status_code=409, detail=error)
    return RedirectResponse(f"/tables/{table_id}", status_code=303)
