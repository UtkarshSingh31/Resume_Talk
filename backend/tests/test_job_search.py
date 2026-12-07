import unittest
from unittest.mock import Mock, patch

import requests

from app.core.graph import nodes


class FetchJobOpeningsTests(unittest.TestCase):
    @patch.object(nodes.settings, "RAPID_API_KEY", "rapid-key")
    @patch.object(nodes.settings, "TAVILY_API_KEY", "tavily-key")
    @patch("app.core.graph.nodes.requests.post")
    @patch("app.core.graph.nodes.requests.get")
    def test_merges_sources_and_removes_duplicate_links(self, mock_get, mock_post):
        rapid_response = Mock()
        rapid_response.json.return_value = {
            "data": [
                {"job_title": "Backend Engineer", "employer_name": "Acme", "job_apply_link": "https://jobs.example/1"}
            ]
        }
        tavily_response = Mock()
        tavily_response.json.return_value = {
            "results": [
                {"title": "Same listing", "url": "https://jobs.example/1/"},
                {"title": "Platform Engineer", "url": "https://jobs.example/2", "content": "Build platform services."},
            ]
        }
        mock_get.return_value = rapid_response
        mock_post.return_value = tavily_response

        result = nodes.fetch_job_openings({"job_role": "Engineer", "job_level": "Senior"})

        self.assertEqual(
            [job["source"] for job in result["job_openings"]],
            ["RapidAPI JSearch", "Tavily"],
        )
        self.assertEqual(result["job_openings"][1]["description"], "Build platform services.")
        self.assertTrue(result["jobs_fetched"])

    @patch.object(nodes.settings, "RAPID_API_KEY", "rapid-key")
    @patch.object(nodes.settings, "TAVILY_API_KEY", "tavily-key")
    @patch("app.core.graph.nodes.requests.post")
    @patch("app.core.graph.nodes.requests.get")
    def test_keeps_rapidapi_results_when_tavily_fails(self, mock_get, mock_post):
        rapid_response = Mock()
        rapid_response.json.return_value = {
            "data": [
                {"job_title": "Backend Engineer", "employer_name": "Acme", "job_apply_link": "https://jobs.example/1"}
            ]
        }
        mock_get.return_value = rapid_response
        mock_post.side_effect = requests.Timeout("Tavily timed out")

        result = nodes.fetch_job_openings({"job_role": "Engineer", "job_level": "Senior"})

        self.assertEqual(len(result["job_openings"]), 1)
        self.assertEqual(result["job_openings"][0]["source"], "RapidAPI JSearch")
        self.assertIn("Tavily job search unavailable", result["job_error"])
        self.assertTrue(any("Tavily job search unavailable" in warning for warning in result["warnings"]))

    @patch.object(nodes.settings, "RAPID_API_KEY", None)
    @patch.object(nodes.settings, "TAVILY_API_KEY", "tavily-key")
    @patch("app.core.graph.nodes.requests.post")
    @patch("app.core.graph.nodes.requests.get")
    def test_uses_tavily_when_rapidapi_key_is_missing(self, mock_get, mock_post):
        tavily_response = Mock()
        tavily_response.json.return_value = {
            "results": [{"title": "Backend Engineer", "url": "https://jobs.example/2"}]
        }
        mock_post.return_value = tavily_response

        result = nodes.fetch_job_openings({"job_role": "Engineer", "job_level": "Senior"})

        mock_get.assert_not_called()
        self.assertEqual(result["job_openings"][0]["source"], "Tavily")
        self.assertTrue(any("RAPID_API_KEY is not configured" in warning for warning in result["warnings"]))


if __name__ == "__main__":
    unittest.main()
