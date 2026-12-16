import unittest

from recruiting.evidence_metrics import analyze


class EvidenceMetricsTest(unittest.TestCase):
    url = "https://jp.linkedin.com/in/example-test"

    def test_empty_and_non_profile(self):
        rows = [{}, {"url": "https://www.linkedin.com/company/example"}, {"url": self.url}]
        result, = analyze(rows, [], [])
        self.assertEqual(result["ranks"], [3])
        self.assertFalse(result["name"] or result["role_text"] or result["dates"])

    def test_english_and_japanese_aliases_merge(self):
        rows = [
            {"url": self.url + "/en", "title": "Example One - Analyst | LinkedIn",
             "snippet": "# Example One\n\n## Analyst\n### \nJapan\n## About\nSome context."},
            {"url": self.url + "/ja", "snippet": (
                "# Example Two\n## 設計者\n\n日本 京都府\n\n## 職務経験\n"
                "* ### Analyst\n\n#### Example\n\n2020年 – 現在\n"
                "* ### 設計者\n#### Other\n2019年 – 2020年\n"
                "* ### 設計者\n#### New\n2021年5月 – 現在 2年")}
        ]
        result, = analyze(rows, ["設計者"], ["京都"])
        self.assertEqual(result["ranks"], [1, 2])
        self.assertEqual(result["url"], rows[0]["url"])
        for key in ("about", "role_title", "role_text", "location_match", "dated_job",
                    "date_range", "job_role", "current_role"):
            self.assertTrue(result[key], key)
        self.assertEqual(result["employer"], "New")
        self.assertEqual(result["dates"], "2021年5月 – 現在")

    def test_plain_snippet_and_metadata(self):
        row = {"url": self.url, "title": "Example - Designers | LinkedIn",
               "snippet": 'Source query: "Designer" Toronto; Sales at an agency in Toronto'}
        result, = analyze([row], ["designer"], ["Toronto"])
        self.assertFalse(result["role_text"] or result["location_match"])
        row.update(title="Example - Lead <strong>Designer</strong> | LinkedIn",
                   snippet="Location: Toronto\nEducation 2014 - 2018")
        result, = analyze([row], "designer", "Toronto")
        self.assertTrue(result["role_title"] and result["location_match"] and result["date_range"])
        self.assertFalse(result["dated_job"])

    def test_no_mixing_roles_and_dates(self):
        row = {"url": self.url, "snippet": (
            "# Example\n## Editor\nLondon\n## Experience\n"
            "* ### Editor\n#### Example\n"
            "* ### Analyst\n#### Elsewhere\nJan 2024 - Present\n"
            "## Education\n* ### Editor\n#### College\n2023 - Present")}
        result, = analyze([row], ["Editor"], ["London"])
        self.assertTrue(result["dated_job"])
        self.assertFalse(result["job_role"] or result["current_role"])

    def test_french(self):
        row = {"url": self.url, "snippet": (
            "# Example\n## Analyste\nParis\n## À propos\n\n## Expérience\n"
            "* ### Analyste\n#### Exemple\navr. 2025 - aujourd’hui 1 an")}
        result, = analyze([row], ["Analyste"], ["Paris"])
        self.assertTrue(result["current_role"])
        self.assertFalse(result["about"])
