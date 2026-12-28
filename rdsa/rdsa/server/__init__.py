"""The web server: turns HTTP requests into calls of the other packages."""
from .app import create_app

__all__ = ["create_app"]
