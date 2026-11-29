import json

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import form_values, get_current_context, require_csrf
from app.repositories.audit_log_repository import AuditLogRepository
from app.services.change_proposal_service import ChangeProposalService
from app.repositories.metadata_repository import ManagedTableRepository
from app.repositories.user_repository import user_names
from app.services.column_metadata_service import ColumnMetadataService
from app.services.data_permission_service import DataPermissionService
from app.services.input_rule_service import InputRuleService
from app.services.table_period_service import TablePeriodService
from app.services.table_metadata_service import TABLE_FIELDS, TableMetadataService

router = APIRouter(prefix="/tables")
templates = Jinja2Templates(directory="app/templates")


def redirect_with_toast(request: Request, url: str, toast: str):
    separator = "&" if "?" in url else "?"
    destination = f"{url}{separator}toast={toast}"
    if request.headers.get("HX-Request"):
        return Response(status_code=204, headers={"HX-Redirect": destination})
    return RedirectResponse(destination, status_code=303)


def render_table_form(request, row, user, csrf_token, errors=None, status_code=200):
    return templates.TemplateResponse(
        request,
        "tables/table_form.html",
        {"row": row, "user": user, "csrf_token": csrf_token, "errors": errors or {}, "fields": TABLE_FIELDS},
        status_code=status_code,
    )


@router.get("")
def index(
    request: Request,
    keyword: str | None = None,
    schema_name: str | None = None,
    status: str | None = None,
    active: str = "active",
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    rows = TableMetadataService(db).list(user, keyword, schema_name, status, active)
    template = "tables/table_list.html" if request.headers.get("HX-Request") else "tables/index.html"
    return templates.TemplateResponse(
        request,
        template,
        {
            "rows": rows,
            "data_table_ids": DataPermissionService(db).list_allowed_table_ids(user),
            "user": user,
            "csrf_token": session.csrf_token,
            "keyword": keyword or "",
            "schema_name": schema_name or "",
            "status": status or "",
            "active": active,
        },
    )


@router.get("/new")
def new_table(request: Request, context=Depends(get_current_context), db: Session = Depends(get_db)):
    user, session = context
    TableMetadataService(db).ensure_can_edit(user)
    stub = type("TableForm", (), {"id": "new", "version": 1, "status": "draft", "is_active": True})()
    return render_table_form(request, stub, user, session.csrf_token)


@router.post("", dependencies=[Depends(require_csrf)])
def create_table(
    request: Request,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    user, session = context
    service = TableMetadataService(db)
    row, errors = service.create(user, form)
    if errors:
        stub = type("TableForm", (), service.normalize(form) | {"id": "new", "version": 1})()
        return render_table_form(request, stub, user, session.csrf_token, errors, 400)
    return redirect_with_toast(request, f"/tables/{row.id}", "table-created")


@router.get("/export")
def export_tables(
    keyword: str | None = None,
    schema_name: str | None = None,
    status: str | None = None,
    active: str = "active",
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    content = TableMetadataService(db).export_csv(context[0], keyword, schema_name, status, active)
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="managed_tables.csv"'},
    )


@router.post("/import", dependencies=[Depends(require_csrf)])
def import_tables(
    request: Request,
    file: UploadFile = File(...),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    count, errors = TableMetadataService(db).import_csv(context[0], file.file.read())
    if errors:
        return templates.TemplateResponse(
            request, "tables/import_errors.html", {"errors": errors}, status_code=400
        )
    message = f"{count}件をインポートしました。"
    return PlainTextResponse(
        message,
        headers={"HX-Trigger": json.dumps({"showToast": {"message": message}})},
    )


@router.get("/{table_id}")
def detail(request: Request, table_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)):
    user, session = context
    service = TableMetadataService(db)
    service.ensure_can_view(user)
    table = ManagedTableRepository(db).get(table_id)
    if not table:
        raise HTTPException(status_code=404)
    columns = ColumnMetadataService(db).list(user, table_id)
    outgoing_relations, incoming_relations = service.list_relations(user, table)
    change_proposals = ChangeProposalService(db).list_by_table(user, table_id)
    data_table_ids = DataPermissionService(db).list_allowed_table_ids(user)
    rule_service = InputRuleService(db)
    input_rules = rule_service.list(user, table_id)
    audit_logs = AuditLogRepository(db).list_for_entity("managed_table", table_id)
    return templates.TemplateResponse(
        request,
        "tables/table_detail.html",
        {
            "table": table,
            "can_open_data": table.is_active and (data_table_ids is None or table.id in data_table_ids),
            "user_names": user_names(db),
            "columns": columns,
            "input_rules": input_rules,
            "rule_sentences": rule_service.sentences(table, input_rules),
            "rule_violations": rule_service.open_counts(input_rules),
            "outgoing_relations": outgoing_relations,
            "incoming_relations": incoming_relations,
            "change_proposals": change_proposals,
            "audit_logs": audit_logs,
            "period": TablePeriodService(db).get(table_id),
            "period_protected": TablePeriodService(db).protected(table_id),
            "column_labels": {column.physical_column_name: column.logical_column_name for column in columns},
            "user": user,
            "csrf_token": session.csrf_token,
        },
    )


@router.get("/{table_id}/edit")
def edit_table(request: Request, table_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)):
    user, session = context
    service = TableMetadataService(db)
    service.ensure_can_edit(user)
    row = service.get_or_404(table_id)
    if not row:
        raise HTTPException(status_code=404)
    return render_table_form(request, row, user, session.csrf_token)


@router.put("/{table_id}", dependencies=[Depends(require_csrf)])
def update_table(
    request: Request,
    table_id: int,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    user, session = context
    service = TableMetadataService(db)
    row, errors = service.update(user, table_id, form)
    if not row:
        raise HTTPException(status_code=404)
    if errors:
        # 入力内容を失わせず、送信されたversionのまま返す（再保存による上書きを防ぐ）。
        stub = type(
            "TableForm", (), service.normalize(form) | {"id": table_id, "version": form.get("version")}
        )()
        return render_table_form(request, stub, user, session.csrf_token, errors, 400)
    return redirect_with_toast(request, f"/tables/{row.id}", "table-updated")


@router.delete("/{table_id}", dependencies=[Depends(require_csrf)])
def disable_table(
    request: Request, table_id: int, version: int | None = None,
    context=Depends(get_current_context), db: Session = Depends(get_db),
):
    row = TableMetadataService(db).disable(context[0], table_id, version)
    if not row:
        raise HTTPException(status_code=404)
    return redirect_with_toast(request, "/tables", "table-disabled")
