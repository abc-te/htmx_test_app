from datetime import date

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from pydantic import BaseModel

from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.services.data_editor_service import DataEditorService
from app.services.audit_log_service import AuditLogService

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


@router.get("/audit-logs", response_class=HTMLResponse)
def audit_log_page(request: Request, context=Depends(get_current_context)):
    user, session = context
    AuditLogService.ensure_can_view(user)
    return templates.TemplateResponse(
        request,
        "audit_logs.html",
        {"user": user, "csrf_token": session.csrf_token},
    )


@router.get("/api/audit-logs/bootstrap")
def bootstrap(context=Depends(get_current_context), db: Session = Depends(get_db)):
    return AuditLogService(db).bootstrap(context[0]) | {"csrf_token": context[1].csrf_token}


@router.get("/api/audit-logs")
def list_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    scope: str = "all",
    entity_type: str | None = None,
    changed_by: int | None = None,
    operation: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    keyword: str | None = None,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    return AuditLogService(db).list(
        context[0], page, page_size, scope, entity_type, changed_by, operation,
        date_from, date_to, keyword,
    )


class RevertRequest(BaseModel):
    # 適用が始まった版を訂正する理由。
    reason: str = ""


@router.post("/api/audit-logs/{audit_id}/revert", dependencies=[Depends(require_csrf)])
def revert_log(
    audit_id: int,
    payload: RevertRequest | None = None,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    return DataEditorService(db).revert_audit(audit_id, context[0], payload.reason if payload else "")
