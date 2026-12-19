"""Automatic reply state and budgets in the plugin's archive database."""

import json
import sqlite3
from collections.abc import Iterator
from datetime import datetime

from .auto_route import activity
from .message_management import date_boundary
from .reporting import DAY, SHANGHAI
from .storage import _Database

_PAGE_SIZE = 20


def _day(now: int) -> str:
    return datetime.fromtimestamp(now, SHANGHAI).date().isoformat()


def _timestamps(value: object) -> Iterator[int]:
    # A log can embed a batch, an issue and/or other message snapshots.
    if isinstance(value, dict):
        if type(value.get("at")) is int:
            yield value["at"]
        for item in value.values():
            if isinstance(item, (dict, list)):
                yield from _timestamps(item)
    elif isinstance(value, list):
        for item in value:
            yield from _timestamps(item)


def _oldest_retained(db: sqlite3.Connection, group: str, data: dict) -> int | None:
    """Reject a late writer carrying a snapshot cleared while it was working."""
    oldest = min(_timestamps(data))
    settings = db.execute("SELECT cutoff_at FROM archive_settings WHERE id = 1").fetchone()
    if settings is not None and oldest < settings[0]:
        return None
    for start, end in db.execute(
        "SELECT start_at, end_at FROM archive_clear_ranges WHERE group_key = ? AND end_at > ?",
        (group, oldest),
    ):
        if any(start <= at < end for at in _timestamps(data)):
            return None
    return oldest


class AutoStore(_Database):
    def open(self) -> dict:
        with self._transaction(write=True, initialize=True) as db:
            db.execute("UPDATE auto_logs SET result = 'interrupted' WHERE result = 'processing'")
            row = db.execute("SELECT config FROM auto_settings WHERE id = 1").fetchone()
            return json.loads(row[0]) if row else {}

    def save(self, cfg: dict) -> None:
        with self._transaction(write=True) as db:
            db.execute(
                """INSERT INTO auto_settings(id, config) VALUES (1, ?)
                   ON CONFLICT(id) DO UPDATE SET config = excluded.config""",
                (json.dumps(cfg, ensure_ascii=False),),
            )

    def load(self, group: str) -> list[dict]:
        with self._transaction() as db:
            return [json.loads(row[0]) for row in db.execute(
                "SELECT body FROM auto_issues WHERE group_key = ? ORDER BY at DESC, issue_id",
                (group,),
            )]

    def issues(self, groups: dict[str, str], cfg: dict, now: int) -> list[dict]:
        if not groups:
            return []
        placeholders = ",".join("?" for _ in groups)
        with self._transaction() as db:
            rows = db.execute(
                f"SELECT group_key, body FROM auto_issues WHERE group_key IN ({placeholders})",
                tuple(groups),
            ).fetchall()
        issues = []
        for row in rows:
            issue = json.loads(row["body"])
            messages = issue.get("messages", [])
            issue.update(
                group=row["group_key"],
                group_label=groups[row["group_key"]],
                activity=activity(issue, now, cfg),
                message_count=len(messages),
                oldest_at=min((message["at"] for message in messages), default=issue["at"]),
                latest_at=max((message["at"] for message in messages), default=issue["at"]),
            )
            issues.append(issue)
        return sorted(issues, key=lambda item: (item["activity"], item["latest_at"], item["id"]), reverse=True)

    def put(self, group: str, issue: dict) -> None:
        with self._transaction(write=True) as db:
            oldest = _oldest_retained(db, group, issue)
            if oldest is not None:
                db.execute(
                    """INSERT INTO auto_issues(group_key, issue_id, at, oldest_at, body)
                       VALUES (?, ?, ?, ?, ?)
                       ON CONFLICT(group_key, issue_id) DO UPDATE SET
                           at = excluded.at, oldest_at = MIN(oldest_at, excluded.oldest_at),
                           body = excluded.body""",
                    (group, issue["id"], issue["at"], oldest, json.dumps(issue, ensure_ascii=False)),
                )

    def reset_issues(self) -> None:
        with self._transaction(write=True) as db:
            db.execute("DELETE FROM auto_issues")

    def log(self, entry: dict) -> int:
        with self._transaction(write=True) as db:
            oldest = _oldest_retained(db, entry["group"], entry)
            if oldest is None:
                return 0
            cursor = db.execute(
                """INSERT INTO auto_logs(group_key, at, oldest_at, mode, action, result, body)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (entry["group"], entry["at"], oldest, entry["mode"], entry["action"],
                 entry["result"], json.dumps(entry, ensure_ascii=False)),
            )
            return cursor.lastrowid

    def update(self, id: int, entry: dict) -> None:
        # Never upsert: cleanup can delete a processing log before the model returns.
        with self._transaction(write=True) as db:
            oldest = _oldest_retained(db, entry["group"], entry)
            if oldest is None:
                db.execute("DELETE FROM auto_logs WHERE id = ? AND group_key = ?", (id, entry["group"]))
                return
            db.execute(
                """UPDATE auto_logs SET at = ?, oldest_at = MIN(oldest_at, ?), mode = ?,
                       action = ?, result = ?, body = ?
                   WHERE id = ? AND group_key = ? AND result != 'interrupted'""",
                (entry["at"], oldest, entry["mode"], entry["action"], entry["result"],
                 json.dumps(entry, ensure_ascii=False), id, entry["group"]),
            )

    def live_logs(self, after: int, groups: dict[str, str], limit: int = 200) -> dict:
        if type(after) is not int or after < 0:
            after = 0
        if not groups:
            return {"logs": [], "next": after}
        placeholders = ",".join("?" for _ in groups)
        order = "DESC" if after == 0 else "ASC"
        with self._transaction() as db:
            rows = db.execute(
                f"""SELECT id, result, body, feedback FROM auto_logs
                    WHERE id > ? AND group_key IN ({placeholders})
                    ORDER BY id {order} LIMIT ?""",
                (after, *groups.keys(), min(max(limit, 1), 500)),
            ).fetchall()
        if after == 0:
            rows = list(reversed(rows))
        logs = []
        cursor = after
        for row in rows:
            entry = json.loads(row["body"])
            entry.update(id=row["id"], result=row["result"], feedback=row["feedback"])
            logs.append(entry)
            cursor = row["id"]
        return {"logs": logs, "next": cursor}
    def logs(self, filters: dict, groups: dict[str, str]) -> dict:
        page = filters.get("page", 1)
        if type(page) is not int or not 1 <= page <= 2**63 // _PAGE_SIZE:
            raise ValueError("日志页码无效。")
        start = date_boundary(filters["start"]) if filters.get("start") else None
        end = date_boundary(filters["end"], next_day=True) if filters.get("end") else None
        if start is not None and end is not None and start >= end:
            raise ValueError("结束日期不能早于开始日期。")
        group = filters.get("group", "")
        if not isinstance(group, str):
            raise ValueError("日志群组无效。")
        if not groups or (group and group not in groups):
            return {"logs": [], "more": False}
        params = [group] if group else list(groups)
        where = [f"group_key IN ({','.join('?' for _ in params)})"]
        for key in ("mode", "action", "result"):
            value = filters.get(key)
            if value:
                if not isinstance(value, str):
                    raise ValueError("日志筛选条件无效。")
                where.append(f"{key} = ?")
                params.append(value)
        if start is not None:
            where.append("at >= ?")
            params.append(start)
        if end is not None:
            where.append("at < ?")
            params.append(end)
        params.extend((_PAGE_SIZE + 1, (page - 1) * _PAGE_SIZE))
        logs = []
        with self._transaction() as db:
            for row in db.execute(
                "SELECT id, result, body, feedback FROM auto_logs WHERE " + " AND ".join(where) +
                " ORDER BY at DESC, id DESC LIMIT ? OFFSET ?",
                params,
            ):
                if len(logs) == _PAGE_SIZE:
                    return {"logs": logs, "more": True}
                entry = json.loads(row["body"])
                entry.update(id=row["id"], result=row["result"], feedback=row["feedback"])
                if row["result"] == "interrupted":
                    entry["reason"] = "插件已重新启动，自动回复已中断。"
                logs.append(entry)
        return {"logs": logs, "more": False}

    def feedback(self, id: int, feedback: str, groups: dict[str, str]) -> bool:
        if type(id) is not int or not 0 < id < 2**63 or not isinstance(feedback, str):
            return False
        with self._transaction(write=True) as db:
            row = db.execute("SELECT group_key FROM auto_logs WHERE id = ?", (id,)).fetchone()
            if not row or row[0] not in groups:
                return False
            db.execute("UPDATE auto_logs SET feedback = ? WHERE id = ?", (feedback, id))
            return True

    def reserve(self, group: str, kind: str, limit: int, total_limit: int, now: int) -> bool:
        if limit <= 0 or total_limit <= 0:
            return False
        day = _day(now)
        with self._transaction(write=True) as db:
            used, total = db.execute(
                """SELECT COALESCE(SUM(CASE WHEN group_key = ? AND kind = ? THEN used END), 0),
                          COALESCE(SUM(used), 0) FROM auto_usage WHERE day = ?""",
                (group, kind, day),
            ).fetchone()
            if used >= limit or total >= total_limit:
                return False
            db.execute(
                """INSERT INTO auto_usage(day, group_key, kind, used) VALUES (?, ?, ?, 1)
                   ON CONFLICT(day, group_key, kind) DO UPDATE SET used = used + 1""",
                (day, group, kind),
            )
            return True

    def claim(self, group: str, message_id: str, now: int) -> bool:
        with self._transaction(write=True) as db:
            return db.execute(
                """INSERT INTO auto_claims(group_key, message_id, at) VALUES (?, ?, ?)
                   ON CONFLICT(group_key, message_id) DO NOTHING""",
                (group, message_id, now),
            ).rowcount == 1

    def prune(self, now: int, log_days: int, retention_days: int) -> None:
        with self._transaction(write=True) as db:
            self._expire_auto(db, now - retention_days * DAY)
            db.execute("DELETE FROM auto_logs WHERE at < ?", (now - log_days * DAY,))
            db.execute("DELETE FROM auto_usage WHERE day < ?", (_day(now),))

    def replay_rows(self, group: str, start: int, end: int, now: int) -> list[dict]:
        with self._transaction() as db:
            cutoff = self._effective_cutoff(db, now)
            return [dict(row) for row in db.execute(
                """SELECT message_id AS id, at, sender, text, reply_to FROM archive_messages
                   WHERE group_key = ? AND at >= ? AND at < ? ORDER BY at, message_id""",
                (group, max(start, cutoff), min(end, now)),
            )]
