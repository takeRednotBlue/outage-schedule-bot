"""ГАВ (emergency outage) queues: catalog validation and on/off episode tracking.

ГАВ has no time schedule; the operator's `enabled` flag marks a queue cut off right now.
"""
import re

GAV_NAME = re.compile(r"[0-9]+(\(Р\))?")


def gav_sort_key(name: str) -> tuple[int, int]:
    return int(name.split("(")[0]), name.endswith("(Р)")


DEFAULT_GAV = sorted([str(n) for n in range(1, 11)] + [f"{n}(Р)" for n in range(1, 11)], key=gav_sort_key)


def parse_gav_catalog(rows: list) -> tuple[dict[str, int], set[str]]:
    catalog, enabled = {}, set()
    for row in rows:
        if row.get("deleted") or row.get("type_id") != 1:
            continue
        name, queue_id = row.get("name"), row.get("id")
        if not isinstance(name, str) or len(name) > 16 or not GAV_NAME.fullmatch(name):
            raise ValueError("Invalid ГАВ queue name")
        if name in catalog or not isinstance(queue_id, int) or queue_id in catalog.values():
            raise ValueError("Invalid ГАВ queue mapping")
        catalog[name] = queue_id
        if row.get("enabled") == 1:
            enabled.add(name)
    if not catalog:
        raise ValueError("Empty ГАВ queue catalog")
    return catalog, enabled


def next_episodes(previous: dict, enabled: set[str], catalog: dict, now: float) -> dict:
    # Names missing from this catalog keep their episode unchanged: a queue that briefly
    # disappears mid-cut and returns still on is the same cut, not a new one.
    episodes = {name: e for name, e in previous.items() if name not in catalog}
    for name in catalog:
        before = previous.get(name)
        if name in enabled:
            episodes[name] = before if before and before["active"] else {"id": now, "active": True, "ended": None}
        elif before:
            episodes[name] = before if not before["active"] else {**before, "active": False, "ended": now}
    return episodes
