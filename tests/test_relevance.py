import unittest

from jobs_auto_apply.jd_match import chunk_words, score_jd, skills_in
from jobs_auto_apply.role_filter import filter_skipped_roles, should_skip_role
from jobs_auto_apply.utils import JobListing


def embed(texts):
    """Tiny bag-of-words embedder over a fixed vocabulary."""
    vocab = ["java", "python", "kafka", "flutter", "dart", "android"]
    return [[float(t.lower().split().count(w)) for w in vocab] for t in texts]


RESUME = "java python kafka " * 40


class ScoreJdTest(unittest.TestCase):
    def test_matching_jd_outscores_unrelated_jd(self):
        good = score_jd("java kafka " * 40, RESUME, embed)
        bad = score_jd("flutter dart android " * 40, RESUME, embed)
        self.assertGreater(good, 0.5)
        self.assertLess(bad, 0.1)

    def test_too_short_jd_has_no_score(self):
        self.assertIsNone(score_jd("apply now", RESUME, embed))

    def test_empty_resume_has_no_score(self):
        self.assertIsNone(score_jd("java kafka " * 40, "", embed))

    def test_chunks_cover_all_words(self):
        chunks = chunk_words("w " * 250, size=100)
        self.assertEqual([len(c.split()) for c in chunks], [100, 100, 50])


class SkillOverlapTest(unittest.TestCase):
    SKILLS = ("Java", "Kafka", "Redis", "AWS", "Generative AI", "Kubernetes")

    def test_named_skills_counted_once_each(self):
        jd = "Java java, Kafka; GenAI and k8s"
        self.assertEqual(skills_in(jd, self.SKILLS), ["Java", "Kafka", "Generative AI", "Kubernetes"])

    def test_java_does_not_match_javascript(self):
        self.assertEqual(skills_in("JavaScript only", self.SKILLS), [])

    def test_jd_naming_no_skill_scores_at_most_half(self):
        self.assertLessEqual(score_jd("flutter dart android " * 40, "flutter " * 40, embed, self.SKILLS), 0.5)

    def test_skill_hits_raise_score(self):
        jd = "java kafka redis aws " * 20
        self.assertGreater(score_jd(jd, RESUME, embed, self.SKILLS), 0.75)


class BlockKeywordTest(unittest.TestCase):
    def test_block_keyword_beats_keep_anchor(self):
        skip, _ = should_skip_role("Flutter Backend Developer", keep_keywords=["backend"], block_keywords=["flutter"])
        self.assertTrue(skip)

    def test_unblocked_manager_is_still_kept(self):
        skip, _ = should_skip_role(
            "Backend Engineering Manager",
            keywords=["manager"],
            keep_keywords=["backend"],
            block_keywords=["flutter"],
        )
        self.assertFalse(skip)


class BlockPatternTest(unittest.TestCase):
    STAFF = (r"^\W*staff\b",)

    def test_block_pattern_beats_keep_anchor(self):
        skip, reason = should_skip_role("Staff Backend Engineer", keep_keywords=["backend"], block_patterns=self.STAFF)
        self.assertTrue(skip)
        self.assertIn("blocked", reason)

    def test_senior_slash_staff_is_kept(self):
        skip, _ = should_skip_role("Senior/ Staff Software Engineer (Data Processing)", block_patterns=self.STAFF)
        self.assertFalse(skip)

    def test_invalid_pattern_is_ignored(self):
        skip, _ = should_skip_role("Backend Engineer", block_patterns=["(unclosed"])
        self.assertFalse(skip)

    def test_filter_skipped_roles_uses_block_patterns(self):
        jobs = [
            JobListing(job_id="1", title="Staff Software Engineer", company="a", url="u1", source="x"),
            JobListing(job_id="2", title="Senior/Staff Software Engineer", company="b", url="u2", source="x"),
        ]
        kept = filter_skipped_roles(jobs, block_patterns=self.STAFF)
        self.assertEqual([j.title for j in kept], ["Senior/Staff Software Engineer"])


if __name__ == "__main__":
    unittest.main()
