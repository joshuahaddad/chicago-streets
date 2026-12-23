"""Live: what serving would see now, from Postgres."""

from fastapi import APIRouter

router = APIRouter(prefix="/api/live")
