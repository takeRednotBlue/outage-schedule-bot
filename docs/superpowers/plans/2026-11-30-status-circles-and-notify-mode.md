# Status Circles and Notification Mode Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Prefix every interval with 🔴/🟡 and let each user choose «Усі» or «Без 🟡 можливих» for interval notifications.

**Architecture:** `describe()` adds the circle, so every screen and alert gets it. `due_events` gains a `kinds` filter that also drives the end-at-boundary rule. A `notify_mode` subscriber column is set from the settings screen and mapped to `kinds` in `notify`.

**Tech Stack:** Python 3.12+, aiogram 3, sqlite3, unittest.

**Spec:** `docs/superpowers/specs/2026-11-30-status-circles-and-notify-mode-design.md`

## Global Constraints

- Tests: `.venv/bin/python -m unittest discover -s tests -v`.
- Circles: `OFF` → 🔴, `SURE_OFF` → 🔴, `PROBABLY_OFF` → 🟡. No green circle anywhere.
- Modes: `all` (default, label «Усі») → OFF, SURE_OFF, PROBABLY_OFF; `no_probable` (label «Без 🟡 можливих») → OFF, SURE_OFF.
- The mode filters only `before` / `start` / `end` interval events. Change notices, ГАВ notices and warnings are unfiltered.
- Schedule displays (`/today`, `/tomorrow`, `/next`) are never filtered.
- Delivery keys unchanged (`{interval.key}:{kind}`).

## Review Focus

1. «Без можливих», 🟡 12:00–14:00 then 🔴 14:00–16:00 → 🔴 still gets its before-reminder and start message at 14:00. Test in Task 2.
2. «Без можливих», 🔴 OFF then 🔴 SURE_OFF adjacent → still no end message at the boundary (both followed). Test in Task 2.
3. User switches to «Без можливих» while a 🟡 interval is running → no end message for it. Test in Task 3.
4. Unknown mode in a stale button `ui:settings:foo` → mode unchanged, no crash. Test in Task 3.
5. Database from before this change → subscribers read as `all`; `/settings 15` still works. Test in Task 3.

---

### Task 1: Circles in interval text

**Files:**
- Modify: `outage_bot/schedule.py` (`STATUS_LABELS` area, `describe`)
- Test: `tests/test_schedule.py`

**Interfaces:**
- Produces: `STATUS_ICONS: dict[str, str]` in `schedule.py`; `describe()` output first line becomes `"{icon} {start} — {end}"`.

- [ ] **Step 1: Write failing test** `test_describe_prefixes_status_circle` in `tests/test_schedule.py`: build one `Interval` per kind (Kyiv 08:00–12:00 on 2026-11-16) and assert
  `describe(i, include_date=False).splitlines()[0]` equals `"🔴 08:00 — 12:00"` for OFF and SURE_OFF and `"🟡 08:00 — 12:00"` for PROBABLY_OFF; assert `"🟢" not in` any output.
- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_schedule -v` — expect that test FAIL.
- [ ] **Step 3: Implement** `STATUS_ICONS` and the prefix in `describe`.
- [ ] **Step 4: Run full suite** — all pass (fix any existing assertion that matched the old first line exactly, without weakening it).
- [ ] **Step 5: Commit** `git commit -m "Show coloured status circles on intervals"`

---

### Task 2: `kinds` filter and end-at-boundary rule in `due_events`

**Files:**
- Modify: `outage_bot/engine.py`
- Test: `tests/test_schedule.py`

**Interfaces:**
- Produces: `due_events(schedule, now, minutes, since, queue="5.1", kinds=frozenset(STATUS_LABELS))`. Intervals whose `kind` is not in `kinds` yield nothing. The `end` event is suppressed only when an interval starting exactly at `interval.end` has `kind in kinds`.

- [ ] **Step 1: Write failing tests** (style of `test_category_boundary_is_not_restoration`):

```python
FOLLOW = frozenset({"OFF", "SURE_OFF"})

def test_filter_skips_unfollowed_intervals(self):
    # single PROBABLY_OFF interval; at start-30m, start, end with kinds=FOLLOW -> no events
    # same times with default kinds -> before, start, end as today

def test_end_sent_when_next_interval_unfollowed(self):
    # OFF 08–12 then PROBABLY_OFF 12–14; at 12:00 with kinds=FOLLOW
    # -> exactly one event, key endswith ":end" for the OFF interval
    # with default kinds -> no events at 12:00 (existing behaviour)

def test_followed_interval_after_unfollowed_still_announced(self):   # Review Focus 1
    # PROBABLY_OFF 12–14 then OFF 14–16; kinds=FOLLOW
    # at 13:30 -> one ":before" for the OFF interval; at 14:00 -> one ":start" for OFF, no ":end"

def test_followed_neighbours_keep_boundary_silent(self):              # Review Focus 2
    # OFF 08–12 then SURE_OFF 12–14; kinds=FOLLOW; at 12:00 -> only SURE_OFF ":start", no ":end"
```

- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_schedule -v` — expect the new tests FAIL (TypeError on `kinds` / wrong events).
- [ ] **Step 3: Implement** the `kinds` parameter and the adjusted adjacency check in `due_events`.
- [ ] **Step 4: Run full suite** — all pass.
- [ ] **Step 5: Commit** `git commit -m "Filter interval events by status and end at unfollowed boundaries"`

---

### Task 3: Per-user notification mode

**Files:**
- Modify: `outage_bot/storage.py`, `outage_bot/ui.py` (`settings_menu`), `outage_bot/app.py` (`notify`, `screen` `/settings`, `HELP_TEXT`), `README.md`
- Test: `tests/test_ui.py`, `tests/test_app.py`, `tests/test_queues.py` (migration)

**Interfaces:**
- Consumes: `due_events(..., kinds=...)` (Task 2).
- Produces:
  - Column `subscribers.notify_mode TEXT NOT NULL DEFAULT 'all'`, migration in `Store.__init__` like `gav_since`.
  - `Store.notify_mode(chat_id: int, mode: str) -> None`.
  - `NOTIFY_MODES = {"all": frozenset({"OFF", "SURE_OFF", "PROBABLY_OFF"}), "no_probable": frozenset({"OFF", "SURE_OFF"})}` in `app.py`.
  - `/settings all` and `/settings no_probable` set the mode (text `🔔 Сповіщення: усі інтервали.` / `🔔 Сповіщення: без 🟡 можливих.`); other values behave as today (show settings). Settings screen gains line `Сповіщення: усі інтервали` / `Сповіщення: без 🟡 можливих`.
  - Buttons reuse the existing 3-part `settings` callback: `ui:settings:all` («Усі»), `ui:settings:no_probable` («Без 🟡 можливих»), ✓ on the current one, row placed right under the 15/30 row. (Spec named these `ui:mode:*`; reusing `settings` avoids a new action — same behaviour.)
  - `notify` passes `kinds=NOTIFY_MODES.get(subscriber["notify_mode"], NOTIFY_MODES["all"])` to `due_events`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_ui.py
async def test_mode_buttons_change_and_mark_current(self):
    _, kb = self.app.screen(1, "/settings")
    self.assertEqual(buttons(kb)["ui:settings:all"], "✓ Усі")
    await self.click("ui:settings:no_probable")
    self.assertEqual(self.store.subscriber(1)["notify_mode"], "no_probable")
    self.assertEqual(buttons(self.edited().kwargs["reply_markup"])["ui:settings:no_probable"], "✓ Без 🟡 можливих")
    await self.click("ui:settings:foo")                       # Review Focus 4
    self.assertEqual(self.store.subscriber(1)["notify_mode"], "no_probable")

# tests/test_app.py (AppTests fixture: OFF interval started 10 s ago)
async def test_no_probable_mode_skips_possible_intervals(self):
    # replace schedule with a PROBABLY_OFF interval started 10 s ago; notify_mode(123, "no_probable")
    # notify -> no messages; notify_mode(123, "all") -> a fresh subscriber sees the start message

async def test_switch_mid_possible_interval_drops_its_end(self):    # Review Focus 3
    # PROBABLY_OFF interval running, start already delivered in "all";
    # switch to "no_probable"; move clock to interval end; notify -> no end message

# tests/test_queues.py — migration test: old DB -> subscriber(1)["notify_mode"] == "all";   # Review Focus 5
# after notify_mode(1, "no_probable") and reopen it persists; /settings 15 still sets minutes=15.
```

- [ ] **Step 2: Run** — expect FAIL.
- [ ] **Step 3: Implement** storage, `settings_menu` row, `/settings` handling, `notify` wiring. Update `HELP_TEXT` line `/settings — час нагадування` to `/settings — час нагадування і які інтервали сповіщати`.
- [ ] **Step 4: Update README** — circles legend (🔴 відключення за графіком / актуальне, 🟡 можливе), the mode setting and what it filters, and the boundary rule (in «Без можливих», the end of a 🔴 interval is announced when 🟡 follows directly).
- [ ] **Step 5: Run full suite** — all pass.
- [ ] **Step 6: Commit** `git commit -m "Add per-user notification mode to skip possible outages"`
