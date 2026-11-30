# ГАВ Notifications Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Users optionally pick a ГАВ (emergency) queue; the bot announces when it turns on/off and suppresses ГПВ notifications for that user while it is on.

**Architecture:** The existing 180 s fetch also pulls `/api/outage-queue/by-type/1`; pure helpers in a new `outage_bot/gav.py` validate the catalog and turn `enabled` flags into episodes stored in `state`. `notify()` checks the user's ГАВ episode before ГПВ logic and delivers on/off notices through the existing `send_once` dedup. The queue picker gains ГПВ/ГАВ tabs.

**Tech Stack:** Python 3.12+, aiogram 3, httpx, sqlite3, unittest.

**Spec:** `docs/superpowers/specs/2026-11-30-gav-notifications-design.md`

## Global Constraints

- Run tests with `.venv/bin/python -m unittest discover -s tests -v` (CI uses the same).
- No new dependencies.
- User-facing text is Ukrainian; schedule term is **ГПВ** (never "ГАП"); ГАВ names use Cyrillic `Р`: `1(Р)`.
- ГАВ queue name pattern: `^[0-9]+(\(Р\))?$`, `type_id == 1`, skip `deleted`.
- Paused users (`active=0`) receive nothing — they are not in `store.subscribers()`.
- Fetch is all-or-nothing: any invalid response leaves every stored snapshot and `last_success` untouched.
- No ГАВ notices while data is stale (existing `fresh()` gate).
- Never claim actual power state at the user's address.

## Review Focus

1. User gets the "on" notice, pauses, the episode ends, user resumes hours later → no late "off" notice (episode `ended` < subscriber `since`). Test in Task 3.
2. User switches/clears ГАВ queue mid-episode → no "off" for the old queue, ГПВ reminders resume on the next cycle. Test in Task 3.
3. Operator drops the selected ГАВ queue from the catalog → one `⚠️` notice, ГПВ continues normally. Test in Task 3.
4. Malformed ГАВ catalog (bad name, duplicate, empty) → refresh fails, ГПВ snapshots and freshness intact. Test in Task 1.
5. Stale/deleted button `ui:gav:99` or click by a deleted subscriber → "Невідома черга"/"Спочатку…" text, no crash, no subscription recreated. Test in Task 2.

---

### Task 1: ГАВ catalog and episodes in fetch

**Files:**
- Create: `outage_bot/gav.py`
- Modify: `outage_bot/app.py` (`fetch`, ~line 55–95)
- Test: `tests/test_gav.py` (new); update mocks in `tests/test_app.py` and `tests/test_queues.py`

**Interfaces:**
- Produces (in `outage_bot/gav.py`):
  - `DEFAULT_GAV: list[str]` = `["1".."10"] + ["1(Р)".."10(Р)"]` in `gav_sort_key` order.
  - `gav_sort_key(name: str) -> tuple[int, int]` — `("3(Р)") -> (3, 1)`, `("3") -> (3, 0)`.
  - `parse_gav_catalog(rows: list) -> tuple[dict[str, int], set[str]]` — returns `({name: id}, {names with enabled == 1})`; raises `ValueError` on invalid name, duplicate name/id, non-int id, or empty result.
  - `next_episodes(previous: dict, enabled: set[str], catalog: dict, now: float) -> dict` — episode dict per name: `{"id": float, "active": bool, "ended": float | None}`.
- Produces (state keys written by `fetch`): `gav_queues` = `{name: id}`, `gav_episodes` = output of `next_episodes`.

- [ ] **Step 1: Write failing tests in `tests/test_gav.py`**

```python
def test_catalog_parses_sample_and_enabled(self):
    rows = json.loads((ROOT / "gav_queues.json").read_text())
    rows[12]["enabled"] = 1  # "3(Р)"
    catalog, enabled = parse_gav_catalog(rows + [{"id": 11, "name": "1", "type_id": 2}])
    self.assertEqual(len(catalog), 20)
    self.assertEqual(catalog["3(Р)"], 31)
    self.assertEqual(enabled, {"3(Р)"})

def test_catalog_rejects_bad_input(self):
    for rows in ([], [{"id": 1, "name": "3(P)", "type_id": 1}],          # Latin P
                 [{"id": 1, "name": "1", "type_id": 1}, {"id": 2, "name": "1", "type_id": 1}]):
        with self.assertRaises(ValueError):
            parse_gav_catalog(rows)

def test_episode_lifecycle(self):
    cat = {"3": 3, "4": 4}
    e1 = next_episodes({}, {"3"}, cat, 100)
    self.assertEqual(e1, {"3": {"id": 100, "active": True, "ended": None}})
    self.assertEqual(next_episodes(e1, {"3"}, cat, 200), e1)                     # still on: same id
    e3 = next_episodes(e1, set(), cat, 300)
    self.assertEqual(e3["3"], {"id": 100, "active": False, "ended": 300})
    self.assertEqual(next_episodes(e3, set(), cat, 400), e3)                     # ended stays put
    self.assertEqual(next_episodes(e3, {"3"}, cat, 500)["3"]["id"], 500)         # new episode
    self.assertNotIn("3", next_episodes(e3, set(), {"4": 4}, 600))               # dropped from catalog

def test_sort_key_and_defaults(self):
    self.assertEqual(sorted(["10", "2(Р)", "2", "1"], key=gav_sort_key), ["1", "2", "2(Р)", "10"])
    self.assertEqual(len(DEFAULT_GAV), 20)
```

Plus, in `tests/test_gav.py`, an async fetch test (MockTransport, same style as `tests/test_queues.py::test_fetch_uses_api_queue_ids_and_notifies_only_changed_queue`):

```python
async def test_fetch_stores_gav_and_bad_gav_fails_whole_refresh(self):
    # by-type/1 returns gav rows with "3" enabled -> gav_queues has 20 entries, gav_episodes["3"]["active"] is True
    # then by-type/1 returns [{"id": 1, "name": "bad", "type_id": 1}] -> ValueError,
    # and store.get("schedules"), store.get("gav_episodes"), store.get("last_success") are unchanged
```

- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_gav -v` — expect ImportError / FAIL.

- [ ] **Step 3: Implement `outage_bot/gav.py`** per the Interfaces block. `next_episodes` only keeps names present in `catalog`; on→on keeps the previous dict unchanged; off→off keeps it unchanged.

- [ ] **Step 4: Extend `Application.fetch`** — add `"/api/outage-queue/by-type/1"` to `paths`; call `parse_gav_catalog` before anything is written; compute `next_episodes(self.store.get("gav_episodes", {}), enabled, gav_catalog, now.timestamp())`; add `gav_queues` and `gav_episodes` to the same `put_many` as `schedules`.

- [ ] **Step 5: Update existing MockTransport responders** in `tests/test_app.py` (3 tests) and `tests/test_queues.py` so a path ending in `by-type/1` returns `[{"id": 1, "name": "1", "type_id": 1, "enabled": 0}]` and the type-3 list is only returned for `by-type/3`.

- [ ] **Step 6: Run full suite** — expect all tests pass.

- [ ] **Step 7: Commit** `git commit -m "Fetch ГАВ queue catalog and track emergency episodes"`

---

### Task 2: ГАВ selection — storage, `/gav`, tabbed picker, combined menu row

**Files:**
- Modify: `outage_bot/storage.py`, `outage_bot/ui.py`, `outage_bot/app.py` (`screen`, `callback`, `run` command registration, `HELP_TEXT`)
- Test: `tests/test_gav.py`, `tests/test_ui.py`, `tests/test_queues.py` (migration)

**Interfaces:**
- Consumes: `DEFAULT_GAV`, `gav_sort_key` (Task 1); state key `gav_queues`.
- Produces:
  - Column `subscribers.gav_queue TEXT` (NULL = none), added by migration in `Store.__init__` like the `queue` column.
  - `Store.select_gav_queue(chat_id: int, queue: str | None) -> None` (does not touch `since`).
  - `ui.menu(subscriber)` first row: text `🔢 ГПВ {queue} · ГАВ {gav or '—'}`, callback `ui:queue`.
  - `ui.queue_menu(available, selected)` gains first row `[✓ ГПВ → ui:queue] [ГАВ → ui:gav]`.
  - `ui.gav_menu(available: list[str], selected: str | None) -> InlineKeyboardMarkup` — row `[ГПВ → ui:queue] [✓ ГАВ → ui:gav]`, then rows `n · n(Р)` (`ui:gav:<name>`, `✓ ` prefix on selected), then `[ГАВ: не стежити → ui:gav:none]`, `[🏠 Головне меню → ui:menu]`.
  - `screen(chat_id, "/gav", args)`: no args → ГАВ tab text; `<name>` in catalog (`store.get("gav_queues")` keys, else `DEFAULT_GAV`) → select; `off`/`none` → clear; unknown → `Невідома черга`; no subscriber → `Спочатку увімкніть сповіщення…`. Keyboard for `/gav` is `gav_menu`.
  - `callback`: `"gav"` added to actions; 3-part form allowed for `gav`; `ui:gav:none` → `/gav off`.

- [ ] **Step 1: Write failing tests**

```python
# tests/test_queues.py — migration: old DB without gav_queue -> subscriber(1)["gav_queue"] is None;
# select_gav_queue(1, "3(Р)") survives Store reopen; queue/minutes/since unchanged.

# tests/test_ui.py
async def test_main_menu_combines_queues(self):
    _, kb = self.app.screen(1, "/menu")
    self.assertEqual(buttons(kb)["ui:queue"], "🔢 ГПВ 5.1 · ГАВ —")
    self.store.select_gav_queue(1, "3(Р)")
    _, kb = self.app.screen(1, "/menu")
    self.assertEqual(buttons(kb)["ui:queue"], "🔢 ГПВ 5.1 · ГАВ 3(Р)")

async def test_gav_tab_select_and_clear(self):
    await self.click("ui:gav")
    kb = self.edited().kwargs["reply_markup"]
    self.assertEqual(buttons(kb)["ui:gav"], "✓ ГАВ")
    self.assertEqual(len([d for d in buttons(kb) if d.startswith("ui:gav:") and d != "ui:gav:none"]), 20)
    await self.click("ui:gav:3(Р)")
    self.assertEqual(self.store.subscriber(1)["gav_queue"], "3(Р)")
    self.assertEqual(buttons(self.edited().kwargs["reply_markup"])["ui:gav:3(Р)"], "✓ 3(Р)")
    await self.click("ui:gav:none")
    self.assertIsNone(self.store.subscriber(1)["gav_queue"])

async def test_gpv_tab_has_tab_row(self):
    _, kb = self.app.screen(1, "/queue")
    self.assertEqual(buttons(kb)["ui:queue"], "✓ ГПВ")
    self.assertIn("ui:gav", buttons(kb))

async def test_gav_rejects_unknown_and_deleted(self):   # Review Focus 5
    await self.click("ui:gav:99")
    self.assertIn("Невідома черга", self.edited().args[0])
    self.store.forget(1)
    await self.click("ui:gav:3")
    self.assertIsNone(self.store.subscriber(1))
```

- [ ] **Step 2: Run** the new tests — expect FAIL.
- [ ] **Step 3: Implement** storage column + `select_gav_queue`, `ui` changes, `screen`/`callback` handling. Also add `/gav` to `HELP_TEXT` (`/gav — обрати чергу ГАВ`), to `Command(...)` registration and `set_my_commands` (`("gav", "Черга ГАВ")`). Existing queue-button test in `tests/test_ui.py` that counts/inspects the queue keyboard may need its expected rows adjusted for the tab row — adjust, don't delete.
- [ ] **Step 4: Run full suite** — all pass.
- [ ] **Step 5: Commit** `git commit -m "Add ГАВ queue selection with ГПВ/ГАВ picker tabs"`

---

### Task 3: ГАВ notices and ГПВ suppression in `notify`

**Files:**
- Modify: `outage_bot/app.py` (`notify`, ~line 106–147)
- Test: `tests/test_gav.py`

**Interfaces:**
- Consumes: `subscriber["gav_queue"]` (Task 2); state `gav_queues`, `gav_episodes` (Task 1); existing `send_once`, `describe`.
- Delivery keys: `gav:{name}:{episode_id}:on`, `gav:{name}:{episode_id}:off`, `gav-unavailable:{name}`.

Logic per subscriber, placed **after** the stale check and **before** the `schedule is None` check:

```
gav = subscriber["gav_queue"]
if gav:
    catalog = store.get("gav_queues")
    if catalog is not None and gav not in catalog:
        send_once("gav-unavailable:{gav}", "⚠️ Черга ГАВ {gav} недоступна.\nОберіть іншу кнопкою нижче.")
    else:
        ep = store.get("gav_episodes", {}).get(gav)
        key = f"gav:{gav}:{ep['id']}" if ep
        if ep and ep["active"]:
            send_once(key + ":on", ON_TEXT); continue        # skip all ГПВ work, change flag stays pending
        if ep and ep["ended"] >= subscriber["since"] and store.delivered(chat_id, key + ":on"):
            send_once(key + ":off", OFF_TEXT)
# ...existing ГПВ logic unchanged
```

Copy (exact):
- ON: `🚨 Аварійне відключення (ГАВ)\nЧерга ГАВ {gav} — оператор позначив її як активну.\nНагадування за графіком ГПВ (черга {queue}) призупинено.`
- OFF: `✅ ГАВ черги {gav} завершено\nНагадування за графіком ГПВ (черга {queue}) відновлено.` + if a ГПВ interval contains `now`: `\n\nЗараз за графіком ГПВ:\n{describe(interval)}`.

- [ ] **Step 1: Write failing tests** (setup like `tests/test_queues.py::QueueTests`: fixed clock, fresh data, ГПВ schedule with an interval starting now for queue 5.1, `gav_queues` = `{"3": 3, "4": 4}`, subscriber 1 with `gav_queue="3"`)

```python
async def test_active_gav_sends_on_and_suppresses_gpv(self):
    self.store.put("gav_episodes", {"3": {"id": 50, "active": True, "ended": None}})
    self.store.put("change:1", "rev")
    await self.app.notify(); await self.app.notify()
    texts = [c.args[1] for c in self.bot.send_message.call_args_list if c.args[0] == 1]
    self.assertEqual(len(texts), 1)
    self.assertIn("Аварійне відключення (ГАВ)", texts[0])
    self.assertEqual(self.store.get("change:1"), "rev")          # held

async def test_end_sends_off_then_gpv_resumes(self):
    # after the test above's state: episodes -> {"3": {"id": 50, "active": False, "ended": now}}
    # notify -> exactly: OFF text (contains "ГАВ черги 3 завершено" and "Зараз за графіком ГПВ"),
    # then "Графік змінився", then ГПВ start message; second notify sends nothing new

async def test_other_users_unaffected_and_unselected_gets_nothing(self):
    # subscriber 2 with gav_queue None, same ГПВ queue -> receives ГПВ start; no ГАВ text

async def test_no_off_without_on(self):
    # episode already inactive when user first seen -> no ГАВ message at all

async def test_paused_through_end_gets_no_late_off(self):   # Review Focus 1
    # on delivered; pause; episode ends at t; resume at t+3600 (since=t+3600) -> no OFF

async def test_switching_gav_mid_episode(self):              # Review Focus 2
    # on delivered for "3"; select_gav_queue(1, "4") (inactive) -> no OFF, ГПВ messages flow

async def test_missing_gav_queue_warns_once_and_gpv_continues(self):   # Review Focus 3
    # gav_queue "7" not in catalog -> one "Черга ГАВ 7 недоступна" across two notify calls, plus ГПВ start

async def test_paused_user_gets_nothing_during_gav(self):
    # pause(1) with active episode -> no messages to 1
```

- [ ] **Step 2: Run** `.venv/bin/python -m unittest tests.test_gav -v` — expect FAIL.
- [ ] **Step 3: Implement** the logic above in `notify`.
- [ ] **Step 4: Run full suite** — all pass.
- [ ] **Step 5: Commit** `git commit -m "Send ГАВ on/off notices and pause ГПВ while ГАВ is active"`

---

### Task 4: ГАВ in schedule screens, status, and README

**Files:**
- Modify: `outage_bot/app.py` (`screen`: `/today`, `/tomorrow`, `/next`, `/status`, `/settings`, `/menu` text), `README.md`
- Test: `tests/test_gav.py`

**Interfaces:**
- Consumes: Task 1 state, Task 2 column.
- Add `Application.gav_active(subscriber) -> str | None` — returns the selected ГАВ name if its episode is active, else `None` (reuse it in Task 3's `notify` if convenient).

- [ ] **Step 1: Write failing tests**

```python
async def test_screens_show_gav(self):
    self.store.put("gav_episodes", {"3": {"id": 50, "active": True, "ended": None}})
    for cmd in ["/today", "/next"]:
        self.assertTrue(self.app.screen(1, cmd)[0].startswith("🚨 Зараз діє ГАВ (черга 3)"))
    self.assertIn("ГАВ: 3 · активна", self.app.screen(1, "/status")[0])
    self.store.put("gav_episodes", {})
    self.assertIn("ГАВ: 3 · неактивна", self.app.screen(1, "/status")[0])
    self.store.select_gav_queue(1, None)
    self.assertIn("ГАВ: не обрано", self.app.screen(1, "/status")[0])
```

- [ ] **Step 2: Run** — expect FAIL.
- [ ] **Step 3: Implement.** Banner goes before the stale-data prefix logic result (banner first line). `/status` line goes after the queue line. In `/menu` and `/settings` headers replace `черга {queue}` with `ГПВ {queue} · ГАВ {gav or '—'}`; adjust existing assertions that check those headers if any break.
- [ ] **Step 4: Update README.md** — describe ГАВ: what it is, `/gav`, the picker tabs, that ГАВ has no time schedule (on/off from the operator's `enabled` flag, checked every fetch), ГПВ suppression only while the user's own ГАВ queue is on, paused users get nothing, the extra endpoint `/api/outage-queue/by-type/1`. Replace any "ГАП" wording if present.
- [ ] **Step 5: Run full suite** — all pass.
- [ ] **Step 6: Commit** `git commit -m "Show ГАВ state in schedule and status screens; document ГАВ"`
