"""Hirist question discovery on a form shaped like the live one (CGI, Java Full Stack, Dec 2026)."""

import unittest

from playwright.async_api import async_playwright

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.hirist.questions import discover_hirist_questions

# Question 1 has no "?"; question 2 is a checkbox list of offices.
FORM = """
<div class="screening-questions-container">
  <div>Mandatory Questions</div>
  <div class="yes-no-answer-question-container" id="uan">
    <div class="question-text"><div class="question-num">1. </div>
      <div class="mandatory-question"> Do you have UAN number for all the employment</div></div>
    <div class="answer-options">
      <input type="radio" name="uan" id="uan-yes" value="Yes"><label for="uan-yes">Yes</label>
      <input type="radio" name="uan" id="uan-no" value="No"><label for="uan-no">No</label>
    </div>
  </div>
  <div class="multi-answer-question-container" id="f2f">
    <div class="question-text"><div class="question-num">2. </div>
      <div class="mandatory-question">Are you comfortable attending one round of F2F interview at any nearby
        CGI office? Pick the location?</div></div>
    <div class="answer-options">
      <div class="checkbox"><input type="checkbox" id="f2f-op-1" name="0"><label for="f2f-op-1">Bangalore</label></div>
      <div class="checkbox"><input type="checkbox" id="f2f-op-2" name="1"><label for="f2f-op-2">Hyderabad</label></div>
      <div class="checkbox"><input type="checkbox" id="f2f-op-3" name="2"><label for="f2f-op-3">Chennai</label></div>
    </div>
  </div>
  <div class="submission-btn"><button>Next</button></div>
</div>
"""


class DiscoveryTest(unittest.IsolatedAsyncioTestCase):
    async def test_question_without_question_mark_keeps_its_own_label(self):
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content(FORM)
            fields = {f["label"][:20]: f for f in await discover_hirist_questions(page, prepped=True)}
            await browser.close()

        uan = fields["Do you have UAN numb"]
        self.assertEqual(uan["kind"], "radio")
        self.assertEqual(uan["options"], ["Yes", "No"])
        f2f = fields["Are you comfortable "]
        self.assertEqual(f2f["kind"], "checkbox_group")
        self.assertEqual(f2f["options"], ["Bangalore", "Hyderabad", "Chennai"])


OFFICES = {
    "kind": "checkbox_group",
    "label": "Are you comfortable attending one round of F2F interview at any nearby CGI office? Pick the location?",
    "options": ["Bangalore", "Hyderabad", "Chennai"],
}


class YesNoMisfitTest(unittest.TestCase):
    def test_yes_no_answer_does_not_fit_city_options(self):
        from jobs_auto_apply.answers.validation import answer_usable, option_misfit

        self.assertTrue(option_misfit("No", OFFICES))
        self.assertTrue(option_misfit("Not available", OFFICES))
        self.assertFalse(answer_usable(OFFICES["label"], "No", OFFICES, None))

    def test_yes_no_options_and_other_answers_are_left_alone(self):
        from jobs_auto_apply.answers.validation import option_misfit

        self.assertFalse(option_misfit("Bangalore", OFFICES))
        self.assertFalse(option_misfit("No", {"kind": "radio", "options": ["Yes", "No"]}))
        self.assertFalse(option_misfit("Yes", {"kind": "radio", "options": ["Yes, I can join", "No, I can't"]}))
        self.assertFalse(option_misfit("No", {"kind": "text"}))
        self.assertFalse(option_misfit("Bangalore, Chennai", OFFICES))
        self.assertFalse(option_misfit("Delhi NCR", {"kind": "radio", "options": ["Delhi / NCR", "Other"]}))
        self.assertFalse(option_misfit("4.5", {"kind": "radio", "options": ["4 -5 years", "5 - 7 years"]}))


YEARS = """
<div class="multi-answer-question-container" id="py">
  <div class="question-text"><div class="question-num">2. </div><div>How many years of experience you have in Python ?</div></div>
  <div class="answer-options">
    <div class="checkbox"><input type="checkbox" id="py-op-1" name="0"><label for="py-op-1">4 -5 years</label></div>
    <div class="checkbox"><input type="checkbox" id="py-op-2" name="1"><label for="py-op-2">5 - 7 years</label></div>
    <div class="checkbox"><input type="checkbox" id="py-op-3" name="2"><label for="py-op-3">7 - 10 years</label></div>
  </div>
</div>
"""


class SingleChoiceCheckboxFillTest(unittest.IsolatedAsyncioTestCase):
    """Year ranges are tagged "radio" (pick one) but Hirist draws them as checkboxes."""

    async def _ticked(self, answer: str) -> list[str]:
        from jobs_auto_apply.hirist.questions import _playwright_fill_one_hirist_box

        label = "How many years of experience you have in Python ?"
        options = ["4 -5 years", "5 - 7 years", "7 - 10 years"]
        field = {"kind": "radio", "label": label, "options": options, "platform": "hirist"}
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content(YEARS)
            box = page.locator("#py")
            filled = await _playwright_fill_one_hirist_box(
                page, box, field, answer, label=label, kind="radio", options=options
            )
            ticked = await page.locator("input:checked + label").all_inner_texts()
            await browser.close()
        self.assertTrue(filled)
        return ticked

    async def test_range_answer_ticks_its_box(self):
        self.assertEqual(await self._ticked("4 -5 years"), ["4 -5 years"])

    async def test_years_tick_one_box_even_where_ranges_meet(self):
        self.assertEqual(len(await self._ticked("5")), 1)


if __name__ == "__main__":
    unittest.main()
