"""Entry point for the web access MCP server."""

from __future__ import annotations

import argparse

from .server import DEFAULT_MAX_BYTES, DEFAULT_MAX_REDIRECTS, DEFAULT_TIMEOUT_MS, build_server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="mind.websearch")
    parser.add_argument("--searxng-url", required=True, help="search endpoint, e.g. http://host:port")
    parser.add_argument("--timeout-ms", type=int, default=DEFAULT_TIMEOUT_MS)
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    parser.add_argument("--max-redirects", type=int, default=DEFAULT_MAX_REDIRECTS)
    args = parser.parse_args(argv)
    server = build_server(
        args.searxng_url,
        timeout_ms=args.timeout_ms,
        max_bytes=args.max_bytes,
        max_redirects=args.max_redirects,
    )
    server.run("stdio")


if __name__ == "__main__":
    main()
