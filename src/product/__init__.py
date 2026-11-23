"""Local offline product backend and Web UI for O2 audit workflows (P-TASK-01..16)."""

from .server import create_server, serve_command
from .store import ProductStore

__all__ = ["ProductStore", "create_server", "serve_command"]
