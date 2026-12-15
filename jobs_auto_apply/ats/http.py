"""Small JSON-over-HTTP helper for the public job APIs (stdlib only)."""

from __future__ import annotations

import html
import json
import logging
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

logger = logging.getLogger("job_apply")

_HEADERS = {"User-Agent": "Mozilla/5.0 (jobs-auto-apply)", "Accept": "application/json"}


def page_title(url: str, *, timeout: float = 20.0) -> str | None:
    """The HTML <title> of a page, or None when it cannot be read."""
    try:
        with urlopen(Request(url, headers={**_HEADERS, "Accept": "text/html"}), timeout=timeout) as response:
            head = response.read(200_000).decode("utf-8", "replace")
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        return None
    match = re.search(r"<title[^>]*>(.*?)</title>", head, re.I | re.S)
    return html.unescape(match.group(1)).strip() if match else ""


class FetchError(Exception):
    """The resource could not be read this time (network, rate limit, server error): not proof it is gone."""


def get_json(url: str, *, timeout: float = 20.0, strict: bool = False) -> Any | None:
    """Parsed JSON, or None when the resource does not exist or cannot be read.

    With ``strict``, only a 404 gives None; any other failure raises ``FetchError``.
    """
    try:
        with urlopen(Request(url, headers=_HEADERS), timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8", "replace"))
    except HTTPError as exc:
        if exc.code == 404:
            return None
        logger.debug("GET %s -> HTTP %s", url, exc.code)
        if strict:
            raise FetchError(f"HTTP {exc.code}") from exc
        return None
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        logger.debug("GET %s failed: %s", url, exc)
        if strict:
            raise FetchError(str(exc)) from exc
        return None
