"""Live ingestion for the boards that publish schema.org data.

Hirist, iimjobs and Weekday have no listings API. They do publish schema.org JobPosting
JSON-LD for search engines, and their robots.txt allows the pages we read, so the scanner
parses that data with the declared crawl delay honoured. Three promises are protected here:

1. The parser is generic — arrays, @graph, ListItem wrappers and malformed blocks are all
   handled, so a small template change on a site does not silently break ingestion.
2. A page that stops publishing JobPosting data raises an explicit error. It never returns
   an empty list that looks like "nothing was posted today".
3. Every field the policy engine depends on (url, title, company, location, datePosted)
   survives the mapping, and remote/TELECOMMUTE work is not lost.
"""
from __future__ import annotations

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import scanner


def _page(*documents: object) -> str:
    blocks = "".join(
        f'<script type="application/ld+json">{json.dumps(document)}</script>' for document in documents
    )
    return f"<html><head>{blocks}</head><body><h1>Jobs</h1></body></html>"


POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Data Analyst",
    "datePosted": "2026-12-27",
    "url": "https://www.iimjobs.com/j/example-data-analyst-123456",
    "hiringOrganization": {"@type": "Organization", "name": "Reventage"},
    "jobLocation": {
        "@type": "Place",
        "address": {"@type": "PostalAddress", "addressLocality": "Bangalore", "addressCountry": "IN"},
    },
    "description": "<p>SQL, Power BI and reporting for the operations team.</p>",
    "employmentType": "FULL_TIME",
    "baseSalary": {"@type": "MonetaryAmount", "value": {"@type": "QuantitativeValue", "value": 900000, "unitText": "YEAR"}},
}


class JsonLdExtractionTests(unittest.TestCase):
    def test_single_posting_is_found(self):
        postings = scanner.extract_json_ld_jobpostings(_page(POSTING))
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0]["title"], "Data Analyst")

    def test_array_graph_and_list_item_wrappers_are_unwrapped(self):
        page = _page(
            [POSTING, {"@type": "JobPosting", "title": "MIS Executive", "url": "https://example.test/2"}],
            {"@context": "https://schema.org", "@graph": [{"@type": "WebSite"}, POSTING]},
            {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "item": POSTING}]},
        )
        titles = [posting.get("title") for posting in scanner.extract_json_ld_jobpostings(page)]
        self.assertEqual(titles.count("Data Analyst"), 3)
        self.assertIn("MIS Executive", titles)

    def test_broken_and_unrelated_blocks_are_ignored(self):
        page = (
            '<script type="application/ld+json">{not json</script>'
            '<script type="application/ld+json">{"@type": "Organization", "name": "X"}</script>'
            "<script type='application/ld+json'>   </script>"
        )
        self.assertEqual(scanner.extract_json_ld_jobpostings(page), [])


class JsonLdMappingTests(unittest.TestCase):
    def test_fields_survive_the_mapping(self):
        job = scanner.json_ld_job("iimjobs", POSTING, "Data Analyst / MIS", "iimjobs public search page")
        self.assertIsNotNone(job)
        self.assertEqual(job["source"], "iimjobs")
        self.assertEqual(job["title"], "Data Analyst")
        self.assertEqual(job["company"], "Reventage")
        self.assertIn("Bangalore", job["location"])
        self.assertEqual(job["url"], POSTING["url"])
        self.assertTrue(job["posted_at"].startswith("2026-12-27"))
        self.assertNotIn("<p>", job["description"])
        self.assertIn("900000", job["salary_text"])
        self.assertEqual(job["employment_type"], "FULL_TIME")

    def test_telecommute_posting_keeps_a_remote_location(self):
        node = {"title": "Reporting Analyst", "url": "https://example.test/remote", "jobLocationType": "TELECOMMUTE"}
        job = scanner.json_ld_job("Weekday", node, "Data Analyst", "weekday page")
        self.assertEqual(job["location"], "Remote (worldwide)")

    def test_posting_without_a_url_is_dropped(self):
        self.assertIsNone(scanner.json_ld_job("Hirist", {"title": "Data Analyst"}, "Data Analyst", "hirist board"))
        self.assertIsNone(scanner.json_ld_job("Hirist", {"url": "https://example.test/x"}, "Data Analyst", "hirist board"))


class StructuredSourceRunTests(unittest.TestCase):
    def _client(self, responses: list[str]):
        client = AsyncMock()
        client.get = AsyncMock(side_effect=[_FakeResponse(body) for body in responses])
        return client

    def test_jobs_are_read_from_every_declared_page(self):
        with patch.object(asyncio, "sleep", new=AsyncMock()) as slept:
            jobs, errors = asyncio.run(
                scanner.structured_source_jobs(self._client([_page(POSTING), _page(POSTING)]), "iimjobs")
            )
        self.assertEqual(len(jobs), 2)
        self.assertEqual(errors, [])
        slept.assert_awaited(), "the second page must wait for the declared crawl delay"

    def test_missing_structured_data_is_an_explicit_error(self):
        with patch.object(asyncio, "sleep", new=AsyncMock()):
            jobs, errors = asyncio.run(
                scanner.structured_source_jobs(self._client(["<html><body>nothing here</body></html>"]), "Hirist")
            )
        self.assertEqual(jobs, [])
        self.assertEqual(len(errors), 1)
        self.assertIn("no JobPosting structured data", errors[0])
        self.assertIn("Hirist", errors[0])

    def test_http_failure_is_reported_not_raised(self):
        client = AsyncMock()
        client.get = AsyncMock(side_effect=RuntimeError("403 blocked"))
        with patch.object(asyncio, "sleep", new=AsyncMock()):
            jobs, errors = asyncio.run(scanner.structured_source_jobs(client, "Weekday"))
        self.assertEqual(jobs, [])
        self.assertTrue(all("Weekday" in error for error in errors))

    def test_crawl_delay_respects_each_sites_robots_txt(self):
        # iimjobs and Hirist declare Crawl-delay: 10, Weekday declares 1. We must not go faster.
        self.assertGreaterEqual(scanner.STRUCTURED_PAGE_SOURCES["iimjobs"]["delay"], 10)
        self.assertGreaterEqual(scanner.STRUCTURED_PAGE_SOURCES["Hirist"]["delay"], 10)
        self.assertGreaterEqual(scanner.STRUCTURED_PAGE_SOURCES["Weekday"]["delay"], 1)
        for config in scanner.STRUCTURED_PAGE_SOURCES.values():
            self.assertTrue(config["pages"])
            for page in config["pages"]:
                self.assertTrue(page.startswith("https://"), page)


class _FakeResponse:
    def __init__(self, text: str):
        self.text = text
        self.status_code = 200

    def raise_for_status(self):
        return None


if __name__ == "__main__":
    unittest.main()
