"""Web access tools exposed over MCP: search and fetch. GET only, read only."""

from __future__ import annotations

import asyncio
import json
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

DEFAULT_TIMEOUT_MS = 10_000
DEFAULT_MAX_BYTES = 1_048_576
DEFAULT_MAX_REDIRECTS = 5
MAX_QUERY_CHARS = 512
DEFAULT_MAX_RESULTS = 8
MAX_RESULTS_LIMIT = 15
DEFAULT_MAX_CHARS = 4000
MAX_CHARS_LIMIT = 6000
PAYLOAD_BUDGET_BYTES = 24_576
TITLE_CHARS = 200
URL_CHARS = 2000
SNIPPET_CHARS = 300
ENGINE_CHARS = 40
ANSWERS_LIMIT = 3
ANSWER_CHARS = 300
HTTP_ERROR_THRESHOLD = 400
USER_AGENT = "mind-websearch/0.1"
ALLOWED_SCHEMES = ("http", "https")
HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})
TEXT_TYPES = frozenset({"application/json", "application/xml"})
TEXT_SUFFIXES = ("+json", "+xml")
SKIP_TAGS = frozenset({"script", "style", "noscript", "template"})
BLOCK_TAGS = frozenset(
    {
        "address", "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
        "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6",
        "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section", "table",
        "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
    }
)
PAGE_OPEN = "[web page {url}]"
PAGE_CLOSE = "[end of page]"


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in SKIP_TAGS:
            self._skip += 1
        elif tag in BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._parts.append(data)

    @property
    def text(self) -> str:
        return "".join(self._parts)


def build_server(
    endpoint: str,
    *,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> MCPServer[Any]:
    base = normalize_endpoint(endpoint)
    server: MCPServer[Any] = MCPServer("mind-websearch")

    @server.tool(description="Search the web through the configured search endpoint. Read-only.")
    async def search(query: str, max_results: int = DEFAULT_MAX_RESULTS) -> dict[str, Any]:
        text = query.strip()
        if not text:
            raise ToolError("ERR-WS-003: empty query")
        limit = min(max(1, max_results), MAX_RESULTS_LIMIT)
        page = await _get(
            f"{base}/search",
            params={"q": text[:MAX_QUERY_CHARS], "format": "json"},
            max_bytes=max_bytes,
            timeout_ms=timeout_ms,
            max_redirects=max_redirects,
            transport=transport,
        )
        if page.capped:
            raise ToolError("ERR-WS-002: search response exceeded the byte limit")
        try:
            data = json.loads(_decode(page.body, page.charset))
        except ValueError as exc:
            raise ToolError("ERR-WS-002: search backend returned non-JSON response") from exc
        return _fit_search(_shape_results(data, limit))

    @server.tool(description="Fetch one http(s) URL and return its text. Read-only.")
    async def fetch(url: str, max_chars: int = DEFAULT_MAX_CHARS) -> dict[str, Any]:
        target = _check_url(url)
        limit = min(max(1, max_chars), MAX_CHARS_LIMIT)
        page = await _get(
            target,
            params=None,
            max_bytes=max_bytes,
            timeout_ms=timeout_ms,
            max_redirects=max_redirects,
            transport=transport,
        )
        return _fit_fetch(await _shape_page(page, limit))

    return server


class _Page:
    def __init__(self, url: str, media: str, charset: str | None, body: bytes, capped: bool) -> None:
        self.url = url
        self.media = media
        self.charset = charset
        self.body = body
        self.capped = capped


def normalize_endpoint(raw: str) -> str:
    parts = urlsplit(raw)
    if parts.scheme not in ALLOWED_SCHEMES:
        raise SystemExit(f"mind.websearch: unsupported endpoint scheme: {parts.scheme or '(none)'}")
    if parts.username or parts.password:
        raise SystemExit("mind.websearch: endpoint must not contain credentials")
    if parts.query or parts.fragment:
        raise SystemExit("mind.websearch: endpoint must not contain a query or fragment")
    if not parts.netloc:
        raise SystemExit("mind.websearch: endpoint needs a host")
    return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


def _check_url(raw: str) -> str:
    parts = urlsplit(raw)
    if parts.scheme not in ALLOWED_SCHEMES:
        raise ToolError(f"ERR-WS-004: unsupported scheme: {parts.scheme or '(none)'}")
    if parts.username or parts.password:
        raise ToolError("ERR-WS-004: credentials in url are not allowed")
    if not parts.netloc:
        raise ToolError("ERR-WS-004: url needs a host")
    return raw


def _public(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _client(transport: httpx.AsyncBaseTransport | None, max_redirects: int, timeout_ms: int) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=transport,
        timeout=timeout_ms / 1000,
        follow_redirects=True,
        max_redirects=max_redirects,
        headers={"User-Agent": USER_AGENT},
    )


async def _get(
    url: str,
    *,
    params: dict[str, str] | None,
    max_bytes: int,
    timeout_ms: int,
    max_redirects: int,
    transport: httpx.AsyncBaseTransport | None,
) -> _Page:
    try:
        async with asyncio.timeout(timeout_ms / 1000):
            async with _client(transport, max_redirects, timeout_ms) as client:
                async with client.stream("GET", url, params=params) as response:
                    final_url = str(response.url)
                    if response.status_code >= HTTP_ERROR_THRESHOLD:
                        raise ToolError(f"ERR-WS-001: HTTP {response.status_code} from {_public(final_url)}")
                    body, capped = await _read_capped(response, max_bytes)
                    return _Page(
                        final_url,
                        _media_type(response.headers.get("content-type")),
                        response.charset_encoding,
                        body,
                        capped,
                    )
    except ToolError:
        raise
    except httpx.TooManyRedirects as exc:
        raise ToolError("ERR-WS-005: too many redirects") from exc
    except httpx.UnsupportedProtocol as exc:
        reason = exc.request.url.scheme if exc.request is not None else "unknown"
        raise ToolError(f"ERR-WS-004: unsupported scheme: {reason}") from exc
    except TimeoutError as exc:
        raise ToolError("ERR-WS-003: TimeoutError: total deadline exceeded") from exc
    except httpx.HTTPError as exc:
        raise ToolError(f"ERR-WS-003: {type(exc).__name__}: {exc}") from exc


async def _read_capped(response: httpx.Response, max_bytes: int) -> tuple[bytes, bool]:
    buffer = bytearray()
    async for chunk in response.aiter_bytes():
        room = max_bytes - len(buffer)
        if room <= 0 or len(chunk) > room:
            buffer.extend(chunk[: max(0, room)])
            return bytes(buffer), True
        buffer.extend(chunk)
    return bytes(buffer), False


def _media_type(raw: str | None) -> str:
    if not raw:
        return ""
    return raw.split(";", 1)[0].strip().lower()


def _is_text_type(media: str) -> bool:
    return media.startswith("text/") or media in TEXT_TYPES or media.endswith(TEXT_SUFFIXES)


async def _shape_page(page: _Page, limit: int) -> dict[str, Any]:
    if not page.media:
        raise ToolError("ERR-WS-004: unsupported content-type: (none)")
    if page.media in HTML_TYPES:
        content = await asyncio.to_thread(_html_to_text, _decode(page.body, page.charset))
    elif _is_text_type(page.media):
        content = _decode(page.body, page.charset)
    else:
        raise ToolError(f"ERR-WS-004: unsupported content-type: {page.media}")
    opened = PAGE_OPEN.format(url=_public(page.url))
    room = max(0, limit - len(opened) - len(PAGE_CLOSE) - 2)
    truncated = page.capped or len(content) > room
    return {
        "url": page.url,
        "content_type": page.media,
        "text": f"{opened}\n{content[:room]}\n{PAGE_CLOSE}",
        "truncated": truncated,
        "bytes": len(page.body),
    }


def _decode(body: bytes, charset: str | None) -> str:
    if charset:
        try:
            return body.decode(charset)
        except (LookupError, UnicodeDecodeError):
            pass
    return body.decode("utf-8", errors="replace")


def _html_to_text(raw: str) -> str:
    parser = _TextExtractor()
    parser.feed(raw)
    parser.close()
    lines = [" ".join(line.split()) for line in parser.text.splitlines()]
    return "\n".join(line for line in lines if line)


def _shape_results(data: Any, limit: int) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {"items": [], "answers": [], "truncated": False}
    results = data.get("results")
    items: list[dict[str, str]] = []
    total = len(results) if isinstance(results, list) else 0
    if isinstance(results, list):
        for entry in results[:limit]:
            if not isinstance(entry, dict):
                continue
            items.append(
                {
                    "title": _text(entry.get("title"))[:TITLE_CHARS],
                    "url": _text(entry.get("url"))[:URL_CHARS],
                    "snippet": _text(entry.get("content"))[:SNIPPET_CHARS],
                    "engine": _text(entry.get("engine"))[:ENGINE_CHARS],
                }
            )
    answers = [_text(item)[:ANSWER_CHARS] for item in _answers(data.get("answers"))]
    return {"items": items, "answers": answers[:ANSWERS_LIMIT], "truncated": total > limit}


def _answers(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, str)]


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _payload_bytes(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False).encode())


def _fit_search(payload: dict[str, Any]) -> dict[str, Any]:
    while _payload_bytes(payload) > PAYLOAD_BUDGET_BYTES and payload["items"]:
        payload["items"].pop()
        payload["truncated"] = True
    return payload


def _fit_fetch(payload: dict[str, Any]) -> dict[str, Any]:
    while _payload_bytes(payload) > PAYLOAD_BUDGET_BYTES and payload["text"]:
        overflow = _payload_bytes(payload) - PAYLOAD_BUDGET_BYTES
        payload["text"] = payload["text"][: max(0, len(payload["text"]) - overflow)]
        payload["truncated"] = True
    return payload
