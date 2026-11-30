from datetime import UTC, datetime
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from outage_bot.app import Application
from outage_bot.gav import DEFAULT_GAV, gav_sort_key, next_episodes, parse_gav_catalog
from outage_bot.storage import Store

ROOT = Path(__file__).resolve().parents[1]


class GavCatalogTests(unittest.TestCase):
    def test_catalog_parses_sample_and_enabled(self):
        rows = json.loads((ROOT / "gav_queues.json").read_text())
        rows[12]["enabled"] = 1  # "3(Р)"
        catalog, enabled = parse_gav_catalog(rows + [{"id": 11, "name": "1", "type_id": 2}])
        self.assertEqual(len(catalog), 20)
        self.assertEqual(catalog["3(Р)"], 31)
        self.assertEqual(enabled, {"3(Р)"})

    def test_catalog_skips_deleted(self):
        rows = [{"id": 1, "name": "1", "type_id": 1}, {"id": 2, "name": "2", "type_id": 1, "deleted": 1}]
        self.assertEqual(parse_gav_catalog(rows), ({"1": 1}, set()))

    def test_catalog_rejects_bad_input(self):
        for rows in ([], [{"id": 1, "name": "3(P)", "type_id": 1}],  # Latin P
                     [{"id": 1, "name": "1", "type_id": 1}, {"id": 2, "name": "1", "type_id": 1}],
                     [{"id": 1, "name": "1", "type_id": 1}, {"id": 1, "name": "2", "type_id": 1}],
                     [{"id": "1", "name": "1", "type_id": 1}]):
            with self.assertRaises(ValueError):
                parse_gav_catalog(rows)

    def test_episode_lifecycle(self):
        cat = {"3": 3, "4": 4}
        e1 = next_episodes({}, {"3"}, cat, 100)
        self.assertEqual(e1, {"3": {"id": 100, "active": True, "ended": None}})
        self.assertEqual(next_episodes(e1, {"3"}, cat, 200), e1)
        e3 = next_episodes(e1, set(), cat, 300)
        self.assertEqual(e3["3"], {"id": 100, "active": False, "ended": 300})
        self.assertEqual(next_episodes(e3, set(), cat, 400), e3)
        self.assertEqual(next_episodes(e3, {"3"}, cat, 500)["3"]["id"], 500)
        self.assertNotIn("3", next_episodes(e3, set(), {"4": 4}, 600))

    def test_sort_key_and_defaults(self):
        self.assertEqual(sorted(["10", "2(Р)", "2", "1"], key=gav_sort_key), ["1", "2", "2(Р)", "10"])
        self.assertEqual(len(DEFAULT_GAV), 20)
        self.assertEqual(DEFAULT_GAV[:3], ["1", "1(Р)", "2"])


class GavFetchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = datetime(2026, 11, 16, 10, tzinfo=UTC)
        self.clock = patch("outage_bot.app.datetime", wraps=datetime)
        self.clock.start().now.return_value = self.now
        self.store = Store(":memory:")
        self.app = Application(AsyncMock(), None, self.store)

    async def asyncTearDown(self):
        self.clock.stop()
        self.store.db.close()

    async def test_fetch_stores_gav_and_bad_gav_fails_whole_refresh(self):
        slots = json.loads((ROOT / "time_series.json").read_text())
        gav = json.loads((ROOT / "gav_queues.json").read_text())
        gav[2]["enabled"] = 1  # "3"
        def respond(request):
            path = request.url.path
            if path.endswith("active"):
                value = [{"from": "2026-11-15T22:00:00Z", "series": []}]
            elif path.endswith("time-series"):
                value = slots
            elif path.endswith("by-type/1"):
                value = gav
            else:
                value = [{"id": 24, "name": "5.1", "type_id": 3}]
            return httpx.Response(200, json=value)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            self.app.client = client
            await self.app.fetch()
            self.assertEqual(len(self.store.get("gav_queues")), 20)
            self.assertTrue(self.store.get("gav_episodes")["3"]["active"])
            before = [self.store.get(k) for k in ("schedules", "gav_episodes", "last_success")]
            gav = [{"id": 1, "name": "bad", "type_id": 1}]
            with self.assertRaises(ValueError):
                await self.app.fetch()
            self.assertEqual([self.store.get(k) for k in ("schedules", "gav_episodes", "last_success")], before)


if __name__ == "__main__":
    unittest.main()
