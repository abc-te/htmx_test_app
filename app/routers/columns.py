import json

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import PlainTextResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.repositories.metadata_repository import ManagedColumnRepository, ManagedTableRepository
from app.services.column_metadata_service import COLUMN_FIELDS, ColumnMetadataService

router = APIRouter(prefix="/tables/{table_id}/columns")
templates = Jinja2Templates(directory="app/templates")


def render_column_row(request, table_id, row, user, csrf_token, errors=None, edit=False, status_code=200):
    return templates.TemplateResponse(
        request,
        "columns/column_row_edit.html" if edit else "columns/column_row_display.html",
        {
            "table_id": table_id,
            "row": row,
            "user": user,
            "csrf_token": csrf_token,
            "errors": errors or {},
            "fields": COLUMN_FIELDS,
        },
        status_code=status_code,
    )


def render_sorted_column_table(
    request, table_id: int, user, csrf_token: str, db: Session, message: str
):
    table = ManagedTableRepository(db).get(table_id)
    if not table:
        raise HTTPException(status_code=404)
    rows = ColumnMetadataService(db).list(user, table_id)
    return templates.TemplateResponse(
        request,
        "columns/column_table.html",
        {"table": table, "columns": rows, "user": user, "csrf_token": csrf_token},
        headers={
            "HX-Retarget": "#column-table",
            "HX-Reswap": "outerHTML",
            "HX-Trigger": json.dumps({"showToast": {"message": message}}),
        },
    )


@router.get("")
def list_columns(
    request: Request,
    table_id: int,
    active: str = "active",
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    table = ManagedTableRepository(db).get(table_id)
    if not table:
        raise HTTPException(status_code=404)
    rows = ColumnMetadataService(db).list(user, table_id, active)
    return templates.TemplateResponse(
        request,
        "columns/column_list.html",
        {"table": table, "columns": rows, "user": user, "csrf_token": session.csrf_token},
    )


@router.get("/new")
def new_column(request: Request, table_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)):
    user, session = context
    ColumnMetadataService(db).ensure_can_edit(user)
    stub = type(
        "ColumnForm",
        (),
        {
            "id": "new",
            "version": 1,
            "is_active": True,
            "is_nullable": True,
            "is_primary_key": False,
            "is_unique": False,
            "is_foreign_key": False,
        },
    )()
    return render_column_row(request, table_id, stub, user, session.csrf_token, edit=True)


@router.post("", dependencies=[Depends(require_csrf)])
async def create_column(
    request: Request, table_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)
):
    user, session = context
    service = ColumnMetadataService(db)
    form = dict(await request.form())
    row, errors = service.create(user, table_id, form)
    if errors:
        stub = type("ColumnForm", (), service.normalize(form) | {"id": "new", "version": 1})()
        return render_column_row(request, table_id, stub, user, session.csrf_token, errors, True, 400)
    return render_sorted_column_table(
        request, table_id, user, session.csrf_token, db, "列を追加しました。"
    )


@router.get("/export")
def export_columns(table_id: int, active: str = "active", context=Depends(get_current_context), db: Session = Depends(get_db)):
    content = ColumnMetadataService(db).export_csv(context[0], table_id, active)
    return Response(content, media_type="text/csv; charset=utf-8", headers={"Content-Disposition": 'attachment; filename="managed_columns.csv"'})


@router.post("/import", dependencies=[Depends(require_csrf)])
async def import_columns(
    table_id: int,
    file: UploadFile = File(...),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    count, errors = ColumnMetadataService(db).import_csv(context[0], table_id, await file.read())
    if errors:
        return PlainTextResponse(str(errors), status_code=400)
    message = f"{count}件をインポートしました。"
    return PlainTextResponse(
        message,
        headers={"HX-Trigger": json.dumps({"showToast": {"message": message}})},
    )


@router.get("/{column_id}/edit")
def edit_column(
    request: Request,
    table_id: int,
    column_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    service = ColumnMetadataService(db)
    service.ensure_can_edit(user)
    row = ManagedColumnRepository(db).get(column_id)
    if not row or row.table_id != table_id:
        raise HTTPException(status_code=404)
    return render_column_row(request, table_id, row, user, session.csrf_token, edit=True)


@router.put("/{column_id}", dependencies=[Depends(require_csrf)])
async def update_column(
    request: Request,
    table_id: int,
    column_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    row, errors = ColumnMetadataService(db).update(user, table_id, column_id, dict(await request.form()))
    if not row:
        raise HTTPException(status_code=404)
    if errors:
        return render_column_row(request, table_id, row, user, session.csrf_token, errors, True, 400)
    return render_sorted_column_table(
        request, table_id, user, session.csrf_token, db, "列情報を更新しました。"
    )


@router.delete("/{column_id}", dependencies=[Depends(require_csrf)])
def disable_column(
    request: Request,
    table_id: int,
    column_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    row = ColumnMetadataService(db).disable(user, table_id, column_id)
    if not row:
        raise HTTPException(status_code=404)
    return render_sorted_column_table(
        request, table_id, user, session.csrf_token, db, "列を無効化しました。"
    )


@router.post("/{column_id}/cancel")
def cancel_column(
    request: Request,
    table_id: int,
    column_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    row = ManagedColumnRepository(db).get(column_id)
    if not row or row.table_id != table_id:
        raise HTTPException(status_code=404)
    return render_column_row(request, table_id, row, user, session.csrf_token)
