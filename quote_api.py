"""External quote API integration and payload normalization."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable
import requests


class QuoteAPIError(Exception):
    """Raised when fetching or parsing a quote from an external API fails."""


@dataclass(frozen=True)
class FetchedQuote:
    """Normalized quote record returned by an external provider."""

    text: str
    author: str
    source_api: str
    external_id: str | None = None


@dataclass(frozen=True)
class ProviderSpec:
    """Configuration and parser for a single external quote API."""

    key: str
    label: str
    url: str
    parser: Callable[[Any], FetchedQuote]


def _clean_text(value: Any) -> str:
    """Normalize whitespace in external text fields."""
    if not isinstance(value, str):
        return ""
    return " ".join(value.split()).strip()


def _parse_dummyjson(payload: Any) -> FetchedQuote:
    """Parse a response from https://dummyjson.com/quotes/random."""
    if not isinstance(payload, dict):
        raise QuoteAPIError("DummyJSON returned an unexpected payload type.")

    text = _clean_text(payload.get("quote"))
    if not text:
        raise QuoteAPIError("DummyJSON response did not contain a quote.")

    author = _clean_text(payload.get("author")) or "Unknown"
    raw_id = payload.get("id")
    external_id = str(raw_id) if raw_id is not None else None
    return FetchedQuote(
        text=text,
        author=author,
        source_api="DummyJSON",
        external_id=external_id,
    )


def _parse_zenquotes(payload: Any) -> FetchedQuote:
    """Parse a response from https://zenquotes.io/api/random."""
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
        raise QuoteAPIError("ZenQuotes returned an unexpected payload structure.")

    item = payload[0]
    text = _clean_text(item.get("q"))
    if not text:
        raise QuoteAPIError("ZenQuotes response did not contain a quote.")

    author = _clean_text(item.get("a")) or "Unknown"
    return FetchedQuote(
        text=text,
        author=author,
        source_api="ZenQuotes",
        external_id=None,
    )


PROVIDERS: dict[str, ProviderSpec] = {
    "dummyjson": ProviderSpec(
        key="dummyjson",
        label="DummyJSON Quotes API",
        url="https://dummyjson.com/quotes/random",
        parser=_parse_dummyjson,
    ),
    "zenquotes": ProviderSpec(
        key="zenquotes",
        label="ZenQuotes API",
        url="https://zenquotes.io/api/random",
        parser=_parse_zenquotes,
    ),
}

DEFAULT_PROVIDER_ORDER = ("dummyjson", "zenquotes")


def _fetch_from_provider(spec: ProviderSpec, timeout: float = 6.0) -> FetchedQuote:
    """Perform an HTTP GET request to a configured provider and normalize its output."""
    try:
        response = requests.get(
            spec.url,
            timeout=timeout,
            headers={"Accept": "application/json", "User-Agent": "QuoteHistoryApp/1.0"},
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise QuoteAPIError(f"{spec.label} request failed: {exc}") from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise QuoteAPIError(f"{spec.label} returned invalid JSON.") from exc

    return spec.parser(payload)


def fetch_random_quote(source: str = "auto", timeout: float = 6.0) -> FetchedQuote:
    """Fetch a random quote from the requested external API (or auto-fallback)."""
    normalized_source = (source or "auto").strip().lower()

    if normalized_source == "auto":
        errors: list[str] = []
        for provider_key in DEFAULT_PROVIDER_ORDER:
            spec = PROVIDERS[provider_key]
            try:
                return _fetch_from_provider(spec, timeout=timeout)
            except QuoteAPIError as exc:
                errors.append(str(exc))
        raise QuoteAPIError("All quote APIs failed: " + " | ".join(errors))

    spec = PROVIDERS.get(normalized_source)
    if spec is None:
        raise QuoteAPIError(f"Unsupported quote provider: {normalized_source}")

    return _fetch_from_provider(spec, timeout=timeout)
