"""Pure event selection: persisted delivery records handle retry and restart."""
from datetime import datetime, timedelta

from .schedule import KYIV, STATUS_LABELS, Schedule, describe, transition_day


START_TEXT = {
    "SURE_OFF": "⚡ Оператор позначив інтервал як актуальне відключення.",
    "POSSIBLE_OUTAGE": "⚡ Початок інтервалу можливого відключення",
    "PROBABLY_OFF": "⚡ Початок інтервалу «Електропостачання можливе»",
}


def due_events(schedule: Schedule, now: datetime, minutes: int, since: float, queue: str = "5.1",
               kinds: frozenset = frozenset(STATUS_LABELS)):
    if transition_day(now.astimezone(KYIV).date()):
        return
    # Catch up only recent events; never deliver yesterday's reminders after downtime.
    for interval in schedule.intervals:
        if interval.kind not in kinds:
            continue  # The user does not follow this status.
        start_text = START_TEXT.get(interval.kind, "⚡ Початок інтервалу за графіком")
        events = [
            ("before", interval.start - timedelta(minutes=minutes),
             f"⏰ Нагадування за {minutes} хв\nЧерга {queue} · час за Києвом\n\n{describe(interval)}"),
            ("start", interval.start,
             f"{start_text}\nЧерга {queue} · час за Києвом\n\n{describe(interval)}\n\nФактичне знеструмлення за вашою адресою не підтверджено."),
            ("end", interval.end,
             f"Інтервал за графіком завершився\nЧерга {queue} · час за Києвом\n\n{describe(interval)}\n\nФактичне відновлення не підтверджено."),
        ]
        for kind, at, text in events:
            if at.timestamp() < since or not timedelta(0) <= now - at <= timedelta(minutes=5):
                continue
            if kind == "before" and now >= interval.start:
                continue
            # A boundary into another followed category is not restoration; into an
            # unfollowed one it is, from the user's point of view.
            if kind == "end" and any(i.start == interval.end and i.kind in kinds for i in schedule.intervals):
                continue
            yield f"{interval.key}:{kind}", text
