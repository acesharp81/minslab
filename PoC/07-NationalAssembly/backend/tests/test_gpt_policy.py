"""No upstream or real metering calls. Exercise gateway boundaries and price validation."""

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from app import openrouter_gateway
from app.services import gpt_policy as policy
from fastapi.testclient import TestClient
from pydantic import ValidationError


class PolicyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(openrouter_gateway.app)
        self.enterContext(patch.dict(os.environ, {"MINSLAB_GPT_DOT": "x" * 48}))
        self.headers = {"x-minslab-project": "dot", "x-minslab-gpt-token": "x" * 48}
        migration = (Path(__file__).parents[1] / "migrations/0072_gpt_policy.sql").read_text()
        self.roles = json.loads(migration.split("VALUES ('")[1].split("', 'Initial")[0])

    def test_permissions(self) -> None:
        url = "/internal/v2/models"
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.get(url + "?detail=true", headers=self.headers).status_code, 403)
        with patch.object(policy, "connect") as conn, patch.object(policy, "get_settings"):
            conn.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = (
                1,
                self.roles,
            )
            self.assertEqual(self.client.get(url, headers=self.headers).json()["roles"], self.roles)
        change = {"version": 1, "roles": self.roles, "reason": "test", "verified": True}
        self.assertEqual(self.client.post(url, json=change, headers=self.headers).status_code, 403)
        data = {
            "event_id": "gpt2-" + "a" * 32,
            "role": "daily_main",
            "version": 1,
            "project": "home_chat",
            "workload": "chat",
            "input_bound": 100,
            "output_bound": 250,
        }
        reserve = "/internal/v2/budget/reserve"
        self.assertEqual(self.client.post(reserve, json=data, headers=self.headers).status_code, 403)
        data.update(project="dot", workload="insight", model="other")
        self.assertEqual(self.client.post(reserve, json=data, headers=self.headers).status_code, 422)

    def test_validation_and_cache(self) -> None:
        event = "gpt2-" + "b" * 32
        data = policy.Settlement(
            event_id=event,
            outcome="used",
            input_tokens=1000,
            output_tokens=100,
            cached=100,
            writes=100,
            long_writes=100,
        )
        self.assertAlmostEqual(policy.charge(self.roles["standard_astra"], data), 0.01244)
        with self.assertRaises(ValidationError):
            policy.Settlement(event_id=event, outcome="used", input_tokens=1, cached=2)
        with self.assertRaises(ValidationError):
            policy.Update(version=1, roles=self.roles, reason="test", verified=False)
        self.roles["daily_main"]["model"] = "gpt-6-test"
        with self.assertRaises(ValidationError):
            policy.Update(version=1, roles=self.roles, reason="test", verified=True)
