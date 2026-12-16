"""Country-limited remote jobs, weighted skills and Claude's fit check."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from jobs_auto_apply.ats.platform import choose_jobs
from jobs_auto_apply.fit_check import FitCheckUnavailable, ask_claude_cli, check_fit, parse_verdicts
from jobs_auto_apply.jd_match import jd_skip_reason, remote_country_limit, skill_score
from jobs_auto_apply.utils import JobListing

BLURB = (
    "We empower millions of developers worldwide. You will work with customers globally. Offices in the US and India."
)


@pytest.mark.parametrize(
    "location",
    [
        "Remote - US",
        "Remote, United Kingdom",
        "Remote - Poland",
        "Germany - Remote",
        "Remote - EMEA",
        "US / Canada (Remote)",
    ],
)
def test_country_limited_remote_is_skipped(location):
    assert remote_country_limit(BLURB, {"location": location})


@pytest.mark.parametrize(
    ("location", "jd"),
    [
        ("Remote", BLURB),
        ("", BLURB),
        ("Remote (Worldwide)", BLURB),
        ("Remote - US, India", BLURB),
        ("Remote - APAC", BLURB),
        ("Pune, India", BLURB),
        ("London, UK", BLURB),  # onsite: the sponsorship rule handles it
        ("Remote - US", "You can work from anywhere."),
        ("Remote - US", "We are hiring in India too."),
        ("Remote - US", "We offer visa sponsorship."),
    ],
)
def test_open_remote_is_kept(location, jd):
    assert remote_country_limit(jd, {"location": location}) is None


@pytest.mark.parametrize(
    "jd",
    [
        "Work from anywhere in the US.",
        "We offer relocation assistance.",
        "We offer relocation assistance. No visa sponsorship.",
    ],
)
def test_us_only_wording_does_not_lift_the_limit(jd):
    assert remote_country_limit(jd, {"location": "Remote - US"})


def test_limit_read_from_jd_when_location_is_bare():
    assert remote_country_limit("You must be based in the United States.", {"location": "Remote"})


def test_jd_skip_reason_names_the_country():
    config = SimpleNamespace(application=SimpleNamespace(min_jd_score=0.65))
    with patch("jobs_auto_apply.jd_match.resume_jd_score", return_value=0.9):
        reason = jd_skip_reason(config, "ML Engineer", BLURB, meta={"location": "Remote - US", "remote": True})
    assert reason == "remote only within Remote - US"


WEIGHTS = {"LLM": 3, "RAG": 3, "Python": 1.5, "Docker": 0.5, "Kubernetes": 0.5, "Platform Engineering": 0.5}
SKILLS = list(WEIGHTS)


def test_generic_skills_count_less_than_specialty():
    devops = skill_score("Python Docker Kubernetes platform engineering", SKILLS, WEIGHTS)
    genai = skill_score("Python LLM RAG Docker", SKILLS, WEIGHTS)
    assert devops < 0.5 < 0.75 < genai


def test_no_full_marks_after_four_matches():
    four = skill_score("LLM RAG Python Docker", SKILLS, WEIGHTS)
    assert four < skill_score("LLM RAG Python Docker Kubernetes", SKILLS, WEIGHTS) < 1
    assert skill_score("Salesforce", SKILLS, WEIGHTS) == 0


GOOD = {
    "id": 1,
    "missing_must_haves": [],
    "years_required": 5,
    "location_ok": True,
    "match": "strong",
    "reason": "fits",
}


def _job(title="GenAI Engineer"):
    return JobListing(
        job_id=title,
        title=title,
        company=title,
        url="u",
        source="ats",
        description="LLM work",
        meta={"location": "Remote"},
    )


def _config(tmp_path, **ats):
    (tmp_path / "profile").mkdir(exist_ok=True)
    (tmp_path / "profile" / "resume_facts.yaml").write_text("total_experience_years: 4.5", encoding="utf-8")
    return SimpleNamespace(
        base_dir=Path(tmp_path),
        applied_jobs_path=Path(tmp_path) / "applied.json",
        ats=SimpleNamespace(**{"claude_fit_check": True, "fit_check_model": "opus", "fit_check_batch_size": 20, **ats}),
        profile=SimpleNamespace(years_experience=4.5),
        application=SimpleNamespace(daily_caps={"ats": 30}, daily_cap_per_platform=30, min_jd_score=0.65),
    )


def _ask(*rows):
    return lambda _system, _prompt: json.dumps(list(rows))


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({}, None),
        ({"missing_must_haves": ["Azure", "Terraform"]}, "missing Azure, Terraform"),
        ({"years_required": 8}, "8+ years"),
        ({"years_required": None}, None),
        ({"location_ok": False}, "location"),
        ({"match": "partial"}, "only a partial match"),
        ({"match": "weak"}, "only a weak match"),
    ],
)
def test_verdict_decides(tmp_path, change, expected):
    reason = check_fit(_config(tmp_path), [_job()], ask=_ask({**GOOD, **change}))["GenAI Engineer"]
    assert reason is None if expected is None else expected in reason


def test_one_call_for_all_jobs_and_verdicts_matched_by_id(tmp_path):
    calls = []

    def ask(system, prompt):
        calls.append((system, prompt))
        return json.dumps([{**GOOD, "id": 2, "location_ok": False}, {**GOOD, "id": 1}])

    out = check_fit(_config(tmp_path), [_job("A"), _job("B"), _job("C")], ask=ask)
    assert len(calls) == 1
    assert out["A"] is None
    assert "location" in out["B"]
    assert "C" not in out  # no verdict is not an approval


@pytest.mark.parametrize(
    "reply",
    [
        "",
        "Looks great, apply!",
        "[broken",
        '[{"id": 1, "missing_must_haves": []}]',
        json.dumps([{**GOOD, "id": 9}]),
        json.dumps([{k: v for k, v in GOOD.items() if k != "match"}]),
        json.dumps([GOOD, {**GOOD, "location_ok": False}]),
    ],
)
def test_unusable_reply_is_not_an_approval(reply):
    assert parse_verdicts(reply, 1) == {}


def test_contact_details_are_not_sent(tmp_path):
    config = _config(tmp_path)
    facts = tmp_path / "profile" / "resume_facts.yaml"
    facts.write_text("email: a@b.c\nphone: '123456'\ntotal_experience_years: 4.5", encoding="utf-8")
    sent = []
    check_fit(config, [_job()], ask=lambda system, prompt: sent.append(system + prompt) or "[]")
    assert "a@b.c" not in sent[0] and "123456" not in sent[0] and "4.5" in sent[0]


def test_cli_call_does_not_see_the_proxy(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://proxy.invalid")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "secret")
    done = SimpleNamespace(returncode=0, stdout=json.dumps({"is_error": False, "result": "[]"}), stderr="")
    with patch("jobs_auto_apply.fit_check.subprocess.run", return_value=done) as run:
        assert ask_claude_cli("opus", "s", "p") == "[]"
    assert not [k for k in run.call_args.kwargs["env"] if k.startswith("ANTHROPIC_")]


def test_cli_error_is_unavailable():
    done = SimpleNamespace(returncode=0, stdout=json.dumps({"is_error": True, "result": "limit"}), stderr="")
    with (
        patch("jobs_auto_apply.fit_check.subprocess.run", return_value=done),
        pytest.raises(FitCheckUnavailable, match="limit"),
    ):
        ask_claude_cli("opus", "s", "p")


def test_check_can_be_switched_off(tmp_path):
    assert check_fit(_config(tmp_path, claude_fit_check=False), [_job()]) == {"GenAI Engineer": None}


def _choose(tmp_path, jobs, check, **ats):
    remembered = []
    with (
        patch("jobs_auto_apply.pacing.applied_today", return_value=0),
        patch("jobs_auto_apply.salary.salary_skip_reason", return_value=None),
        patch("jobs_auto_apply.jd_match.jd_skip_reason", return_value=None),
        patch("jobs_auto_apply.fit_check.check_fit", side_effect=check),
        patch("jobs_auto_apply.ats.platform.unknown_only", side_effect=lambda _c, jobs: jobs),
        patch("jobs_auto_apply.ats.platform.remember", side_effect=lambda _c, job, _r: remembered.append(job.title)),
    ):
        picked = choose_jobs(_config(tmp_path, **ats), jobs, score=lambda _jd: 0.9)
    return [j.title for j in picked], remembered


def test_choose_jobs_drops_misfits_and_holds_unchecked_jobs(tmp_path):
    verdicts = {"Misfit": "Claude fit check: missing Azure", "Fit": None}
    picked, remembered = _choose(tmp_path, [_job("Held"), _job("Misfit"), _job("Fit")], lambda _c, _jobs: verdicts)
    assert picked == ["Fit"]
    assert remembered == ["Misfit"]


def test_choose_jobs_checks_in_batches_of_20(tmp_path):
    sizes = []

    def check(_config, jobs):
        sizes.append(len(jobs))
        return {job.job_id: None for job in jobs}

    picked, _ = _choose(tmp_path, [_job(f"J{n}") for n in range(45)], check)
    assert sizes == [20, 20, 5]
    assert len(picked) == 45


def test_choose_jobs_applies_to_nothing_when_claude_is_down(tmp_path):
    def down(_config, _jobs):
        raise FitCheckUnavailable("down")

    assert _choose(tmp_path, [_job("A")], down) == ([], [])


JD_WITH_SECTIONS = """Acme builds the future of payments for millions of merchants worldwide. Founded in 2015, we are
backed by top investors and love our culture of ownership, craft and kindness in everything we ship.

What you'll do:
- Build Python services and LLM pipelines that serve millions of requests a day
- Own the design, rollout and on-call of the retrieval and ranking backend end to end
- Work with product to turn vague asks into small, shipped, measured changes every week

Requirements:
- 4+ years building backend systems in Python or Go, with Postgres and Kafka in production
- Hands-on experience shipping LLM features: prompting, evals, retrieval, guardrails
- Remote from anywhere in APAC; we sponsor visas for those who want to relocate

Benefits:
- Unlimited PTO, a home office budget, free lunches and gym membership

About Acme
We are a team of 200 people across 12 countries.

Equal Opportunity Employer
Acme does not discriminate on any basis protected by law.
"""


def test_claude_gets_duties_and_requirements_only():
    from jobs_auto_apply.fit_check import requirements_text

    text = requirements_text(JD_WITH_SECTIONS)
    assert "Python services and LLM pipelines" in text and "4+ years" in text
    assert "Remote from anywhere in APAC" in text
    for dropped in ("investors", "Unlimited PTO", "200 people", "discriminate"):
        assert dropped not in text


def test_jd_without_headings_is_sent_whole():
    from jobs_auto_apply.fit_check import requirements_text

    post = "Acme | Backend Engineer | REMOTE\nWe need Python and Kafka. Unlimited PTO. Email jobs@acme.io"
    assert requirements_text(post) == post


def test_posting_prompt_is_trimmed(tmp_path):
    sent = []
    job = JobListing(job_id="x", title="Backend", company="Acme", url="u", source="ats", description=JD_WITH_SECTIONS)
    check_fit(_config(tmp_path), [job], ask=lambda system, prompt: sent.append(prompt) or "[]")
    assert "Unlimited PTO" not in sent[0] and "4+ years" in sent[0]
