import tempfile
import unittest
from pathlib import Path

from jobs_auto_apply.profile_data import load_resume_facts


class ResumeFactsTest(unittest.TestCase):
    def test_highlight_with_a_colon_stays_text(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "profile").mkdir()
            (Path(folder) / "profile" / "resume_facts.yaml").write_text(
                "experience:\n  - company: A\n    highlights:\n      - Platform: built it\n      - Plain\n"
            )
            facts = load_resume_facts(Path(folder))
        self.assertEqual(facts.experience[0]["highlights"], ["Platform: built it", "Plain"])


if __name__ == "__main__":
    unittest.main()
