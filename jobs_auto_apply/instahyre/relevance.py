"""Relevance gate for Instahyre's modal apply queue.

Instahyre's "View job" modal walks a queue of jobs and the old code clicked Apply on every
one of them. That was tolerable on the personalised ``matching`` feed (Instahyre pre-filters
it), but search feeds return thousands of jobs, so each job must be checked here first, using
the same config-driven rules every other platform uses (role keywords, skills with no
experience, skipped companies) plus the job's required-experience window.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..apply_filters import _known_experience_skills
from ..config import AppConfig
from ..jd_match import jd_skip_reason
from ..role_filter import role_filter_kwargs, should_skip_no_experience_role, should_skip_role
from ..salary import salary_skip_reason
from ..utils import should_skip_company

# "5-7 Years", "5 - 7 yrs", "5 to 7 years"
_EXP_RANGE_RE = re.compile(r"(\d{1,2})\s*(?:-|–|to)\s*(\d{1,2})\s*(?:years?|yrs?)", re.I)
# "6+ years"
_EXP_PLUS_RE = re.compile(r"(\d{1,2})\s*\+\s*(?:years?|yrs?)", re.I)
# How far below the title the experience chip can appear in the modal text.
_HEADER_WINDOW = 500


@dataclass(frozen=True)
class JobPanel:
    """What the open Instahyre job modal tells us about the job."""

    title: str
    company: str
    experience: tuple[int, int] | None = None  # required years (min, max)
    text: str = ""  # whole modal, including the job description
    jd: str = ""  # description section only; empty when not found


def parse_experience(text: str) -> tuple[int, int] | None:
    """Pull a required-experience range out of modal header text, if there is one."""
    match = _EXP_RANGE_RE.search(text or "")
    if match:
        low, high = int(match.group(1)), int(match.group(2))
        return (min(low, high), max(low, high))
    match = _EXP_PLUS_RE.search(text or "")
    if match:
        low = int(match.group(1))
        return (low, low)
    return None


def experience_from_modal_text(text: str, title: str) -> tuple[int, int] | None:
    """Read the experience chip that sits just below the title in the modal header.

    The modal also contains the JD ("6+ years of experience in ..."), so only the window
    right after the title is searched; a miss returns None (and the job is not filtered on
    experience) instead of guessing from the JD.
    """
    if not text:
        return None
    start = text.find(title) if title else -1
    if start < 0:
        return None
    return parse_experience(text[start : start + len(title) + _HEADER_WINDOW])


class RelevanceGate:
    """Decides whether an Instahyre job is worth applying to; built once per feed run."""

    def __init__(self, config: AppConfig) -> None:
        self._config = config
        self._profile = config.profile
        filters = config.instahyre.filters
        self._exp_min: int | None = getattr(filters, "experience_min", None)
        self._exp_max: int | None = getattr(filters, "experience_max", None)
        self._known_skills = _known_experience_skills(config)

    def skip_reason(self, panel: JobPanel) -> str | None:
        """Why this job should be skipped, or None when it is relevant."""
        profile = self._profile
        if panel.company and should_skip_company(panel.company, profile.skip_companies):
            return f"skipped company {panel.company!r}"

        skip, reason = should_skip_role(panel.title, **role_filter_kwargs(profile))
        if skip:
            return reason

        skip, reason = should_skip_no_experience_role(
            panel.title,
            no_exp_skills=profile.skip_no_experience_skills,
            known_skills=self._known_skills,
        )
        if skip:
            return reason

        if panel.experience is not None:
            low, high = panel.experience
            if self._exp_max is not None and low > self._exp_max:
                return f"needs {low}+ years (max {self._exp_max})"
            if self._exp_min is not None and high < self._exp_min:
                return f"asks only up to {high} years (min {self._exp_min})"
        return salary_skip_reason(self._config, jd=panel.jd) or jd_skip_reason(self._config, panel.title, panel.jd)
