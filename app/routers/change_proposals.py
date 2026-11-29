import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import form_values, get_current_context, require_csrf
from app.repositories.metadata_repository import ManagedTableRepository
from app.repositories.user_repository import user_names
from app.services.change_proposal_service import FIELD_LABELS, ChangeProposalService
from app.services.column_metadata_service import COLUMN_FIELDS
from app.services.table_metadata_service import TABLE_FIELDS

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


def render_form(request, table, proposal, proposal_json, user, csrf_token, base, errors=None, status_code=200):
    try:
        proposal_data = json.loads(proposal_json)
    except (TypeError, json.JSONDecodeError):
        proposal_data = {}
    # 正しくない形のデータが送られても、エラーを付けてフォームを表示できるようにする。
    table_data = proposal_data.get("table") if isinstance(proposal_data, dict) else None
    column_data = proposal_data.get("columns") if isinstance(proposal_data, dict) else None
    proposal_data = {
        "table": table_data if isinstance(table_data, dict) else {},
        "columns": [item for item in column_data if isinstance(item, dict)] if isinstance(column_data, list) else [],
    }
    return templates.TemplateResponse(
        request,
        "change_proposals/form.html",
        {
            "table": table,
            "proposal": proposal,
            "proposal_json": proposal_json,
            "proposal_data": proposal_data,
            "base": base,
            "table_fields": TABLE_FIELDS,
            "column_fields": COLUMN_FIELDS,
            "user": user,
            "csrf_token": csrf_token,
            "errors": errors or {},
        },
        status_code=status_code,
    )


def submitted_base(form: dict) -> dict | None:
    """送信された比較元を保つ。最新の定義に置き換えると、その間の変更が削除案などになってしまう。"""
    if not form.get("base_json"):
        return None
    return {"base_json": form["base_json"], "base_token": form.get("base_token") or ""}


@router.get("/tables/{table_id}/change-proposals/new")
def new_proposal(
    request: Request,
    table_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    service = ChangeProposalService(db)
    service.ensure_can_edit(user)
    table = ManagedTableRepository(db).get(table_id)
    if not table:
        raise HTTPException(status_code=404)
    stub = type(
        "ProposalForm",
        (),
        {"id": "new", "title": f"{table.logical_table_name} 変更案", "description": "", "status": "draft", "version": 1},
    )()
    return render_form(
        request, table, stub, service.snapshot_json(table_id), user, session.csrf_token, service.base_fields(table_id)
    )


@router.post("/tables/{table_id}/change-proposals", dependencies=[Depends(require_csrf)])
def create_proposal(
    request: Request,
    table_id: int,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    user, session = context
    service = ChangeProposalService(db)
    row, errors = service.create(user, table_id, form)
    if errors:
        table = ManagedTableRepository(db).get(table_id)
        stub = type(
            "ProposalForm",
            (),
            {
                "id": "new",
                "title": form.get("title") or "",
                "description": form.get("description") or "",
                "status": "draft",
                "version": 1,
            },
        )()
        return render_form(
            request,
            table,
            stub,
            form.get("proposal_json") or service.snapshot_json(table_id),
            user,
            session.csrf_token,
            submitted_base(form),
            errors,
            400,
        )
    return RedirectResponse(f"/change-proposals/{row.id}", status_code=303)


@router.get("/change-proposals/{proposal_id}")
def proposal_detail(
    request: Request,
    proposal_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    service = ChangeProposalService(db)
    proposal = service.get_or_404(user, proposal_id)
    if not proposal:
        raise HTTPException(status_code=404)
    table = ManagedTableRepository(db).get(proposal.table_id)
    return templates.TemplateResponse(
        request,
        "change_proposals/detail.html",
        {
            "proposal": proposal,
            "table": table,
            **service.detail(proposal),
            "user": user,
            "csrf_token": session.csrf_token,
            "application_errors": {},
            "status_options": service.allowed_statuses(proposal.status),
            "user_names": user_names(db),
            "field_labels": FIELD_LABELS,
        },
    )


@router.get("/change-proposals/{proposal_id}/edit")
def edit_proposal(
    request: Request,
    proposal_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    service = ChangeProposalService(db)
    service.ensure_can_edit(user)
    proposal = service.get_or_404(user, proposal_id)
    if not proposal:
        raise HTTPException(status_code=404)
    if proposal.status != "draft":
        raise HTTPException(status_code=409, detail="「作成中」の変更案だけ編集できます。")
    table = ManagedTableRepository(db).get(proposal.table_id)
    return render_form(
        request,
        table,
        proposal,
        service.proposal_json_for_template(proposal, proposal.table_id),
        user,
        session.csrf_token,
        None if service.stored_base(proposal) else service.base_fields(proposal.table_id),
    )


@router.put("/change-proposals/{proposal_id}", dependencies=[Depends(require_csrf)])
def update_proposal(
    request: Request,
    proposal_id: int,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    user, session = context
    service = ChangeProposalService(db)
    row, errors = service.update(user, proposal_id, form)
    if not row:
        raise HTTPException(status_code=404)
    if errors:
        table = ManagedTableRepository(db).get(row.table_id)
        # 送信されたversionを保つ。最新のversionを返すと、再保存で他の利用者の変更を上書きできてしまう。
        stub = type(
            "ProposalForm",
            (),
            {
                "id": row.id,
                "title": form.get("title") or "",
                "description": form.get("description") or "",
                "status": row.status,
                "version": form.get("version") or 0,
            },
        )()
        return render_form(
            request,
            table,
            stub,
            form.get("proposal_json") or service.proposal_json_for_template(row, row.table_id),
            user,
            session.csrf_token,
            submitted_base(form),
            errors,
            400,
        )
    if request.headers.get("HX-Request"):
        return Response(status_code=204, headers={"HX-Redirect": f"/change-proposals/{row.id}"})
    return RedirectResponse(f"/change-proposals/{row.id}", status_code=303)


@router.post("/change-proposals/{proposal_id}/status", dependencies=[Depends(require_csrf)])
def update_status(
    request: Request,
    proposal_id: int,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    row, error = ChangeProposalService(db).change_status(
        context[0], proposal_id, str(form.get("status") or ""), str(form.get("version") or "")
    )
    if not row:
        raise HTTPException(status_code=404)
    if error:
        raise HTTPException(status_code=409, detail=error)
    return RedirectResponse(f"/change-proposals/{row.id}", status_code=303)


@router.post("/change-proposals/{proposal_id}/rebase", dependencies=[Depends(require_csrf)])
def rebase_proposal(
    request: Request,
    proposal_id: int,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    row, error = ChangeProposalService(db).rebase(context[0], proposal_id, str(form.get("version") or ""))
    if not row:
        raise HTTPException(status_code=404)
    if error:
        raise HTTPException(status_code=409, detail=error)
    return RedirectResponse(f"/change-proposals/{row.id}", status_code=303)


@router.post("/change-proposals/{proposal_id}/applications", dependencies=[Depends(require_csrf)])
def record_application(
    request: Request,
    proposal_id: int,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    user, session = context
    service = ChangeProposalService(db)
    row, errors = service.record_application(user, proposal_id, form)
    if not row:
        raise HTTPException(status_code=404)
    if errors:
        table = ManagedTableRepository(db).get(row.table_id)
        return templates.TemplateResponse(
            request,
            "change_proposals/detail.html",
            {
                "proposal": row,
                "table": table,
                **service.detail(row),
                "user": user,
                "csrf_token": session.csrf_token,
                "application_errors": errors,
                "status_options": service.allowed_statuses(row.status),
                "user_names": user_names(db),
                "field_labels": FIELD_LABELS,
            },
            status_code=400,
        )
    return RedirectResponse(f"/change-proposals/{row.id}", status_code=303)
