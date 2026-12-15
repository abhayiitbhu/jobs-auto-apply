import json

from jobs_auto_apply.answers.validation import saved_answer_fits_field
from jobs_auto_apply.pending_questions import pending_questions_path, queue_unanswered

AGREEMENT = (
    "Are you subject to any employment agreements and/or post-employment restrictions "
    "with your current employer or a past employer?"
)


def test_company_name_does_not_fill_yes_no_dropdown():
    field = {"label": AGREEMENT, "kind": "select", "options": ["Yes", "No"]}
    assert not saved_answer_fits_field("KNS Group", field)


def test_yes_fills_yes_no_dropdown():
    field = {"label": AGREEMENT, "kind": "select", "options": ["Yes", "No"]}
    assert saved_answer_fits_field("No", field)


def test_dropdown_without_options_still_takes_text():
    field = {"label": "Current employer", "kind": "select", "options": []}
    assert saved_answer_fits_field("KNS Group", field)


def test_why_fit_question_never_queued(tmp_path):
    added = queue_unanswered(
        tmp_path,
        source="ats",
        job_title="Backend Engineer",
        company="Oscilar",
        job_url="https://example.com/job",
        labels=["Please share a non-AI version of why you are a great fit for this role and Oscilar."],
        fields_by_label={},
    )
    assert added == 0


def test_stale_why_fit_entry_dropped_on_load(tmp_path):
    path = pending_questions_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "questions": {
                    "a": {"question": "Why are you a great fit for this role?", "key": "a", "jobs": []},
                    "b": {"question": "Do you contribute to open source repos?", "key": "b", "jobs": []},
                }
            }
        ),
        encoding="utf-8",
    )
    queue_unanswered(tmp_path, source="ats", job_title="t", company="c", job_url="u", labels=["Do you speak Japanese?"])
    kept = {q["question"] for q in json.loads(path.read_text())["questions"].values()}
    assert "Why are you a great fit for this role?" not in kept
    assert "Do you contribute to open source repos?" in kept
