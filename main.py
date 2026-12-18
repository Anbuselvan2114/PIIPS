"""
PIIPS start point. The service runs:  uvicorn main:app --host 127.0.0.1 --port 8000

The web API itself is backend/api/app.py; this file only hands it to uvicorn,
so the service command never changes when backend files move.
"""

from backend.api.app import app

__all__ = ["app"]
