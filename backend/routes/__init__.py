"""API routes package"""
from .cameras import router as cameras_router
from .preview import router as preview_router
from .ptz import router as ptz_router
from .ai import router as ai_router

__all__ = ["cameras_router", "preview_router", "ptz_router", "ai_router"]

