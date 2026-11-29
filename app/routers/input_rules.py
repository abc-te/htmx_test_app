import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import form_values, get_current_context, require_csrf
from app.models.input_rule import InputRule
from app.repositories.metadata_repository import ManagedTableRepository
from app.services.input_rule_service import InputRuleService

router = APIRouter(prefix="/tables/{table_id}/input-rules")
templates = Jinja2Templates(directory="app/templates")


def get_rule(service: InputRuleService, table_id: int, rule_id: int) -> InputRule:
    row = service.get(table_id, rule_id)
    if not row:
        raise HTTPException(status_code=404)
    return row


def render_section(
    request, table_id, context, db, *, form=None, errors=None, check=None, message=None,
    toast_type="success", status_code=200,
):
    user, session = context
    table = ManagedTableRepository(db).get(table_id)
    if not table:
        raise HTTPException(status_code=404)
    service = InputRuleService(db)
    rules = service.list(user, table_id)
    headers = None
    if message:
        headers = {"HX-Trigger": json.dumps({"showToast": {"message": message, "type": toast_type}})}
    return templates.TemplateResponse(
        request,
        "input_rules/section.html",
        {
            "table": table,
            "input_rules": rules,
            "rule_sentences": service.sentences(table, rules),
            "rule_violations": service.open_counts(rules),
            "rule_form": form,
            "rule_options": service.builder_options(table) if form else None,
            "rule_errors": errors or {},
            "rule_check": check,
            "user": user,
            "csrf_token": session.csrf_token,
        },
        status_code=status_code,
        headers=headers,
    )


@router.get("")
def list_rules(
    request: Request, table_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)
):
    return render_section(request, table_id, context, db)


@router.get("/new")
def new_rule(
    request: Request, table_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)
):
    InputRuleService(db).ensure_can_edit(context[0])
    return render_section(request, table_id, context, db, form={"id": "new", "builder": {}})


@router.post("", dependencies=[Depends(require_csrf)])
def create_rule(
    request: Request,
    table_id: int,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    service = InputRuleService(db)
    _, errors = service.create(context[0], table_id, form)
    if errors:
        return render_section(
            request, table_id, context, db,
            form=service.submitted_form(form, "new"), errors=errors, status_code=400,
        )
    return render_section(request, table_id, context, db, message="入力ルールを追加しました。")


@router.get("/{rule_id}/edit")
def edit_rule(
    request: Request, table_id: int, rule_id: int,
    context=Depends(get_current_context), db: Session = Depends(get_db),
):
    service = InputRuleService(db)
    service.ensure_can_edit(context[0])
    row = get_rule(service, table_id, rule_id)
    return render_section(request, table_id, context, db, form=service.edit_form(row))


@router.put("/{rule_id}", dependencies=[Depends(require_csrf)])
def update_rule(
    request: Request, table_id: int, rule_id: int,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    service = InputRuleService(db)
    row = get_rule(service, table_id, rule_id)
    errors = service.update(context[0], row, form)
    if errors:
        return render_section(
            request, table_id, context, db,
            form=service.submitted_form(form, rule_id),
            errors=errors, status_code=400,
        )
    return render_section(request, table_id, context, db, message="入力ルールを更新しました。")


@router.post("/{rule_id}/check", dependencies=[Depends(require_csrf)])
def check_rule(
    request: Request, table_id: int, rule_id: int,
    context=Depends(get_current_context), db: Session = Depends(get_db),
):
    service = InputRuleService(db)
    row = get_rule(service, table_id, rule_id)
    return render_section(request, table_id, context, db, check=service.check(context[0], row))


@router.post("/{rule_id}/status", dependencies=[Depends(require_csrf)])
def change_rule_status(
    request: Request, table_id: int, rule_id: int,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    service = InputRuleService(db)
    row = get_rule(service, table_id, rule_id)
    check, error = service.change_status(
        context[0], row, str(form.get("status") or ""), str(form.get("version") or ""),
        form.get("confirmed") == "true",
    )
    if error:
        return render_section(
            request, table_id, context, db, message=error, toast_type="error", status_code=400
        )
    if check:
        return render_section(request, table_id, context, db, check=check)
    return render_section(request, table_id, context, db, message="入力ルールの状態を変更しました。")
