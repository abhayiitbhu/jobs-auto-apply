import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from jobs_auto_apply import answers, llm_answers  # noqa: F401  (this order avoids an import cycle)
from jobs_auto_apply.ats import greenhouse_search as gs
from jobs_auto_apply.config import AtsConfig

NOW = datetime(2026, 12, 15, tzinfo=UTC)


def _config(tmp, *, cookies=True, **ats):
    sessions = Path(tmp)
    if cookies:
        state = {
            "cookies": [
                {"name": "_session_id", "value": "s", "domain": "my.greenhouse.io"},
                {"name": "wide", "value": "w", "domain": ".greenhouse.io"},
                {"name": "other", "value": "x", "domain": "support.greenhouse.io"},
            ]
        }
        (sessions / "greenhouse.json").write_text(json.dumps(state))
    settings = {"sources": ["mygreenhouse"], "greenhouse_queries": ["ai engineer"], "greenhouse_pages": 3, **ats}
    return SimpleNamespace(
        ats=AtsConfig(**settings), auth_sessions_dir=sessions, profile=SimpleNamespace(skip_companies=[])
    )


def _post(**over):
    base = {"slug": "acme", "id": "7", "title": "AI Engineer", "company": "Acme", "locations": ["India"]}
    return {**base, "work_type": "hybrid", "pay": "", "applied": False, "scopes": ["India"], **over}


def _hit(job_id, **over):
    return {
        "id": job_id,
        "title": "AI Engineer",
        "companyName": "Acme",
        "urlToken": "acme",
        "locations": ["Pune, MH"],
        **over,
    }


class SearchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        patcher = patch.object(gs, "_PAGE_DELAY_SECONDS", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_searches_all_work_types_at_home_and_remote_worldwide(self):
        asked = []

        def get(url, headers):
            self.assertEqual(headers["Cookie"], "_session_id=s; wide=w")  # not the support site's cookie
            if "page=" not in url:
                return '<div data-page="{&quot;version&quot;:&quot;v1&quot;}">'
            self.assertEqual(headers["X-Inertia-Version"], "v1")
            q = parse_qs(urlparse(url).query)
            asked.append(q)
            page = int(q["page"][0])
            return json.dumps({"props": {"jobPosts": [_hit(page), _hit(99)], "moreResultsAvailable": page < 2}})

        with patch.object(gs, "_get", get):
            posts = gs.find_posts(_config(self.tmp, max_age_days=15))
        home, world = asked[:2], asked[2:]
        self.assertEqual([len(home), len(world)], [2, 2])  # stops when there are no more results
        self.assertTrue(all(q["country_short_name"] == ["IN"] and "work_type[]" not in q for q in home))
        self.assertTrue(all(q["work_type[]"] == ["remote"] and "location" not in q for q in world))
        self.assertEqual(home[0]["date_posted"], ["past_thirty_days"])
        self.assertEqual([p["id"] for p in posts], ["1", "99", "2"])
        self.assertEqual(posts[0]["scopes"], ["India", ""])

    def test_post_wanted(self):
        config = _config(self.tmp)
        with patch.object(gs, "title_wanted", lambda _c, title: "AI" in title):
            self.assertTrue(gs.post_wanted(config, _post(locations=["Pune, MH"])))
            self.assertFalse(gs.post_wanted(config, _post(title="Nurse")))
            self.assertFalse(gs.post_wanted(config, _post(applied=True)))
            # Worldwide remote search: one foreign city is not "remote from anywhere".
            self.assertFalse(gs.post_wanted(config, _post(scopes=[""], locations=["Boston, MA"])))
            self.assertTrue(gs.post_wanted(config, _post(scopes=[""], locations=[])))
            self.assertTrue(gs.post_wanted(config, _post(scopes=[""], locations=["Boston, MA", "Worldwide"])))

    def test_listing_keeps_country_and_work_type(self):
        payload = {"id": 7, "title": "AI Engineer", "location": {"name": "Remote"}, "content": "Build"}
        job = gs.to_listing(_post(), payload)
        self.assertEqual(job.job_id, "greenhouse-acme-7")
        self.assertEqual(job.meta["location"], "Remote / India")
        self.assertFalse(job.meta["remote"])  # the search says hybrid
        job = gs.to_listing(_post(scopes=[""], locations=["United States"], work_type="remote"), payload)
        self.assertEqual(job.meta["location"], "Remote / United States")
        self.assertTrue(job.meta["remote"])

    def test_results_are_reused_then_refreshed(self):
        config, store = _config(self.tmp), {}
        with (
            patch.object(gs, "find_posts", return_value=[_post()]) as find,
            patch.object(gs, "title_wanted", return_value=True),
            patch.object(gs, "_read_job", lambda post: post["id"]),
        ):
            self.assertEqual(gs.search_jobs(config, store, NOW), ["7"])
            gs.search_jobs(config, store, NOW + timedelta(hours=1))
            self.assertEqual(find.call_count, 1)
            config.ats.greenhouse_queries = ["llm engineer"]
            gs.search_jobs(config, store, NOW + timedelta(hours=1))
            self.assertEqual(find.call_count, 2)
            gs.search_jobs(config, store, NOW + timedelta(hours=5))
            self.assertEqual(find.call_count, 3)

    def test_missing_or_expired_login_does_not_stop_the_run(self):
        with self.assertLogs("job_apply", "WARNING") as logs:
            self.assertEqual(gs.search_jobs(_config(self.tmp, cookies=False), {}, NOW), [])
        self.assertIn("import-chrome-cookies greenhouse", logs.output[0])
        with patch.object(gs, "_get", side_effect=gs.LoginNeeded("login expired")), self.assertLogs("job_apply"):
            self.assertEqual(gs.search_jobs(_config(self.tmp), {}, NOW), [])

    def test_off_unless_listed_as_a_source(self):
        with patch.object(gs, "find_posts", side_effect=AssertionError("searched")):
            self.assertEqual(gs.search_jobs(_config(self.tmp, sources=["hn"]), {}, NOW), [])


if __name__ == "__main__":
    unittest.main()
