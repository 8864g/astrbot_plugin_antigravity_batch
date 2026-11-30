import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from .configuration import GroupSettings


class JobStore:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS questions (
              group_id INTEGER NOT NULL, message_id TEXT NOT NULL, created INTEGER NOT NULL,
              text TEXT NOT NULL, job_id TEXT, PRIMARY KEY (group_id, message_id)
            );
            CREATE INDEX IF NOT EXISTS pending_questions ON questions(group_id, job_id, created);
            CREATE TABLE IF NOT EXISTS jobs (
              id TEXT PRIMARY KEY, group_id INTEGER NOT NULL, platform TEXT NOT NULL,
              kind TEXT NOT NULL, key TEXT UNIQUE, payload TEXT NOT NULL,
              created INTEGER NOT NULL, updated INTEGER NOT NULL, state TEXT NOT NULL,
              worker TEXT, filename TEXT, reason TEXT, item_count INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """
        )
        with self.db:
            self.db.execute(
                "UPDATE jobs SET state='uncertain', reason='上传时服务中断，请先核对群文件。' "
                "WHERE state='sending'"
            )

    def close(self) -> None:
        self.db.close()

    def paused(self) -> bool:
        row = self.db.execute("SELECT value FROM state WHERE key='paused'").fetchone()
        return bool(row and row["value"] == "1")

    def set_pause(self, paused: bool) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state VALUES ('paused',?)", (str(int(paused)),))

    def question(self, group: int, message: str, text: str, now: int) -> bool:
        with self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO questions VALUES(?,?,?,?,NULL)", (group, message, now, text)
            )
        return cur.rowcount == 1

    def pending(self, group: int) -> int:
        return self.db.execute(
            "SELECT count(*) FROM questions WHERE group_id=? AND job_id IS NULL", (group,)
        ).fetchone()[0]

    def batch(self, settings: GroupSettings, now: int, force: bool = False) -> str | None:
        rows = self.db.execute(
            "SELECT message_id,created,text FROM questions WHERE group_id=? AND job_id IS NULL "
            "ORDER BY created,rowid LIMIT ?", (settings.group_id, settings.max_items)
        ).fetchall()
        if not rows:
            return None
        count, total = 0, 0
        for row in rows:
            if total + len(row["text"]) > settings.max_chars:
                break
            total += len(row["text"])
            count += 1
        if not count:
            # A question accepted under an older, larger limit still gets its own batch.
            count = 1
        if not force and count == len(rows) and count < settings.max_items and now - rows[0]["created"] < settings.period:
            return None
        with self.db:
            job = self._insert(settings, "questions", [{"text": row["text"]} for row in rows[:count]], now)
            self.db.executemany(
                "UPDATE questions SET job_id=? WHERE group_id=? AND message_id=?",
                [(job, settings.group_id, row["message_id"]) for row in rows[:count]],
            )
        return job

    def existing(self, key: str) -> str | None:
        row = self.db.execute("SELECT id FROM jobs WHERE key=?", (key,)).fetchone()
        return row["id"] if row else None

    def history(self, settings: GroupSettings, items: list[dict], start: int, end: int, now: int) -> str:
        key = f"history:{settings.group_id}:{start}:{end}"
        with self.db:
            return self.existing(key) or self._insert(settings, "history", items, now, key, [start, end])

    def _insert(self, settings: GroupSettings, kind: str, items: list[dict], now: int,
                key: str | None = None, window: list[int] | None = None) -> str:
        ident = uuid.uuid4().hex[:16]
        payload = json.dumps(
            {"id": ident, "kind": kind, "prompt": settings.prompt, "items": items, "window": window},
            ensure_ascii=False,
        )
        self.db.execute(
            "INSERT INTO jobs(id,group_id,platform,kind,key,payload,created,updated,state,item_count) "
            "VALUES(?,?,?,?,?,?,?,?,'queued',?)",
            (ident, settings.group_id, settings.platform, kind, key, payload, now, now, len(items)),
        )
        return ident

    def claim(self, worker: str, now: int) -> dict[str, Any] | None:
        active = self.db.execute("SELECT * FROM jobs WHERE state='running' LIMIT 1").fetchone()
        if active:
            return json.loads(active["payload"]) if active["worker"] == worker else None
        if self.paused():
            return None
        job = self.next_state("queued")
        if not job:
            return None
        with self.db:
            updated = self.db.execute(
                "UPDATE jobs SET state='running',worker=?,updated=? WHERE id=? AND state='queued' "
                "AND NOT EXISTS(SELECT 1 FROM jobs WHERE state='running')",
                (worker, now, job["id"]),
            )
            if updated.rowcount != 1:
                return None
        return json.loads(job["payload"])

    def get(self, ident: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM jobs WHERE id=?", (ident,)).fetchone()

    def next_state(self, state: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM jobs WHERE state=? ORDER BY created,rowid LIMIT 1", (state,)
        ).fetchone()

    def mark(self, ident: str, current: str, state: str, reason: str | None = None,
             filename: str | None = None) -> bool:
        with self.db:
            return self.db.execute(
                "UPDATE jobs SET state=?,updated=?,reason=?,filename=COALESCE(?,filename) WHERE id=? AND state=?",
                (state, int(time.time()), reason, filename, ident, current),
            ).rowcount == 1

    def expire(self, now: int, timeout: int) -> None:
        with self.db:
            self.db.execute(
                "UPDATE jobs SET state='timeout',updated=?,reason='制作超时，保留原批次。' "
                "WHERE state='running' AND updated<=?", (now, now - timeout),
            )

    def recent(self, group: int | None = None) -> list[dict[str, Any]]:
        where = "" if group is None else "WHERE group_id=?"
        params = () if group is None else (group,)
        rows = self.db.execute(
            f"SELECT id,group_id,kind,created,updated,state,reason,item_count,filename FROM jobs "
            f"{where} ORDER BY created DESC,rowid DESC LIMIT 25", params,
        )
        return [dict(row) for row in rows]

    def prune(self, cutoff: int) -> list[str]:
        with self.db:
            ids = [row["id"] for row in self.db.execute(
                "SELECT id FROM jobs WHERE updated<? AND state='sent' AND payload!='{}'", (cutoff,)
            )]
            self.db.executemany("DELETE FROM questions WHERE job_id=?", [(ident,) for ident in ids])
            # Retain metadata and the history key to prevent resending a pruned time window.
            self.db.executemany("UPDATE jobs SET payload='{}',filename=NULL WHERE id=?", [(ident,) for ident in ids])
        return ids
