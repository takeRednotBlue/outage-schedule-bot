import json
from pathlib import Path
import sqlite3

from .schedule import Schedule


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS subscribers (
                chat_id INTEGER PRIMARY KEY, minutes INTEGER NOT NULL DEFAULT 30,
                active INTEGER NOT NULL DEFAULT 1, since REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS delivered (
                chat_id INTEGER NOT NULL, event TEXT NOT NULL, sent REAL NOT NULL,
                PRIMARY KEY(chat_id, event));
        """)
        # Existing installations keep their subscriptions and default to 5.1.
        columns = {r["name"] for r in self.db.execute("PRAGMA table_info(subscribers)")}
        if "queue" not in columns:
            with self.db:
                self.db.execute("ALTER TABLE subscribers ADD COLUMN queue TEXT NOT NULL DEFAULT '5.1'")
        if "gav_queue" not in columns:
            with self.db:
                self.db.execute("ALTER TABLE subscribers ADD COLUMN gav_queue TEXT")  # NULL: not watching ГАВ
        if "gav_since" not in columns:
            with self.db:
                self.db.execute("ALTER TABLE subscribers ADD COLUMN gav_since REAL NOT NULL DEFAULT 0")
        if "notify_mode" not in columns:
            with self.db:
                self.db.execute("ALTER TABLE subscribers ADD COLUMN notify_mode TEXT NOT NULL DEFAULT 'all'")

    def subscribe(self, chat_id: int, now: float):
        with self.db:
            self.db.execute("INSERT INTO subscribers(chat_id, since) VALUES (?, ?) "
                            "ON CONFLICT(chat_id) DO UPDATE SET active=1, since=excluded.since", (chat_id, now))

    def subscribers(self):
        return self.db.execute("SELECT * FROM subscribers WHERE active=1").fetchall()

    def subscriber(self, chat_id):
        return self.db.execute("SELECT * FROM subscribers WHERE chat_id=?", (chat_id,)).fetchone()

    def pause(self, chat_id):
        with self.db:
            self.db.execute("UPDATE subscribers SET active=0 WHERE chat_id=?", (chat_id,))

    def reminder(self, chat_id, minutes):
        with self.db:
            self.db.execute("UPDATE subscribers SET minutes=? WHERE chat_id=?", (minutes, chat_id))

    def notify_mode(self, chat_id, mode):
        with self.db:
            self.db.execute("UPDATE subscribers SET notify_mode=? WHERE chat_id=?", (mode, chat_id))

    def select_queue(self, chat_id, queue, now):
        with self.db:
            self.db.execute("UPDATE subscribers SET queue=?, since=? WHERE chat_id=?", (queue, now, chat_id))
            self.db.execute("DELETE FROM state WHERE key=?", (f"change:{chat_id}",))

    def select_gav_queue(self, chat_id, queue, now):
        with self.db:
            self.db.execute("UPDATE subscribers SET gav_queue=?, gav_since=? WHERE chat_id=?", (queue, now, chat_id))

    def forget(self, chat_id):
        with self.db:
            self.db.execute("DELETE FROM subscribers WHERE chat_id=?", (chat_id,))
            self.db.execute("DELETE FROM delivered WHERE chat_id=?", (chat_id,))
            self.db.execute("DELETE FROM state WHERE key=?", (f"change:{chat_id}",))

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        self.put_many({key: value})

    def put_many(self, values):
        with self.db:
            self.db.executemany("INSERT INTO state VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                                [(key, json.dumps(value)) for key, value in values.items()])

    def load_schedule(self, queue="5.1"):
        schedules = self.get("schedules")
        if schedules is not None:
            value = schedules.get(queue)
        else:
            value = self.get("schedule") if queue == "5.1" else None
        return Schedule.from_json(value) if value is not None else None

    def delivered(self, chat_id, event):
        return self.db.execute("SELECT 1 FROM delivered WHERE chat_id=? AND event=?", (chat_id, event)).fetchone() is not None

    def unmark(self, chat_id, event):
        with self.db:
            self.db.execute("DELETE FROM delivered WHERE chat_id=? AND event=?", (chat_id, event))

    def mark(self, chat_id, event, now):
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO delivered VALUES (?, ?, ?)", (chat_id, event, now))

    def prune(self, now):
        with self.db:
            # ГАВ on/off records live as long as an episode can, so a long cut is not re-announced.
            self.db.execute("DELETE FROM delivered WHERE sent < ? AND event NOT LIKE 'gav:%'", (now - 7 * 86400,))
            self.db.execute("DELETE FROM delivered WHERE sent < ? AND event LIKE 'gav:%'", (now - 90 * 86400,))
