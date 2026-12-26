"""Flags: what has been marked. The flags themselves are the shared /api/flags."""

from fastapi import APIRouter

router = APIRouter(prefix="/api/flags")
