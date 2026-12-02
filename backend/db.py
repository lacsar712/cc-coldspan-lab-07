# -*- coding: utf-8 -*-
"""SQLite for 冷链跨段中转台."""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

def data_dir() -> Path:
    """库目录按调用时环境解析，便于测试隔离与容器内改挂载。"""
    return Path(os.environ.get("COLDSPAN_DATA", "/data"))


def db_path() -> Path:
    return data_dir() / "coldspan.sqlite3"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS lane_zone (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lane_code TEXT NOT NULL UNIQUE,
    zone_name TEXT NOT NULL,
    temp_set_c REAL NOT NULL,
    status TEXT NOT NULL DEFAULT '停用',
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS intake_lot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lot_no TEXT NOT NULL UNIQUE,
    box_code TEXT NOT NULL,
    lane_code TEXT NOT NULL,
    product_sku TEXT NOT NULL,
    qty INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT '影收',
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS logger_bind (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    box_code TEXT NOT NULL,
    logger_no TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '有效',
    bound_at TEXT NOT NULL,
    unbound_at TEXT,
    void_reason TEXT,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);


CREATE TABLE IF NOT EXISTS excursion (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    box_code TEXT NOT NULL,
    peak_c REAL NOT NULL,
    threshold_c REAL NOT NULL,
    status TEXT NOT NULL DEFAULT '未关',
    opened_at TEXT NOT NULL,
    closed_at TEXT,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS hold_box (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    box_code TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '扣留中',
    placed_at TEXT NOT NULL,
    released_at TEXT,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS release_cert (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cert_no TEXT NOT NULL UNIQUE,
    box_code TEXT NOT NULL,
    cert_kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '草案',
    issued_at TEXT,
    void_reason TEXT,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS route_seal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seal_no TEXT NOT NULL UNIQUE,
    box_code TEXT NOT NULL,
    route_seg TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT '完好',
    sealed_at TEXT NOT NULL,
    broken_at TEXT,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS handoff_survey (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    survey_no TEXT NOT NULL UNIQUE,
    box_code TEXT NOT NULL,
    kit_light TEXT NOT NULL DEFAULT '未齐',
    status TEXT NOT NULL DEFAULT '待贯验',
    concluded_at TEXT,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_trail (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity TEXT NOT NULL,
    entity_id INTEGER,
    action TEXT NOT NULL,
    detail TEXT NOT NULL,
    actor TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

BUSINESS_TABLES = (
    "lane_zone",
    "intake_lot",
    "logger_bind",
    "excursion",
    "hold_box",
    "release_cert",
    "route_seal",
    "handoff_survey",
)

# 有效绑仪唯一性：偏索引只约束 status='有效' 的行；失效行保留历史、不参与。
# 复绑在同一事务内“废旧+插新”，任何第二套并存都会被数据库拒回。
LOGGER_ACTIVE_INDEXES = """
CREATE UNIQUE INDEX IF NOT EXISTS ux_logger_bind_box_active
    ON logger_bind(box_code) WHERE status = '有效';
CREATE UNIQUE INDEX IF NOT EXISTS ux_logger_bind_logger_active
    ON logger_bind(logger_no) WHERE status = '有效';
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    # 原生连接无 row_factory，按位置取 name
    return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


_ENSURED: set[str] = set()


def ensure_db() -> None:
    path_key = str(db_path())
    if path_key in _ENSURED:
        return
    data_dir().mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path_key, timeout=30) as conn:
        conn.executescript(SCHEMA_SQL)
        # 旧库补列：void_reason 用于废旧键留痕
        if "void_reason" not in _column_names(conn, "logger_bind"):
            conn.execute("ALTER TABLE logger_bind ADD COLUMN void_reason TEXT")
        # 旧库里可能已存在双有效行，先归档再建唯一索引，避免启动即崩
        dup_box = conn.execute(
            "SELECT box_code FROM logger_bind WHERE status='有效'"
            " GROUP BY box_code HAVING COUNT(*) > 1"
        ).fetchall()
        for r in dup_box:
            rows = conn.execute(
                "SELECT id FROM logger_bind WHERE box_code=? AND status='有效' ORDER BY id DESC",
                (r[0],),
            ).fetchall()
            for stale in rows[1:]:
                conn.execute(
                    "UPDATE logger_bind SET status='失效', unbound_at=?,"
                    " void_reason=COALESCE(void_reason, '旧库双有效归档'), updated_at=? WHERE id=?",
                    (now_iso(), now_iso(), stale[0]),
                )
        dup_logger = conn.execute(
            "SELECT logger_no FROM logger_bind WHERE status='有效'"
            " GROUP BY logger_no HAVING COUNT(*) > 1"
        ).fetchall()
        for r in dup_logger:
            rows = conn.execute(
                "SELECT id FROM logger_bind WHERE logger_no=? AND status='有效' ORDER BY id DESC",
                (r[0],),
            ).fetchall()
            for stale in rows[1:]:
                conn.execute(
                    "UPDATE logger_bind SET status='失效', unbound_at=?,"
                    " void_reason=COALESCE(void_reason, '旧库双有效归档'), updated_at=? WHERE id=?",
                    (now_iso(), now_iso(), stale[0]),
                )
        conn.executescript(LOGGER_ACTIVE_INDEXES)
        conn.commit()
    _ENSURED.add(path_key)


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    ensure_db()
    conn = sqlite3.connect(db_path(), timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def audit(entity: str, entity_id: int | None, action: str, detail: str, actor: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_trail(entity, entity_id, action, detail, actor, created_at) VALUES (?,?,?,?,?,?)",
            (entity, entity_id, action, detail, actor, now_iso()),
        )
        conn.commit()


def count_table(table: str) -> int:
    if table not in BUSINESS_TABLES and table != "audit_trail":
        raise ValueError(f"拒绝查询未知表 {table}")
    with connect() as conn:
        return int(conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"])


def recent_audit(limit: int = 30) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_trail ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def table_status_histogram(table: str) -> dict[str, int]:
    if table not in BUSINESS_TABLES:
        raise ValueError(f"拒绝统计未知表 {table}")
    with connect() as conn:
        rows = conn.execute(f"SELECT status, COUNT(*) AS c FROM {table} GROUP BY status").fetchall()
    return {str(r["status"]): int(r["c"]) for r in rows}


def fetch_by_box(table: str, box_code: str, limit: int = 20) -> list[dict[str, Any]]:
    if table not in BUSINESS_TABLES:
        raise ValueError(f"拒绝按箱查询未知表 {table}")
    # lane_zone 无 box_code
    if table == "lane_zone":
        return []
    with connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM {table} WHERE box_code=? ORDER BY id DESC LIMIT ?",
            (box_code, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def health_snapshot() -> dict[str, Any]:
    return {
        "db_path": str(db_path()),
        "counts": {t: count_table(t) for t in BUSINESS_TABLES},
        "audit": count_table("audit_trail"),
        "generated_at": now_iso(),
    }
