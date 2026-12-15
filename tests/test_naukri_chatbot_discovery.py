"""Naukri chatbot: read the question of the current turn, however it is worded."""

import asyncio
import unittest

from playwright.async_api import async_playwright

import jobs_auto_apply.answers  # noqa: F401  (avoids a circular import)
from jobs_auto_apply.naukri.questions import discover_naukri_chatbot_questions

LONG = (
    "Relevent years of hands-on experience in LangGraph, LangChain, and modern AI orchestration "
    "frameworks for building multi-agent systems."
)
SKILLS = "skills in Design develop test, deploy maintain AI Applications AI Agents GenAI applications using LLMs"
COMPOSER = '<div class="footerInputBoxWrapper"><div class="textArea" contenteditable="true">&#8203;</div></div>'


def panel(*turns: tuple[str, str], extra: str = "") -> str:
    items = "".join(
        f'<li class="{who}Item"><div class="{who}Msg msg"><span>{text}</span></div></li>' for who, text in turns
    )
    return f'<div class="chatbot_Drawer" style="width:400px"><ul class="list">{items}</ul>{extra}{COMPOSER}</div>'


def discover(html: str) -> list[str]:
    async def run() -> list[str]:
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content(html)
            found = await discover_naukri_chatbot_questions(page)
            await browser.close()
            return [f["label"] for f in found]

    return asyncio.run(run())


class ChatbotDiscoveryTest(unittest.TestCase):
    def test_long_statement_question_is_found(self):
        self.assertEqual(discover(panel(("bot", LONG))), [LONG])

    def test_new_question_without_keywords_beats_an_answered_older_one(self):
        html = panel(
            ("bot", "How many years of experience do you have in FastAPI Node.js?"), ("user", "1"), ("bot", SKILLS)
        )
        self.assertEqual(discover(html), [SKILLS])

    def test_greeting_alone_is_not_a_question(self):
        greeting = (
            "Hi Abhay jain, thank you for showing interest. Kindly answer all the recruiter's questions "
            "to successfully apply for the job."
        )
        self.assertEqual(discover(panel(("bot", greeting))), [])


if __name__ == "__main__":
    unittest.main()
