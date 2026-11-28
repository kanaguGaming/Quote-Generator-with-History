"""Unit and WSGI integration tests for Quote Generator with History."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlencode, urlsplit
import requests

import app as quote_app
import database
import quote_api


class QuoteApiTests(unittest.TestCase):
    """Tests for external API integration, normalization, and error handling."""

    @patch("quote_api.requests.get")
    def test_fetch_dummyjson_normalizes_payload(self, mock_get: Mock) -> None:
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            "id": 42,
            "quote": "  Simplicity   is prerequisite for reliability. ",
            "author": "  Edsger W. Dijkstra ",
        }
        mock_get.return_value = response

        fetched = quote_api.fetch_random_quote("dummyjson")

        self.assertEqual(fetched.text, "Simplicity is prerequisite for reliability.")
        self.assertEqual(fetched.author, "Edsger W. Dijkstra")
        self.assertEqual(fetched.source_api, "DummyJSON")
        self.assertEqual(fetched.external_id, "42")

    @patch("quote_api.requests.get")
    def test_fetch_zenquotes_normalizes_payload_and_blank_author(self, mock_get: Mock) -> None:
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = [
            {
                "q": "Stay hungry, stay foolish.",
                "a": "  ",
                "h": "<blockquote>...</blockquote>",
            }
        ]
        mock_get.return_value = response

        fetched = quote_api.fetch_random_quote("zenquotes")

        self.assertEqual(fetched.text, "Stay hungry, stay foolish.")
        self.assertEqual(fetched.author, "Unknown")
        self.assertEqual(fetched.source_api, "ZenQuotes")
        self.assertIsNone(fetched.external_id)

    @patch("quote_api.requests.get")
    def test_auto_mode_falls_back_to_zenquotes_on_primary_failure(self, mock_get: Mock) -> None:
        zen_response = Mock()
        zen_response.raise_for_status.return_value = None
        zen_response.json.return_value = [{"q": "Fallback worked.", "a": "Ada Lovelace"}]

        mock_get.side_effect = [
            requests.Timeout("primary timed out"),
            zen_response,
        ]

        fetched = quote_api.fetch_random_quote("auto")

        self.assertEqual(fetched.text, "Fallback worked.")
        self.assertEqual(fetched.author, "Ada Lovelace")
        self.assertEqual(fetched.source_api, "ZenQuotes")
        self.assertEqual(mock_get.call_count, 2)

    @patch("quote_api.requests.get")
    def test_invalid_json_raises_quote_api_error(self, mock_get: Mock) -> None:
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.side_effect = ValueError("not json")
        mock_get.return_value = response

        with self.assertRaises(quote_api.QuoteAPIError):
            quote_api.fetch_random_quote("dummyjson")

    def test_unknown_provider_raises_quote_api_error(self) -> None:
        with self.assertRaises(quote_api.QuoteAPIError):
            quote_api.fetch_random_quote("nonexistent")


class DatabaseTests(unittest.TestCase):
    """Tests for SQLite persistence and query helpers."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "quotes.db"
        database.init_db(self.db_path)

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_save_list_search_favorite_delete_and_clear(self) -> None:
        first = database.save_quote(
            self.db_path,
            quote_api.FetchedQuote("First quote", "Grace Hopper", "DummyJSON", "1"),
        )
        second = database.save_quote(
            self.db_path,
            quote_api.FetchedQuote("Second quote", "Alan Turing", "ZenQuotes", None),
        )

        latest = database.get_latest_quote(self.db_path)
        self.assertIsNotNone(latest)
        self.assertEqual(latest.id, second.id)

        all_quotes = database.list_quotes(self.db_path)
        self.assertEqual([q.id for q in all_quotes], [second.id, first.id])

        searched = database.list_quotes(self.db_path, query="Hopper")
        self.assertEqual([q.id for q in searched], [first.id])

        self.assertTrue(database.toggle_favorite(self.db_path, first.id))
        favorites = database.list_quotes(self.db_path, favorites_only=True)
        self.assertEqual([q.id for q in favorites], [first.id])

        stats = database.get_stats(self.db_path)
        self.assertEqual(
            stats,
            {"total_quotes": 2, "favorite_quotes": 1, "unique_authors": 2},
        )

        self.assertTrue(database.delete_quote(self.db_path, second.id))
        self.assertIsNone(database.get_quote_by_id(self.db_path, second.id))

        removed = database.clear_history(self.db_path)
        self.assertEqual(removed, 1)
        self.assertEqual(database.list_quotes(self.db_path), [])


class WsgiAppTests(unittest.TestCase):
    """End-to-end WSGI application tests with mocked external quote fetching."""

    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "app_test.db"
        self.mock_quotes = iter(
            [
                quote_api.FetchedQuote(
                    text="Programs must be written for people to read.",
                    author="Harold Abelson",
                    source_api="DummyJSON",
                    external_id="101",
                ),
                quote_api.FetchedQuote(
                    text="Keep it simple <script>alert('xss')</script>.",
                    author="Test Author",
                    source_api="ZenQuotes",
                    external_id=None,
                ),
            ]
        )
        self.should_fail = False

        def fake_fetcher(source: str) -> quote_api.FetchedQuote:
            if self.should_fail:
                raise quote_api.QuoteAPIError("Simulated upstream failure")
            return next(self.mock_quotes)

        self.wsgi_app = quote_app.QuoteApplication(
            db_path=self.db_path,
            fetcher=fake_fetcher,
        )

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def _call(
        self,
        method: str,
        url: str,
        form_data: dict[str, str] | None = None,
        follow_redirects: bool = True,
    ) -> tuple[int, dict[str, str], str]:
        parsed = urlsplit(url)
        body_bytes = urlencode(form_data or {}).encode("utf-8") if form_data is not None else b""
        environ: dict[str, object] = {
            "REQUEST_METHOD": method,
            "PATH_INFO": parsed.path or "/",
            "QUERY_STRING": parsed.query,
            "CONTENT_LENGTH": str(len(body_bytes)),
            "wsgi.input": BytesIO(body_bytes),
        }

        captured: dict[str, object] = {}

        def start_response(status: str, headers: list[tuple[str, str]]) -> None:
            captured["status"] = int(status.split()[0])
            captured["headers"] = {k.lower(): v for k, v in headers}

        chunks = list(self.wsgi_app(environ, start_response))
        status_code = int(captured["status"])
        headers = dict(captured["headers"])  # type: ignore[arg-type]
        body_text = b"".join(chunks).decode("utf-8")

        if follow_redirects and status_code in (301, 302, 303):
            return self._call("GET", headers["location"], follow_redirects=False)
        return status_code, headers, body_text

    def test_full_user_flow_and_xss_escaping(self) -> None:
        status, _, body = self._call("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("No quotes saved yet", body)

        css_status, css_headers, css_body = self._call("GET", "/static/styles.css")
        self.assertEqual(css_status, 200)
        self.assertIn("text/css", css_headers["content-type"])
        self.assertIn(".spotlight-card", css_body)

        status, _, body = self._call("POST", "/generate", {"source": "dummyjson"})
        self.assertEqual(status, 200)
        self.assertIn("Programs must be written for people to read.", body)
        self.assertIn("Harold Abelson", body)
        self.assertIn("API ID: 101", body)

        status, _, body = self._call("POST", "/generate", {"source": "zenquotes"})
        self.assertEqual(status, 200)
        self.assertNotIn("<script>alert('xss')</script>", body)
        self.assertIn("&lt;script&gt;alert(&#39;xss&#39;)&lt;/script&gt;", body)

        saved = database.list_quotes(self.db_path)
        self.assertEqual(len(saved), 2)

        status, _, _ = self._call(
            "POST",
            f"/history/{saved[1].id}/favorite",
            {"source": "auto"},
        )
        self.assertEqual(status, 200)

        status, _, filtered = self._call("GET", "/?favorites=1")
        self.assertEqual(status, 200)
        history_section = filtered.split('<ol class="history-list">', 1)[1]
        self.assertIn("Harold Abelson", history_section)
        self.assertNotIn("Test Author", history_section)

        status, _, searched = self._call("GET", "/?q=Abelson")
        self.assertEqual(status, 200)
        searched_history = searched.split('<ol class="history-list">', 1)[1]
        self.assertIn("Harold Abelson", searched_history)
        self.assertNotIn("Test Author", searched_history)

        status, _, spotlighted = self._call("GET", f"/?quote_id={saved[1].id}")
        self.assertEqual(status, 200)
        spotlight_card = spotlighted.split('<article class="spotlight-card">', 1)[1].split("</article>", 1)[0]
        self.assertIn("Harold Abelson", spotlight_card)

        self.should_fail = True
        status, _, err_body = self._call("POST", "/generate", {"source": "auto"})
        self.assertEqual(status, 200)
        self.assertIn("Simulated upstream failure", err_body)

        status, _, _ = self._call(
            "POST",
            f"/history/{saved[0].id}/delete",
            {"source": "auto"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(database.list_quotes(self.db_path)), 1)

        status, _, cleared_body = self._call("POST", "/history/clear", {})
        self.assertEqual(status, 200)
        self.assertIn("No quotes saved yet", cleared_body)
        self.assertEqual(database.list_quotes(self.db_path), [])


if __name__ == "__main__":
    unittest.main()
