from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_context, require_csrf
from app.services.trend_service import PAGE_SIZE, TREND_FIELDS, TrendError, TrendService

router = APIRouter(prefix="/trends")
templates = Jinja2Templates(directory="app/templates")


async def trend_form(request: Request):
    """同じ名前の欄が複数あるため、辞書にせずに受け取る。"""
    return await request.form()


def get_view(service: TrendService, view_id: int):
    view = service.get(view_id)
    if view is None:
        raise HTTPException(status_code=404)
    return view


@router.get("")
def trends_page(
    request: Request,
    view: int | None = None,
    start: str | None = Query(None, alias="from"),
    end: str | None = Query(None, alias="to"),
    q: str | None = None,
    page: int = Query(1, ge=1),
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    user, session = context
    service = TrendService(db)
    views = service.list(user, include_inactive=True)
    selected = next((item for item in views if item.id == view), None)
    if view is not None and selected is None:
        raise HTTPException(status_code=404)
    selected = selected or next((item for item in views if item.is_active), None)
    data, error = None, ""
    if selected is not None:
        try:
            data = service.page(user, selected, start, end, q, page)
        except TrendError as exc:
            error = str(exc)
        except HTTPException as exc:
            error = str(exc.detail)
    return templates.TemplateResponse(
        request,
        "trends/index.html",
        {
            "user": user, "csrf_token": session.csrf_token, "views": views, "selected": selected, "data": data,
            "error": error, "number": service.number, "page_size": PAGE_SIZE,
        },
    )


@router.get("/{view_id}/export")
def export_trend(
    view_id: int,
    start: str | None = Query(None, alias="from"),
    end: str | None = Query(None, alias="to"),
    q: str | None = None,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    service = TrendService(db)
    try:
        content = service.export_csv(context[0], get_view(service, view_id), start, end, q)
    except TrendError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return Response(
        content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="trend-{view_id}.csv"'},
    )


def render_form(request, context, service, view, table_id, values, errors=None, status_code=200):
    user, session = context
    return templates.TemplateResponse(
        request,
        "trends/form.html",
        {
            "user": user, "csrf_token": session.csrf_token, "view": view, "table_id": table_id, "values": values,
            "errors": errors or {}, "options": service.form_options(table_id),
            "labels": {field.name: field.label for field in TREND_FIELDS},
        },
        status_code=status_code,
    )


@router.get("/new")
def new_trend(
    request: Request,
    table: int | None = None,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    service = TrendService(db)
    service.ensure_admin(context[0])
    return render_form(request, context, service, None, table, {"digits": 4, "warning_pct": 10, "alert_pct": 20})


@router.post("", dependencies=[Depends(require_csrf)])
def create_trend(
    request: Request,
    context=Depends(get_current_context),
    form=Depends(trend_form),
    db: Session = Depends(get_db),
):
    service = TrendService(db)
    table = str(form.get("table_id") or "")
    table_id = int(table) if table.isdigit() else 0
    view, errors = service.save(context[0], None, table_id, dict(form), form.getlist("row_columns"))
    if errors:
        values = dict(form) | {"row_columns": form.getlist("row_columns")}
        return render_form(request, context, service, None, table_id, values, errors, 400)
    return RedirectResponse(f"/trends?view={view.id}", status_code=303)


@router.get("/{view_id}/edit")
def edit_trend(
    request: Request,
    view_id: int,
    context=Depends(get_current_context),
    db: Session = Depends(get_db),
):
    service = TrendService(db)
    service.ensure_admin(context[0])
    view = get_view(service, view_id)
    values = {field.name: getattr(view, field.name) for field in TREND_FIELDS} | {"version": view.version}
    return render_form(request, context, service, view, view.table_id, values)


@router.post("/{view_id}", dependencies=[Depends(require_csrf)])
def update_trend(
    request: Request,
    view_id: int,
    context=Depends(get_current_context),
    form=Depends(trend_form),
    db: Session = Depends(get_db),
):
    service = TrendService(db)
    service.ensure_admin(context[0])
    view = get_view(service, view_id)
    saved, errors = service.save(context[0], view, view.table_id, dict(form), form.getlist("row_columns"))
    if errors:
        # 送信されたversionのまま返す（再保存による上書きを防ぐ）。
        values = dict(form) | {"row_columns": form.getlist("row_columns")}
        return render_form(request, context, service, view, view.table_id, values, errors, 400)
    return RedirectResponse(f"/trends?view={saved.id}", status_code=303)


@router.post("/{view_id}/active", dependencies=[Depends(require_csrf)])
def change_active(
    view_id: int,
    context=Depends(get_current_context),
    form=Depends(trend_form),
    db: Session = Depends(get_db),
):
    service = TrendService(db)
    service.ensure_admin(context[0])
    view = get_view(service, view_id)
    active = form.get("active") == "true"
    error = service.set_active(context[0], view, active, str(form.get("version") or ""))
    if error:
        raise HTTPException(status_code=409, detail=error)
    return RedirectResponse(f"/trends?view={view.id}" if active else "/trends", status_code=303)
