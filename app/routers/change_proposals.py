import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.repositories.metadata_repository import ManagedTableRepository
from app.repositories.user_repository import user_names
from app.services.change_proposal_service import ChangeProposalService
from app.services.column_metadata_service import COLUMN_FIELDS
from app.services.table_metadata_service import TABLE_FIELDS

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")
FIELD_LABELS = {field.name: field.label for field in (*TABLE_FIELDS, *COLUMN_FIELDS)}


def render_form(request, table, proposal, proposal_json, user, csrf_token, errors=None, status_code=200):
    try:
        proposal_data = json.loads(proposal_json)
    except (TypeError, json.JSONDecodeError):
        proposal_data = {"table": {}, "columns": []}
    return templates.TemplateResponse(
        request,
        "change_proposals/form.html",
        {
            "table": table,
            "proposal": proposal,
            "proposal_json": proposal_json,
            "proposal_data": proposal_data,
            "table_fields": TABLE_FIELDS,
            "column_fields": COLUMN_FIELDS,
            "user": user,
            "csrf_token": csrf_token,
            "errors": errors or {},
        },
        status_code=status_code,
    )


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
    return render_form(request, table, stub, service.snapshot_json(table_id), user, session.csrf_token)


@router.post("/tables/{table_id}/change-proposals", dependencies=[Depends(require_csrf)])
async def create_proposal(
    request: Request,
    table_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    service = ChangeProposalService(db)
    form = dict(await request.form())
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
            "diff": service.compare(proposal),
            "ddl_preview": service.ddl_preview(proposal),
            "alembic_template": service.alembic_template(proposal),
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
    )


@router.put("/change-proposals/{proposal_id}", dependencies=[Depends(require_csrf)])
async def update_proposal(
    request: Request,
    proposal_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    service = ChangeProposalService(db)
    form = dict(await request.form())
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
            errors,
            400,
        )
    if request.headers.get("HX-Request"):
        return Response(status_code=204, headers={"HX-Redirect": f"/change-proposals/{row.id}"})
    return RedirectResponse(f"/change-proposals/{row.id}", status_code=303)


@router.post("/change-proposals/{proposal_id}/status", dependencies=[Depends(require_csrf)])
async def update_status(
    request: Request,
    proposal_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    form = dict(await request.form())
    row, error = ChangeProposalService(db).change_status(
        context[0], proposal_id, str(form.get("status") or ""), str(form.get("version") or "")
    )
    if not row:
        raise HTTPException(status_code=404)
    if error:
        raise HTTPException(status_code=409, detail=error)
    return RedirectResponse(f"/change-proposals/{row.id}", status_code=303)


@router.post("/change-proposals/{proposal_id}/applications", dependencies=[Depends(require_csrf)])
async def record_application(
    request: Request,
    proposal_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    service = ChangeProposalService(db)
    row, errors = service.record_application(user, proposal_id, dict(await request.form()))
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
                "diff": service.compare(row),
                "ddl_preview": service.ddl_preview(row),
                "alembic_template": service.alembic_template(row),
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
