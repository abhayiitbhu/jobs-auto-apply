"""Email drafts: skill and years claims are checked against the facts; a failing draft is never sent."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jobs_auto_apply.answers  # noqa: F401  (import order avoids a cycle)
from jobs_auto_apply import llm_answers
from jobs_auto_apply.ats import hn_email
from jobs_auto_apply.ats.manual import add_manual, load_manual
from jobs_auto_apply.claim_check import bad_claims
from jobs_auto_apply.config import load_config

ROOT = Path(__file__).resolve().parents[1]
FACTS = """skill_years:
  python: 4.5
  kafka: 4.5
  backend: 4.5
  java: 4
  genai: 2
  databricks: 0
  react: 0
  golang: 0
"""


def make_config():
    config = load_config(ROOT / "config.example.yaml")
    config.base_dir = Path(tempfile.mkdtemp())
    (config.base_dir / "data").mkdir()
    (config.base_dir / "profile").mkdir()
    (config.base_dir / "profile" / "application_facts.yaml").write_text(FACTS)
    (config.base_dir / "profile" / "resume_facts.yaml").write_text(
        "name: A B\ntotal_experience_years: 4.5\ntechnical_skills:\n  languages: [Python, Kafka]\n"
    )
    llm_answers.clear_profile_context_cache()
    return config


class BadClaimsTest(unittest.TestCase):
    def setUp(self):
        self.config = make_config()

    def check(self, text, **kwargs):
        return bad_claims(self.config, text, **kwargs)

    def test_true_claims_pass(self):
        self.assertEqual(self.check("I have 4.5 years of Python and Kafka. I spent 2 years on GenAI."), [])
        self.assertEqual(self.check("I have 4.5+ years of experience and am happy to go over it."), [])

    def test_number_belongs_to_the_first_thing_it_is_said_about(self):
        self.assertEqual(self.check("I have 4.5 years of backend work in Python and Java."), [])
        self.assertEqual(len(self.check("I have 4.5 years in Java.")), 1)
        self.assertEqual(len(self.check("I have 4.5 years of Python and GenAI.")), 1)

    def test_zero_year_skill_is_named(self):
        self.assertEqual(self.check("I built pipelines on Databricks."), ["Databricks: 0 years, don't claim it"])
        self.assertEqual(len(self.check("I write services in Go.")), 1)

    def test_tool_absent_from_profile(self):
        self.assertEqual(self.check("I run Terraform daily."), ["Terraform: not in your profile, don't claim it"])

    def test_too_many_years_for_a_skill(self):
        self.assertEqual(len(self.check("I have 4 years of GenAI work.")), 1)
        self.assertEqual(len(self.check("I have used GenAI for four years.")), 1)

    def test_total_is_never_rounded_up(self):
        self.assertEqual(len(self.check("I have 5 years of experience.")), 1)

    def test_company_and_role_names_are_not_claims(self):
        text = "I'm applying for the React Engineer role at Databricks."
        self.assertEqual(self.check(text, ignore=("React Engineer", "Databricks")), [])

    def test_role_name_does_not_hide_a_year_claim(self):
        text = "I have 6 years of Rust."
        self.assertTrue(self.check(text, ignore=("Rust Engineer", "Go")))

    def test_tool_named_in_the_post_may_be_echoed(self):
        self.assertEqual(self.check("I'd enjoy your Kafka work.", source="We run Kafka pipelines"), [])


class SendGateTest(unittest.TestCase):
    def setUp(self):
        self.config = make_config()
        self.config.resume.path = "data/resume.pdf"
        self.config.resume_path.write_bytes(b"%PDF-1.4 test")
        self.config.application.dry_run = False
        self.config.ats.claude_fit_check = False  # never call the real claude command
        self.config.ats.gmail_app_password = "abcd"
        add_manual(
            self.config.base_dir,
            key="hn:42",
            url="https://news.ycombinator.com/item?id=42",
            title="Acme | Backend Engineer | REMOTE",
            company="Acme",
            reason="HN post, no ATS link",
            source="hn",
            note="Email: jobs@acme.io",
        )
        self.sent, self.calls, self.drafts = [], [], []

        def generate(*_args, **kwargs):
            self.calls.append(kwargs)
            return self.drafts[min(len(self.calls), len(self.drafts)) - 1]

        for target, name, value in (
            (hn_email, "_post_text", lambda _id: "We need Python. Email jobs@acme.io"),
            (hn_email, "_send", lambda _c, _pw, msg: self.sent.append(msg)),
            (llm_answers, "generate_hn_email_llm", generate),
        ):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_rewrite_names_the_bad_claim_then_sends(self):
        self.drafts = ["Hi,\n\nI use Databricks.", "Hi,\n\nI use Python."]
        self.assertEqual(hn_email.send_hn_emails(self.config), 1)
        self.assertEqual(self.calls[1]["fix"], ["Databricks: 0 years, don't claim it"])
        self.assertEqual(self.calls[1]["draft"], self.drafts[0])
        self.assertIn("I use Python", self.sent[0].get_body(("plain",)).get_content())

    def test_still_failing_goes_to_manual_with_reason(self):
        self.drafts = ["Hi,\n\nI use Databricks."]
        self.assertEqual(hn_email.send_hn_emails(self.config), 0)
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.calls), 3)  # the draft and two rewrites
        # Not held: drafted again on the next run.
        self.assertNotIn("Databricks", load_manual(self.config.base_dir)["hn:42"].get("reason", ""))
        self.assertEqual(hn_email.send_hn_emails(self.config), 0)
        self.assertEqual(len(self.calls), 6)

    def test_dry_run_does_not_hold_the_job(self):
        self.config.application.dry_run = True
        self.drafts = ["Hi,\n\nI use Databricks."]
        self.assertEqual(hn_email.send_hn_emails(self.config), 0)
        self.assertNotIn("hold", load_manual(self.config.base_dir)["hn:42"])


if __name__ == "__main__":
    unittest.main()
