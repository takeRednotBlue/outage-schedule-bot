from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from outage_bot.engine import due_events
from outage_bot.schedule import KYIV, Interval, Schedule, describe, parse_schedule, render_day, render_days
from outage_bot.storage import Store

ROOT = Path(__file__).resolve().parents[1]
FOLLOW = frozenset({"OFF", "SURE_OFF"})


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.slots = json.loads((ROOT / "time_series.json").read_text())

    def schedule(self, rows, day="2026-11-13T22:00:00Z"):
        return parse_schedule([{"from": day, "series": [
            {"outage_queue_id": queue, "time_series_id": slot, "type": kind}
            for queue, slot, kind in rows]}], self.slots)

    def test_saved_provider_response(self):
        result = parse_schedule(json.loads((ROOT / "active.json").read_text()), self.slots)
        self.assertEqual(result.days, {date(2026, 11, 15), date(2026, 11, 16)})
        # Exact queue 5.1 intervals in the updated multi-day provider sample.
        self.assertEqual(
            [(i.start.strftime("%d %H:%M"), i.end.strftime("%d %H:%M"), i.kind)
             for i in result.intervals],
            [("15 15:00", "15 15:30", "PROBABLY_OFF"),
             ("15 15:30", "15 19:00", "SURE_OFF"),
             ("15 19:00", "15 21:30", "OFF"),
             ("15 21:30", "15 22:00", "PROBABLY_OFF"),
             ("16 12:00", "16 12:30", "PROBABLY_OFF"),
             ("16 12:30", "16 15:00", "OFF"),
             ("16 15:00", "16 15:30", "PROBABLY_OFF")])
        self.assertEqual(Schedule.from_json(result.to_json()), result)

    def test_sure_off_merges_and_keeps_neighboring_statuses(self):
        result = self.schedule([(24, 1, "PROBABLY_OFF"), (24, 2, "SURE_OFF"),
                                (24, 3, "SURE_OFF"), (24, 4, "OFF")])
        self.assertEqual([i.kind for i in result.intervals], ["PROBABLY_OFF", "SURE_OFF", "OFF"])
        self.assertEqual(result.intervals[1].end - result.intervals[1].start, timedelta(hours=1))
        self.assertIn("Актуальне відключення за даними оператора", describe(result.intervals[1]))

    def test_duplicate_slot_keeps_most_severe_status(self):
        # Provider sends OFF and SURE_OFF for the same slot (seen 2026-12-08, queues 2.2/5.2).
        result = self.schedule([(24, 12, "OFF"), (24, 13, "OFF"), (24, 14, "OFF"),
                                (24, 14, "SURE_OFF"), (24, 15, "PROBABLY_OFF"), (24, 15, "OFF")])
        self.assertEqual([(i.start.strftime("%H:%M"), i.end.strftime("%H:%M"), i.kind)
                          for i in result.intervals],
                         [("03:30", "04:30", "OFF"), ("04:30", "05:00", "SURE_OFF"),
                          ("05:00", "05:30", "OFF")])

    def test_merge_midnight_and_queue_filter(self):
        result = self.schedule([(24, 47, "OFF"), (24, 48, "OFF"), (25, 1, "OFF")])
        self.assertEqual(result.intervals, [Interval(datetime(2026, 11, 14, 21, tzinfo=UTC),
                                                    datetime(2026, 11, 14, 22, tzinfo=UTC), "OFF")])

    def test_live_response_with_possible_outage(self):
        # 2026-12-18: the operator added POSSIBLE_OUTAGE, sent under other statuses for the same slot.
        result = parse_schedule(json.loads((ROOT / "active_2026-12-18.json").read_text()), self.slots)
        self.assertEqual(result.days, {date(2026, 12, 18)})
        self.assertEqual(
            [(i.start.astimezone(KYIV).strftime("%H:%M"), i.end.astimezone(KYIV).strftime("%H:%M"), i.kind)
             for i in result.intervals],
            [("00:00", "01:30", "OFF"), ("01:30", "02:00", "PROBABLY_OFF"),
             ("04:00", "08:00", "POSSIBLE_OUTAGE"),
             ("10:00", "10:30", "PROBABLY_OFF"), ("10:30", "13:30", "OFF"), ("13:30", "14:00", "PROBABLY_OFF"),
             ("16:00", "18:00", "POSSIBLE_OUTAGE"),
             ("18:00", "18:30", "PROBABLY_OFF"), ("18:30", "19:30", "OFF"), ("19:30", "20:00", "PROBABLY_OFF"),
             ("22:00", "22:30", "PROBABLY_OFF"), ("22:30", "23:30", "OFF"), ("23:30", "00:00", "PROBABLY_OFF")])
        expected = [
            "📅 5.1 · 18.12", "",
            "🔴 00:00–01:30  🟠 +30", "🟢 02:00–04:00", "🟡 04:00–08:00", "🟢 08:00–10:00",
            "🔴 10:30–13:30  🟠 ±30", "🟢 14:00–16:00", "🟡 16:00–18:00",
            "🔴 18:30–19:30  🟠 ±30", "🟢 20:00–22:00",
            "🔴 22:30–23:30  🟠 ±30", "",
            "🔴 6:30 · 🟡 6:00",
            "🔴 відключення · 🟢 світло є",
            "🟡 можливе · 🟠 межі ±30 хв"]
        self.assertEqual(render_day(result, date(2026, 12, 18)), "\n".join(expected))
        # Each line must fit a phone screen; emoji count as two characters.
        for line in expected:
            self.assertLessEqual(len(line) + sum(1 for c in line if ord(c) > 0x1F000), 31, line)

    def test_today_hides_past_rows_and_marks_current(self):
        result = parse_schedule(json.loads((ROOT / "active_2026-12-18.json").read_text()), self.slots)
        # 10:15 falls in the 🟠 edge before the 10:30 🔴 block, so that whole row is current.
        text = render_day(result, date(2026, 12, 18), now=datetime(2026, 12, 18, 10, 15, tzinfo=KYIV))
        self.assertTrue(text.startswith("📅 5.1 · сьогодні, 18.12\n"))
        self.assertIn("⋯ минулі інтервали приховано (4)\n▶ 🔴 10:30–13:30  🟠 ±30\n🟢 14:00–16:00", text)
        self.assertNotIn("04:00", text)
        self.assertEqual(text.count("▶"), 1)
        self.assertIn("🔴 6:30 · 🟡 6:00", text)  # Totals still cover the whole day.
        late = render_day(result, date(2026, 12, 18), now=datetime(2026, 12, 19, 0, 5, tzinfo=KYIV))
        self.assertIn("На сьогодні інтервалів більше немає.", late)

    def test_power_on_gap_is_marked_current(self):
        result = self.schedule([(24, 4, "OFF")])
        text = render_day(result, date(2026, 11, 14), now=datetime(2026, 11, 14, 0, 30, tzinfo=KYIV))
        self.assertIn("▶ 🟢 00:00–01:30\n🔴 01:30–02:00\n🟢 02:00–24:00", text)

    def test_change_notice_days_share_one_legend(self):
        result = parse_schedule([{"from": "2026-11-13T22:00:00Z", "series": [
            {"outage_queue_id": 24, "time_series_id": 3, "type": "OFF"}]},
            {"from": "2026-11-14T22:00:00Z", "series": [
            {"outage_queue_id": 24, "time_series_id": 5, "type": "POSSIBLE_OUTAGE"}]}], self.slots)
        text = render_days(result, [date(2026, 11, 14), date(2026, 11, 15)], "5.1",
                           datetime(2026, 11, 14, 0, 0, tzinfo=KYIV))
        self.assertEqual(text.count("🔴 відключення"), 1)
        self.assertTrue(text.endswith("🔴 відключення · 🟢 світло є\n🟡 можливе"))
        self.assertIn("🔴 0:30\n\n📅 5.1 · завтра, 15.11", text)
        self.assertIn("\n🟡 0:30\n", text)

    def test_possible_outage_never_hides_other_statuses(self):
        result = self.schedule([(24, 1, "OFF"), (24, 1, "POSSIBLE_OUTAGE"),
                                (24, 2, "POSSIBLE_OUTAGE"), (24, 2, "PROBABLY_OFF"),
                                (24, 3, "POSSIBLE_OUTAGE")])
        self.assertEqual([i.kind for i in result.intervals], ["OFF", "PROBABLY_OFF", "POSSIBLE_OUTAGE"])

    def test_possible_and_definite_are_separate(self):
        result = self.schedule([(24, 1, "PROBABLY_OFF"), (24, 2, "OFF")])
        self.assertEqual(len(result.intervals), 2)
        text = render_day(result, date(2026, 11, 14))
        self.assertIn("🔴 00:30–01:00  🟠 −30\n🟢 01:00–24:00", text)
        self.assertIn("🟠 межі ±30 хв", text)
        self.assertNotIn("🟡", text)  # The legend lists only icons in use.
        # A 🟠 edge not touching a 🔴 interval keeps its own row.
        text = render_day(self.schedule([(24, 1, "PROBABLY_OFF"), (24, 2, "POSSIBLE_OUTAGE")]), date(2026, 11, 14))
        self.assertIn("🟠 00:00–00:30\n🟡 00:30–01:00", text)
        self.assertIn("🟠 світло можливе", text)

    def test_uneven_edges_show_both_sides(self):
        result = self.schedule([(24, 1, "PROBABLY_OFF"), (24, 2, "OFF"), (24, 3, "PROBABLY_OFF"),
                                (24, 4, "PROBABLY_OFF")])
        text = render_day(result, date(2026, 11, 14))
        self.assertIn("🔴 00:30–01:00  🟠 −30 +60", text)
        self.assertIn("🟠 межі ± хв", text)

    def test_cross_midnight_interval_is_clipped_per_day(self):
        result = parse_schedule([{"from": "2026-11-13T22:00:00Z", "series": [
            {"outage_queue_id": 24, "time_series_id": 47, "type": "OFF"},
            {"outage_queue_id": 24, "time_series_id": 48, "type": "OFF"}]},
            {"from": "2026-11-14T22:00:00Z", "series": [
            {"outage_queue_id": 24, "time_series_id": 1, "type": "OFF"}]}], self.slots)
        self.assertEqual(len(result.intervals), 1)
        self.assertIn("🔴 23:00–24:00\n\n🔴 1:00", render_day(result, date(2026, 11, 14)))
        self.assertIn("🔴 00:00–00:30\n🟢 00:30–24:00\n\n🔴 0:30", render_day(result, date(2026, 11, 15)))

    def test_unknown_status_is_skipped_but_unknown_slot_fails_closed(self):
        with self.assertLogs("outage_bot.schedule", "WARNING") as logs:
            result = self.schedule([(24, 1, "NEW_STATUS"), (24, 2, "OFF")])
        self.assertEqual([i.kind for i in result.intervals], ["OFF"])
        self.assertIn("NEW_STATUS", logs.output[0])
        with self.assertRaises(KeyError):
            self.schedule([(24, 99, "OFF")])

    def test_no_publication_differs_from_no_intervals(self):
        result = self.schedule([])
        self.assertIn("ще не опубліковано", render_day(result, date(2026, 11, 15)))
        self.assertIn("немає інтервалів", render_day(result, date(2026, 11, 14)))

    def test_summer_timezone(self):
        result = self.schedule([(24, 1, "OFF")], "2026-07-01T21:00:00Z")
        self.assertEqual(result.intervals[0].start, datetime(2026, 7, 1, 21, tzinfo=UTC))

    def test_describe_prefixes_status_circle(self):
        start = datetime(2026, 11, 16, 6, tzinfo=UTC)  # 08:00 Kyiv
        for kind, icon in [("OFF", "🔴"), ("SURE_OFF", "🔴"), ("POSSIBLE_OUTAGE", "🟡"), ("PROBABLY_OFF", "🟠")]:
            text = describe(Interval(start, start + timedelta(hours=4), kind), include_date=False)
            self.assertEqual(text.splitlines()[0], f"{icon} 08:00 — 12:00")
            self.assertNotIn("🟢", text)


class ReminderTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 11, 14, 10, tzinfo=UTC)
        self.interval = Interval(self.start, self.start + timedelta(hours=1), "OFF")
        self.schedule = Schedule([self.interval], {self.start.date()})

    def test_reminder_start_end_and_obsolete(self):
        for delta, expected in [(-30, "before"), (0, "start"), (60, "end")]:
            events = list(due_events(self.schedule, self.start + timedelta(minutes=delta), 30, 0))
            self.assertEqual(len(events), 1)
            self.assertTrue(events[0][0].endswith(expected))
        self.assertEqual(list(due_events(self.schedule, self.start + timedelta(hours=2), 30, 0)), [])

    def test_no_backlog_for_new_subscription(self):
        self.assertEqual(list(due_events(self.schedule, self.start + timedelta(seconds=60), 30,
                                        (self.start + timedelta(seconds=30)).timestamp())), [])

    def test_category_boundary_is_not_restoration(self):
        self.schedule.intervals.append(Interval(self.interval.end, self.interval.end + timedelta(hours=1), "PROBABLY_OFF"))
        events = list(due_events(self.schedule, self.interval.end, 30, 0))
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0][0].endswith("start"))

    def at(self, schedule, hour_offset_minutes, kinds=None):
        args = {} if kinds is None else {"kinds": kinds}
        return [key for key, _ in due_events(schedule, self.start + timedelta(minutes=hour_offset_minutes), 30, 0, **args)]

    def pair(self, first, second):
        a = Interval(self.start, self.start + timedelta(hours=1), first)
        b = Interval(a.end, a.end + timedelta(hours=1), second)
        return a, b, Schedule([a, b], {self.start.date()})

    def test_filter_skips_unfollowed_intervals(self):
        schedule = Schedule([Interval(self.start, self.interval.end, "PROBABLY_OFF")], {self.start.date()})
        for delta in (-30, 0, 60):
            self.assertEqual(self.at(schedule, delta, FOLLOW), [])
        self.assertEqual([len(self.at(schedule, d)) for d in (-30, 0, 60)], [1, 1, 1])

    def test_end_sent_when_next_interval_unfollowed(self):
        a, _, schedule = self.pair("OFF", "PROBABLY_OFF")
        self.assertEqual(self.at(schedule, 60, FOLLOW), [f"{a.key}:end"])
        self.assertEqual([k for k in self.at(schedule, 60) if k.endswith(":end")], [])

    def test_followed_interval_after_unfollowed_still_announced(self):
        _, b, schedule = self.pair("PROBABLY_OFF", "OFF")
        self.assertEqual(self.at(schedule, 30, FOLLOW), [f"{b.key}:before"])
        self.assertEqual(self.at(schedule, 60, FOLLOW), [f"{b.key}:start"])

    def test_followed_neighbours_keep_boundary_silent(self):
        _, b, schedule = self.pair("OFF", "SURE_OFF")
        self.assertEqual(self.at(schedule, 60, FOLLOW), [f"{b.key}:start"])

    def test_dst_transition_suppresses_timed_events(self):
        start = datetime(2026, 10, 25, 1, tzinfo=UTC)
        schedule = Schedule([Interval(start, start + timedelta(hours=1), "OFF")], {start.date()})
        self.assertEqual(list(due_events(schedule, start, 30, 0)), [])

    def test_sure_off_alerts_keep_operator_status(self):
        interval = Interval(self.start, self.interval.end, "SURE_OFF")
        schedule = Schedule([interval], {self.start.date()})
        for delta, kind in [(-30, "before"), (0, "start"), (60, "end")]:
            events = list(due_events(schedule, self.start + timedelta(minutes=delta), 30, 0))
            self.assertEqual(len(events), 1)
            self.assertTrue(events[0][0].endswith(kind))
            self.assertIn("Актуальне відключення за даними оператора", events[0][1])
            if kind == "start":
                self.assertIn("Оператор позначив", events[0][1])
                self.assertIn("за вашою адресою не підтверджено", events[0][1])

    def test_storage_survives_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / "state.sqlite3")
            store = Store(path)
            store.subscribe(1, 0)
            store.reminder(1, 15)
            store.put("schedule", self.schedule.to_json())
            store.mark(1, "event", self.start.timestamp())
            store.db.close()
            restarted = Store(path)
            self.assertTrue(restarted.delivered(1, "event"))
            self.assertEqual(restarted.subscriber(1)["minutes"], 15)
            self.assertEqual(restarted.load_schedule(), self.schedule)
            restarted.pause(1)
            self.assertEqual(restarted.subscribers(), [])
            restarted.forget(1)
            self.assertIsNone(restarted.subscriber(1))
            self.assertFalse(restarted.delivered(1, "event"))
            restarted.db.close()


if __name__ == "__main__":
    unittest.main()
