"""WSGI web application and HTTP server for the Quote Generator with History app."""

from __future__ import annotations

from http import HTTPStatus
import json
import os
from pathlib import Path
import re
from socketserver import ThreadingMixIn
from typing import Callable, Iterable
from urllib.parse import parse_qs, urlencode
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from jinja2 import Environment, FileSystemLoader, select_autoescape

from database import (
    clear_history,
    delete_quote,
    get_latest_quote,
    get_quote_by_id,
    get_stats,
    init_db,
    list_quotes,
    save_quote,
    toggle_favorite,
)
from quote_api import FetchedQuote, PROVIDERS, QuoteAPIError, fetch_random_quote

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"
DEFAULT_DB_PATH = BASE_DIR / "data" / "quotes.db"

NOTICE_MESSAGES = {
    "fetched": "Fetched a new quote from the external API and saved it to history.",
    "favorited": "Updated favorite status.",
    "deleted": "Removed quote from history.",
    "cleared": "Cleared all saved quotes from history.",
}

FAVORITE_ROUTE_RE = re.compile(r"^/history/(\d+)/favorite$")
DELETE_ROUTE_RE = re.compile(r"^/history/(\d+)/delete$")


def _build_redirect_url(
    *,
    source: str = "auto",
    query: str = "",
    favorites_only: bool = False,
    quote_id: int | None = None,
    notice: str = "",
    error: str = "",
) -> str:
    """Build a relative redirect URL preserving active filters."""
    params: dict[str, str] = {}
    if source and source != "auto":
        params["source"] = source
    if query.strip():
        params["q"] = query.strip()
    if favorites_only:
        params["favorites"] = "1"
    if quote_id is not None:
        params["quote_id"] = str(quote_id)
    if notice:
        params["notice"] = notice
    if error:
        params["error"] = error
    encoded = urlencode(params)
    return f"/?{encoded}" if encoded else "/"


def _parse_int(value: str | None) -> int | None:
    """Parse a positive integer string, returning None if invalid."""
    if not value:
        return None
    try:
        parsed = int(value)
    except ValueError:
        return None
    return parsed if parsed > 0 else None


class QuoteApplication:
    """WSGI application serving the quote generator UI, CSS, and history endpoints."""

    def __init__(
        self,
        *,
        db_path: Path | str = DEFAULT_DB_PATH,
        templates_dir: Path = TEMPLATES_DIR,
        static_dir: Path = STATIC_DIR,
        fetcher: Callable[[str], FetchedQuote] = fetch_random_quote,
    ) -> None:
        self.db_path = Path(db_path)
        init_db(self.db_path)
        self.static_dir = static_dir
        self.fetcher = fetcher
        self.jinja_env = Environment(
            loader=FileSystemLoader(str(templates_dir)),
            autoescape=select_autoescape(["html", "xml"]),
        )

    def __call__(
        self,
        environ: dict[str, object],
        start_response: Callable[[str, list[tuple[str, str]]], object],
    ) -> Iterable[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))
        query_string = str(environ.get("QUERY_STRING", ""))

        if method == "GET":
            if path == "/":
                return self._handle_home(query_string, start_response)
            if path == "/static/styles.css":
                return self._handle_css(start_response)
            if path == "/health":
                payload = json.dumps({"status": "ok"}).encode("utf-8")
                return self._send_bytes(
                    start_response,
                    HTTPStatus.OK,
                    payload,
                    "application/json; charset=utf-8",
                )

        if method == "POST":
            form = self._read_form_body(environ)
            if path == "/generate":
                return self._handle_generate(form, start_response)
            if path == "/history/clear":
                return self._handle_clear_history(form, start_response)

            fav_match = FAVORITE_ROUTE_RE.match(path)
            if fav_match:
                return self._handle_toggle_favorite(
                    int(fav_match.group(1)), form, start_response
                )

            delete_match = DELETE_ROUTE_RE.match(path)
            if delete_match:
                return self._handle_delete_quote(
                    int(delete_match.group(1)), form, start_response
                )

        return self._send_bytes(
            start_response,
            HTTPStatus.NOT_FOUND,
            b"<h1>404 Not Found</h1>",
            "text/html; charset=utf-8",
        )

    @staticmethod
    def _send_bytes(
        start_response: Callable[[str, list[tuple[str, str]]], object],
        status: HTTPStatus,
        body: bytes,
        content_type: str,
    ) -> list[bytes]:
        headers = [
            ("Content-Type", content_type),
            ("Content-Length", str(len(body))),
            ("Cache-Control", "no-cache"),
        ]
        start_response(f"{status.value} {status.phrase}", headers)
        return [body]

    @staticmethod
    def _redirect(
        start_response: Callable[[str, list[tuple[str, str]]], object],
        location: str,
    ) -> list[bytes]:
        headers = [("Location", location), ("Content-Length", "0")]
        start_response(f"{HTTPStatus.SEE_OTHER.value} {HTTPStatus.SEE_OTHER.phrase}", headers)
        return [b""]

    @staticmethod
    def _read_form_body(environ: dict[str, object]) -> dict[str, list[str]]:
        raw_length = str(environ.get("CONTENT_LENGTH") or "0")
        content_length = int(raw_length) if raw_length.isdigit() else 0
        body_stream = environ.get("wsgi.input")
        if body_stream is None or content_length == 0:
            return {}
        raw_body = body_stream.read(content_length).decode("utf-8", errors="replace")
        return parse_qs(raw_body, keep_blank_values=True)

    @staticmethod
    def _form_value(form: dict[str, list[str]], key: str, default: str = "") -> str:
        values = form.get(key)
        return values[0] if values else default

    def _handle_home(
        self,
        query_string: str,
        start_response: Callable[[str, list[tuple[str, str]]], object],
    ) -> list[bytes]:
        params = parse_qs(query_string, keep_blank_values=True)
        query = (params.get("q") or [""])[0].strip()
        favorites_only = (params.get("favorites") or [""])[0] == "1"
        selected_source = (params.get("source") or ["auto"])[0].strip().lower()
        if selected_source not in {"auto", *PROVIDERS.keys()}:
            selected_source = "auto"

        requested_id = _parse_int((params.get("quote_id") or [""])[0])
        featured_quote = (
            get_quote_by_id(self.db_path, requested_id) if requested_id else None
        )
        if featured_quote is None:
            featured_quote = get_latest_quote(self.db_path)

        notice_key = (params.get("notice") or [""])[0]
        notice_text = NOTICE_MESSAGES.get(notice_key, "")
        error_text = (params.get("error") or [""])[0].strip()

        history = list_quotes(
            self.db_path,
            query=query,
            favorites_only=favorites_only,
        )
        stats = get_stats(self.db_path)

        template = self.jinja_env.get_template("index.html")
        rendered = template.render(
            featured_quote=featured_quote,
            history=history,
            stats=stats,
            query=query,
            favorites_only=favorites_only,
            selected_source=selected_source,
            providers=list(PROVIDERS.values()),
            notice=notice_text,
            error=error_text,
        )
        return self._send_bytes(
            start_response,
            HTTPStatus.OK,
            rendered.encode("utf-8"),
            "text/html; charset=utf-8",
        )

    def _handle_css(
        self,
        start_response: Callable[[str, list[tuple[str, str]]], object],
    ) -> list[bytes]:
        css_path = self.static_dir / "styles.css"
        if not css_path.is_file():
            return self._send_bytes(
                start_response,
                HTTPStatus.NOT_FOUND,
                b"/* styles.css not found */",
                "text/css; charset=utf-8",
            )
        return self._send_bytes(
            start_response,
            HTTPStatus.OK,
            css_path.read_bytes(),
            "text/css; charset=utf-8",
        )

    def _handle_generate(
        self,
        form: dict[str, list[str]],
        start_response: Callable[[str, list[tuple[str, str]]], object],
    ) -> list[bytes]:
        source = self._form_value(form, "source", "auto").strip().lower()
        query = self._form_value(form, "q", "")
        favorites_only = self._form_value(form, "favorites", "") == "1"

        try:
            fetched = self.fetcher(source)
            saved = save_quote(self.db_path, fetched)
        except QuoteAPIError as exc:
            return self._redirect(
                start_response,
                _build_redirect_url(
                    source=source,
                    query=query,
                    favorites_only=favorites_only,
                    error=str(exc),
                ),
            )

        return self._redirect(
            start_response,
            _build_redirect_url(
                source=source,
                query=query,
                favorites_only=False,
                quote_id=saved.id,
                notice="fetched",
            ),
        )

    def _handle_toggle_favorite(
        self,
        quote_id: int,
        form: dict[str, list[str]],
        start_response: Callable[[str, list[tuple[str, str]]], object],
    ) -> list[bytes]:
        source = self._form_value(form, "source", "auto")
        query = self._form_value(form, "q", "")
        favorites_only = self._form_value(form, "favorites", "") == "1"
        active_quote_id = _parse_int(self._form_value(form, "quote_id", ""))

        toggle_favorite(self.db_path, quote_id)
        return self._redirect(
            start_response,
            _build_redirect_url(
                source=source,
                query=query,
                favorites_only=favorites_only,
                quote_id=active_quote_id,
                notice="favorited",
            ),
        )

    def _handle_delete_quote(
        self,
        quote_id: int,
        form: dict[str, list[str]],
        start_response: Callable[[str, list[tuple[str, str]]], object],
    ) -> list[bytes]:
        source = self._form_value(form, "source", "auto")
        query = self._form_value(form, "q", "")
        favorites_only = self._form_value(form, "favorites", "") == "1"
        active_quote_id = _parse_int(self._form_value(form, "quote_id", ""))

        delete_quote(self.db_path, quote_id)
        next_quote_id = None if active_quote_id == quote_id else active_quote_id
        return self._redirect(
            start_response,
            _build_redirect_url(
                source=source,
                query=query,
                favorites_only=favorites_only,
                quote_id=next_quote_id,
                notice="deleted",
            ),
        )

    def _handle_clear_history(
        self,
        form: dict[str, list[str]],
        start_response: Callable[[str, list[tuple[str, str]]], object],
    ) -> list[bytes]:
        source = self._form_value(form, "source", "auto")
        clear_history(self.db_path)
        return self._redirect(
            start_response,
            _build_redirect_url(source=source, notice="cleared"),
        )


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    """Multi-threaded WSGI HTTP server."""

    daemon_threads = True


class QuietRequestHandler(WSGIRequestHandler):
    """WSGI handler that respects QUIET_LOGS=1."""

    def log_message(self, format: str, *args: object) -> None:
        if os.environ.get("QUIET_LOGS") == "1":
            return
        super().log_message(format, *args)


def create_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    db_path: Path | str = DEFAULT_DB_PATH,
    fetcher: Callable[[str], FetchedQuote] = fetch_random_quote,
) -> WSGIServer:
    """Create a configured ThreadingWSGIServer instance."""
    wsgi_app = QuoteApplication(db_path=db_path, fetcher=fetcher)
    return make_server(
        host,
        port,
        wsgi_app,
        server_class=ThreadingWSGIServer,
        handler_class=QuietRequestHandler,
    )


def main() -> None:
    """Run the Quote Generator with History web server."""
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    db_path = Path(os.environ.get("DB_PATH", str(DEFAULT_DB_PATH)))

    server = create_server(host=host, port=port, db_path=db_path)
    actual_host, actual_port = server.server_address
    print(f"Quote Generator with History running at http://{actual_host}:{actual_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down server...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
