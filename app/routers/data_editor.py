from typing import Any

import json

from fastapi import APIRouter, Cookie, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db
from app.dependencies import get_current_context, require_csrf
from app.services.data_editor_service import DataEditorService
from app.services.auth_service import AuthService
from app.services.data_change_events import data_change_events

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


class CreateRowRequest(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)


class UpdateRowRequest(BaseModel):
    key: dict[str, Any]
    values: dict[str, Any] = Field(default_factory=dict)
    version: int | None = None


class DeleteRowRequest(BaseModel):
    key: dict[str, Any]
    version: int | None = None


@router.get("/data-editor", response_class=HTMLResponse)
def data_editor_page(request: Request, context=Depends(get_current_context)):
    user, session = context
    return templates.TemplateResponse(
        request,
        "data_editor.html",
        {"user": user, "csrf_token": session.csrf_token},
    )


@router.get("/api/data-editor/bootstrap")
def bootstrap(context=Depends(get_current_context), db: Session = Depends(get_db)):
    user, session = context
    return {
        "user": {"id": user.id, "display_name": user.display_name, "role": user.role},
        "csrf_token": session.csrf_token,
        "tables": DataEditorService(db).list_tables(user),
    }


@router.get("/api/data-editor/events")
def data_events(session_id: str | None = Cookie(default=None)):
    with SessionLocal() as db:
        if AuthService(db).current_user(session_id) is None:
            raise HTTPException(status_code=401, detail="認証が必要です。")

    def stream():
        sequence = data_change_events.current_sequence()
        yield "retry: 3000\n\n"
        while True:
            events = data_change_events.wait_after(sequence)
            if not events:
                yield ": keep-alive\n\n"
                continue
            for event in events:
                sequence = event.sequence
                payload = json.dumps(
                    {
                        "sequence": event.sequence,
                        "table_id": event.table_id,
                        "changed_by": event.changed_by,
                    }
                )
                yield f"event: data-change\ndata: {payload}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/api/data-editor/tables/{table_id}")
def list_rows(
    table_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    keyword: str | None = None,
    active: str = Query("active", pattern="^(active|inactive|all)$"),
    filters: str | None = None,
    include_metadata: bool = True,
    include_total: bool = True,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    return DataEditorService(db).list_rows(
        table_id, page, page_size, keyword, active, context[0], filters,
        include_metadata, include_total,
    )


@router.post("/api/data-editor/tables/{table_id}/rows", dependencies=[Depends(require_csrf)])
def create_row(
    table_id: int,
    payload: CreateRowRequest,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, _ = context
    return DataEditorService(db).create(table_id, payload.values, user)


@router.put("/api/data-editor/tables/{table_id}/rows", dependencies=[Depends(require_csrf)])
def update_row(
    table_id: int,
    payload: UpdateRowRequest,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, _ = context
    return DataEditorService(db).update(table_id, payload.key, payload.values, payload.version, user)


@router.delete("/api/data-editor/tables/{table_id}/rows", dependencies=[Depends(require_csrf)])
def disable_row(
    table_id: int,
    payload: DeleteRowRequest,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, _ = context
    DataEditorService(db).disable(table_id, payload.key, payload.version, user)
    return {"ok": True}


@router.post("/api/data-editor/tables/{table_id}/rows/restore", dependencies=[Depends(require_csrf)])
def restore_row(
    table_id: int,
    payload: DeleteRowRequest,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, _ = context
    return DataEditorService(db).restore(table_id, payload.key, payload.version, user)


@router.get("/api/data-editor/tables/{table_id}/export")
def export_rows(
    table_id: int,
    keyword: str | None = None,
    active: str = Query("active", pattern="^(active|inactive|all)$"),
    filters: str | None = None,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    content = DataEditorService(db).export_csv(
        table_id, context[0], keyword, active, filters
    )
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="table-{table_id}.csv"'},
    )


@router.post("/api/data-editor/tables/{table_id}/import", dependencies=[Depends(require_csrf)])
async def import_rows(
    table_id: int,
    file: UploadFile = File(...),
    dry_run: bool = Query(True),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, _ = context
    if not (file.filename or "").lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="CSVファイルを選択してください。")
    content = await file.read()
    if len(content) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="CSVは5MB以内にしてください。")
    return DataEditorService(db).import_csv(table_id, content, user, dry_run)
