"""
tests/test_request.py - Unit tests for the HTTP request parser and router.

We test in complete isolation: no real sockets, no server process.
Each test constructs raw bytes the way a browser or curl would send them,
then asserts on the resulting HTTPRequest fields.

Run with:
    python -m pytest tests/
  or:
    python -m unittest tests/test_request.py
"""

import sys
import os
import unittest

# Ensure the project root is on sys.path so imports work whether the tests are
# run from the repo root or from within the tests/ directory.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from request import HTTPRequest, parse_request
from response import HTTPResponse
from router import Router


# ── Helper ─────────────────────────────────────────────────────────────────

def _make_raw_request(
    method: str = "GET",
    path: str = "/",
    version: str = "HTTP/1.1",
    headers: dict | None = None,
    body: str = "",
) -> bytes:
    """
    Construct a well-formed raw HTTP request byte string.

    This mirrors exactly what a TCP client sends so tests are as realistic as
    possible without requiring a live socket.
    """
    header_lines = f"{method} {path} {version}\r\n"
    if headers:
        for name, value in headers.items():
            header_lines += f"{name}: {value}\r\n"
    return (header_lines + "\r\n" + body).encode("iso-8859-1")


# ── parse_request tests ─────────────────────────────────────────────────────

class TestParseRequest(unittest.TestCase):
    """Tests for request.parse_request()."""

    # ── Happy path ────────────────────────────────────────────────────────

    def test_parses_method_from_valid_get_request(self) -> None:
        """parse_request extracts the HTTP method correctly."""
        raw = _make_raw_request(method="GET", path="/")
        req = parse_request(raw)
        self.assertIsNone(req.error)
        self.assertEqual(req.method, "GET")

    def test_parses_path_from_valid_get_request(self) -> None:
        """parse_request extracts the request path correctly."""
        raw = _make_raw_request(method="GET", path="/api/hello")
        req = parse_request(raw)
        self.assertIsNone(req.error)
        self.assertEqual(req.path, "/api/hello")

    def test_parses_http_version(self) -> None:
        """parse_request extracts the protocol version string."""
        raw = _make_raw_request(version="HTTP/1.1")
        req = parse_request(raw)
        self.assertIsNone(req.error)
        self.assertEqual(req.version, "HTTP/1.1")

    def test_parses_headers_into_lowercase_dict(self) -> None:
        """Header names are normalised to lower-case for consistent access."""
        raw = _make_raw_request(headers={"Host": "localhost", "Content-Type": "text/plain"})
        req = parse_request(raw)
        self.assertIsNone(req.error)
        self.assertIn("host", req.headers)
        self.assertIn("content-type", req.headers)
        self.assertEqual(req.headers["host"], "localhost")

    def test_parses_post_request_with_body(self) -> None:
        """parse_request correctly separates headers from a non-empty body."""
        body_text = '{"name": "test"}'
        raw = _make_raw_request(
            method="POST",
            path="/api/data",
            headers={"Content-Length": str(len(body_text))},
            body=body_text,
        )
        req = parse_request(raw)
        self.assertIsNone(req.error)
        self.assertEqual(req.method, "POST")
        self.assertEqual(req.body.decode(), body_text)

    def test_parses_root_path(self) -> None:
        """The simplest valid path '/' is parsed correctly."""
        raw = _make_raw_request(path="/")
        req = parse_request(raw)
        self.assertIsNone(req.error)
        self.assertEqual(req.path, "/")

    def test_parses_nested_path(self) -> None:
        """Multi-segment paths are captured verbatim."""
        raw = _make_raw_request(path="/a/b/c")
        req = parse_request(raw)
        self.assertIsNone(req.error)
        self.assertEqual(req.path, "/a/b/c")

    # ── Error / malformed input ───────────────────────────────────────────

    def test_returns_400_for_empty_bytes(self) -> None:
        """Empty input cannot be a valid HTTP request — expect error=400."""
        req = parse_request(b"")
        self.assertEqual(req.error, 400)

    def test_returns_400_for_garbage_bytes(self) -> None:
        """Random binary garbage should yield error=400, not raise an exception."""
        req = parse_request(b"\x00\x01\x02\xff\xfeGARBAGE DATA!!")
        self.assertEqual(req.error, 400)

    def test_returns_400_when_header_separator_missing(self) -> None:
        """A request with no \\r\\n\\r\\n is structurally invalid."""
        req = parse_request(b"GET / HTTP/1.1\r\nHost: localhost")
        self.assertEqual(req.error, 400)

    def test_returns_400_for_malformed_request_line(self) -> None:
        """Request line must have exactly three space-separated tokens."""
        req = parse_request(b"BADLINE\r\n\r\n")
        self.assertEqual(req.error, 400)

    def test_returns_400_for_missing_slash_in_path(self) -> None:
        """Path must start with '/' per RFC 7230."""
        raw = b"GET no-slash HTTP/1.1\r\n\r\n"
        req = parse_request(raw)
        self.assertEqual(req.error, 400)

    def test_returns_400_for_lowercase_method(self) -> None:
        """HTTP method tokens must be upper-case; lower-case is rejected."""
        raw = b"get / HTTP/1.1\r\n\r\n"
        req = parse_request(raw)
        self.assertEqual(req.error, 400)

    def test_no_exception_on_arbitrary_garbage(self) -> None:
        """parse_request must never raise — it always returns an HTTPRequest."""
        for garbage in [b"\xff" * 100, b"\r\n" * 10, b"   ", b"HEAD"]:
            with self.subTest(garbage=garbage):
                result = parse_request(garbage)
                self.assertIsInstance(result, HTTPRequest)


# ── Router tests ────────────────────────────────────────────────────────────

class TestRouter(unittest.TestCase):
    """Tests for router.Router dispatch logic."""

    def setUp(self) -> None:
        """Create a fresh router and register a single test route."""
        self.router = Router()

        from response import make_text_response

        @self.router.route("/hello")
        def hello_handler(req: HTTPRequest) -> HTTPResponse:
            return make_text_response("hello")

        self._hello_handler = hello_handler

    def _make_request(self, path: str, method: str = "GET") -> HTTPRequest:
        """Construct a minimal HTTPRequest for routing tests."""
        return HTTPRequest(
            method=method,
            path=path,
            version="HTTP/1.1",
            headers={},
            body=b"",
            error=None,
        )

    def test_dispatches_to_registered_route(self) -> None:
        """A known path routes to the correct handler and returns 200."""
        req = self._make_request("/hello")
        resp = self.router.dispatch(req)
        self.assertEqual(resp.status_code, 200)

    def test_returns_404_for_unknown_path(self) -> None:
        """An unregistered path should yield a 404 response."""
        req = self._make_request("/does-not-exist")
        resp = self.router.dispatch(req)
        self.assertEqual(resp.status_code, 404)

    def test_returns_404_for_root_when_not_registered(self) -> None:
        """'/' is not special — it 404s if not explicitly registered."""
        fresh_router = Router()
        req = self._make_request("/")
        resp = fresh_router.dispatch(req)
        self.assertEqual(resp.status_code, 404)

    def test_404_body_contains_path(self) -> None:
        """The 404 body should mention the missing path for debugging."""
        req = self._make_request("/missing-page")
        resp = self.router.dispatch(req)
        self.assertIn(b"/missing-page", resp.body)

    def test_handler_exception_returns_500(self) -> None:
        """If a handler raises, the router must return 500 (not propagate)."""
        from response import make_text_response

        @self.router.route("/boom")
        def broken_handler(req: HTTPRequest) -> HTTPResponse:
            raise RuntimeError("intentional test error")

        req = self._make_request("/boom")
        resp = self.router.dispatch(req)
        self.assertEqual(resp.status_code, 500)

    def test_add_route_registers_handler(self) -> None:
        """add_route() is an alternative to the decorator and must work."""
        from response import make_text_response

        fresh_router = Router()
        fresh_router.add_route("/direct", lambda r: make_text_response("ok"))
        req = self._make_request("/direct")
        resp = fresh_router.dispatch(req)
        self.assertEqual(resp.status_code, 200)


# ── HTTPResponse tests ──────────────────────────────────────────────────────

class TestHTTPResponse(unittest.TestCase):
    """Tests for response.HTTPResponse.to_bytes() serialisation."""

    def test_status_line_format(self) -> None:
        """Status line must be 'HTTP/1.1 <code> <reason>\\r\\n'."""
        from response import HTTPResponse
        resp = HTTPResponse(200, b"OK")
        raw = resp.to_bytes()
        self.assertTrue(raw.startswith(b"HTTP/1.1 200 OK\r\n"))

    def test_content_length_header_matches_body(self) -> None:
        """Content-Length header must equal the actual byte length of the body."""
        from response import HTTPResponse
        body = b"Hello, world!"
        resp = HTTPResponse(200, body)
        raw = resp.to_bytes()
        expected_header = f"Content-Length: {len(body)}".encode()
        self.assertIn(expected_header, raw)

    def test_blank_line_before_body(self) -> None:
        """Headers and body must be separated by \\r\\n\\r\\n."""
        from response import HTTPResponse
        resp = HTTPResponse(200, b"body content")
        raw = resp.to_bytes()
        self.assertIn(b"\r\n\r\n", raw)
        # Body appears after the separator
        separator_idx = raw.index(b"\r\n\r\n")
        self.assertEqual(raw[separator_idx + 4:], b"body content")

    def test_404_reason_phrase(self) -> None:
        """404 status must include the 'Not Found' reason phrase."""
        from response import HTTPResponse
        raw = HTTPResponse(404, b"").to_bytes()
        self.assertIn(b"404 Not Found", raw)

    def test_connection_close_header_present(self) -> None:
        """Every response must declare 'Connection: close'."""
        from response import HTTPResponse
        raw = HTTPResponse(200, b"data").to_bytes()
        self.assertIn(b"Connection: close", raw)


if __name__ == "__main__":
    unittest.main()
