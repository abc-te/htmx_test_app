from typing import Any

import json
from time import monotonic

from fastapi import APIRouter, Cookie, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import SessionLocal, get_db
from app.dependencies import get_current_context, require_csrf
from app.services.data_editor_service import DataEditorService
from app.services.auth_service import AuthService
from app.services.data_change_events import data_change_events
from app.services.violation_service import ViolationService

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


class CreateRowRequest(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    # 適用が始まった版を訂正する理由（管理者）。
    reason: str = ""


class UpdateRowRequest(BaseModel):
    key: dict[str, Any]
    values: dict[str, Any] = Field(default_factory=dict)
    version: int | str | None = None
    reason: str = ""


class ValidateRow(BaseModel):
    key: dict[str, Any] | None = None
    values: dict[str, Any] = Field(default_factory=dict)


class ValidateRowsRequest(BaseModel):
    rows: list[ValidateRow] = Field(max_length=200)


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


EVENT_KEEPALIVE_SECONDS = 20
MAX_CSV_BYTES = 5 * 1024 * 1024
EVENT_RECHECK_SECONDS = 60


def watched_tables(session_id: str | None, table_id: int) -> set[int]:
    # 接続中にDB接続を占有しないよう、確認のたびにセッションを閉じる。
    with SessionLocal() as db:
        context = AuthService(db).current_user(session_id)
        if context is None:
            raise HTTPException(status_code=401, detail="認証が必要です。")
        return DataEditorService(db).related_table_ids(table_id, context[0])


@router.get("/api/data-editor/events")
async def data_events(table_id: int, session_id: str | None = Cookie(default=None)):
    table_ids = await run_in_threadpool(watched_tables, session_id, table_id)

    async def stream():
        checked_at = monotonic()
        with data_change_events.subscribe(table_ids) as subscription:
            yield "retry: 3000\n\n"
            while True:
                events = await subscription.get(EVENT_KEEPALIVE_SECONDS)
                if monotonic() - checked_at >= EVENT_RECHECK_SECONDS:
                    # ログアウトや権限の変更を、開いたままの画面にも反映する。
                    try:
                        subscription.table_ids = await run_in_threadpool(watched_tables, session_id, table_id)
                    except HTTPException:
                        yield "event: access-changed\ndata: {}\n\n"
                        return
                    checked_at = monotonic()
                if not events:
                    yield ": keep-alive\n\n"
                for item in events:
                    name = "resync" if item.get("resync") else "data-change"
                    yield f"event: {name}\ndata: {json.dumps(item)}\n\n"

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
    filters: str | None = None,
    include_metadata: bool = True,
    include_total: bool = True,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    result = DataEditorService(db).list_rows(
        table_id, page, page_size, keyword, context[0], filters,
        include_metadata, include_total,
    )
    if include_metadata:
        result["violation_count"] = ViolationService(db).open_count(context[0], table_id)
    return result


@router.post("/api/data-editor/tables/{table_id}/rows", dependencies=[Depends(require_csrf)])
def create_row(
    table_id: int,
    payload: CreateRowRequest,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, _ = context
    return DataEditorService(db).create(table_id, payload.values, user, payload.reason)


@router.put("/api/data-editor/tables/{table_id}/rows", dependencies=[Depends(require_csrf)])
def update_row(
    table_id: int,
    payload: UpdateRowRequest,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, _ = context
    return DataEditorService(db).update(table_id, payload.key, payload.values, payload.version, user, payload.reason)


@router.post("/api/data-editor/tables/{table_id}/validate", dependencies=[Depends(require_csrf)])
def validate_rows(
    table_id: int,
    payload: ValidateRowsRequest,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    items = [item.model_dump() for item in payload.rows]
    return {"rows": DataEditorService(db).validate_rows(table_id, items, context[0])}


@router.post("/api/data-editor/tables/{table_id}/impact", dependencies=[Depends(require_csrf)])
def preview_impact(
    table_id: int,
    payload: ValidateRowsRequest,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    items = [item.model_dump() for item in payload.rows]
    return {"impact": DataEditorService(db).preview_impact(table_id, items, context[0])}


@router.get("/api/data-editor/tables/{table_id}/export")
def export_rows(
    table_id: int,
    keyword: str | None = None,
    filters: str | None = None,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    content = DataEditorService(db).export_csv(
        table_id, context[0], keyword, filters
    )
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="table-{table_id}.csv"'},
    )


@router.post("/api/data-editor/tables/{table_id}/import", dependencies=[Depends(require_csrf)])
def import_rows(
    table_id: int,
    file: UploadFile = File(...),
    dry_run: bool = Query(True),
    reason: str = Form(""),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, _ = context
    if not (file.filename or "").lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="CSVファイルを選択してください。")
    # 5MBを超えるファイルを、メモリへすべて読み込まない。
    content = file.file.read(MAX_CSV_BYTES + 1)
    if len(content) > MAX_CSV_BYTES:
        raise HTTPException(status_code=413, detail="CSVは5MB以内にしてください。")
    return DataEditorService(db).import_csv(table_id, content, user, dry_run, reason)
