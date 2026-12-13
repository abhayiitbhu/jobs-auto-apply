"""Hirist job page JD extraction."""

from __future__ import annotations

import asyncio

from jobs_auto_apply.hirist.apply import _page_jd

JD = "Job Description: build retrieval pipelines in Python and FastAPI. " * 5


class _Locator:
    def __init__(self, text: str | None) -> None:
        self._text = text

    @property
    def first(self) -> _Locator:
        return self

    async def count(self) -> int:
        return 0 if self._text is None else 1

    async def inner_text(self) -> str:
        return self._text or ""


class _Page:
    """Mirrors the live page: hashed MUI classes, JD marked only by a test id."""

    def locator(self, selector: str) -> _Locator:
        return _Locator(JD if selector == '[data-testid="job-description-container"]' else None)


def test_reads_jd_from_test_id_container() -> None:
    assert asyncio.run(_page_jd(_Page(), body_fallback=False)) == JD.strip()
