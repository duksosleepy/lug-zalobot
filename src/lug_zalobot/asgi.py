"""ASGI module entrypoint for external ASGI servers (optional)."""

from .app import create_app

app = create_app()
