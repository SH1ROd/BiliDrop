"""SQLite persistence layer (WAL mode) for members, tasks, cache, kv_state and usage logs."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from .models import BriefSummary, CacheRecord, MemberRecord, TaskRecord
from .security import encrypt_value, generate_member_token, hash_token, make_token_hint

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    token_hint TEXT NOT NULL,
    token_encrypted TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    credits_remaining INTEGER NOT NULL DEFAULT -1,
    daily_limit INTEGER NOT NULL DEFAULT 0,
    allow_force_refresh INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS content_cache (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cache_key TEXT NOT NULL UNIQUE,
    platform TEXT NOT NULL,
    canonical_id TEXT NOT NULL,
    part INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT '',
    canonical_url TEXT NOT NULL DEFAULT '',
    brief_json TEXT NOT NULL,
    deep_markdown TEXT NOT NULL,
    html_path TEXT NOT NULL DEFAULT '',
    archive_zip_path TEXT NOT NULL DEFAULT '',
    keyframes_json TEXT NOT NULL DEFAULT '[]',
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    member_id INTEGER NOT NULL,
    raw_input TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT '',
    canonical_id TEXT NOT NULL DEFAULT '',
    part INTEGER NOT NULL DEFAULT 1,
    canonical_url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    force_refresh INTEGER NOT NULL DEFAULT 0,
    cache_hit INTEGER NOT NULL DEFAULT 0,
    cache_id INTEGER,
    credit_charged INTEGER NOT NULL DEFAULT 0,
    retry_count INTEGER NOT NULL DEFAULT 0,
    error_message TEXT NOT NULL DEFAULT '',
    progress_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    started_at REAL NOT NULL DEFAULT 0,
    finished_at REAL NOT NULL DEFAULT 0,
    FOREIGN KEY(member_id) REFERENCES members(id)
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_created ON tasks(status, created_at);
CREATE INDEX IF NOT EXISTS idx_tasks_member_created ON tasks(member_id, created_at DESC);

CREATE TABLE IF NOT EXISTS kv_state (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    cache_hit_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    audio_seconds REAL NOT NULL DEFAULT 0,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    cost_cny REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);
"""


class Database:
    def __init__(self, db_path: Path, secrets_dir: Path) -> None:
        self.db_path = Path(db_path)
        self.secrets_dir = Path(secrets_dir)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA busy_timeout=15000;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            # Safe idempotent migration for existing NAS databases
            u_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(usage_logs)").fetchall()}
            if "cache_hit_tokens" not in u_cols:
                conn.execute("ALTER TABLE usage_logs ADD COLUMN cache_hit_tokens INTEGER NOT NULL DEFAULT 0")
            if "cost_cny" not in u_cols:
                conn.execute("ALTER TABLE usage_logs ADD COLUMN cost_cny REAL NOT NULL DEFAULT 0")

            m_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(members)").fetchall()}
            if "credits_remaining" not in m_cols:
                conn.execute("ALTER TABLE members ADD COLUMN credits_remaining INTEGER NOT NULL DEFAULT -1")
            if "daily_limit" not in m_cols:
                conn.execute("ALTER TABLE members ADD COLUMN daily_limit INTEGER NOT NULL DEFAULT 0")
            if "allow_force_refresh" not in m_cols:
                conn.execute("ALTER TABLE members ADD COLUMN allow_force_refresh INTEGER NOT NULL DEFAULT 1")
            if "note" not in m_cols:
                conn.execute("ALTER TABLE members ADD COLUMN note TEXT NOT NULL DEFAULT ''")

            t_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(tasks)").fetchall()}
            if "credit_charged" not in t_cols:
                conn.execute("ALTER TABLE tasks ADD COLUMN credit_charged INTEGER NOT NULL DEFAULT 0")

    # ---- Members ------------------------------------------------------------

    def _row_to_member(self, row: sqlite3.Row) -> MemberRecord:
        keys = set(row.keys())
        return MemberRecord(
            id=int(row["id"]),
            name=str(row["name"]),
            email=str(row["email"]),
            token_hash=str(row["token_hash"]),
            token_hint=str(row["token_hint"]),
            token_encrypted=str(row["token_encrypted"] or ""),
            enabled=bool(row["enabled"]),
            credits_remaining=int(row["credits_remaining"]) if "credits_remaining" in keys else -1,
            daily_limit=int(row["daily_limit"]) if "daily_limit" in keys else 0,
            allow_force_refresh=bool(row["allow_force_refresh"]) if "allow_force_refresh" in keys else True,
            note=str(row["note"] or "") if "note" in keys else "",
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
        )

    def create_member(
        self,
        name: str,
        email: str,
        *,
        token: str | None = None,
        credits_remaining: int = -1,
        daily_limit: int = 0,
        allow_force_refresh: bool = True,
        note: str = "",
    ) -> tuple[MemberRecord, str]:
        plain = (token or "").strip() or generate_member_token()
        now = time.time()
        th = hash_token(plain)
        hint = make_token_hint(plain)
        enc = encrypt_value(plain, self.secrets_dir)
        credits_val = -1 if int(credits_remaining) < 0 else int(credits_remaining)
        daily_val = max(0, int(daily_limit))
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO members (
                    name, email, token_hash, token_hint, token_encrypted, enabled,
                    credits_remaining, daily_limit, allow_force_refresh, note,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
                """,
                (
                    name.strip(),
                    email.strip(),
                    th,
                    hint,
                    enc,
                    credits_val,
                    daily_val,
                    int(bool(allow_force_refresh)),
                    (note or "").strip()[:120],
                    now,
                    now,
                ),
            )
            mid = cur.lastrowid
            row = conn.execute("SELECT * FROM members WHERE id = ?", (mid,)).fetchone()
        return self._row_to_member(row), plain

    def list_members(self) -> list[MemberRecord]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM members ORDER BY id ASC").fetchall()
        return [self._row_to_member(r) for r in rows]

    def get_member(self, member_id: int) -> Optional[MemberRecord]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
        return self._row_to_member(row) if row else None

    def get_member_by_token(self, token: str) -> Optional[MemberRecord]:
        if not token or not token.strip():
            return None
        th = hash_token(token.strip())
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM members WHERE token_hash = ? AND enabled = 1", (th,)).fetchone()
        return self._row_to_member(row) if row else None

    def update_member(
        self,
        member_id: int,
        *,
        name: str | None = None,
        email: str | None = None,
        enabled: bool | None = None,
        credits_remaining: int | None = None,
        daily_limit: int | None = None,
        allow_force_refresh: bool | None = None,
        note: str | None = None,
    ) -> Optional[MemberRecord]:
        existing = self.get_member(member_id)
        if not existing:
            return None
        new_name = existing.name if name is None else name.strip()
        new_email = existing.email if email is None else email.strip()
        new_enabled = existing.enabled if enabled is None else bool(enabled)
        new_credits = existing.credits_remaining if credits_remaining is None else (-1 if int(credits_remaining) < 0 else int(credits_remaining))
        new_daily = existing.daily_limit if daily_limit is None else max(0, int(daily_limit))
        new_force = existing.allow_force_refresh if allow_force_refresh is None else bool(allow_force_refresh)
        new_note = existing.note if note is None else note.strip()[:120]
        now = time.time()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE members
                SET name = ?, email = ?, enabled = ?,
                    credits_remaining = ?, daily_limit = ?, allow_force_refresh = ?, note = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (new_name, new_email, int(new_enabled), new_credits, new_daily, int(new_force), new_note, now, member_id),
            )
            row = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
        return self._row_to_member(row) if row else None

    def adjust_member_credits(
        self,
        member_id: int,
        *,
        delta: int | None = None,
        set_credits: int | None = None,
    ) -> Optional[MemberRecord]:
        """Atomically top up (`delta`) or explicitly set (`set_credits`, -1 = unlimited) member credits."""
        now = time.time()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
            if not row:
                return None
            cur = int(row["credits_remaining"])
            if set_credits is not None:
                nxt = -1 if int(set_credits) < 0 else int(set_credits)
            elif delta is not None:
                base = 0 if cur < 0 else cur
                nxt = max(0, base + int(delta))
            else:
                nxt = cur
            conn.execute(
                "UPDATE members SET credits_remaining = ?, updated_at = ? WHERE id = ?",
                (nxt, now, member_id),
            )
            updated = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
        return self._row_to_member(updated) if updated else None

    def reset_member_token(self, member_id: int) -> Optional[tuple[MemberRecord, str]]:
        existing = self.get_member(member_id)
        if not existing:
            return None
        plain = generate_member_token()
        th = hash_token(plain)
        hint = make_token_hint(plain)
        enc = encrypt_value(plain, self.secrets_dir)
        now = time.time()
        with self.connect() as conn:
            conn.execute(
                "UPDATE members SET token_hash = ?, token_hint = ?, token_encrypted = ?, updated_at = ? WHERE id = ?",
                (th, hint, enc, now, member_id),
            )
            row = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
        return (self._row_to_member(row), plain) if row else None

    def delete_member(self, member_id: int) -> bool:
        with self.connect() as conn:
            conn.execute("DELETE FROM tasks WHERE member_id = ?", (member_id,))
            cur = conn.execute("DELETE FROM members WHERE id = ?", (member_id,))
            return cur.rowcount > 0

    # ---- Tasks --------------------------------------------------------------

    def _row_to_task(self, row: sqlite3.Row) -> TaskRecord:
        try:
            progress = json.loads(row["progress_json"] or "[]")
        except json.JSONDecodeError:
            progress = []
        keys = set(row.keys())
        return TaskRecord(
            id=str(row["id"]),
            member_id=int(row["member_id"]),
            raw_input=str(row["raw_input"]),
            platform=str(row["platform"] or ""),
            canonical_id=str(row["canonical_id"] or ""),
            part=int(row["part"] or 1),
            canonical_url=str(row["canonical_url"] or ""),
            title=str(row["title"] or ""),
            status=str(row["status"]),
            force_refresh=bool(row["force_refresh"]),
            cache_hit=bool(row["cache_hit"]),
            cache_id=row["cache_id"],
            credit_charged=bool(row["credit_charged"]) if "credit_charged" in keys else False,
            retry_count=int(row["retry_count"] or 0),
            error_message=str(row["error_message"] or ""),
            progress=progress if isinstance(progress, list) else [],
            created_at=float(row["created_at"]),
            started_at=float(row["started_at"] or 0.0),
            finished_at=float(row["finished_at"] or 0.0),
            member_name=str(row["member_name"]) if "member_name" in keys and row["member_name"] else "",
            member_email=str(row["member_email"]) if "member_email" in keys and row["member_email"] else "",
        )

    def create_task(
        self,
        *,
        member_id: int,
        raw_input: str,
        platform: str = "",
        canonical_id: str = "",
        part: int = 1,
        canonical_url: str = "",
        force_refresh: bool = False,
    ) -> TaskRecord:
        tid = uuid.uuid4().hex[:16]
        now = time.time()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks (
                    id, member_id, raw_input, platform, canonical_id, part,
                    canonical_url, status, force_refresh, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)
                """,
                (tid, member_id, raw_input, platform, canonical_id, part, canonical_url, int(force_refresh), now),
            )
            row = conn.execute(
                """
                SELECT t.*, m.name AS member_name, m.email AS member_email
                FROM tasks t JOIN members m ON m.id = t.member_id
                WHERE t.id = ?
                """,
                (tid,),
            ).fetchone()
        return self._row_to_task(row)

    def get_task(self, task_id: str) -> Optional[TaskRecord]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT t.*, m.name AS member_name, m.email AS member_email
                FROM tasks t JOIN members m ON m.id = t.member_id
                WHERE t.id = ?
                """,
                (task_id,),
            ).fetchone()
        return self._row_to_task(row) if row else None

    def list_tasks(self, *, limit: int = 50, member_id: int | None = None) -> list[TaskRecord]:
        with self.connect() as conn:
            if member_id is not None:
                rows = conn.execute(
                    """
                    SELECT t.*, m.name AS member_name, m.email AS member_email
                    FROM tasks t JOIN members m ON m.id = t.member_id
                    WHERE t.member_id = ?
                    ORDER BY t.created_at DESC LIMIT ?
                    """,
                    (member_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT t.*, m.name AS member_name, m.email AS member_email
                    FROM tasks t JOIN members m ON m.id = t.member_id
                    ORDER BY t.created_at DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def count_queued_tasks(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM tasks WHERE status = 'queued'").fetchone()
        return int(row["cnt"]) if row else 0

    @staticmethod
    def _cst_day_start_ts(now: float | None = None) -> float:
        from datetime import datetime, timedelta, timezone

        bjt = timezone(timedelta(hours=8))
        dt = datetime.fromtimestamp(time.time() if now is None else now, tz=bjt)
        start = datetime(dt.year, dt.month, dt.day, tzinfo=bjt)
        return start.timestamp()

    def get_maintenance_mode(self) -> dict[str, Any]:
        raw = self.get_state("maintenance_mode") or {}
        return {
            "enabled": bool(raw.get("enabled", False)),
            "message": str(raw.get("message") or "").strip() or "系统维护中，预计 10 分钟后恢复，请稍后再试",
        }

    def set_maintenance_mode(self, enabled: bool, message: str = "") -> dict[str, Any]:
        msg = (message or "").strip()[:240] or "系统维护中，预计 10 分钟后恢复，请稍后再试"
        payload = {"enabled": bool(enabled), "message": msg}
        self.set_state("maintenance_mode", payload)
        return payload

    def count_active_tasks_for_member(self, member_id: int) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM tasks WHERE member_id = ? AND status NOT IN ('done', 'failed')",
                (member_id,),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def count_today_tasks_for_member(self, member_id: int, *, now: float | None = None) -> int:
        day_start = self._cst_day_start_ts(now)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM tasks WHERE member_id = ? AND created_at >= ? AND status != 'failed'",
                (member_id, day_start),
            ).fetchone()
        return int(row["cnt"]) if row else 0

    def member_today_counts(self, *, now: float | None = None) -> dict[int, int]:
        day_start = self._cst_day_start_ts(now)
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT member_id, COUNT(*) AS cnt
                FROM tasks
                WHERE created_at >= ? AND status != 'failed'
                GROUP BY member_id
                """,
                (day_start,),
            ).fetchall()
        return {int(r["member_id"]): int(r["cnt"]) for r in rows}

    def submit_member_task_checked(
        self,
        *,
        member_id: int,
        raw_input: str,
        platform: str,
        force_refresh: bool = False,
        max_active_tasks_per_member: int = 2,
    ) -> tuple[Optional[TaskRecord], Optional[tuple[int, str]]]:
        """Atomically enforce maintenance mode, queue cap, credits (incl. in-flight), daily limit, and force_refresh."""
        now = time.time()
        day_start = self._cst_day_start_ts(now)
        with self.connect() as conn:
            # 1. Maintenance mode
            m_row = conn.execute("SELECT value_json FROM kv_state WHERE key = 'maintenance_mode'").fetchone()
            if m_row:
                try:
                    m_cfg = json.loads(m_row["value_json"])
                except Exception:
                    m_cfg = {}
                if isinstance(m_cfg, dict) and bool(m_cfg.get("enabled")):
                    msg = str(m_cfg.get("message") or "").strip() or "系统维护中，请稍后再试"
                    return None, (503, msg)

            # 2. Fresh member row
            mem_row = conn.execute("SELECT * FROM members WHERE id = ? AND enabled = 1", (member_id,)).fetchone()
            if not mem_row:
                return None, (401, "成员 Token 无效或已停用，请联系管理员重新配置")

            credits = int(mem_row["credits_remaining"])
            daily_limit = int(mem_row["daily_limit"])
            allow_force = bool(mem_row["allow_force_refresh"])

            # 3. Active in-flight tasks cap
            active_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM tasks WHERE member_id = ? AND status NOT IN ('done', 'failed')",
                (member_id,),
            ).fetchone()
            active_cnt = int(active_row["cnt"]) if active_row else 0
            if max_active_tasks_per_member > 0 and active_cnt >= max_active_tasks_per_member:
                return None, (
                    429,
                    f"你当前已有 {active_cnt} 个视频正在排队或生成中（上限 {max_active_tasks_per_member} 个），请稍等完成后再投递",
                )

            # 4. Credits check (subtracting in-flight tasks prevents concurrent overdraft)
            if credits >= 0 and (credits - active_cnt) <= 0:
                if active_cnt > 0 and credits > 0:
                    return None, (
                        403,
                        f"剩余点数（{credits} 次）已全部被当前处理中的任务占用，请等待结果或联系管理员充值",
                    )
                return None, (
                    403,
                    "可用研报点数已用完，请联系管理员补充点数，或前往开源仓库免费自托管部署",
                )

            # 5. Daily quota check (CST 00:00 reset; failed tasks do not count)
            if daily_limit > 0:
                today_row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM tasks WHERE member_id = ? AND created_at >= ? AND status != 'failed'",
                    (member_id, day_start),
                ).fetchone()
                today_used = int(today_row["cnt"]) if today_row else 0
                if today_used >= daily_limit:
                    return None, (
                        429,
                        f"今日投递已达上限（{daily_limit} 篇/天），明天 0 点自动重置",
                    )

            # 6. Create task inside the same lock
            eff_force = bool(force_refresh and allow_force)
            tid = uuid.uuid4().hex[:16]
            conn.execute(
                """
                INSERT INTO tasks (
                    id, member_id, raw_input, platform, canonical_id, part,
                    canonical_url, status, force_refresh, created_at
                ) VALUES (?, ?, ?, ?, '', 1, '', 'queued', ?, ?)
                """,
                (tid, member_id, raw_input.strip(), platform, int(eff_force), now),
            )
            row = conn.execute(
                """
                SELECT t.*, m.name AS member_name, m.email AS member_email
                FROM tasks t JOIN members m ON m.id = t.member_id
                WHERE t.id = ?
                """,
                (tid,),
            ).fetchone()
        return self._row_to_task(row), None

    def finalize_task_done_and_charge(
        self,
        task_id: str,
        *,
        cache_id: int | None = None,
        progress_detail: str = "",
    ) -> tuple[bool, int]:
        """Atomically mark a task `done` and deduct 1 credit once (idempotent via `credit_charged`).

        Returns `(charged, credits_remaining_after)`. Unlimited members (`-1`) are never decremented.
        """
        now = time.time()
        with self.connect() as conn:
            t_row = conn.execute(
                "SELECT member_id, credit_charged, progress_json FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            if not t_row:
                return False, -1
            mid = int(t_row["member_id"])
            already_charged = bool(t_row["credit_charged"])
            try:
                steps = json.loads(t_row["progress_json"] or "[]")
                if not isinstance(steps, list):
                    steps = []
            except json.JSONDecodeError:
                steps = []
            if progress_detail:
                steps.append({"at": round(now, 3), "stage": "done", "detail": progress_detail})

            m_row = conn.execute("SELECT credits_remaining FROM members WHERE id = ?", (mid,)).fetchone()
            cur_credits = int(m_row["credits_remaining"]) if m_row else -1
            charged = False
            new_credits = cur_credits
            if not already_charged and cur_credits > 0:
                new_credits = cur_credits - 1
                conn.execute(
                    "UPDATE members SET credits_remaining = ?, updated_at = ? WHERE id = ?",
                    (new_credits, now, mid),
                )
                charged = True

            if cache_id is not None:
                conn.execute(
                    """
                    UPDATE tasks
                    SET status = 'done', cache_id = ?, credit_charged = ?,
                        finished_at = ?, progress_json = ?
                    WHERE id = ?
                    """,
                    (int(cache_id), int(already_charged or charged), now, json.dumps(steps, ensure_ascii=False), task_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE tasks
                    SET status = 'done', credit_charged = ?,
                        finished_at = ?, progress_json = ?
                    WHERE id = ?
                    """,
                    (int(already_charged or charged), now, json.dumps(steps, ensure_ascii=False), task_id),
                )
        return charged, new_credits

    def reset_stuck_tasks_on_startup(self) -> int:
        """Re-queue tasks that were mid-flight when the container restarted."""
        in_flight = ("extracting", "transcribing", "summarizing_deep", "summarizing_brief", "rendering", "sending")
        placeholders = ",".join("?" for _ in in_flight)
        with self.connect() as conn:
            cur = conn.execute(
                f"UPDATE tasks SET status = 'queued', error_message = '' WHERE status IN ({placeholders})",
                in_flight,
            )
            return cur.rowcount

    def claim_next_task(self) -> Optional[TaskRecord]:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT t.*, m.name AS member_name, m.email AS member_email
                FROM tasks t JOIN members m ON m.id = t.member_id
                WHERE t.status = 'queued'
                ORDER BY t.created_at ASC LIMIT 1
                """
            ).fetchone()
            if not row:
                return None
            now = time.time()
            conn.execute(
                "UPDATE tasks SET status = 'extracting', started_at = ? WHERE id = ? AND status = 'queued'",
                (now, row["id"]),
            )
            row2 = conn.execute(
                """
                SELECT t.*, m.name AS member_name, m.email AS member_email
                FROM tasks t JOIN members m ON m.id = t.member_id
                WHERE t.id = ?
                """,
                (row["id"],),
            ).fetchone()
        return self._row_to_task(row2) if row2 else None

    def update_task(
        self,
        task_id: str,
        *,
        status: str | None = None,
        platform: str | None = None,
        canonical_id: str | None = None,
        part: int | None = None,
        canonical_url: str | None = None,
        title: str | None = None,
        cache_hit: bool | None = None,
        cache_id: int | None = None,
        retry_count: int | None = None,
        error_message: str | None = None,
        finished_at: float | None = None,
        progress_step: dict[str, Any] | None = None,
    ) -> Optional[TaskRecord]:
        with self.connect() as conn:
            cur_row = conn.execute("SELECT progress_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not cur_row:
                return None
            sets: list[str] = []
            params: list[Any] = []
            if status is not None:
                sets.append("status = ?")
                params.append(status)
            if platform is not None:
                sets.append("platform = ?")
                params.append(platform)
            if canonical_id is not None:
                sets.append("canonical_id = ?")
                params.append(canonical_id)
            if part is not None:
                sets.append("part = ?")
                params.append(int(part))
            if canonical_url is not None:
                sets.append("canonical_url = ?")
                params.append(canonical_url)
            if title is not None:
                sets.append("title = ?")
                params.append(title)
            if cache_hit is not None:
                sets.append("cache_hit = ?")
                params.append(int(cache_hit))
            if cache_id is not None:
                sets.append("cache_id = ?")
                params.append(int(cache_id))
            if retry_count is not None:
                sets.append("retry_count = ?")
                params.append(int(retry_count))
            if error_message is not None:
                sets.append("error_message = ?")
                params.append(error_message)
            if finished_at is not None:
                sets.append("finished_at = ?")
                params.append(float(finished_at))
            if progress_step is not None:
                try:
                    prog = json.loads(cur_row["progress_json"] or "[]")
                except json.JSONDecodeError:
                    prog = []
                prog.append({"at": round(time.time(), 1), **progress_step})
                sets.append("progress_json = ?")
                params.append(json.dumps(prog, ensure_ascii=False))
            if sets:
                params.append(task_id)
                conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", params)
            row = conn.execute(
                """
                SELECT t.*, m.name AS member_name, m.email AS member_email
                FROM tasks t JOIN members m ON m.id = t.member_id
                WHERE t.id = ?
                """,
                (task_id,),
            ).fetchone()
        return self._row_to_task(row) if row else None

    def requeue_task(self, task_id: str, *, force_refresh: bool = False) -> Optional[TaskRecord]:
        with self.connect() as conn:
            row = conn.execute("SELECT id FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if not row:
                return None
            conn.execute(
                """
                UPDATE tasks
                SET status = 'queued', force_refresh = ?, error_message = '',
                    retry_count = 0, finished_at = 0, cache_hit = 0
                WHERE id = ?
                """,
                (int(force_refresh), task_id),
            )
            out = conn.execute(
                """
                SELECT t.*, m.name AS member_name, m.email AS member_email
                FROM tasks t JOIN members m ON m.id = t.member_id
                WHERE t.id = ?
                """,
                (task_id,),
            ).fetchone()
        return self._row_to_task(out) if out else None

    # ---- Content Cache ------------------------------------------------------

    def _row_to_cache(self, row: sqlite3.Row) -> CacheRecord:
        brief_dict = json.loads(row["brief_json"] or "{}")
        keyframes = json.loads(row["keyframes_json"] or "[]")
        meta = json.loads(row["meta_json"] or "{}")
        return CacheRecord(
            id=int(row["id"]),
            cache_key=str(row["cache_key"]),
            platform=str(row["platform"]),
            canonical_id=str(row["canonical_id"]),
            part=int(row["part"] or 1),
            title=str(row["title"] or ""),
            author=str(row["author"] or ""),
            canonical_url=str(row["canonical_url"] or ""),
            brief=BriefSummary.from_dict(brief_dict),
            deep_markdown=str(row["deep_markdown"] or ""),
            html_path=str(row["html_path"] or ""),
            archive_zip_path=str(row["archive_zip_path"] or ""),
            keyframes=keyframes if isinstance(keyframes, list) else [],
            meta=meta if isinstance(meta, dict) else {},
            created_at=float(row["created_at"]),
            expires_at=float(row["expires_at"]),
        )

    def get_valid_cache(self, cache_key: str, *, now: float | None = None) -> Optional[CacheRecord]:
        ts = time.time() if now is None else now
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM content_cache WHERE cache_key = ? AND expires_at > ?",
                (cache_key, ts),
            ).fetchone()
        return self._row_to_cache(row) if row else None

    def get_cache_by_id(self, cache_id: int) -> Optional[CacheRecord]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM content_cache WHERE id = ?", (cache_id,)).fetchone()
        return self._row_to_cache(row) if row else None

    def save_cache(
        self,
        *,
        cache_key: str,
        platform: str,
        canonical_id: str,
        part: int,
        title: str,
        author: str,
        canonical_url: str,
        brief: BriefSummary,
        deep_markdown: str,
        html_path: str,
        archive_zip_path: str,
        keyframes: list[dict[str, Any]],
        meta: dict[str, Any],
        ttl_days: int = 7,
    ) -> CacheRecord:
        now = time.time()
        expires_at = now + max(1, ttl_days) * 86400.0
        brief_json = json.dumps(brief.to_dict(), ensure_ascii=False)
        kf_json = json.dumps(keyframes, ensure_ascii=False)
        meta_json = json.dumps(meta, ensure_ascii=False)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO content_cache (
                    cache_key, platform, canonical_id, part, title, author, canonical_url,
                    brief_json, deep_markdown, html_path, archive_zip_path,
                    keyframes_json, meta_json, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    title = excluded.title,
                    author = excluded.author,
                    canonical_url = excluded.canonical_url,
                    brief_json = excluded.brief_json,
                    deep_markdown = excluded.deep_markdown,
                    html_path = excluded.html_path,
                    archive_zip_path = excluded.archive_zip_path,
                    keyframes_json = excluded.keyframes_json,
                    meta_json = excluded.meta_json,
                    created_at = excluded.created_at,
                    expires_at = excluded.expires_at
                """,
                (
                    cache_key,
                    platform,
                    canonical_id,
                    part,
                    title,
                    author,
                    canonical_url,
                    brief_json,
                    deep_markdown,
                    html_path,
                    archive_zip_path,
                    kf_json,
                    meta_json,
                    now,
                    expires_at,
                ),
            )
            row = conn.execute("SELECT * FROM content_cache WHERE cache_key = ?", (cache_key,)).fetchone()
        return self._row_to_cache(row)

    def list_caches(self, *, limit: int = 50) -> list[CacheRecord]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM content_cache ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_cache(r) for r in rows]

    def list_all_caches(self) -> list[CacheRecord]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM content_cache ORDER BY created_at DESC").fetchall()
        return [self._row_to_cache(r) for r in rows]

    def delete_cache_rows(self, cache_ids: list[int]) -> int:
        clean = [int(cid) for cid in cache_ids if cid]
        if not clean:
            return 0
        placeholders = ",".join("?" for _ in clean)
        with self.connect() as conn:
            conn.execute(f"UPDATE tasks SET cache_id = NULL WHERE cache_id IN ({placeholders})", tuple(clean))
            cur = conn.execute(f"DELETE FROM content_cache WHERE id IN ({placeholders})", tuple(clean))
            return int(cur.rowcount or 0)

    # ---- KV State -----------------------------------------------------------

    def get_state(self, key: str) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM kv_state WHERE key = ?", (key,)).fetchone()
        if not row:
            return None
        try:
            data = json.loads(row["value_json"])
            return data if isinstance(data, dict) else {"value": data}
        except json.JSONDecodeError:
            return None

    def set_state(self, key: str, value: dict[str, Any]) -> None:
        now = time.time()
        raw = json.dumps(value, ensure_ascii=False)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO kv_state (key, value_json, updated_at) VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (key, raw, now),
            )

    # ---- Usage Logs ---------------------------------------------------------

    def record_usage(
        self,
        *,
        task_id: str,
        stage: str,
        provider: str,
        model: str,
        prompt_tokens: int = 0,
        cache_hit_tokens: int = 0,
        completion_tokens: int = 0,
        audio_seconds: float = 0.0,
        duration_ms: int = 0,
        cost_cny: Optional[float] = None,
    ) -> None:
        from .ai.billing import estimate_usage_cost_cny

        now = time.time()
        computed_cost = (
            float(cost_cny)
            if cost_cny is not None
            else estimate_usage_cost_cny(
                stage=stage,
                model=model,
                prompt_tokens=prompt_tokens,
                cache_hit_tokens=cache_hit_tokens,
                completion_tokens=completion_tokens,
                audio_seconds=audio_seconds,
                ts=now,
            )
        )
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO usage_logs (
                    task_id, stage, provider, model, prompt_tokens, cache_hit_tokens,
                    completion_tokens, audio_seconds, duration_ms, cost_cny, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    stage,
                    provider,
                    model,
                    int(prompt_tokens),
                    int(cache_hit_tokens),
                    int(completion_tokens),
                    float(audio_seconds),
                    int(duration_ms),
                    float(computed_cost),
                    now,
                ),
            )

    def _effective_row_cost(self, r: sqlite3.Row) -> float:
        stored = float(r["cost_cny"] or 0.0)
        if stored > 0.0:
            return stored
        from .ai.billing import estimate_usage_cost_cny

        return estimate_usage_cost_cny(
            stage=str(r["stage"] or ""),
            model=str(r["model"] or ""),
            prompt_tokens=int(r["prompt_tokens"] or 0),
            cache_hit_tokens=int(r["cache_hit_tokens"] or 0),
            completion_tokens=int(r["completion_tokens"] or 0),
            audio_seconds=float(r["audio_seconds"] or 0.0),
            ts=float(r["created_at"] or 0.0),
        )

    def task_costs_by_ids(self, task_ids: list[str]) -> dict[str, float]:
        clean = [tid for tid in task_ids if tid]
        if not clean:
            return {}
        placeholders = ",".join("?" for _ in clean)
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT task_id, stage, model, prompt_tokens, cache_hit_tokens,
                       completion_tokens, audio_seconds, cost_cny, created_at
                FROM usage_logs WHERE task_id IN ({placeholders})
                """,
                tuple(clean),
            ).fetchall()
        totals: dict[str, float] = {tid: 0.0 for tid in clean}
        for r in rows:
            tid = str(r["task_id"])
            totals[tid] = totals.get(tid, 0.0) + self._effective_row_cost(r)
        return {k: round(v, 4) for k, v in totals.items()}

    def usage_summary(self, *, days: int = 30) -> dict[str, Any]:
        from .ai.billing import beijing_today_start_ts

        now = time.time()
        since = now - max(1, days) * 86400.0
        today_start = beijing_today_start_ts(now)
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT stage, model, prompt_tokens, cache_hit_tokens, completion_tokens,
                       audio_seconds, duration_ms, cost_cny, created_at
                FROM usage_logs WHERE created_at >= ?
                """,
                (since,),
            ).fetchall()
            task_stats = conn.execute(
                """
                SELECT status, COUNT(*) AS cnt FROM tasks WHERE created_at >= ? GROUP BY status
                """,
                (since,),
            ).fetchall()

        prompt_total = 0
        cache_hit_total = 0
        completion_total = 0
        audio_total = 0.0
        duration_total = 0
        search_calls = 0
        period_cost = 0.0
        today_cost = 0.0
        llm_cost = 0.0
        search_cost = 0.0
        asr_cost = 0.0

        for r in rows:
            st = str(r["stage"] or "").lower()
            pt = int(r["prompt_tokens"] or 0)
            ht = int(r["cache_hit_tokens"] or 0)
            ct = int(r["completion_tokens"] or 0)
            aud = float(r["audio_seconds"] or 0.0)
            dur = int(r["duration_ms"] or 0)
            c = self._effective_row_cost(r)

            prompt_total += pt
            cache_hit_total += ht
            completion_total += ct
            audio_total += aud
            duration_total += dur
            period_cost += c
            if float(r["created_at"] or 0.0) >= today_start:
                today_cost += c

            if st == "asr" or aud > 0:
                asr_cost += c
            elif st.startswith("web_search") or "search" in str(r["model"] or "").lower():
                search_calls += 1
                search_cost += c
            else:
                llm_cost += c

        return {
            "days": days,
            "calls": len(rows),
            "prompt_tokens": prompt_total,
            "cache_hit_tokens": cache_hit_total,
            "completion_tokens": completion_total,
            "audio_seconds": round(audio_total, 1),
            "search_calls": search_calls,
            "duration_ms": duration_total,
            "today_cost_cny": round(today_cost, 4),
            "period_cost_cny": round(period_cost, 4),
            "llm_cost_cny": round(llm_cost, 4),
            "search_cost_cny": round(search_cost, 4),
            "asr_cost_cny": round(asr_cost, 4),
            "tasks_by_status": {str(r["status"]): int(r["cnt"]) for r in task_stats},
        }

    @staticmethod
    def _classify_usage_category(stage: str, model: str, audio_seconds: float) -> str:
        st = (stage or "").lower()
        md = (model or "").lower()
        if st == "asr" or audio_seconds > 0:
            return "asr"
        if st.startswith("web_search") or "search" in md:
            return "search"
        return "llm"

    def member_30d_stats(self, *, days: int = 30) -> dict[int, dict[str, Any]]:
        since = time.time() - max(1, days) * 86400.0
        with self.connect() as conn:
            t_rows = conn.execute(
                """
                SELECT member_id, COUNT(*) AS cnt,
                       SUM(CASE WHEN cache_hit = 1 THEN 1 ELSE 0 END) AS cache_hits
                FROM tasks
                WHERE created_at >= ? AND status = 'done'
                GROUP BY member_id
                """,
                (since,),
            ).fetchall()
            u_rows = conn.execute(
                """
                SELECT t.member_id AS member_id, u.stage, u.model, u.prompt_tokens,
                       u.cache_hit_tokens, u.completion_tokens, u.audio_seconds,
                       u.cost_cny, u.created_at
                FROM usage_logs u
                JOIN tasks t ON t.id = u.task_id
                WHERE u.created_at >= ?
                """,
                (since,),
            ).fetchall()
        out: dict[int, dict[str, Any]] = {}
        for r in t_rows:
            mid = int(r["member_id"])
            out[mid] = {
                "reports_30d": int(r["cnt"] or 0),
                "cache_hits_30d": int(r["cache_hits"] or 0),
                "cost_30d": 0.0,
            }
        for r in u_rows:
            mid = int(r["member_id"])
            bucket = out.setdefault(mid, {"reports_30d": 0, "cache_hits_30d": 0, "cost_30d": 0.0})
            bucket["cost_30d"] += self._effective_row_cost(r)
        for v in out.values():
            v["cost_30d"] = round(float(v["cost_30d"]), 4)
        return out

    def usage_analytics(
        self,
        *,
        days: int = 30,
        member_id: int | None = None,
        category: str = "all",
    ) -> dict[str, Any]:
        from datetime import datetime, timedelta, timezone

        bjt = timezone(timedelta(hours=8))
        days_clamped = max(1, min(365, int(days)))
        cat = (category or "all").strip().lower()
        if cat not in ("all", "llm", "search", "asr"):
            cat = "all"

        now_dt = datetime.now(bjt)
        today_date = now_dt.date()
        start_date = today_date - timedelta(days=days_clamped - 1)
        start_ts = datetime(start_date.year, start_date.month, start_date.day, tzinfo=bjt).timestamp()

        members = self.list_members()
        member_names: dict[str, str] = {str(m.id): m.name for m in members}

        # Pre-seed every day so charts always have continuous axes
        daily_map: dict[str, dict[str, Any]] = {}
        ordered_days: list[str] = []
        for offset in range(days_clamped):
            d = start_date + timedelta(days=offset)
            key = d.strftime("%Y-%m-%d")
            ordered_days.append(key)
            daily_map[key] = {
                "date": key,
                "label": d.strftime("%m-%d"),
                "total_cost": 0.0,
                "by_member": {},
                "by_type": {"llm": 0.0, "search": 0.0, "asr": 0.0},
                "reports": 0,
                "cache_hits": 0,
                "prompt_tokens": 0,
                "cache_hit_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "calls": 0,
            }

        with self.connect() as conn:
            u_rows = conn.execute(
                """
                SELECT u.task_id, u.stage, u.model, u.prompt_tokens, u.cache_hit_tokens,
                       u.completion_tokens, u.audio_seconds, u.duration_ms, u.cost_cny,
                       u.created_at, t.member_id AS member_id, m.name AS member_name
                FROM usage_logs u
                LEFT JOIN tasks t ON t.id = u.task_id
                LEFT JOIN members m ON m.id = t.member_id
                WHERE u.created_at >= ?
                ORDER BY u.created_at ASC
                """,
                (start_ts,),
            ).fetchall()

            all_u_rows = conn.execute(
                """
                SELECT stage, model, prompt_tokens, cache_hit_tokens, completion_tokens,
                       audio_seconds, cost_cny, created_at
                FROM usage_logs
                """
            ).fetchall()

            if member_id is not None:
                t_rows = conn.execute(
                    """
                    SELECT status, cache_hit, created_at, finished_at
                    FROM tasks
                    WHERE created_at >= ? AND member_id = ?
                    """,
                    (start_ts, int(member_id)),
                ).fetchall()
            else:
                t_rows = conn.execute(
                    """
                    SELECT status, cache_hit, created_at, finished_at
                    FROM tasks
                    WHERE created_at >= ?
                    """,
                    (start_ts,),
                ).fetchall()

        lifetime_cost = sum(self._effective_row_cost(r) for r in all_u_rows)

        total_cost = 0.0
        total_prompt = 0
        total_hit = 0
        total_completion = 0
        total_calls = 0
        llm_cost = 0.0
        search_cost = 0.0
        asr_cost = 0.0
        seen_member_keys: list[str] = []

        for r in u_rows:
            r_mid = r["member_id"]
            if member_id is not None and (r_mid is None or int(r_mid) != int(member_id)):
                continue
            r_cat = self._classify_usage_category(
                str(r["stage"] or ""),
                str(r["model"] or ""),
                float(r["audio_seconds"] or 0.0),
            )
            if cat != "all" and r_cat != cat:
                continue

            ts = float(r["created_at"] or 0.0)
            day_key = datetime.fromtimestamp(ts, tz=bjt).strftime("%Y-%m-%d")
            bucket = daily_map.get(day_key)
            if bucket is None:
                continue

            c = self._effective_row_cost(r)
            pt = int(r["prompt_tokens"] or 0)
            ht = int(r["cache_hit_tokens"] or 0)
            ct = int(r["completion_tokens"] or 0)

            m_key = str(int(r_mid)) if r_mid is not None else "system"
            if m_key == "system":
                member_names.setdefault("system", "系统/其他")
            elif r["member_name"]:
                member_names.setdefault(m_key, str(r["member_name"]))
            if m_key not in seen_member_keys:
                seen_member_keys.append(m_key)

            bucket["total_cost"] += c
            bucket["by_member"][m_key] = bucket["by_member"].get(m_key, 0.0) + c
            bucket["by_type"][r_cat] = bucket["by_type"].get(r_cat, 0.0) + c
            bucket["prompt_tokens"] += pt
            bucket["cache_hit_tokens"] += ht
            bucket["completion_tokens"] += ct
            bucket["total_tokens"] += pt + ct
            bucket["calls"] += 1

            total_cost += c
            total_prompt += pt
            total_hit += ht
            total_completion += ct
            total_calls += 1
            if r_cat == "llm":
                llm_cost += c
            elif r_cat == "search":
                search_cost += c
            else:
                asr_cost += c

        total_reports = 0
        total_cache_hits = 0
        for t in t_rows:
            if str(t["status"]) != "done":
                continue
            ts = float(t["finished_at"] or t["created_at"] or 0.0)
            day_key = datetime.fromtimestamp(ts, tz=bjt).strftime("%Y-%m-%d")
            bucket = daily_map.get(day_key)
            if bucket is None:
                continue
            bucket["reports"] += 1
            total_reports += 1
            if bool(t["cache_hit"]):
                bucket["cache_hits"] += 1
                total_cache_hits += 1

        # Round values cleanly
        daily_series: list[dict[str, Any]] = []
        for dk in ordered_days:
            b = daily_map[dk]
            b["total_cost"] = round(b["total_cost"], 4)
            b["by_member"] = {k: round(v, 4) for k, v in b["by_member"].items()}
            b["by_type"] = {k: round(v, 4) for k, v in b["by_type"].items()}
            daily_series.append(b)

        paid_reports = max(0, total_reports - total_cache_hits)
        avg_paid_cost = (total_cost / paid_reports) if paid_reports > 0 else 0.16
        cache_saved_cny = round(total_cache_hits * avg_paid_cost, 4)
        context_cache_saved_cny = round((total_hit / 1_000_000.0) * 0.98, 4)
        hit_rate_pct = round((total_hit / total_prompt) * 100.0, 1) if total_prompt > 0 else 0.0

        # Ordered member legend list (active family members first)
        legend_members: list[dict[str, Any]] = []
        used_keys: set[str] = set()
        for m in members:
            mk = str(m.id)
            used_keys.add(mk)
            legend_members.append({"key": mk, "id": m.id, "name": m.name})
        for mk in seen_member_keys:
            if mk not in used_keys:
                legend_members.append({"key": mk, "id": None, "name": member_names.get(mk, mk)})

        return {
            "days": days_clamped,
            "member_id": member_id,
            "category": cat,
            "lifetime_cost_cny": round(lifetime_cost, 4),
            "summary": {
                "total_cost_cny": round(total_cost, 4),
                "avg_report_cost_cny": round(total_cost / total_reports, 4) if total_reports > 0 else 0.0,
                "total_reports": total_reports,
                "cache_hits": total_cache_hits,
                "cache_saved_cny": cache_saved_cny,
                "context_cache_saved_cny": context_cache_saved_cny,
                "total_saved_cny": round(cache_saved_cny + context_cache_saved_cny, 4),
                "calls": total_calls,
                "prompt_tokens": total_prompt,
                "cache_hit_tokens": total_hit,
                "completion_tokens": total_completion,
                "total_tokens": total_prompt + total_completion,
                "cache_hit_rate_pct": hit_rate_pct,
                "llm_cost_cny": round(llm_cost, 4),
                "search_cost_cny": round(search_cost, 4),
                "asr_cost_cny": round(asr_cost, 4),
            },
            "members": legend_members,
            "daily_series": daily_series,
        }

    def usage_export_rows(
        self,
        *,
        days: int = 30,
        member_id: int | None = None,
        category: str = "all",
    ) -> list[dict[str, Any]]:
        from datetime import datetime, timedelta, timezone

        bjt = timezone(timedelta(hours=8))
        days_clamped = max(1, min(365, int(days)))
        cat = (category or "all").strip().lower()
        if cat not in ("all", "llm", "search", "asr"):
            cat = "all"
        now_dt = datetime.now(bjt)
        start_date = now_dt.date() - timedelta(days=days_clamped - 1)
        start_ts = datetime(start_date.year, start_date.month, start_date.day, tzinfo=bjt).timestamp()

        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT u.created_at, u.task_id, u.stage, u.provider, u.model,
                       u.prompt_tokens, u.cache_hit_tokens, u.completion_tokens,
                       u.audio_seconds, u.duration_ms, u.cost_cny,
                       t.member_id AS member_id, t.title AS task_title, t.canonical_id AS bvid,
                       m.name AS member_name
                FROM usage_logs u
                LEFT JOIN tasks t ON t.id = u.task_id
                LEFT JOIN members m ON m.id = t.member_id
                WHERE u.created_at >= ?
                ORDER BY u.created_at DESC
                """,
                (start_ts,),
            ).fetchall()

        out: list[dict[str, Any]] = []
        for r in rows:
            r_mid = r["member_id"]
            if member_id is not None and (r_mid is None or int(r_mid) != int(member_id)):
                continue
            r_cat = self._classify_usage_category(
                str(r["stage"] or ""),
                str(r["model"] or ""),
                float(r["audio_seconds"] or 0.0),
            )
            if cat != "all" and r_cat != cat:
                continue
            ts = float(r["created_at"] or 0.0)
            out.append(
                {
                    "time_bjt": datetime.fromtimestamp(ts, tz=bjt).strftime("%Y-%m-%d %H:%M:%S"),
                    "member": str(r["member_name"] or "系统"),
                    "task_id": str(r["task_id"] or ""),
                    "bvid": str(r["bvid"] or ""),
                    "title": str(r["task_title"] or ""),
                    "category": r_cat,
                    "stage": str(r["stage"] or ""),
                    "model": str(r["model"] or ""),
                    "prompt_tokens": int(r["prompt_tokens"] or 0),
                    "cache_hit_tokens": int(r["cache_hit_tokens"] or 0),
                    "completion_tokens": int(r["completion_tokens"] or 0),
                    "audio_seconds": round(float(r["audio_seconds"] or 0.0), 1),
                    "duration_ms": int(r["duration_ms"] or 0),
                    "cost_cny": round(self._effective_row_cost(r), 4),
                }
            )
        return out
