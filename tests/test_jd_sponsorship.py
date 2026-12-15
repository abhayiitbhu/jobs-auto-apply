from types import SimpleNamespace
from unittest.mock import patch

import pytest

from jobs_auto_apply.jd_match import SPONSOR_BONUS, jd_skip_reason, sponsorship_signal


@pytest.mark.parametrize(
    "jd",
    [
        "We are unable to sponsor visas for this role.",
        "Note: no visa sponsorship is available.",
        "This position does not offer visa sponsorship.",
        "Candidates must be able to work without requiring sponsorship.",
        "Sponsorship is not available for this position.",
        "We will not sponsor work visas.",
        "Open to U.S. citizens only.",
        "You must be authorized to work in the United States.",
        "Visa sponsorship: No",
    ],
)
def test_no_sponsorship_detected(jd):
    assert sponsorship_signal(jd) == "none"


@pytest.mark.parametrize(
    "jd",
    [
        "We offer visa sponsorship and relocation support to Berlin.",
        "Relocation package provided.",
        "We sponsor work visas for strong candidates.",
        "Visa sponsorship available.",
        "Full relocation assistance to Tokyo.",
    ],
)
def test_sponsorship_offered_detected(jd):
    assert sponsorship_signal(jd) == "offered"


@pytest.mark.parametrize(
    "jd",
    [
        "Backend role in Bengaluru, hybrid.",
        "Must be authorized to work in India.",
        "",
    ],
)
def test_neutral(jd):
    assert sponsorship_signal(jd) is None


def _config(minimum=0.55):
    return SimpleNamespace(application=SimpleNamespace(min_jd_score=minimum))


def test_skip_when_no_sponsorship_even_with_high_score():
    with patch("jobs_auto_apply.jd_match.resume_jd_score", return_value=0.9):
        reason = jd_skip_reason(
            _config(), "Backend Engineer", "We are unable to sponsor visas.", meta={"location": "London, UK"}
        )
    assert reason and "sponsor" in reason


@pytest.mark.parametrize(
    "meta",
    [
        {"location": "Remote (Worldwide)"},
        {"location": "Remote - India or Germany", "remote": True},
        {"location": "Bengaluru, India"},
        {"location": ""},
        None,
    ],
)
def test_no_sponsorship_moot_when_no_visa_needed(meta):
    with patch("jobs_auto_apply.jd_match.resume_jd_score", return_value=0.9):
        assert jd_skip_reason(_config(), "Backend Engineer", "We do not offer visa sponsorship.", meta=meta) is None


def test_min_score_zero_disables_sponsorship_skip():
    jd = "Must be authorized to work in the US."
    assert jd_skip_reason(_config(0), "Backend Engineer", jd, meta={"location": "New York, US"}) is None


def test_bonus_lifts_sponsoring_job_over_cutoff():
    jd = "Visa sponsorship available. Python backend."
    with patch("jobs_auto_apply.jd_match.resume_jd_score", return_value=0.55 - SPONSOR_BONUS / 2):
        assert jd_skip_reason(_config(), "Backend Engineer", jd) is None


def test_no_bonus_without_sponsorship():
    with patch("jobs_auto_apply.jd_match.resume_jd_score", return_value=0.52):
        assert jd_skip_reason(_config(), "Backend Engineer", "Python backend role.") is not None


def test_approved_job_never_skipped():
    assert jd_skip_reason(_config(), "Backend Engineer", "We cannot sponsor visas.", approved=True) is None


def test_sponsor_tag_logged_only_for_offers(caplog):
    import logging

    with (
        patch("jobs_auto_apply.jd_match.resume_jd_score", return_value=0.9),
        caplog.at_level(logging.INFO, logger="job_apply"),
    ):
        jd_skip_reason(_config(), "Backend Engineer", "We cannot sponsor visas.", meta={"location": "Remote"})
    assert "+sponsor" not in caplog.text
