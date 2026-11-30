# ГАВ (emergency outage) notifications — design

Date: 2026-11-30 · Size: small change

## Intent

The bot follows ГПВ (hourly outage schedule, queues 1.1–6.2). Миколаївобленерго also runs
ГАВ (emergency outages, queues 1–10 and 1(Р)–10(Р)). When a user's ГАВ queue is cut, ГПВ
reminders are misleading. Each user may pick a ГАВ queue; the bot tells them when it turns
on and off, and stays quiet about ГПВ while it is on.

## What the data provides (checked against the live API on 2026-11-30)

- `GET /api/outage-queue/by-type/1` lists the 20 ГАВ queues (`type_id: 1`; ids 1–10 named
  `"1"`–`"10"`, ids 29–38 named `"1(Р)"`–`"10(Р)"` — Cyrillic `Р`). Sample: `gav_queues.json`.
- ГАВ has **no time schedule**: `/api/v2/schedule/active` contains only ГПВ queue ids.
- `enabled` means "cut off right now". Verified on ГПВ: at 22:04 Kyiv, `enabled: 1` was set on
  exactly the queues whose current slot was `OFF`/`SURE_OFF`. So a ГАВ queue with
  `enabled: 1` is an active emergency cut. No advance warning is possible.
- `/by-type/2` (queues 1–3) exists; out of scope.

## Goals

- Per-user, optional ГАВ queue selection (default: none). Existing subscribers unaffected.
- Notice when the selected ГАВ queue turns on, and when it turns off.
- While the user's own ГАВ queue is on, no ГПВ notifications for that user (decided: only
  their own queue, not "any ГАВ queue in the region").
- Paused users get nothing (decided).

## Non-goals / anti-goals

- No mapping between ГПВ and ГАВ numbering; no guessing a user's ГАВ queue.
- No type-2 queues, no general multi-type refactor.
- No faster ГАВ polling — same 180 s fetch.
- Must not claim power is actually off/on at the user's address (same wording rule as ГПВ).

## Approaches

- **A. Extend what exists (chosen).** Fetch `/by-type/1` in the same refresh; track ГАВ
  episodes in `state`; deliver on/off through existing `send_once` keys; add a `gav_queue`
  column. Smallest change, reuses retry/restart/dedup behavior.
- B. Generalize queue types (subscription = list of (type, queue)). Rejected: big rewrite
  for a need that doesn't exist yet.
- A + 60 s ГАВ polling. Rejected for now: 3× requests to the operator.

## Design

### Menu (chosen: V3, tabs)

Main menu's first row combines both queues and opens the picker:
`🔢 ГПВ 5.1 · ГАВ 3(Р)` (or `ГАВ —` when not chosen). Settings' "Змінити чергу" opens the same picker.

Picker opens on the ГПВ tab (identical to today's grid). Top row `[✓ ГПВ] [ГАВ]` switches tabs.
ГАВ tab: rows of `n  n(Р)` for n = 1..10, ✓ on the selected one, then
`[ГАВ: не стежити]`, `[🏠 Головне меню]`.
Callbacks: `ui:queue` (ГПВ tab), `ui:gav` (ГАВ tab), `ui:gav:<name>`, `ui:gav:none`.
Commands: `/queue` unchanged; new `/gav` opens the ГАВ tab (`/gav <name>` / `/gav off` also accepted).

### Fetch

- Fetch `/by-type/1` alongside the three existing endpoints; any failure fails the whole refresh
  (all-or-nothing, as today).
- Validate: `type_id == 1`, not deleted, name matches `^[0-9]+(\(Р\))?$`, unique names/ids;
  empty catalog is an error.
- Store `gav_queues` {name: id} and `gav_episodes` {name: {"id": <start ts>, "active": bool}}.
  `enabled` 0→1 starts an episode (id = fetch time); 1→0 marks it inactive, keeping the id.
- Before the first successful fetch the picker offers the known 1–10 / 1(Р)–10(Р).

### Notify (per active subscriber, only when data is fresh)

- **On:** episode active → `send_once(gav:<name>:<episode>:on)`:
  `🚨 Аварійне відключення (ГАВ)` / `Черга ГАВ 3(Р) — оператор позначив її як активну.` /
  `Нагадування за графіком ГПВ (черга 5.1) призупинено.`
  Sent also if the user selects the queue or resumes during an episode.
- **Suppression:** while the user's episode is active, skip `due_events` and leave any pending
  ГПВ change notice pending.
- **Off:** episode inactive and the user got its `on` notice → `send_once(...:off)`:
  `✅ ГАВ черги 3(Р) завершено` / `Нагадування за графіком ГПВ (черга 5.1) відновлено.` —
  plus the current ГПВ interval if one is running. No catch-up of skipped ГПВ reminders
  (existing 5-minute catch-up window may still deliver very recent ones).
  Then the held ГПВ change notice (if any) goes out as usual.
- Stale data: no ГАВ notices; last known state keeps suppressing; existing stale warning applies.
- Selected ГАВ queue missing from catalog: one `⚠️` notice (like ГПВ's), treated as not active.

### Other

- Changing/clearing the ГАВ queue: no off notice for the old one; ГПВ resumes immediately.
- `/delete` also clears the ГАВ selection (it's a subscriber column).
- `/today`, `/tomorrow`, `/next`: prefix `🚨 Зараз діє ГАВ (черга 3(Р))` while active.
- `/status`: line `ГАВ: 3(Р) · активна / неактивна / не обрано`.
- Migration: `ALTER TABLE subscribers ADD COLUMN gav_queue TEXT` (NULL = none).
- README updated; `gav_queues.json` committed as a sample next to `outage_queues.json`.

## Left to the builder

Exact Ukrainian wording beyond the drafts above, helper/function names, test layout
(follow `tests/test_app.py`, `tests/test_ui.py`, `tests/test_queues.py`).
