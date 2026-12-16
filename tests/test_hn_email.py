"""Email-only HN posts: who gets mailed, what is sent, and that nothing is sent twice."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jobs_auto_apply.answers  # noqa: F401  (import order avoids a cycle)
from jobs_auto_apply import llm_answers
from jobs_auto_apply.ats import hn_email
from jobs_auto_apply.ats.manual import add_manual, load_manual
from jobs_auto_apply.config import load_config
from jobs_auto_apply.fit_check import FitCheckUnavailable

ROOT = Path(__file__).resolve().parents[1]


class AddressTest(unittest.TestCase):
    def test_hiring_address_beats_others(self):
        text = "Questions: support@acme.io. Apply: jobs@acme.io or roman@acme.io."
        self.assertEqual(hn_email.pick_address(text), "jobs@acme.io")

    def test_no_reply_is_never_used(self):
        self.assertEqual(hn_email.pick_address("noreply@acme.io"), "")
        self.assertEqual(hn_email.pick_address("Email: roman@altfunding.com."), "roman@altfunding.com")

    def test_region_limited_remote_is_skipped(self):
        self.assertTrue(hn_email.region_ok("Taskdesk | Software Engineer | REMOTE (US or anywhere) | Full-time"))
        self.assertTrue(hn_email.region_ok("Revieve | Senior Infrastructure Engineer | REMOTE | Full-time"))
        self.assertFalse(hn_email.region_ok("NetBird | Staff Engineer | Berlin | HYBRID or REMOTE (Europe)"))
        self.assertFalse(hn_email.region_ok("Acme | Backend Engineer | REMOTE | US only"))

    def test_full_time_role_is_picked_from_a_list(self):
        config = load_config(ROOT / "config.example.yaml")
        header = "Taskdesk | Software Engineer, Student Software Engineer (part-time) | REMOTE (US or anywhere)"
        with patch("jobs_auto_apply.ats.discover.title_wanted", side_effect=lambda _c, t: "engineer" in t.lower()):
            self.assertEqual(hn_email.pick_role(config, header), "Software Engineer")

    def test_role_from_header(self):
        self.assertEqual(
            hn_email.role_from_header("Acme | Senior Backend Engineer | REMOTE"), "Senior Backend Engineer"
        )


class SendTest(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.example.yaml")
        self.config.base_dir = Path(tempfile.mkdtemp())
        (self.config.base_dir / "data").mkdir()
        (self.config.base_dir / "profile").mkdir(exist_ok=True)
        (self.config.base_dir / "profile" / "resume_facts.yaml").write_text("name: A B\n")
        self.config.resume.path = "data/resume.pdf"
        self.config.resume_path.write_bytes(b"%PDF-1.4 test")
        self.config.application.dry_run = False
        self.config.ats.gmail_app_password = "abcd efgh ijkl mnop"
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
        self.sent = []
        fit = patch("jobs_auto_apply.fit_check.check_fit", return_value={"42": None})
        fit.start()
        self.addCleanup(fit.stop)
        for target, name, value in (
            (hn_email, "_post_text", lambda _id: "We need Python and Kafka. Email jobs@acme.io"),
            (hn_email, "_send", lambda _c, pw, msg: self.sent.append((pw, msg))),
            (llm_answers, "generate_hn_email_llm", lambda *a, **k: "Hi,\n\nI'd like to apply for Backend Engineer."),
        ):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_post_failing_the_fit_check_is_held_not_mailed(self):
        verdict = "Claude fit check: asks for 10+ years"
        with patch("jobs_auto_apply.fit_check.check_fit", return_value={"42": verdict}) as check:
            self.assertEqual(hn_email.send_hn_emails(self.config), 0)
            self.assertEqual(hn_email.send_hn_emails(self.config), 0)
        self.assertEqual(self.sent, [])
        self.assertEqual(check.call_count, 1)  # held, so not judged again
        self.assertIn("Python and Kafka", check.call_args.args[1][0].description)
        self.assertEqual(load_manual(self.config.base_dir)["hn:42"]["reason"], verdict)

    def test_no_verdict_means_no_email(self):
        for outcome in ({"return_value": {}}, {"side_effect": FitCheckUnavailable("down")}):
            with patch("jobs_auto_apply.fit_check.check_fit", **outcome):
                self.assertEqual(hn_email.send_hn_emails(self.config), 0)
        self.assertEqual(self.sent, [])
        self.assertFalse(load_manual(self.config.base_dir)["hn:42"].get("hold"))

    def test_unreadable_post_waits_when_fit_check_is_on(self):
        with (
            patch.object(hn_email, "_post_text", lambda _id: ""),
            patch("jobs_auto_apply.fit_check.check_fit", return_value={"42": None}),
        ):
            self.assertEqual(hn_email.send_hn_emails(self.config), 0)

    def test_sends_once_with_resume_and_signature(self):
        self.assertEqual(hn_email.send_hn_emails(self.config), 1)
        password, msg = self.sent[0]
        self.assertEqual(password, "abcdefghijklmnop")
        self.assertEqual(msg["To"], "jobs@acme.io")
        self.assertIn("Backend Engineer", msg["Subject"])
        body = msg.get_body(("plain",)).get_content()
        self.assertIn("I'd like to apply", body)
        self.assertIn(self.config.user.email, body)
        self.assertEqual([a.get_filename() for a in msg.iter_attachments()], ["resume.pdf"])
        self.assertNotIn("hn:42", load_manual(self.config.base_dir))
        # A second run finds nothing left to send.
        self.assertEqual(hn_email.send_hn_emails(self.config), 0)
        self.assertEqual(len(self.sent), 1)

    def test_nothing_sent_without_password(self):
        self.config.ats.gmail_app_password = ""
        with patch.dict("os.environ", {"GMAIL_APP_PASSWORD": ""}):
            self.assertEqual(hn_email.send_hn_emails(self.config), 0)
        self.assertEqual(self.sent, [])
        self.assertIn("hn:42", load_manual(self.config.base_dir))

    def add_post(self, n: int, role: str = "Backend Engineer") -> None:
        add_manual(
            self.config.base_dir,
            key=f"hn:{n}",
            url=f"https://news.ycombinator.com/item?id={n}",
            title=f"Co{n} | {role} | REMOTE",
            company=f"Co{n}",
            reason="HN post, no ATS link",
            source="hn",
            note=f"Email: jobs@co{n}.io",
        )

    def test_posts_share_one_claude_call(self):
        for n in range(1, 4):
            self.add_post(n)
        self.config.ats.hn_email_daily_limit = 1
        with patch("jobs_auto_apply.fit_check.check_fit", return_value={}) as check:
            hn_email.send_hn_emails(self.config)
        self.assertEqual(check.call_count, 1)
        self.assertEqual(len(check.call_args.args[1]), 4)

    def test_title_rules_and_similarity_run_before_claude(self):
        self.add_post(7, role="Frontend Engineer")
        with (
            patch("jobs_auto_apply.ats.discover.title_wanted", side_effect=lambda _c, t: "Frontend" not in t),
            patch("jobs_auto_apply.jd_match.jd_skip_reason", return_value="JD match 0.40 below 0.65"),
            patch("jobs_auto_apply.fit_check.check_fit") as check,
        ):
            self.assertEqual(hn_email.send_hn_emails(self.config), 0)
        check.assert_not_called()
        self.assertEqual(self.sent, [])
        from jobs_auto_apply.skip_ledger import known_skips

        self.assertEqual(known_skips(self.config), {"hn:42", "hn:7"})

    def test_dry_run_sends_nothing(self):
        self.config.application.dry_run = True
        self.assertEqual(hn_email.send_hn_emails(self.config), 0)
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()


def test_body_remote_ok_and_role():
    from jobs_auto_apply.ats.discover import body_remote_ok

    assert body_remote_ok("We hire anywhere. Fully remote team.")
    assert body_remote_ok("Open to candidates in India.")
    assert not body_remote_ok("Remote is not available, onsite only.")
    assert not body_remote_ok("Remote, US only.")
    assert not body_remote_ok("CLOSED: we are no longer accepting applications. Remote.")


def test_best_fit_role_is_picked_from_several():
    config = load_config(ROOT / "config.example.yaml")
    config.profile.keep_role_keywords = ["backend", "ai engineer"]
    config.profile.target_roles = []
    with patch("jobs_auto_apply.ats.discover.title_wanted", return_value=True):
        header = "Acme | Frontend Engineer, Senior Backend Engineer, Designer Engineer | REMOTE"
        assert hn_email.pick_role(config, header) == "Senior Backend Engineer"
        assert hn_email.pick_role(config, "Proofline | Founding Staff / Principal Engineer | REMOTE") == (
            "Founding Staff / Principal Engineer"
        )
