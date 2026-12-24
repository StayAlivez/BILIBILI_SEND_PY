"""BiliGo 本地数据层：SQLite 持久化弹幕归档、录播、订阅、发送记录与下载历史。

只依赖标准库 ``sqlite3``。所有访问通过内部锁串行化，供 HTTP 线程、
录播线程、下载线程共同使用。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS danmaku (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id INTEGER NOT NULL,
    uid TEXT NOT NULL DEFAULT '',
    nickname TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    timeline TEXT NOT NULL DEFAULT '',
    captured_at REAL NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_danmaku_room_time ON danmaku(room_id, captured_at);
CREATE INDEX IF NOT EXISTS idx_danmaku_room_text ON danmaku(room_id, text);

CREATE TABLE IF NOT EXISTS recordings (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL DEFAULT '',
    room_id INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '',
    anchor TEXT NOT NULL DEFAULT '',
    quality TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'recording',
    dir TEXT NOT NULL DEFAULT '',
    started_at REAL NOT NULL,
    ended_at REAL,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    duration REAL NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    segments TEXT NOT NULL DEFAULT '[]',
    highlights TEXT NOT NULL DEFAULT '[]',
    auto INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_recordings_room_time ON recordings(room_id, started_at);

CREATE TABLE IF NOT EXISTS subscriptions (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'season',
    mid TEXT NOT NULL DEFAULT '',
    season_id TEXT NOT NULL DEFAULT '',
    bvid TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    cover TEXT NOT NULL DEFAULT '',
    quality TEXT NOT NULL DEFAULT 'best',
    account_id TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    last_check REAL,
    last_new_at REAL,
    last_error TEXT NOT NULL DEFAULT '',
    meta_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS subscription_seen (
    sub_id TEXT NOT NULL,
    item_key TEXT NOT NULL,
    seen_at REAL NOT NULL,
    PRIMARY KEY (sub_id, item_key)
);

CREATE TABLE IF NOT EXISTS send_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL DEFAULT '',
    room_id INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    ok INTEGER NOT NULL DEFAULT 0,
    code INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT 'runner',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_send_log_time ON send_log(created_at);

CREATE TABLE IF NOT EXISTS downloads (
    id TEXT PRIMARY KEY,
    bvid TEXT NOT NULL DEFAULT '',
    cid INTEGER NOT NULL DEFAULT 0,
    page INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '',
    quality TEXT NOT NULL DEFAULT 'best',
    status TEXT NOT NULL DEFAULT 'queued',
    filename TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    finished_at REAL,
    source TEXT NOT NULL DEFAULT 'manual'
);
"""

_RECORD_JSON_FIELDS = ("segments", "highlights")
_SUBSCRIPTION_JSON_FIELDS = ("meta",)


def _decode_record(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    for key in _RECORD_JSON_FIELDS:
        raw = data.get(key)
        if isinstance(raw, str):
            try:
                data[key] = json.loads(raw)
            except ValueError:
                data[key] = []
    data["auto"] = bool(data.get("auto"))
    return data


def _decode_subscription(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    raw = data.pop("meta_json", "{}")
    try:
        data["meta"] = json.loads(raw) if isinstance(raw, str) else {}
    except ValueError:
        data["meta"] = {}
    data["enabled"] = bool(data.get("enabled"))
    return data


class Database:
    """线程安全的 SQLite 封装。"""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(SCHEMA)
            self._conn.commit()
            # 上次异常退出时未完成的下载标记为中断
            self._conn.execute(
                "UPDATE downloads SET status='interrupted', error='程序退出时下载被中断' "
                "WHERE status IN ('queued','running')"
            )
            self._conn.execute("UPDATE recordings SET status='interrupted' WHERE status='recording'")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass

    # ------------------------------------------------------------------ 弹幕
    def add_danmaku(
        self,
        room_id: int,
        uid: str,
        nickname: str,
        text: str,
        timeline: str = "",
        captured_at: float | None = None,
        is_admin: bool = False,
    ) -> int:
        text = (text or "").strip()
        if not text:
            return 0
        now = float(captured_at or time.time())
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO danmaku(room_id, uid, nickname, text, timeline, captured_at, is_admin) "
                "VALUES(?,?,?,?,?,?,?)",
                (int(room_id), str(uid or ""), str(nickname or ""), text, str(timeline or ""), now, int(bool(is_admin))),
            )
            return int(cur.lastrowid or 0)

    def add_danmaku_bulk(self, room_id: int, rows: Iterable[dict[str, Any]]) -> int:
        values: list[tuple[Any, ...]] = []
        now = time.time()
        for item in rows:
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            values.append(
                (
                    int(room_id),
                    str(item.get("uid") or ""),
                    str(item.get("nickname") or ""),
                    text,
                    str(item.get("timeline") or ""),
                    float(item.get("captured_at") or now),
                    int(bool(item.get("is_admin"))),
                )
            )
        if not values:
            return 0
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT INTO danmaku(room_id, uid, nickname, text, timeline, captured_at, is_admin) "
                "VALUES(?,?,?,?,?,?,?)",
                values,
            )
        return len(values)

    def danmaku_rows(
        self,
        room_id: int,
        since: float | None = None,
        until: float | None = None,
        limit: int = 5000,
        offset: int = 0,
        desc: bool = False,
    ) -> list[dict[str, Any]]:
        sql = "SELECT id, room_id, uid, nickname, text, timeline, captured_at, is_admin FROM danmaku WHERE room_id=?"
        params: list[Any] = [int(room_id)]
        if since is not None:
            sql += " AND captured_at>=?"
            params.append(float(since))
        if until is not None:
            sql += " AND captured_at<=?"
            params.append(float(until))
        sql += " ORDER BY captured_at " + ("DESC" if desc else "ASC") + " LIMIT ? OFFSET ?"
        params.extend([max(1, int(limit)), max(0, int(offset))])
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(row) for row in rows]

    def danmaku_count(self, room_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM danmaku WHERE room_id=?", (int(room_id),)
            ).fetchone()
        return int(row["n"] if row else 0)

    def room_danmaku_summary(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT room_id, COUNT(*) AS count, MIN(captured_at) AS first_at, MAX(captured_at) AS last_at "
                "FROM danmaku GROUP BY room_id ORDER BY count DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def clear_danmaku(self, room_id: int) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM danmaku WHERE room_id=?", (int(room_id),))
            return int(cur.rowcount or 0)

    # ------------------------------------------------------------------ 录播
    def create_recording(
        self,
        rec_id: str,
        task_id: str,
        room_id: int,
        title: str,
        anchor: str,
        quality: str,
        directory: str,
        started_at: float,
        auto: bool,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO recordings"
                "(id, task_id, room_id, title, anchor, quality, status, dir, started_at, ended_at, auto) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rec_id,
                    task_id,
                    int(room_id),
                    title,
                    anchor,
                    quality,
                    "recording",
                    directory,
                    float(started_at),
                    None,
                    int(bool(auto)),
                ),
            )

    def update_recording(self, rec_id: str, **fields: Any) -> None:
        allowed = {
            "title",
            "anchor",
            "quality",
            "status",
            "dir",
            "started_at",
            "ended_at",
            "total_bytes",
            "duration",
            "error",
            "segments",
            "highlights",
        }
        assignments: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key in _RECORD_JSON_FIELDS and not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False)
            if key == "auto":
                value = int(bool(value))
            assignments.append(f"{key}=?")
            params.append(value)
        if not assignments:
            return
        params.append(rec_id)
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE recordings SET {', '.join(assignments)} WHERE id=?", params)

    def get_recording(self, rec_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM recordings WHERE id=?", (rec_id,)).fetchone()
        return _decode_record(row) if row else None

    def list_recordings(self, limit: int = 100, room_id: int | None = None, task_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM recordings WHERE 1=1"
        params: list[Any] = []
        if room_id is not None:
            sql += " AND room_id=?"
            params.append(int(room_id))
        if task_id:
            sql += " AND task_id=?"
            params.append(task_id)
        sql += " ORDER BY started_at DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [_decode_record(row) for row in rows]

    def delete_recording_row(self, rec_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM recordings WHERE id=?", (rec_id,))

    # ------------------------------------------------------------------ 订阅
    def add_subscription(self, sub: dict[str, Any]) -> None:
        meta = json.dumps(sub.get("meta") or {}, ensure_ascii=False)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO subscriptions"
                "(id, kind, mid, season_id, bvid, title, cover, quality, account_id, enabled, created_at, last_check, last_new_at, last_error, meta_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    sub["id"],
                    sub.get("kind", "season"),
                    str(sub.get("mid", "")),
                    str(sub.get("season_id", "")),
                    str(sub.get("bvid", "")),
                    str(sub.get("title", "")),
                    str(sub.get("cover", "")),
                    str(sub.get("quality", "best")),
                    str(sub.get("account_id", "")),
                    int(bool(sub.get("enabled", True))),
                    float(sub.get("created_at") or time.time()),
                    sub.get("last_check"),
                    sub.get("last_new_at"),
                    str(sub.get("last_error", "")),
                    meta,
                ),
            )

    def update_subscription(self, sub_id: str, **fields: Any) -> None:
        allowed = {
            "title",
            "cover",
            "quality",
            "account_id",
            "enabled",
            "last_check",
            "last_new_at",
            "last_error",
            "meta",
        }
        assignments: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "meta":
                key, value = "meta_json", json.dumps(value or {}, ensure_ascii=False)
            elif key == "enabled":
                value = int(bool(value))
            assignments.append(f"{key}=?")
            params.append(value)
        if not assignments:
            return
        params.append(sub_id)
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE subscriptions SET {', '.join(assignments)} WHERE id=?", params)

    def get_subscription(self, sub_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM subscriptions WHERE id=?", (sub_id,)).fetchone()
        return _decode_subscription(row) if row else None

    def list_subscriptions(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM subscriptions ORDER BY created_at DESC").fetchall()
        return [_decode_subscription(row) for row in rows]

    def delete_subscription(self, sub_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM subscriptions WHERE id=?", (sub_id,))
            self._conn.execute("DELETE FROM subscription_seen WHERE sub_id=?", (sub_id,))

    def subscription_seen(self, sub_id: str) -> set[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT item_key FROM subscription_seen WHERE sub_id=?", (sub_id,)
            ).fetchall()
        return {str(row["item_key"]) for row in rows}

    def mark_subscription_seen(self, sub_id: str, keys: Iterable[str]) -> None:
        values = [(sub_id, str(key), time.time()) for key in keys if key]
        if not values:
            return
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT OR IGNORE INTO subscription_seen(sub_id, item_key, seen_at) VALUES(?,?,?)", values
            )

    # ------------------------------------------------------------------ 发送记录
    def add_send_log(
        self,
        task_id: str,
        room_id: int,
        text: str,
        ok: bool,
        code: int = 0,
        message: str = "",
        target: str = "runner",
    ) -> int:
        with self._lock, self._conn:
            cur = self._conn.execute(
                "INSERT INTO send_log(task_id, room_id, text, ok, code, message, target, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (task_id, int(room_id), text[:200], int(bool(ok)), int(code), message[:300], target, time.time()),
            )
            return int(cur.lastrowid or 0)

    def list_send_log(self, limit: int = 80, task_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM send_log WHERE 1=1"
        params: list[Any] = []
        if task_id:
            sql += " AND task_id=?"
            params.append(task_id)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["ok"] = bool(item.get("ok"))
            result.append(item)
        return result

    def send_stats(self, task_id: str) -> dict[str, int]:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total, COALESCE(SUM(ok),0) AS ok FROM send_log WHERE task_id=?",
                (task_id,),
            ).fetchone()
        total = int(row["total"] if row else 0)
        ok = int(row["ok"] if row else 0)
        return {"total": total, "ok": ok, "failed": total - ok}

    # ------------------------------------------------------------------ 下载历史
    def upsert_download(self, job: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO downloads"
                "(id, bvid, cid, page, title, quality, status, filename, error, size, created_at, finished_at, source) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    job["id"],
                    str(job.get("bvid") or ""),
                    int(job.get("cid") or 0),
                    int(job.get("page") or 0),
                    str(job.get("title") or ""),
                    str(job.get("quality") or "best"),
                    str(job.get("status") or "queued"),
                    str(job.get("filename") or ""),
                    str(job.get("error") or ""),
                    int(job.get("size") or 0),
                    float(job.get("created_at") or time.time()),
                    job.get("finished_at"),
                    str(job.get("source") or "manual"),
                ),
            )

    def list_downloads(self, limit: int = 60) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM downloads ORDER BY created_at DESC LIMIT ?", (max(1, int(limit)),)
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_download(self, download_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM downloads WHERE id=?", (download_id,))
