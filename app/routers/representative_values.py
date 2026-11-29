import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import form_values, get_current_context, require_csrf
from app.repositories.metadata_repository import ManagedColumnRepository, RepresentativeValueRepository
from app.services.representative_value_service import VALUE_FIELDS, RepresentativeValueService

router = APIRouter(prefix="/columns/{column_id}/representative-values")
templates = Jinja2Templates(directory="app/templates")


def render_value_row(
    request,
    column_id,
    row,
    user,
    csrf_token,
    errors=None,
    edit=False,
    status_code=200,
    message=None,
):
    headers = None
    if message:
        headers = {"HX-Trigger": json.dumps({"showToast": {"message": message}})}
    return templates.TemplateResponse(
        request,
        "representative_values/value_row_edit.html" if edit else "representative_values/value_row_display.html",
        {
            "column_id": column_id,
            "row": row,
            "user": user,
            "csrf_token": csrf_token,
            "errors": errors or {},
            "fields": VALUE_FIELDS,
        },
        status_code=status_code,
        headers=headers,
    )


@router.get("")
def list_values(
    request: Request,
    column_id: int,
    active: str = "active",
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    column = ManagedColumnRepository(db).get(column_id)
    if not column:
        raise HTTPException(status_code=404)
    rows = RepresentativeValueService(db).list(user, column_id, active)
    return templates.TemplateResponse(
        request,
        "representative_values/value_list.html",
        {"column": column, "values": rows, "user": user, "csrf_token": session.csrf_token},
    )


@router.get("/new")
def new_value(request: Request, column_id: int, context=Depends(get_current_context), db: Session = Depends(get_db)):
    user, session = context
    RepresentativeValueService(db).ensure_can_edit(user)
    stub = type("ValueForm", (), {"id": "new", "version": 1, "is_active": True})()
    return render_value_row(request, column_id, stub, user, session.csrf_token, edit=True)


@router.post("", dependencies=[Depends(require_csrf)])
def create_value(
    request: Request,
    column_id: int,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    user, session = context
    service = RepresentativeValueService(db)
    row, errors = service.create(user, column_id, form)
    if errors:
        stub = type("ValueForm", (), service.normalize(form) | {"id": "new", "version": 1})()
        return render_value_row(request, column_id, stub, user, session.csrf_token, errors, True, 400)
    return render_value_row(
        request, column_id, row, user, session.csrf_token, message="値の候補を追加しました。"
    )


@router.get("/{value_id}/edit")
def edit_value(
    request: Request,
    column_id: int,
    value_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    RepresentativeValueService(db).ensure_can_edit(user)
    row = RepresentativeValueRepository(db).get(value_id)
    if not row or row.column_id != column_id:
        raise HTTPException(status_code=404)
    return render_value_row(request, column_id, row, user, session.csrf_token, edit=True)


@router.put("/{value_id}", dependencies=[Depends(require_csrf)])
def update_value(
    request: Request,
    column_id: int,
    value_id: int,
    context=Depends(get_current_context),
    form: dict = Depends(form_values),
    db: Session = Depends(get_db),
):
    user, session = context
    service = RepresentativeValueService(db)
    row, errors = service.update(user, column_id, value_id, form)
    if not row:
        raise HTTPException(status_code=404)
    if errors:
        row = type(
            "ValueForm", (), service.normalize(form) | {"id": value_id, "version": form.get("version")}
        )()
    return render_value_row(
        request,
        column_id,
        row,
        user,
        session.csrf_token,
        errors,
        bool(errors),
        400 if errors else 200,
        None if errors else "値の候補を更新しました。",
    )


@router.delete("/{value_id}", dependencies=[Depends(require_csrf)])
def disable_value(
    request: Request,
    column_id: int,
    value_id: int,
    version: int | None = None,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    row = RepresentativeValueService(db).disable(user, column_id, value_id, version)
    if not row:
        raise HTTPException(status_code=404)
    return render_value_row(
        request, column_id, row, user, session.csrf_token, message="値の候補を無効化しました。"
    )


@router.post("/{value_id}/cancel")
def cancel_value(
    request: Request,
    column_id: int,
    value_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    row = RepresentativeValueRepository(db).get(value_id)
    if not row or row.column_id != column_id:
        raise HTTPException(status_code=404)
    return render_value_row(request, column_id, row, user, session.csrf_token)
