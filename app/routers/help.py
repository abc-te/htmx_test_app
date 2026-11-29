from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_context
from app.services.data_permission_service import DataPermissionService

router = APIRouter()
templates = Jinja2Templates(directory="app/templates")


@router.get("/help", response_class=HTMLResponse)
def help_page(request: Request, context=Depends(get_current_context), db: Session = Depends(get_db)):
    user, session = context
    return templates.TemplateResponse(
        request,
        "help.html",
        {
            "user": user,
            "csrf_token": session.csrf_token,
            "access": DataPermissionService(db).accessible_names(user),
        },
    )
