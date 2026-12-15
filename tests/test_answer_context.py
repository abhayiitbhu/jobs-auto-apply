import tempfile
import unittest
from pathlib import Path

import yaml

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.config import load_config
from jobs_auto_apply.llm_answers import _build_application_context, clear_profile_context_cache

ROOT = Path(__file__).resolve().parents[1]


class ProfileContextTest(unittest.TestCase):
    """The local model must see skill years, education details and career breaks."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        (base / "profile").mkdir()
        resume = yaml.safe_load((ROOT / "profile.example" / "resume_facts.yaml").read_text(encoding="utf-8"))
        resume["career_break"] = [{"activity": "Exam preparation", "period": "2016 – 2022", "note": "full time"}]
        (base / "profile" / "resume_facts.yaml").write_text(yaml.safe_dump(resume), encoding="utf-8")
        facts = {
            "notice_period_days": 0,
            "skill_years": {"python": 4.5, "langgraph": 1, "azure": 0},
            "education": {"graduation_year": 2016, "cgpa": 7.64, "percentage": ""},
        }
        (base / "profile" / "application_facts.yaml").write_text(
            yaml.safe_dump(facts, sort_keys=False), encoding="utf-8"
        )
        self.config = load_config(ROOT / "config.example.yaml")
        self.config.base_dir = base
        self.config.llm.provider = "ollama"
        clear_profile_context_cache()

    def tearDown(self):
        clear_profile_context_cache()
        self.tmp.cleanup()

    def test_context_lists_details(self):
        text = _build_application_context(self.config)
        self.assertIn("python 4.5, langgraph 1, azure 0", text)
        self.assertIn("graduation_year: 2016; cgpa: 7.64", text)
        self.assertNotIn("percentage", text)
        self.assertIn("NOT work experience", text)
        self.assertIn("- Exam preparation, 2016 – 2022 (full time)", text)


class RagCutoffDefaultTest(unittest.TestCase):
    def test_missing_setting_keeps_the_cutoff_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = yaml.safe_load((ROOT / "config.example.yaml").read_text(encoding="utf-8"))
            raw["llm"].pop("rag_min_score", None)
            path = Path(tmp) / "config.yaml"
            path.write_text(yaml.safe_dump(raw), encoding="utf-8")
            self.assertEqual(load_config(path).llm.rag_min_score, 0.5)


if __name__ == "__main__":
    unittest.main()
