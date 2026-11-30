# Status circles and notification mode — design

Date: 2026-11-30 · Size: small change

## Intent

Make outage status readable at a glance with coloured circles, and let a user stop
interval notifications for possible outages (PROBABLY_OFF) without losing the rest.

## Decisions (from the user)

- Circles: 🔴 `OFF`, 🔴 `SURE_OFF`, 🟡 `PROBABLY_OFF`. No green / "power on" circle.
- Notification mode, per user, two values:
  - **Усі** (default, current behaviour): OFF, SURE_OFF, PROBABLY_OFF.
  - **Без можливих**: OFF and SURE_OFF only.
- The mode filters only interval notifications: the reminder before start, the start message, the end message.
- Not filtered: «🔄 Графік змінився» notices, ГАВ notices, stale-data and unavailable-queue warnings.
- Boundary rule (option A): when a followed interval is directly followed by one the user
  does not follow (🔴 08:00–12:00 then 🟡 12:00–14:00 in «Без можливих»), the end message
  for the followed interval is sent at 12:00. Today it is suppressed for any adjacent interval.

## Non-goals

- No "SURE_OFF only" mode (dropped).
- No filtering of schedule displays — `/today`, `/tomorrow`, `/next` still show every interval.

## Approaches

One sensible way: filter inside `engine.due_events`, which already owns the per-interval
event rules including the adjacency (boundary) rule that option A changes. Filtering in
`app.notify` by inspecting delivery keys was rejected: it can't see adjacency, so option A
would need duplicated logic.

## Design

- `schedule.py`: `STATUS_ICONS = {"OFF": "🔴", "SURE_OFF": "🔴", "PROBABLY_OFF": "🟡"}`;
  `describe()` prefixes the time line: `🔴 08:00 — 12:00\nВідключення за графіком`.
  Applies everywhere `describe` is used (schedules, `/next`, reminders, start/end, change notices).
- `storage.py`: column `notify_mode TEXT NOT NULL DEFAULT 'all'` (values `all`, `no_probable`),
  added by migration like the other columns; `Store.notify_mode(chat_id, mode)` setter.
- `engine.py`: `due_events(..., kinds=frozenset(STATUS_LABELS))` skips intervals whose kind is not
  in `kinds`; the end message is suppressed only when an adjacent following interval's kind
  is in `kinds`. Delivery keys unchanged.
- `app.py`: maps mode → kinds (`all` → all three, `no_probable` → OFF, SURE_OFF) and passes it.
  Settings screen text gains `Сповіщення: усі інтервали` / `без 🟡 можливих`.
  Callback `ui:mode:all` / `ui:mode:no_probable` (unknown value → no change).
- `ui.py`: settings row `[✓ Усі] [Без 🟡 можливих]` under the 15/30 row.
- Changing mode takes effect from the next cycle; no catch-up of skipped messages beyond the
  existing 5-minute window. Existing users migrate to `all`.
- README: circles legend, mode setting, boundary behaviour.

## Left to the builder

Exact settings copy, test layout (follow `tests/test_ui.py`, `tests/test_app.py`); updating
existing tests whose expected text changes because of the circle prefix.
