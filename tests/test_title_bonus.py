from types import SimpleNamespace

import pytest

from jobs_auto_apply.jd_match import TITLE_BONUS, title_bonus

CONFIG = SimpleNamespace(
    profile=SimpleNamespace(
        core_skills=["Java", "Spring Boot", "Python", "LLM", "Generative AI", "AWS", "Docker", "Redis"],
        skill_weights={"Java": 2, "Python": 1.5, "LLM": 3, "Generative AI": 3, "AWS": 0.5, "Docker": 0.5, "Redis": 1},
        target_roles=["AI Engineer", "Platform Engineer", "Forward Deployed Engineer"],
    )
)


@pytest.mark.parametrize(
    "title",
    [
        "Sr Java Developer",
        "Senior Python Engineer",
        "Backend SDE II",
        "Senior AI Engineer",
        "GenAI Engineer",
        "Lead Java Engineer - IC Role",
        "Senior Platform Engineer",
    ],
)
def test_stack_titles_get_bonus(title):
    assert title_bonus(CONFIG, title) == TITLE_BONUS


@pytest.mark.parametrize(
    "title",
    [
        "Oracle SOA developer",
        "PHP Fullstack Developer",
        "Forward Deployed Construction Engineer",
        "JavaScript Developer",
        "AWS DevOps Engineer",
        "Docker Redis Admin",
        "",
    ],
)
def test_other_titles_get_none(title):
    assert title_bonus(CONFIG, title) == 0.0


def test_no_profile_is_no_bonus():
    assert title_bonus(SimpleNamespace(), "Java Developer") == 0.0
