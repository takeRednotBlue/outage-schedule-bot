"""Provider-independent intervals and Mykolaiv response parsing."""
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
import logging
from zoneinfo import ZoneInfo

LOG = logging.getLogger(__name__)

KYIV = ZoneInfo("Europe/Kyiv")
# Bare domain: Telegram still links it, and it does not wrap on narrow phones.
SOURCE = "off.energy.mk.ua"
STATUS_LABELS = {
    "OFF": "Відключення за графіком",
    "PROBABLY_OFF": "Електропостачання можливе",
    "POSSIBLE_OUTAGE": "Можливе відключення",
    "SURE_OFF": "Актуальне відключення за даними оператора",
}
STATUS_ICONS = {"OFF": "🔴", "SURE_OFF": "🔴", "POSSIBLE_OUTAGE": "🟡", "PROBABLY_OFF": "🟠"}
# Legend for the day view, one entry per icon, in display order.
POWER_ON = "🟢"
# Short labels so each legend line fits a phone screen (about 31 characters).
ICON_LEGEND = {"🔴": "відключення", POWER_ON: "світло є", "🟡": "можливе", "🟠": "світло можливе"}
EDGE = 30  # Minutes; the operator's 🟠 edges around 🔴 blocks are normally half-hour slots.
DEFINITE = {"OFF", "SURE_OFF"}
# When the provider sends several rows for one slot, the most severe one wins.
# POSSIBLE_OUTAGE is a background layer the operator sends under other statuses
# (the site never lets it override another row), so it ranks lowest.
SEVERITY = {"POSSIBLE_OUTAGE": 0, "PROBABLY_OFF": 1, "OFF": 2, "SURE_OFF": 3}


def transition_day(day: date) -> bool:
    return (datetime.combine(day, time.min, KYIV).utcoffset() !=
            datetime.combine(day + timedelta(days=1), time.min, KYIV).utcoffset())


def timestamp(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Provider timestamp has no timezone")
    return result.astimezone(UTC)


@dataclass(frozen=True, order=True)
class Interval:
    start: datetime
    end: datetime
    kind: str

    @property
    def key(self) -> str:
        return f"{self.start.isoformat()}:{self.end.isoformat()}:{self.kind}"


@dataclass
class Schedule:
    intervals: list[Interval]
    days: set[date]

    def to_json(self) -> dict:
        return {
            "intervals": [[i.start.isoformat(), i.end.isoformat(), i.kind] for i in self.intervals],
            "days": sorted(d.isoformat() for d in self.days),
        }

    @classmethod
    def from_json(cls, value: dict) -> "Schedule":
        return cls([Interval(timestamp(a), timestamp(b), k) for a, b, k in value["intervals"]],
                   {date.fromisoformat(d) for d in value["days"]})


def parse_schedule(active: list, slots: list, queue_id: int = 24) -> Schedule:
    if not isinstance(active, list) or not isinstance(slots, list):
        raise ValueError("Expected provider arrays")
    slot_map = {s["id"]: (time.fromisoformat(s["start"]), time.fromisoformat(s["end"])) for s in slots}
    slot_kinds: dict[tuple[date, int], str] = {}
    days = set()
    unknown: set[str] = set()
    for schedule in active:
        day = timestamp(schedule["from"]).astimezone(KYIV).date()
        days.add(day)
        for row in schedule["series"]:
            if row["outage_queue_id"] != queue_id:
                continue
            kind = row["type"]
            if kind not in STATUS_LABELS:
                # A new operator status must not block the whole refresh.
                unknown.add(kind)
                continue
            slot = row["time_series_id"]
            if slot not in slot_map:
                raise KeyError(f"Unknown time slot: {slot}")
            seen = slot_kinds.get((day, slot))
            if seen is None or SEVERITY[kind] > SEVERITY[seen]:
                slot_kinds[(day, slot)] = kind
    if unknown:
        LOG.warning("Skipped unknown outage types: %s", ", ".join(sorted(unknown)))
    intervals = set()
    for (day, slot), kind in slot_kinds.items():
        start_time, end_time = slot_map[slot]
        start = datetime.combine(day, start_time, KYIV).astimezone(UTC)
        end_day = day + timedelta(days=1) if end_time <= start_time else day
        end = datetime.combine(end_day, end_time, KYIV).astimezone(UTC)
        if end <= start:
            raise ValueError("Invalid interval")
        intervals.add(Interval(start, end, kind))
    merged: list[Interval] = []
    for interval in sorted(intervals):
        if merged and merged[-1].kind == interval.kind and merged[-1].end == interval.start:
            previous = merged.pop()
            merged.append(Interval(previous.start, interval.end, interval.kind))
        else:
            if merged and interval.start < merged[-1].end:
                raise ValueError("Overlapping outage slots")
            merged.append(interval)
    return Schedule(merged, days)


def describe(interval: Interval, *, include_date: bool = True) -> str:
    label = STATUS_LABELS[interval.kind]
    start, end = interval.start.astimezone(KYIV), interval.end.astimezone(KYIV)
    start_format = "%d.%m %H:%M" if include_date else "%H:%M"
    end_format = "%d.%m %H:%M" if include_date or end.date() != start.date() else "%H:%M"
    return f"{STATUS_ICONS[interval.kind]} {start.strftime(start_format)} — {end.strftime(end_format)}\n{label}"


def _clock(moment: datetime, day: date) -> str:
    local = moment.astimezone(KYIV)
    return "24:00" if local.date() > day else local.strftime("%H:%M")


def _duration(delta: timedelta) -> str:
    minutes = int(delta.total_seconds()) // 60
    return f"{minutes // 60}:{minutes % 60:02d}"


@dataclass
class _Row:
    start: datetime  # Span including attached 🟠 edges, used for gaps, ▶ and hiding.
    end: datetime
    text: str
    edges: tuple[int, int] = (0, 0)  # Minutes of 🟠 attached before and after.


def _edge_text(before: int, after: int) -> str:
    if before and after:
        return f"±{before}" if before == after else f"−{before} +{after}"
    return f"−{before}" if before else f"+{after}"


def _rows(parts: list[tuple[datetime, datetime, str]], day: date) -> list[_Row]:
    """One row per interval; 🟠 edges touching a 🔴 interval join that row as minutes."""
    rows, used = [], set()
    for n, (a, b, kind) in enumerate(parts):
        if n in used:
            continue
        text = f"{STATUS_ICONS[kind]} {_clock(a, day)}–{_clock(b, day)}"
        start, end = a, b
        if kind in DEFINITE:
            if n and n - 1 not in used and parts[n - 1][2] == "PROBABLY_OFF" and parts[n - 1][1] == a:
                # The edge before was emitted as its own row; take it back.
                rows.pop()
                start = parts[n - 1][0]
            if n + 1 < len(parts) and parts[n + 1][2] == "PROBABLY_OFF" and parts[n + 1][0] == b:
                used.add(n + 1)
                end = parts[n + 1][1]
            edges = (int((a - start).total_seconds()) // 60, int((end - b).total_seconds()) // 60)
            if any(edges):
                text += f"  🟠 {_edge_text(*edges)}"
            rows.append(_Row(start, end, text, edges))
            continue
        rows.append(_Row(start, end, text))
    return rows


def day_view(schedule: Schedule, day: date, queue: str = "5.1",
             now: datetime | None = None) -> tuple[str, dict[str, str]]:
    """The day's schedule without legend, and the legend entries it needs (icon -> label)."""
    header = f"📅 {queue} · "
    today = now.astimezone(KYIV).date() if now is not None else None
    relative = {today: "сьогодні", today + timedelta(days=1): "завтра"}.get(day) if today else None
    header += f"{relative}, {day:%d.%m}" if relative else f"{day:%d.%m}"
    if day not in schedule.days:
        return f"{header}\n\nГрафік ще не опубліковано або недоступний.", {}
    start = datetime.combine(day, time.min, KYIV).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), time.min, KYIV).astimezone(UTC)
    # Clip to the day so cross-midnight intervals read 00:00/24:00 and totals stay per day.
    parts = [(max(i.start, start), min(i.end, end), i.kind)
             for i in schedule.intervals if i.start < end and i.end > start]
    if not parts:
        return f"{header}\n\nУ публікації немає інтервалів відключення для цієї черги.", {}
    totals: dict[str, timedelta] = {}
    for a, b, kind in parts:
        totals[STATUS_ICONS[kind]] = totals.get(STATUS_ICONS[kind], timedelta()) + (b - a)
    rows, cursor = [], start
    for row in _rows(parts, day):
        if row.start > cursor:
            rows.append(_Row(cursor, row.start, f"{POWER_ON} {_clock(cursor, day)}–{_clock(row.start, day)}"))
        rows.append(row)
        cursor = row.end
    if cursor < end:
        rows.append(_Row(cursor, end, f"{POWER_ON} {_clock(cursor, day)}–24:00"))
    entries = {r.text.split(" ")[0]: "" for r in rows}
    edge_minutes = {m for r in rows for m in r.edges if m}
    if edge_minutes:
        # Only attached edges: explain the ± notation; any standalone 🟠 row: the plain label.
        entries.setdefault("🟠", f"межі ±{EDGE} хв" if edge_minutes == {EDGE} else "межі ± хв")
    legend_entries = {icon: entries[icon] or ICON_LEGEND[icon] for icon in ICON_LEGEND if icon in entries}
    lines = []
    if now is not None:
        past = [r for r in rows if r.end <= now]
        rows = [r for r in rows if r.end > now]
        if past:
            lines.append(f"⋯ минулі інтервали приховано ({len(past)})")
        if not rows:
            lines.append("На сьогодні інтервалів більше немає.")
    lines += [("▶ " if now is not None and r.start <= now < r.end else "") + r.text for r in rows]
    summary = " · ".join(f"{icon} {_duration(totals[icon])}" for icon in ("🔴", "🟡") if icon in totals)
    text = f"{header}\n\n" + "\n".join(lines)
    if summary:
        text += "\n\n" + summary
    return text, legend_entries


def legend(entries: dict[str, str]) -> str:
    # Pairs chosen so each line fits a phone screen: 🔴 with 🟢, 🟡 with 🟠.
    lines = [" · ".join(f"{icon} {entries[icon]}" for icon in pair if icon in entries)
             for pair in (("🔴", POWER_ON), ("🟡", "🟠"))]
    return "\n".join(line for line in lines if line)


def render_day(schedule: Schedule, day: date, queue: str = "5.1", now: datetime | None = None) -> str:
    text, entries = day_view(schedule, day, queue, now)
    return text + (f"\n{legend(entries)}" if entries else "")


def render_days(schedule: Schedule, days: list[date], queue: str, now: datetime | None = None) -> str:
    """Several days with one shared legend at the bottom (used by change notices)."""
    views = [day_view(schedule, day, queue, now) for day in days]
    entries: dict[str, str] = {}
    for _, used in views:
        for icon, label in used.items():
            # Days disagreeing on the 🟠 wording fall back to the generic label.
            entries[icon] = label if entries.get(icon, label) == label else ICON_LEGEND[icon]
    text = "\n\n".join(view for view, _ in views)
    return text + (f"\n\n{legend(entries)}" if entries else "")
