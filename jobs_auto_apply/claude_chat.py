"""Minimal Anthropic Messages API chat model, used when ``llm.provider`` is ``anthropic``.

Exposes ``invoke(messages)`` like the LangChain chat models it stands in for.
The endpoint and key come from ANTHROPIC_BASE_URL and ANTHROPIC_AUTH_TOKEN
(or ANTHROPIC_API_KEY), normally set in ``.env``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("job_apply")
_RETRY_STATUS = {408, 429, 500, 502, 503, 504, 529}
# PAN and UAN never leave the machine; forms get them from rules, not the model.
_ID_NUMBERS = re.compile(r"\b(?:[A-Z]{5}\d{4}[A-Z]|\d{12})\b")


def _redact(text: str) -> str:
    return _ID_NUMBERS.sub("[redacted]", text)


def _content(content: Any) -> Any:
    """Redact text; a list of blocks (with cache_control) passes through block by block."""
    if isinstance(content, list):
        return [{**b, "text": _redact(b["text"])} if b.get("type") == "text" else b for b in content]
    return _redact(str(content))


@dataclass
class Reply:
    content: str


class ClaudeChat:
    def __init__(self, model: str, *, max_tokens: int, timeout: int = 90) -> None:
        self.model = model
        self.max_tokens = max_tokens
        self.timeout = timeout

    def invoke(self, messages: list[Any]) -> Reply:
        token = os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
        if not token:
            raise RuntimeError("Set ANTHROPIC_AUTH_TOKEN in .env to use llm.provider: anthropic")
        base = (os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")
        system = "\n\n".join(_redact(str(m.content)) for m in messages if m.type == "system")
        body = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": _content(m.content)} for m in messages if m.type != "system"],
        }
        headers = {
            "content-type": "application/json",
            "anthropic-version": "2023-06-01",
            "user-agent": "jobs-auto-apply",
        }
        if os.environ.get("ANTHROPIC_AUTH_TOKEN"):
            headers["authorization"] = f"Bearer {token}"
        else:
            headers["x-api-key"] = token
        request = urllib.request.Request(f"{base}/v1/messages", data=json.dumps(body).encode(), headers=headers)
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    data = json.load(response)
                break
            except urllib.error.HTTPError as exc:
                if exc.code not in _RETRY_STATUS or attempt == 2:
                    raise
            except OSError:  # unreachable, timed out, or the connection dropped mid-reply
                if attempt == 2:
                    raise
            time.sleep(2 * (attempt + 1))
        usage = data.get("usage") or {}
        logger.info(
            "Claude usage: in=%s cache_write=%s cache_read=%s out=%s",
            usage.get("input_tokens"),
            usage.get("cache_creation_input_tokens"),
            usage.get("cache_read_input_tokens"),
            usage.get("output_tokens"),
        )
        return Reply("".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text"))
