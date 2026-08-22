from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from app.dependencies import get_current_context

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


@router.get("/help", response_class=HTMLResponse)
def help_page(request: Request, context=Depends(get_current_context)):
    user, session = context
    return templates.TemplateResponse(
        request,
        "help.html",
        {"user": user, "csrf_token": session.csrf_token},
    )
