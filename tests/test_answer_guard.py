"""Unknown skills are asked, the LLM does not decide facts, and answers are logged."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jobs_auto_apply.answers  # noqa: F401  (avoids a circular import)
from jobs_auto_apply import llm_answers
from jobs_auto_apply.answers import guard, resolve
from jobs_auto_apply.answers.draft import DraftResult
from jobs_auto_apply.config import load_config

ROOT = Path(__file__).resolve().parents[1]
FACTS = {"skill_years": {k: 1 for k in ("java", "spring", "angular", "react", "architecture", "javascript", "ai_ml")}}


def q(topic):
    return f"How many years of experience do you have in {topic}?"


class UnlistedTopicTest(unittest.TestCase):
    def test_listed_skills_and_aliases_are_known(self):
        for topic in ("Java", "Java/ Springboot", "Java 17+", "Angular/React", "Node.js", "LLMs (in Years)", "Coding"):
            self.assertFalse(guard.unlisted_topic(q(topic), FACTS), topic)
        self.assertFalse(guard.unlisted_topic("What is your total years of experience?", FACTS))

    def test_anything_else_is_unlisted(self):
        for topic in ("Micro-Frontend Architecture", "Data Architecture", "Salesforce", "Java and Salesforce"):
            self.assertTrue(guard.unlisted_topic(q(topic), FACTS), topic)
        self.assertTrue(guard.unlisted_topic("Do you have experience in Kotlin?", FACTS))


class LlmCannotDecideFactsTest(unittest.TestCase):
    def test_no_llm_option_pick_for_experience(self):
        with patch.object(llm_answers, "_chat_model", side_effect=AssertionError("LLM used")):
            self.assertEqual(
                llm_answers.select_options_for_question(None, question=q("Kafka"), options=["1-2", "3-5"]), []
            )
            self.assertIsNone(
                llm_answers.map_answer_to_option(
                    None, question="Which city are you currently located in?", options=["Pune"], answer="Delhi"
                )
            )


class ResolveTest(unittest.TestCase):
    def _resolve(self, question, *, saved_source=None, draft=None):
        config = load_config(ROOT / "config.example.yaml")
        with tempfile.TemporaryDirectory() as tmp:
            config.base_dir = Path(tmp)
            (config.base_dir / "data").mkdir()
            if saved_source:
                entry = {"question": question, "answer": "3", "source": saved_source, "reviewed": True}
                memory = {"question_answers": {guard.question_key(question): entry}}
                (config.base_dir / "data" / "user_memory.json").write_text(json.dumps(memory))
            job = SimpleNamespace(title="Dev", company="Acme", url="u", source="naukri")
            with (
                patch.object(guard, "load_application_facts", return_value=FACTS),
                patch.object(resolve, "authoritative_config_answer", return_value=None),
                patch.object(resolve, "draft_answers_for_fields", return_value={question: draft or DraftResult()}),
            ):
                answers = asyncio.run(
                    resolve.resolve_question_answers(
                        config, job, "", [{"label": question, "kind": "text"}], defer_new=True
                    )
                )
            log = (config.base_dir / "data" / "answer_log.jsonl").read_text().splitlines()
            return answers, json.loads(log[-1])

    def test_llm_draft_for_a_fact_is_queued(self):
        answers, row = self._resolve(q("Java"), draft=DraftResult(fill="5", canonical="5", source="LLM", confidence=1))
        self.assertEqual(answers, {})
        self.assertEqual((row["source"], row["answer"], row["company"]), ("asked", "", "Acme"))

    def test_human_saved_answer_is_used_and_logged(self):
        answers, row = self._resolve(q("Salesforce"), saved_source="manual")
        self.assertEqual(answers, {q("Salesforce"): "3"})
        self.assertEqual((row["source"], row["answer"]), ("saved:manual", "3"))

    def test_llm_saved_answer_for_a_fact_is_ignored(self):
        answers, row = self._resolve(q("Salesforce"), saved_source="LLM+verified")
        self.assertEqual(answers, {})
        self.assertEqual(row["source"], "asked")
