"""Homepage registration and the boundary between the website and the local MCP."""

import json
import unittest
from unittest.mock import patch

from test_site_api import call_app

from portfolio_loader import load_poc_projects


class MetaRoutes(unittest.IsolatedAsyncioTestCase):
    def test_project(self):
        items = [p for p in load_poc_projects() if p["no"] == "14"]
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(
            (item["id"], item["title"], item["app_path"]), ("meta", "메타문서MCP", "/poc/meta/")
        )
        self.assertEqual(item["code"], "")

    async def test_paths(self):
        for path in ("/meta", "/meta/", "/poc/meta"):
            for method in ("GET", "HEAD"):
                start, body = await call_app(path, method)
                self.assertEqual(start["status"], 307)
                self.assertEqual(dict(start["headers"])[b"location"], b"/poc/meta/")
                self.assertFalse(body)
        for path in (
            "",
            "app.js",
            "styles.css",
            "models.html",
            "editor.js",
            "editor.css",
            "fill.html",
            "work.js",
            "trial.js",
            "reuse.js",
            "work.css",
            "builder.html",
            "assist.js",
            "assist.css",
            "check.html",
            "check.js",
            "check.css",
            "builder.js",
            "builder.css",
            "library.js",
            "api/work/catalog",
            "health",
            "api/demo",
            "demo/C-result.hwpx",
            "demo/project-form.hwpx",
            "demo/project-source.hwpx",
            "demo/training-source.hwpx",
        ):
            start, body = await call_app("/poc/meta/" + path)
            self.assertEqual(start["status"], 200)
            self.assertTrue(body)
            head, empty = await call_app("/poc/meta/" + path, "HEAD")
            self.assertFalse(empty)
            self.assertEqual(int(dict(head["headers"])[b"content-length"]), len(body))

    async def test_example_ai_requires_the_site_session(self):
        url = "/poc/meta/api/work/catalog"
        _, public = await call_app(url, headers=[(b"x-admin", b"true")])
        self.assertFalse(json.loads(public)["models"])
        self.assertFalse(json.loads(public)["practice_ai"])
        for route in ("work", "forms"):
            start, _ = await call_app(
                f"/poc/meta/api/{route}/assist", "POST", headers=[(b"x-admin", b"true")]
            )
            self.assertEqual(start["status"], 403)
        with patch("main.admin_session", return_value={"exp": 1}):
            _, authorised = await call_app(url)
            self.assertEqual(len(json.loads(authorised)["models"]), 3)
            self.assertTrue(json.loads(authorised)["practice_ai"])
            for route in ("work", "forms"):
                start, _ = await call_app(f"/poc/meta/api/{route}/assist", "POST")
                self.assertEqual(start["status"], 422)

    async def test_no_private_files_or_generation(self):
        for path in ("data/review/jobs.sqlite3", "examples/phase2.json", "api/work/open"):
            start, _ = await call_app("/poc/meta/" + path)
            self.assertEqual(start["status"], 404)
        for path in (".env", "../.env", "plan/README.md", "project.json", "meta_mcp/server.py", "mcp"):
            start, _ = await call_app("/poc/meta/" + path)
            self.assertEqual(start["status"], 404)
        for path in ("/meta", "/poc/meta", "/poc/meta/", "/poc/meta/api/models", "/poc/meta/mcp"):
            start, _ = await call_app(path, "POST")
            self.assertEqual(start["status"], 405)
