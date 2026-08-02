from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.master_configs.registry import get_master_config, list_master_configs
from app.models.user import User
from app.services.csv_service import CsvService
from app.services.master_service import MasterService

router = APIRouter(prefix="/masters")
templates = Jinja2Templates(directory="app/templates")


def config_or_404(master_name: str):
    config = get_master_config(master_name)
    if config is None:
        raise HTTPException(status_code=404, detail="master not found")
    return config


def render_row(request: Request, config, row, user: User, csrf_token: str, errors=None, edit=False):
    template = "masters/row_edit.html" if edit else "masters/row_display.html"
    return templates.TemplateResponse(
        request,
        template,
        {
            "config": config,
            "row": row,
            "user": user,
            "csrf_token": csrf_token,
            "errors": errors or {},
        },
    )


@router.get("")
def index(request: Request, context=Depends(get_current_context)):
    user, session = context
    configs = list_master_configs()
    return templates.TemplateResponse(
        request,
        "masters/index.html",
        {"configs": configs, "user": user, "csrf_token": session.csrf_token},
    )


@router.get("/{master_name}")
def detail(
    request: Request,
    master_name: str,
    keyword: str | None = None,
    active: str = "active",
    page: int = 1,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    config = config_or_404(master_name)
    user, session = context
    rows, total = MasterService(db, config).list_rows(user, keyword, active, page)
    return templates.TemplateResponse(
        request,
        "masters/detail.html",
        {
            "config": config,
            "rows": rows,
            "total": total,
            "keyword": keyword or "",
            "active": active,
            "page": page,
            "user": user,
            "csrf_token": session.csrf_token,
            "import_errors": [],
        },
    )


@router.get("/{master_name}/rows")
def rows(
    request: Request,
    master_name: str,
    keyword: str | None = None,
    active: str = "active",
    page: int = 1,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    config = config_or_404(master_name)
    user, session = context
    rows, total = MasterService(db, config).list_rows(user, keyword, active, page)
    return templates.TemplateResponse(
        request,
        "masters/table.html",
        {
            "config": config,
            "rows": rows,
            "total": total,
            "keyword": keyword or "",
            "active": active,
            "page": page,
            "user": user,
            "csrf_token": session.csrf_token,
        },
    )


@router.get("/{master_name}/rows/new")
def new_row(request: Request, master_name: str, context=Depends(get_current_context)):
    config = config_or_404(master_name)
    user, session = context
    service_row = config.model()
    service_row.id = "new"
    service_row.is_active = True
    service_row.version = 1
    return render_row(request, config, service_row, user, session.csrf_token, edit=True)


@router.post("/{master_name}/rows", dependencies=[Depends(require_csrf)])
async def create_row(
    request: Request,
    master_name: str,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    config = config_or_404(master_name)
    user, session = context
    form = dict(await request.form())
    row, errors = MasterService(db, config).create(user, form)
    if errors:
        stub = config.model(**MasterService(db, config).normalize(form))
        stub.id = "new"
        stub.version = 1
        return render_row(request, config, stub, user, session.csrf_token, errors, edit=True)
    return render_row(request, config, row, user, session.csrf_token)


@router.get("/{master_name}/rows/{row_id}/edit")
def edit_row(
    request: Request,
    master_name: str,
    row_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    config = config_or_404(master_name)
    user, session = context
    service = MasterService(db, config)
    service.ensure_can_edit(user)
    row = service.repo.get(row_id)
    if not row:
        raise HTTPException(status_code=404)
    return render_row(request, config, row, user, session.csrf_token, edit=True)


@router.put("/{master_name}/rows/{row_id}", dependencies=[Depends(require_csrf)])
async def update_row(
    request: Request,
    master_name: str,
    row_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    config = config_or_404(master_name)
    user, session = context
    row, errors = MasterService(db, config).update(user, row_id, dict(await request.form()))
    if row is None:
        raise HTTPException(status_code=404)
    return render_row(request, config, row, user, session.csrf_token, errors, edit=bool(errors))


@router.delete("/{master_name}/rows/{row_id}", dependencies=[Depends(require_csrf)])
def disable_row(
    request: Request,
    master_name: str,
    row_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    config = config_or_404(master_name)
    user, session = context
    row = MasterService(db, config).disable(user, row_id)
    if not row:
        raise HTTPException(status_code=404)
    return render_row(request, config, row, user, session.csrf_token)


@router.post("/{master_name}/rows/{row_id}/cancel")
def cancel_row(
    request: Request,
    master_name: str,
    row_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    config = config_or_404(master_name)
    user, session = context
    row = MasterService(db, config).repo.get(row_id)
    if not row:
        return HTMLResponse("", status_code=204)
    return render_row(request, config, row, user, session.csrf_token)


@router.get("/{master_name}/export")
def export_csv(
    master_name: str,
    keyword: str | None = None,
    active: str = "active",
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    config = config_or_404(master_name)
    content = CsvService(db, config).export(context[0], keyword, active)
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{master_name}.csv"'},
    )


@router.post("/{master_name}/import", dependencies=[Depends(require_csrf)])
async def import_csv(
    request: Request,
    master_name: str,
    file: UploadFile = File(...),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    config = config_or_404(master_name)
    user, session = context
    count, errors = CsvService(db, config).import_csv(user, await file.read())
    if errors:
        return templates.TemplateResponse(
            request,
            "masters/errors.html",
            {"errors": errors, "count": 0},
            status_code=400,
        )
    return PlainTextResponse(f"{count}件をインポートしました。")
