import io
import json
import os
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import public_benchmark as bench


@patch.dict(os.environ, {"BRAVE_SEARCH_API_KEY": "fake-test-key"})
@patch("urllib.request.build_opener")
class BraveResultsTests(unittest.TestCase):
    @staticmethod
    def page(count, more):
        row = {"title": "Example", "url": "https://example.org/", "description": None}
        data = {"query": {"more_results_available": more}, "web": {"results": [row] * count}}
        response = io.BytesIO(json.dumps(data).encode())
        response.status = 200
        return response

    def test_keeps_overlaps_and_stable_page_size(self, build):
        opening = build.return_value.open
        opening.side_effect = [self.page(19, True), self.page(20, True)]
        query = 'site:example.org "role title" 東京'
        rows = bench.brave_results(query, 21)
        self.assertEqual(rows, [{"title": "Example", "url": "https://example.org/", "snippet": ""}] * 21)
        self.assertEqual(opening.call_count, 2)
        for offset, call in enumerate(opening.call_args_list):
            req = call.args[0]
            params = parse_qs(urlsplit(req.full_url).query)
            self.assertEqual((params["q"], params["count"], params["offset"]), ([query], ["20"], [str(offset)]))
            self.assertNotIn("fake-test-key", req.full_url)
            self.assertEqual(req.get_header("X-subscription-token"), "fake-test-key")
            self.assertIsNone(build.call_args.args[0].redirect_request(req, None, 302, "", {}, "https://example.org/"))

    def test_end_of_results_and_page_cap(self, build):
        opening = build.return_value.open
        opening.side_effect = [self.page(1, False)] + [self.page(1, True) for _ in range(10)]
        self.assertEqual(len(bench.brave_results("example", 100)), 1)
        self.assertEqual(len(bench.brave_results("example", 100)), 10)
        self.assertEqual(opening.call_count, 11)

    def test_invalid_input_does_not_issue_requests(self, build):
        for limit in (0, 101, -1, 1.1, True):
            with self.assertRaises(RuntimeError):
                bench.brave_results("example", limit)
        os.environ["BRAVE_SEARCH_API_KEY"] = "  "
        with self.assertRaises(RuntimeError):
            bench.brave_results("example", 1)
        build.assert_not_called()

    def test_bad_payload_and_http_error_are_sanitized(self, build):
        opening = build.return_value.open
        for raw in (b"{", b"{}", b'{"web":{"results":[{"title":2}]}}', b'{"web":{"results":null}}'):
            opening.return_value = io.BytesIO(raw)
            opening.return_value.status = 200
            with self.assertRaises(RuntimeError):
                bench.brave_results("example", 20)
        opening.side_effect = HTTPError("https://example.org/", 429, "fake-test-key", {}, None)
        with self.assertRaisesRegex(RuntimeError, "429") as error:
            bench.brave_results("example", 20)
        self.assertNotIn("fake-test-key", str(error.exception))


class PublicBenchmarkTests(unittest.TestCase):
    def test_locale_profiles_and_rejected_paths(self):
        base = "https://jp.linkedin.com/in/anonymous-test"
        target = "https://www.linkedin.com/in/anonymous-test/"
        for suffix in ["/", "/en", "/ja/", "/fr?trk=test", "/zh-cn", "?locale=de_DE"]:
            self.assertEqual(bench.canonical_profile_url(base + suffix), target)
        for suffix in ["/details", "/en/about", "/posts/", "/en/items", "/résumé"]:
            self.assertFalse(bench.canonical_profile_url(base + suffix))
        for url in ["https://linkedin.com.example.com/in/a/en", "https://example.org/in/a/en",
                    "https://fake@linkedin.com/in/a/en", "https://www.linkedin.com/jobs/a/en"]:
            self.assertFalse(bench.canonical_profile_url(url))

    def test_dedupe_preserves_counts_and_ignores_query(self):
        base = "https://jp.linkedin.com/in/anonymous-test"
        rows = [{"url": base + "/ja"}, {"url": base, "title": "Electrician - Example Name",
                "location": "Ottawa", "snippet": "Electrician at Example. 2014 - Present"},
                {"url": "https://example.com"}, {"url": base + "-other",
                "title": "Another Name - Editor", "snippet": "Visited Ottawa"}]
        counts, profiles = bench.measure(rows, ["Electrician"], ["Ottawa"])
        self.assertEqual((counts["rows"], counts["unique_profiles"], counts["duplicates"],
                          counts["invalid_urls"]), (4, 2, 1, 1))
        self.assertEqual(counts["role_title_and_location"], 1)
        self.assertEqual(counts["current_role_and_location"], 0)
        self.assertEqual(profiles[0]["name"], "Example Name")
        self.assertEqual(profiles[0]["ranks"], [1, 2])
        self.assertFalse(profiles[1]["location_match"])

    def test_job_mode_is_local_and_uses_approved_occupation(self):
        import sqlite3
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sample db.sqlite3"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE jobs(id TEXT, payload TEXT)")
            job = {"role":{"search_terms":['"Data Engineer" OR "データエンジニア"', "Insurance"]},
                   "settings":{"city":"Osaka", "country":"Japan"},
                   "discovery":[{"url":"https://jp.linkedin.com/in/test/ja", "title":"Test - データエンジニア"}]}
            for i in (0, 1):
                db.execute("INSERT INTO jobs VALUES(?,?)", (str(i),json.dumps(dict(job, approved=bool(i)))))
            db.commit()
            db.close()
            original = path.read_bytes()
            with patch.dict(os.environ, {"RECRUITING_DB":str(path)}):
                with self.assertRaisesRegex(ValueError, "approved"):
                    bench.job_inputs("0")
                roles, places, rows = bench.job_inputs("1")
                roles = bench.clean_terms(roles)
                self.assertEqual(bench.query_for(roles, places), 'site:linkedin.com/in/ "Data Engineer" Osaka')
                self.assertEqual(bench.measure(rows, roles, places)[0]["role_title"], 1)
            self.assertEqual(path.read_bytes(), original)

    def test_no_guess_and_no_silent_failures(self):
        with self.assertRaises(ValueError):
            bench.query_for([], ["Montreal"])
        with self.assertRaises(ValueError):
            bench.measure([{"title": "missing url"}], [], [])
        with self.assertRaises(ValueError):
            bench.query_for(["site:example.com"], ["Ottawa"])
