"""
router.py - URL Router

Maps incoming HTTP request paths to handler callables.  Handlers are simple
functions with the signature:

    def handler(request: HTTPRequest) -> HTTPResponse

Keeping handlers as plain functions (rather than class methods) makes them
trivial to test in isolation — no server infrastructure needs to be running.

Design note: We use an exact-match dictionary for O(1) path lookups.  A real
production router would support parameterised paths (e.g. /users/:id) and
method-based dispatch, but that complexity is out of scope for this project.
"""

import logging
import os
from typing import Callable, Dict

from request import HTTPRequest
from response import HTTPResponse, make_error_response

logger = logging.getLogger(__name__)

# Type alias for handler functions to make signatures more readable.
HandlerFunc = Callable[[HTTPRequest], HTTPResponse]


class Router:
    """
    Maintains a registry of path → handler mappings and dispatches requests.

    Usage::

        router = Router()

        @router.route("/hello")
        def hello(request: HTTPRequest) -> HTTPResponse:
            return make_text_response("Hello!")

        response = router.dispatch(request)
    """

    def __init__(self) -> None:
        self._routes: Dict[str, HandlerFunc] = {}

    def route(self, path: str) -> Callable[[HandlerFunc], HandlerFunc]:
        """
        Decorator that registers a handler for the given path.

        Example::

            @router.route("/api/status")
            def status_handler(req: HTTPRequest) -> HTTPResponse:
                ...
        """
        def decorator(func: HandlerFunc) -> HandlerFunc:
            self._routes[path] = func
            logger.debug("Registered route: %s -> %s", path, func.__name__)
            return func
        return decorator

    def add_route(self, path: str, handler: HandlerFunc) -> None:
        """Register a handler directly without using the decorator syntax."""
        self._routes[path] = handler
        logger.debug("Registered route: %s -> %s", path, handler.__name__)

    def dispatch(self, request: HTTPRequest) -> HTTPResponse:
        """
        Look up the handler for request.path and call it.

        If no handler is registered for the path, return 404.
        If the handler itself raises, return 500 so the connection can be
        closed cleanly rather than leaking an open socket to the client.
        """
        handler = self._routes.get(request.path)
        if handler is None:
            logger.info("404 %s %s — no route registered", request.method, request.path)
            return make_error_response(404, f"Cannot {request.method} {request.path}")

        try:
            response = handler(request)
            logger.info("%s %s %d", request.method, request.path, response.status_code)
            return response
        except Exception:
            logger.exception("Handler for %s raised an unhandled exception", request.path)
            return make_error_response(500, "Internal Server Error")


# ── Static file handler factory ────────────────────────────────────────────

def make_static_handler(file_path: str) -> HandlerFunc:
    """
    Return a handler that serves the file at *file_path* as text/html.

    We build the handler at registration time (not per-request) so that the
    path is resolved once — this also makes the closure easier to test.
    """
    from response import make_html_response

    def static_handler(request: HTTPRequest) -> HTTPResponse:
        if not os.path.isfile(file_path):
            logger.warning("Static file not found: %s", file_path)
            return make_error_response(404, "File not found")

        with open(file_path, "rb") as fh:
            content = fh.read()

        logger.debug("Serving static file: %s (%d bytes)", file_path, len(content))
        return make_html_response(content)

    static_handler.__name__ = f"static:{os.path.basename(file_path)}"
    return static_handler
