"""Experience years come from the skill_years entries the question names."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import jobs_auto_apply.answers  # noqa: F401  (avoids a circular import)
from jobs_auto_apply.answers import guard
from jobs_auto_apply.config import load_config

ROOT = Path(__file__).resolve().parents[1]
DOSSIER = "Paytm: OCR for Aadhaar and PAN extraction (PyTorch, TensorFlow)\nWECP: full-stack with Node.js, Angular"
FACTS = {"skill_years": {"prompt_engineering": 2, "angular": 1, "react": 0, "java": 4, "kafka": 4.5}}


def _client(payload, stop_reason="end_turn"):
    block = SimpleNamespace(type="text", text=json.dumps(payload))
    response = SimpleNamespace(content=[block], stop_reason=stop_reason)
    messages = SimpleNamespace(create=lambda **kw: response)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages))


class TopicYearsTest(unittest.TestCase):
    def test_years_come_from_the_matched_skill(self):
        q = "How many years of experience do you have in {}?"
        self.assertEqual(guard.topic_years(q.format("Prompt Engineering"), FACTS), 2)
        self.assertEqual(guard.topic_years(q.format("Angular/React"), FACTS), 1)
        self.assertIsNone(guard.topic_years(q.format("Java and Kafka"), FACTS))
        self.assertIsNone(guard.topic_years(q.format("Micro-Frontend"), FACTS))
