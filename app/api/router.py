from fastapi import APIRouter

from app.api.execution import router as execution_router
from app.api.inputs import router as inputs_router
from app.api.projects import router as projects_router
from app.api.reports import router as reports_router
from app.api.v1.endpoints import routines, tables
from app.api.workflows import router as workflows_router

api_router = APIRouter()

api_router.include_router(projects_router)
api_router.include_router(inputs_router)
api_router.include_router(workflows_router)
api_router.include_router(reports_router)
api_router.include_router(execution_router)
api_router.include_router(routines.router)
api_router.include_router(tables.router)