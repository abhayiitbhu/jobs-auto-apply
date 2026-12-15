import asyncio
import email
import email.policy
import unittest
from unittest.mock import patch

from playwright.async_api import async_playwright

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.ats import email_code
from jobs_auto_apply.ats.forms import _captcha_challenge_visible, _enter_code

BODY = (
    "<p>Hi A,</p><p>Copy and paste this code into the security code field on your application:</p>"
    "<h1>AbC12dEf</h1><p>After you enter the code, resubmit your application.</p>"
)


def mail(sender="Greenhouse <no-reply@us.greenhouse-mail.io>", subject="Security code for your application to Twilio"):
    raw = f"From: {sender}\r\nSubject: {subject}\r\nContent-Type: text/html\r\n\r\n{BODY}".encode()
    return email.message_from_bytes(raw, policy=email.policy.default)


class ExtractTest(unittest.TestCase):
    def test_code_from_html(self):
        self.assertEqual(email_code.extract_code(mail()), "AbC12dEf")

    def test_other_senders_and_subjects_are_ignored(self):
        self.assertEqual(email_code.extract_code(mail(sender="x@greenhouse-mail.io.evil.com")), "")
        self.assertEqual(email_code.extract_code(mail(sender="x@notgreenhouse.io")), "")
        self.assertEqual(email_code.extract_code(mail(subject="Thank you for applying")), "")

    def test_company_picks_among_several(self):
        found = [("Security code for your application to Block", "B"), ("... to GitLab Inc.", "G")]
        self.assertEqual(email_code.pick_code(found, "gitlab"), "G")
        self.assertEqual(email_code.pick_code(found, "Twilio"), "")
        self.assertEqual(email_code.pick_code(found[:1], "Square"), "B")


class FetchTest(unittest.TestCase):
    def test_only_mail_after_submit_and_read_only(self):
        with patch.object(email_code.imaplib, "IMAP4_SSL") as ssl:
            imap = ssl.return_value.__enter__.return_value
            imap.search.return_value = ("OK", [b"1 2"])
            stamps = {b"1": b"15-Dec-2026 09:00:00 +0000", b"2": b"15-Dec-2026 10:00:05 +0000"}
            imap.fetch.side_effect = lambda num, _: (
                "OK",
                [(num + b' (INTERNALDATE "' + stamps[num] + b'" BODY[] {9}', mail().as_bytes()), b")"],
            )
            since = 1797328800.0  # 2026-12-15 10:00:00 UTC
            self.assertEqual(len(email_code._fetch("u", "p", since)), 1)
            imap.select.assert_called_once_with("INBOX", readonly=True)


class EnterCodeTest(unittest.TestCase):
    def _run(self, html):
        async def go():
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(html)
                ok = await _enter_code(page, "AbC12dEf")
                values = await page.locator("input").evaluate_all("els => els.map(e => e.value).join('')")
                await browser.close()
                return ok, values

        return asyncio.run(go())

    def test_one_box_per_character(self):
        html = "".join(f'<input id="security-input-{i}" maxlength="1">' for i in range(8))
        self.assertEqual(self._run(html), (True, "AbC12dEf"))

    def test_unknown_layout_types_nothing(self):
        self.assertEqual(self._run('<input id="email">'), (False, ""))


class CaptchaTest(unittest.TestCase):
    def _run(self, visibility):
        async def go():
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.route("**/*hcaptcha*/**", lambda route: route.fulfill(body="x"))
                await page.set_content(
                    '<iframe src="https://newassets.hcaptcha.com/captcha/v1/a/static/hcaptcha-enclave.html#frame=enclave"'
                    f' style="position:fixed;top:0;left:0;width:1280px;height:720px;visibility:{visibility}"></iframe>'
                )
                seen = await _captcha_challenge_visible(page)
                await browser.close()
                return seen

        return asyncio.run(go())

    def test_hcaptcha_enclave_counts_only_when_shown(self):
        self.assertTrue(self._run("visible"))
        self.assertFalse(self._run("hidden"))
