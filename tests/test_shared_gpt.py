import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import shared_gpt as gpt


class SharedGptTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(gpt, "DATA", self.folder))

    def test_missing_usage_is_unknown(self):
        self.assertEqual(gpt.settlement("id", {"output_tokens": 3})["outcome"], "unknown")
        self.assertEqual(gpt.settlement("id", None, True)["outcome"], "rejected")
        result = gpt.settlement(
            "id",
            {
                "input_tokens": 45,
                "output_tokens": 23,
                "input_tokens_details": {"cached_tokens": 12, "cache_write_tokens": 8},
            },
        )
        self.assertEqual((result["outcome"], result["long_writes"]), ("used", 8))

    def test_outbox_replays_only_settlement(self):
        route = {"model": "gpt-sample", "version": 1, "role": "daily_mini", "project": "dot"}
        request = {"model": "gpt-sample", "input": [{"content": "private"}], "max_output_tokens": 100}
        history = []

        def answer(project, path, body):
            history.append(path)
            if path == "/budget/reserve":
                return {
                    "model": route["model"],
                    "version": 1,
                    "event_id": body["event_id"],
                    "duplicate": False,
                }
            if len(history) == 2:
                raise gpt.Unavailable()
            return {"settled": True}

        with patch.object(gpt, "gateway", side_effect=answer):
            event = gpt.reserve(route, request)
            gpt.finish("dot", event, {"input_tokens": 9, "output_tokens": 11}, False)
            path = self.folder / "gpt-outbox" / (event + ".json")
            self.assertNotIn("private", path.read_text())
            self.assertEqual(json.loads(path.read_text())["payload"]["outcome"], "used")
            gpt.deliver(path)
            self.assertFalse(path.exists())
            self.assertEqual(history, ["/budget/reserve", "/budget/settle", "/budget/settle"])

    def test_reject_unknown_provider_ids_and_keep_existing_policy(self):
        roles = {r: {"model": "gpt-sample-" + str(i)} for i, r in enumerate(gpt.ORDER)}
        change = {"version": 1, "roles": {**roles, "light_luna": {"model": "gpt-new"}}, "verified": True}
        with (
            patch.object(gpt, "catalog", return_value={"roles": roles, "version": 1}),
            patch.object(gpt, "gateway") as gate,
            patch.object(gpt.httpx, "Client") as client,
        ):
            get = client.return_value.__enter__.return_value.get
            get.return_value = httpx.Response(404)
            with self.assertRaises(gpt.Unavailable):
                gpt.publish(change, "test")
            gate.assert_not_called()
            get.return_value = httpx.Response(200, json={"id": "gpt-new"})
            gpt.publish(change, "test")
            gate.assert_called_once_with("admin", "/models", change)
