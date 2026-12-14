from fastapi import APIRouter

from app.api.v1.endpoints import routines, tables

api_router = APIRouter()
api_router.include_router(routines.router)
api_router.include_router(tables.router)