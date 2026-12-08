from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from outage_bot.engine import due_events
from outage_bot.schedule import Interval, Schedule, describe, parse_schedule, render_day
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

    def test_possible_and_definite_are_separate(self):
        result = self.schedule([(24, 1, "PROBABLY_OFF"), (24, 2, "OFF")])
        self.assertEqual(len(result.intervals), 2)
        self.assertIn("Можливе", render_day(result, date(2026, 11, 14)))

    def test_unknown_status_or_slot_fails_closed(self):
        for rows in [[(24, 1, "NEW_STATUS")], [(24, 99, "OFF")]]:
            with self.assertRaises((ValueError, KeyError)):
                self.schedule(rows)

    def test_no_publication_differs_from_no_intervals(self):
        result = self.schedule([])
        self.assertIn("ще не опубліковано", render_day(result, date(2026, 11, 15)))
        self.assertIn("немає інтервалів", render_day(result, date(2026, 11, 14)))

    def test_summer_timezone(self):
        result = self.schedule([(24, 1, "OFF")], "2026-07-01T21:00:00Z")
        self.assertEqual(result.intervals[0].start, datetime(2026, 7, 1, 21, tzinfo=UTC))

    def test_describe_prefixes_status_circle(self):
        start = datetime(2026, 11, 16, 6, tzinfo=UTC)  # 08:00 Kyiv
        for kind, icon in [("OFF", "🔴"), ("SURE_OFF", "🔴"), ("PROBABLY_OFF", "🟡")]:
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
