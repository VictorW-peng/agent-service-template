"""Public assembly surface for the optional local application."""
from .api import build_router, build_xinjing_router
from .client import LocalClient
from .db import schema
from .service import verify_admin
from .settings import load_settings
from .xinjing import verify_xinjing_admin

__all__ = ["LocalClient", "build_router", "build_xinjing_router", "load_settings", "schema",
           "verify_admin", "verify_xinjing_admin"]
