import json
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from app.services.brief_projection import BriefProjections


class ProjectionTests(TestCase):
    def test_versions_and_views(self):
        projections = BriefProjections()
        topic = {"segment_ids": [1], "title": "본회의"}
        build = Mock(return_value={"brief": topic, "structured_brief": topic})
        uid = uuid4()
        def fetch(screen):
            return projections.get("database", uid, build, screen=screen)
        with patch("app.services.brief_projection.revision", side_effect=["a","a","a","b",None]):
            self.assertIsNone(fetch(None))
            self.assertEqual(json.loads(fetch(True))["brief"], {"title":"본회의"})
            self.assertEqual(json.loads(fetch(False)), build.return_value)
            build.assert_called_once_with(uid)
            fetch(True)
            self.assertEqual(build.call_count, 2)
            self.assertIsNone(fetch(True))

    def test_failure_keeps_short_cache_path(self):
        with patch("app.services.brief_projection.revision", side_effect=RuntimeError):
            self.assertIsNone(BriefProjections().get("db", uuid4(), Mock(), screen=True))
