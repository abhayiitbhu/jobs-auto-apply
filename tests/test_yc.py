import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.utils import JobListing
from jobs_auto_apply.yc import (
    choose_jobs,
    founder_note,
    listings_from_companies,
    next_window,
    record_limit,
    skip_reason,
    slots_left,
)

PAYLOAD = {
    "companies": [
        {"name": "Radical", "jobs": []},
        {
            "name": "Zip",
            "jobs": [
                {
                    "id": 87516,
                    "state": "visible",
                    "job_type": "fulltime",
                    "title": "Software Engineer, Identity",
                    "description": "Build identity",
                    "pretty_salary_range": "$140K - $190K",
                    "min_experience": 3,
                    "show_path": "https://www.workatastartup.com/jobs/87516",
                }
            ],
        },
    ]
}


def _config(years=5):
    return SimpleNamespace(profile=SimpleNamespace(years_experience=years, skip_companies=[]))


class YcTest(unittest.TestCase):
    def test_listing(self):
        [job] = listings_from_companies(PAYLOAD, _config())
        self.assertEqual((job.job_id, job.company, job.source), ("87516", "Zip", "workatastartup"))
        self.assertEqual(job.description, "Build identity")
        self.assertEqual(job.meta["listed_salary"], "$140K - $190K")

    def test_internship_is_left_out(self):
        intern = {**PAYLOAD["companies"][1]["jobs"][0], "job_type": "intern"}
        self.assertEqual(listings_from_companies({"companies": [{"name": "Zip", "jobs": [intern]}]}, _config()), [])

    def test_too_senior(self):
        self.assertEqual(listings_from_companies(PAYLOAD, _config(years=0.5)), [])

    def test_skip_reasons(self):
        ok = {"appliedToCompany": None, "appliedJobIds": [], "locationEligible": True, "customQuestions": []}
        self.assertIsNone(skip_reason(ok, "87516"))
        for change in (
            {"appliedToCompany": {"x": 1}},
            {"appliedJobIds": [87516]},
            {"locationEligible": False},
            {"customQuestions": [{"q": "why"}]},
        ):
            self.assertIsNotNone(skip_reason({**ok, **change}, "87516"), change)

    def test_note_falls_back_when_model_writes_a_cover_letter(self):
        job = JobListing(job_id="1", title="Engineer", company="Zip", url="u", source="x", description="Python")
        config = SimpleNamespace(profile=SimpleNamespace(core_skills=["Python"]), base_dir=".")
        facts = SimpleNamespace(name="Asha Rao", experience=[{"title": "Developer", "company": "Acme"}])
        with (
            patch("jobs_auto_apply.yc.load_resume_facts", return_value=facts),
            patch("jobs_auto_apply.llm_answers.generate_founder_note_llm", return_value="word " * 200),
        ):
            note = founder_note(config, job, "Lu")
        self.assertTrue(note.startswith("Hi Lu,"))
        self.assertTrue(note.endswith("Asha"))
        self.assertLessEqual(len(note.split()), 100)

    def test_note_keeps_a_short_model_reply(self):
        job = JobListing(job_id="1", title="Engineer", company="Zip", url="u", source="x")
        reply = "Hi Lu,\n\nI built a **RAG** assistant and like what Zip does. Open to a short chat?\n\nAsha"
        with patch("jobs_auto_apply.llm_answers.generate_founder_note_llm", return_value=reply):
            self.assertEqual(founder_note(SimpleNamespace(), job, "Lu"), reply.replace("**", ""))


class QuotaTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.now = datetime(2026, 12, 14, 4, 0, tzinfo=UTC)
        self.config = SimpleNamespace(
            base_dir=self.dir,
            applied_jobs_path=self.dir / "applied.json",
            application=SimpleNamespace(min_inr_salary_lpa=0, skip_ineligible_salary=False),
        )

    def _sent(self, *hours_ago, source="workatastartup"):
        history = [
            {
                "source": source,
                "status": "applied",
                "company": f"Co{i}",
                "applied_at": (self.now - timedelta(hours=h)).isoformat(),
            }
            for i, h in enumerate(hours_ago)
        ]
        self.config.applied_jobs_path.write_text(json.dumps({"applied": [], "history": history}))

    def test_slots_count_only_the_last_week(self):
        self._sent(1, 2, 200, source="workatastartup")
        self.assertEqual(slots_left(self.config, self.now), 3)

    def test_full_week_waits_for_the_oldest_send(self):
        self._sent(13, 12, 11, 10, 9)
        self.assertEqual(slots_left(self.config, self.now), 0)
        self.assertEqual(next_window(self.config, self.now), self.now - timedelta(hours=13) + timedelta(days=7))

    def test_limit_reply_blocks_until_the_window_opens(self):
        self._sent(20)
        until = record_limit(self.config, self.now)
        self.assertEqual(until, self.now - timedelta(hours=20) + timedelta(days=7))
        self.assertEqual(slots_left(self.config, self.now), 0)
        self.assertIsNone(next_window(self.config, until + timedelta(minutes=1)))

    def test_choose_ranks_by_score_one_per_company(self):
        self._sent(1, 2, 3)  # 2 slots left
        jobs = [
            JobListing(job_id=str(i), title=t, company=c, url="u", source="workatastartup", description=d)
            for i, (t, c, d) in enumerate(
                [
                    ("A", "Zip", "0.80"),
                    ("B", "Zip", "0.86"),
                    ("C", "Lu", "0.70"),
                    ("D", "Mo", "0.83"),
                    ("E", "Co0", "0.9"),
                ]
            )
        ]
        with patch("jobs_auto_apply.yc.salary_skip_reason", return_value=None):
            chosen = choose_jobs(self.config, jobs, score=float)
        self.assertEqual([j.title for j in chosen], ["B", "D"])  # Co0 already applied; Lu below floor


if __name__ == "__main__":
    unittest.main()
