from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from outage_bot.app import Application
from outage_bot.gav import DEFAULT_GAV, gav_sort_key, next_episodes, parse_gav_catalog
from outage_bot.schedule import Interval, Schedule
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
        # A queue briefly missing from the catalog keeps its episode, so its return is not a new cut.
        e5 = next_episodes(e1, set(), {"4": 4}, 600)
        self.assertEqual(e5["3"], e1["3"])
        self.assertEqual(next_episodes(e5, {"3"}, cat, 700)["3"], e1["3"])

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


class GavNotifyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = datetime(2026, 11, 16, 10, tzinfo=UTC)
        self.clock = patch("outage_bot.app.datetime", wraps=datetime)
        self.clock.start().now.return_value = self.now
        self.store = Store(":memory:")
        self.bot = AsyncMock()
        self.app = Application(self.bot, None, self.store)
        self.store.subscribe(1, 0)
        self.store.select_gav_queue(1, "3", 0)
        self.store.put("queues", {"5.1": 24})
        self.store.put("gav_queues", {"3": 3, "4": 4})
        self.store.put("schedules", {"5.1": Schedule(
            [Interval(self.now - timedelta(seconds=10), self.now + timedelta(hours=1), "OFF")],
            {self.now.date()}).to_json()})
        self.store.put("last_success", self.now.timestamp())

    async def asyncTearDown(self):
        self.clock.stop()
        self.store.db.close()

    def episode(self, active, ended=None, start=50):
        self.store.put("gav_episodes", {"3": {"id": start, "active": active, "ended": ended}})

    def sent(self, chat=1):
        return [c.args[1] for c in self.bot.send_message.call_args_list if c.args[0] == chat]

    async def test_active_gav_sends_on_and_suppresses_gpv(self):
        self.episode(True)
        self.store.put("change:1", "rev")
        await self.app.notify()
        await self.app.notify()
        texts = self.sent()
        self.assertEqual(len(texts), 1)
        self.assertIn("🚨 Аварійне відключення (ГАВ)\nЧерга ГАВ 3 — оператор позначив її як активну.\n"
                      "Нагадування за графіком ГПВ (черга 5.1) призупинено.", texts[0])
        self.assertEqual(self.store.get("change:1"), "rev")

    async def test_end_sends_off_then_gpv_resumes(self):
        self.episode(True)
        self.store.put("change:1", "rev")
        await self.app.notify()
        self.episode(False, ended=self.now.timestamp())
        await self.app.notify()
        texts = self.sent()[1:]
        self.assertEqual(len(texts), 3)
        self.assertIn("✅ ГАВ черги 3 завершено\nНагадування за графіком ГПВ (черга 5.1) відновлено.", texts[0])
        self.assertIn("Зараз за графіком ГПВ:", texts[0])
        self.assertIn("Графік змінився", texts[1])
        self.assertIn("Початок інтервалу", texts[2])
        await self.app.notify()
        self.assertEqual(len(self.sent()), 4)

    async def test_other_users_unaffected_and_unselected_gets_nothing(self):
        self.episode(True)
        self.store.subscribe(2, 0)
        await self.app.notify()
        texts = self.sent(2)
        self.assertEqual(len(texts), 1)
        self.assertIn("Початок інтервалу", texts[0])
        self.assertNotIn("ГАВ", texts[0])

    async def test_no_off_without_on(self):
        self.episode(False, ended=self.now.timestamp())
        await self.app.notify()
        self.assertEqual(len(self.sent()), 1)
        self.assertNotIn("ГАВ", self.sent()[0])

    async def test_paused_through_end_gets_no_late_off(self):
        self.episode(True)
        await self.app.notify()
        self.store.pause(1)
        self.episode(False, ended=self.now.timestamp())
        await self.app.notify()
        self.store.subscribe(1, self.now.timestamp() + 3600)
        await self.app.notify()
        self.assertFalse(any("завершено" in t for t in self.sent()))

    async def test_switching_gav_mid_episode(self):
        self.episode(True)
        await self.app.notify()
        self.store.select_gav_queue(1, "4", 0)
        await self.app.notify()
        texts = self.sent()
        self.assertEqual(len(texts), 2)
        self.assertNotIn("завершено", texts[1])
        self.assertIn("Початок інтервалу", texts[1])

    async def test_switching_back_after_end_sends_no_late_off(self):
        self.episode(True)
        await self.app.notify()
        self.store.select_gav_queue(1, "4", self.now.timestamp() + 60)
        self.episode(False, ended=self.now.timestamp() + 120)
        await self.app.notify()
        self.store.select_gav_queue(1, "3", self.now.timestamp() + 3600)
        await self.app.notify()
        self.assertFalse(any("завершено" in t for t in self.sent()))

    async def test_long_episode_on_notice_survives_weekly_prune(self):
        self.episode(True)
        await self.app.notify()
        self.store.prune(self.now.timestamp() + 8 * 86400)
        await self.app.notify()
        self.assertEqual(len([t for t in self.sent() if "🚨" in t]), 1)

    async def test_queue_returning_mid_cut_keeps_episode(self):
        self.episode(True)
        await self.app.notify()
        self.store.put("gav_queues", {"4": 4})
        await self.app.notify()
        self.store.put("gav_queues", {"3": 3, "4": 4})
        await self.app.notify()
        self.assertEqual(len([t for t in self.sent() if "🚨" in t]), 1)

    async def test_unavailable_warning_repeats_after_queue_returns(self):
        self.store.put("gav_queues", {"4": 4})
        await self.app.notify()
        self.store.put("gav_queues", {"3": 3, "4": 4})
        await self.app.notify()
        self.store.put("gav_queues", {"4": 4})
        await self.app.notify()
        self.assertEqual(len([t for t in self.sent() if "недоступна" in t]), 2)

    async def test_selecting_active_queue_says_active_now(self):
        self.store.select_gav_queue(1, None, 0)
        self.episode(True)
        text = self.app.screen(1, "/gav", ["3"])[0]
        self.assertIn("Черга ГАВ 3 зараз активна", text)
        self.assertNotIn("повідомить, коли", text)

    async def test_missing_gav_queue_warns_once_and_gpv_continues(self):
        self.store.select_gav_queue(1, "7", 0)
        await self.app.notify()
        await self.app.notify()
        texts = self.sent()
        self.assertEqual(len(texts), 2)
        self.assertIn("⚠️ Черга ГАВ 7 недоступна.", texts[0])
        self.assertIn("Початок інтервалу", texts[1])

    async def test_paused_user_gets_nothing_during_gav(self):
        self.episode(True)
        self.store.pause(1)
        await self.app.notify()
        self.bot.send_message.assert_not_awaited()

    async def test_stale_data_sends_no_gav_notice(self):
        self.episode(True)
        self.store.put("last_success", self.now.timestamp() - 10_000)
        self.app.started = 0
        await self.app.notify()
        self.assertFalse(any("ГАВ" in t for t in self.sent()))


    async def test_screens_show_gav(self):
        self.episode(True)
        for cmd in ["/today", "/next"]:
            self.assertTrue(self.app.screen(1, cmd)[0].startswith("🚨 Зараз діє ГАВ (черга 3)"))
        self.assertIn("ГАВ: 3 · активна", self.app.screen(1, "/status")[0])
        self.assertIn("ГПВ 5.1 · ГАВ 3", self.app.screen(1, "/menu")[0])
        self.store.put("gav_episodes", {})
        self.assertIn("ГАВ: 3 · неактивна", self.app.screen(1, "/status")[0])
        self.assertFalse(self.app.screen(1, "/today")[0].startswith("🚨"))
        self.store.select_gav_queue(1, None, 0)
        self.assertIn("ГАВ: не обрано", self.app.screen(1, "/status")[0])
        self.assertIn("ГПВ 5.1 · ГАВ —", self.app.screen(1, "/settings")[0])


if __name__ == "__main__":
    unittest.main()
