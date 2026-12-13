import unittest
from types import SimpleNamespace
from unittest.mock import patch

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.utils import JobListing
from jobs_auto_apply.yc import founder_note, listings_from_companies, skip_reason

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
        self.assertEqual(listings_from_companies(PAYLOAD, _config(years=2)), [])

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


if __name__ == "__main__":
    unittest.main()
