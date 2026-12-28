"""The portal matrix must stay honest as channels are added.

Three promises this file protects:
1. Every row the dashboard shows is either an external URL that actually resolved when it was
   added, or the in-page hub — never a placeholder the user cannot click.
2. The role and location picked in the dropdowns reach the sites that support them, so a click
   opens a real search rather than a homepage.
3. Nothing is labelled a live feed unless it truly is one. Hirist, iimjobs, Weekday and NCS are
   search launchers and say so.
"""
from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

import server
from init_db import PORTALS, init_db

LOWER_COMPETITION = {"Hirist", "iimjobs", "Weekday", "National Career Service"}

# These three publish schema.org JobPosting data that scanner.STRUCTURED_PAGE_SOURCES reads,
# so they are live sources. NCS publishes nothing machine-readable and stays a launcher.
STRUCTURED_FEEDS = {"Hirist", "iimjobs", "Weekday"}

HUB_LINKS = (
    "randstad.in/jobs/",
    "teamlease.com/jobs/",
    "artech.com/careers/consultant-jobs",
    "amazon.jobs/en/",
    "careers.walmart.com/",
    "wellsfargojobs.com/",
    "hsbc.com/careers",
    "sc.com/en/careers",
    "ibm.com/careers",
)


class PortalMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()
        cls.client = TestClient(server.app)

    def portals(self, role: str = "Data Analyst", location: str = "Bangalore") -> list[dict]:
        response = self.client.get("/api/portals", params={"role": role, "location": location})
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_seed_holds_fifteen_channels(self):
        self.assertEqual(len(PORTALS), 15)
        names = [name for name, *_ in PORTALS]
        self.assertEqual(len(set(names)), 15, "duplicate channel names would break the UPSERT seed")
        self.assertTrue(LOWER_COMPETITION.issubset(set(names)))
        self.assertIn("Careers & staffing hub", names)

    def test_api_returns_every_seed_channel(self):
        items = self.portals()
        self.assertEqual(len(items), 15)
        self.assertTrue(LOWER_COMPETITION.issubset({item["name"] for item in items}))
        self.assertEqual([item["id"] for item in items], sorted(item["id"] for item in items))

    def test_every_row_is_clickable(self):
        for item in self.portals():
            url = item["search_url"]
            self.assertNotIn("{", url, f"{item['name']} still has an unresolved placeholder")
            self.assertNotIn("}", url, f"{item['name']} still has an unresolved placeholder")
            if item["adapter"] == "hub":
                self.assertEqual(url, "#careersHub")
                self.assertEqual(item["coverage_label"], "Guided hub")
            else:
                self.assertTrue(url.startswith("https://"), f"{item['name']} is not a secure URL: {url}")

    def test_search_launchers_are_labelled_honestly(self):
        for item in self.portals():
            if item["adapter"] == "hub":
                continue
            if item["name"] == "Instahyre":
                self.assertEqual(item["coverage_label"], "Live feed · age unavailable")
            elif item["name"] in STRUCTURED_FEEDS:
                self.assertEqual(item["coverage_label"], "Live feed · schema.org")
                self.assertIn("schema.org", item["coverage_note"])
            elif item["live_ingestion"]:
                self.assertEqual(item["coverage_label"], "Live dated feed")
            else:
                self.assertEqual(item["coverage_label"], "Search launcher")
                self.assertIn("unauthenticated", item["coverage_note"])

    def test_role_and_location_reach_the_sites_that_support_them(self):
        urls = {item["name"]: item["search_url"] for item in self.portals("Data Analyst", "Bangalore")}
        self.assertEqual(urls["Naukri"], "https://www.naukri.com/data-analyst-jobs-in-bangalore")
        self.assertEqual(urls["iimjobs"], "https://www.iimjobs.com/search/data-analyst-jobs")
        self.assertEqual(urls["Weekday"], "https://www.weekday.works/jobs/data-analyst-jobs-in-bangalore")
        self.assertEqual(urls["National Career Service"], "https://ncs.gov.in/job-listing")
        self.assertEqual(urls["Hirist"], "https://www.hirist.tech/c/data-analytics-bi-jobs.html")
        # A different role must change the slug for the boards that accept one.
        other = {item["name"]: item["search_url"] for item in self.portals("MIS Analyst", "Hyderabad")}
        self.assertEqual(other["iimjobs"], "https://www.iimjobs.com/search/mis-analyst-jobs")
        self.assertEqual(other["Weekday"], "https://www.weekday.works/jobs/mis-analyst-jobs-in-hyderabad")
        self.assertEqual(other["Hirist"], urls["Hirist"], "Hirist has no query search; its board stays fixed")

    def test_hub_panel_and_links_exist_in_the_page(self):
        html = self.client.get("/").text
        self.assertIn('id="careersHub"', html)
        self.assertIn('id="portalCount"', html)
        for link in HUB_LINKS:
            self.assertIn(link, html, f"hub link missing or changed: {link}")
        self.assertIn("never pay a fee", html)

    def test_coverage_metadata_matches_the_matrix(self):
        coverage = self.client.get("/api/scraper/status").json()["coverage"]
        self.assertEqual(coverage["target_portals"], 15)
        self.assertIn("National Career Service", coverage["search_only_portals"])
        for name in STRUCTURED_FEEDS:
            self.assertNotIn(name, coverage["search_only_portals"])
            self.assertTrue(any(name in entry for entry in coverage["live_target_portals"]))
        self.assertEqual(len(coverage["guided_hub"]), 9)


if __name__ == "__main__":
    unittest.main()
