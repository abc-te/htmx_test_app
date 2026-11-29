import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.models.input_rule import InputRule
from app.services.input_rule_service import InputRuleService
from app.services.violation_service import ViolationService

router = APIRouter(prefix="/violations")
templates = Jinja2Templates(directory="app/templates")


def render(request, context, db, *, table_id=None, rule_id=None, state="open", page=1, message=None):
    user, session = context
    headers = None
    if message:
        headers = {"HX-Trigger": json.dumps({"showToast": {"message": message}})}
    data = ViolationService(db).page(user, table_id, rule_id, state, page)
    return templates.TemplateResponse(
        request, "violations.html", data | {"user": user, "csrf_token": session.csrf_token}, headers=headers
    )


@router.get("")
def violations_page(
    request: Request,
    table_id: int | None = None,
    rule_id: int | None = None,
    state: str = "open",
    page: int = Query(1, ge=1),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    return render(request, context, db, table_id=table_id, rule_id=rule_id, state=state, page=page)


@router.post("/recheck/{rule_id}", dependencies=[Depends(require_csrf)])
def recheck_rule(
    request: Request, rule_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)
):
    service = InputRuleService(db)
    service.ensure_can_edit(context[0])
    rule = db.get(InputRule, rule_id)
    if rule is None or rule.status != "active":
        raise HTTPException(status_code=404)
    result = service.run_check(rule, "recheck")
    db.commit()
    if request.headers.get("HX-Request"):
        message = f"{result.checked}行を検査しました。違反は{result.violations}件です。"
        return render(request, context, db, message=message)
    return RedirectResponse("/violations", status_code=303)
