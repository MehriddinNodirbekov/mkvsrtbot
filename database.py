import sqlite3
import threading
import time
from pathlib import Path


class Database:
    def __init__(self, path: Path):
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()
        self._x("PRAGMA journal_mode=WAL")
        self._x(
            """CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY,
                username TEXT, first_name TEXT,
                added_by INTEGER, added_at INTEGER,
                last_used INTEGER)"""
        )
        self._x(
            """CREATE TABLE IF NOT EXISTS jobs(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER, filename TEXT, size INTEGER,
                action TEXT, ts INTEGER)"""
        )

    def _x(self, sql, params=()):
        with self.lock:
            cur = self.conn.execute(sql, params)
            self.conn.commit()
            return cur

    def _q(self, sql, params=()):
        with self.lock:
            return self.conn.execute(sql, params).fetchall()

    # --- users ---
    def add_user(self, uid, username=None, first_name=None, added_by=None) -> bool:
        exists = self.is_allowed(uid)
        if exists:
            self.touch(uid, username, first_name)
            return False
        self._x(
            "INSERT INTO users(id,username,first_name,added_by,added_at) VALUES(?,?,?,?,?)",
            (uid, username, first_name, added_by, int(time.time())),
        )
        return True

    def remove_user(self, uid) -> bool:
        return self._x("DELETE FROM users WHERE id=?", (uid,)).rowcount > 0

    def is_allowed(self, uid) -> bool:
        return bool(self._q("SELECT 1 FROM users WHERE id=?", (uid,)))

    def touch(self, uid, username=None, first_name=None):
        self._x(
            "UPDATE users SET username=COALESCE(?,username), first_name=COALESCE(?,first_name), last_used=? WHERE id=?",
            (username, first_name, int(time.time()), uid),
        )

    def list_users(self, offset=0, limit=8):
        return self._q("SELECT * FROM users ORDER BY added_at DESC LIMIT ? OFFSET ?", (limit, offset))

    def all_user_ids(self):
        return [r["id"] for r in self._q("SELECT id FROM users")]

    def count_users(self) -> int:
        return self._q("SELECT COUNT(*) c FROM users")[0]["c"]

    # --- jobs ---
    def log_job(self, uid, filename, size, action):
        self._x(
            "INSERT INTO jobs(user_id,filename,size,action,ts) VALUES(?,?,?,?,?)",
            (uid, filename, size, action, int(time.time())),
        )

    def stats(self) -> dict:
        day = int(time.time() // 86400 * 86400)
        return {
            "users": self.count_users(),
            "jobs_total": self._q("SELECT COUNT(*) c FROM jobs")[0]["c"],
            "jobs_today": self._q("SELECT COUNT(*) c FROM jobs WHERE ts>=?", (day,))[0]["c"],
            "translations": self._q("SELECT COUNT(*) c FROM jobs WHERE action LIKE 'tr:%'")[0]["c"],
        }
