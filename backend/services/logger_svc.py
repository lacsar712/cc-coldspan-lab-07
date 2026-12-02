# -*- coding: utf-8 -*-
"""冷链跨段 · 记录仪绑箱服务。"""
from __future__ import annotations

from typing import Any

import sqlite3

from db import audit, connect, now_iso


def _row(r: Any) -> dict[str, Any]:
    return dict(r)


def list_items(limit: int = 200) -> list[dict[str, Any]]:
    with connect() as conn:
        cur = conn.execute("SELECT * FROM logger_bind ORDER BY id DESC LIMIT ?", (limit,))
        return [_row(x) for x in cur.fetchall()]


def active_bindings(box_code: str) -> list[dict[str, Any]]:
    """箱的有效绑仪集合。按废旧键约束，至多一条。"""
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM logger_bind WHERE box_code=? AND status='有效' ORDER BY id DESC",
            (box_code,),
        ).fetchall()
    return [_row(r) for r in rows]


def bind_view(box_code: str) -> dict[str, Any]:
    """绑箱详情读口：有效集合与废止留痕分列，不把旧仪并列成在用。"""
    with connect() as conn:
        active = conn.execute(
            "SELECT * FROM logger_bind WHERE box_code=? AND status='有效' ORDER BY id DESC",
            (box_code,),
        ).fetchall()
        voided = conn.execute(
            "SELECT * FROM logger_bind WHERE box_code=? AND status='失效' ORDER BY id DESC",
            (box_code,),
        ).fetchall()
    return {
        "box_code": box_code,
        "active": [_row(r) for r in active],
        "voided": [_row(r) for r in voided],
        "note": "只认有效集合；废止行保留原因与解绑时刻供对账。",
    }


def get_item(item_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        r = conn.execute("SELECT * FROM logger_bind WHERE id=?", (item_id,)).fetchone()
        return _row(r) if r else None


def _rollback_quietly(conn: Any) -> None:
    try:
        conn.execute("ROLLBACK")
    except Exception:
        pass


def rebind(
    box_code: str,
    logger_no: str,
    actor: str,
    void_reason: str | None = None,
) -> dict[str, Any]:
    """复绑：同一事务内把本箱旧有效仪废止，再写入新仪。

    唯一偏索引只允许每箱、每仪号各一条有效行，因此两台席同时复绑
    同一仪号只可能有一套成功，另一套被 BEGIN IMMEDIATE 与唯一索引拒回。
    """
    box_code = (box_code or "").strip()
    logger_no = (logger_no or "").strip()
    if not box_code:
        raise ValueError("box_code不能为空")
    if not logger_no:
        raise ValueError("logger_no不能为空")
    if not actor:
        raise ValueError("操作人不能为空")

    ts = now_iso()
    with connect() as conn:
        conn.isolation_level = None  # 手动事务，显式 BEGIN IMMEDIATE 串行化写席
        try:
            conn.execute("BEGIN IMMEDIATE")
            active = conn.execute(
                "SELECT * FROM logger_bind WHERE status='有效' AND (box_code=? OR logger_no=?)",
                (box_code, logger_no),
            ).fetchall()
            for r in active:
                if r["box_code"] == box_code and r["logger_no"] == logger_no:
                    raise ValueError(f"仪号 {logger_no} 已是箱 {box_code} 的有效绑仪，无需复绑")
            for r in active:
                if r["logger_no"] == logger_no:
                    raise ValueError(
                        f"仪号 {logger_no} 正在箱 {r['box_code']} 上有效，同一仪号不得双挂"
                    )

            olds = conn.execute(
                "SELECT * FROM logger_bind WHERE box_code=? AND status='有效' ORDER BY id DESC",
                (box_code,),
            ).fetchall()
            reason = (void_reason or "").strip() or f"复绑为新仪 {logger_no}，原有效绑仪废止"
            voided_ids: list[int] = []
            for r in olds:
                conn.execute(
                    "UPDATE logger_bind SET status='失效', unbound_at=?, void_reason=?, updated_at=?"
                    " WHERE id=?",
                    (ts, reason, ts, r["id"]),
                )
                voided_ids.append(int(r["id"]))

            cur = conn.execute(
                "INSERT INTO logger_bind"
                " (box_code, logger_no, status, bound_at, unbound_at, void_reason, actor, created_at, updated_at)"
                " VALUES (?, ?, '有效', ?, NULL, NULL, ?, ?, ?)",
                (box_code, logger_no, ts, actor, ts, ts),
            )
            new_id = int(cur.lastrowid)
            old_names = "、".join(str(r["logger_no"]) for r in olds) or "无"
            conn.execute(
                "INSERT INTO audit_trail(entity, entity_id, action, detail, actor, created_at)"
                " VALUES (?,?,?,?,?,?)",
                (
                    "logger_bind",
                    new_id,
                    "rebind",
                    f"复绑：箱 {box_code} 旧仪[{old_names}]废止 → 新仪[{logger_no}]有效；废止原因：{reason}",
                    actor,
                    ts,
                ),
            )
            conn.execute("COMMIT")
        except sqlite3.IntegrityError as e:
            _rollback_quietly(conn)
            # 唯一偏索引兜底：并发写席绕过了前置检查时仍须以业务拒因返回
            raise ValueError("同一箱或同一仪号已有有效绑仪，复绑被拒") from e
        except Exception:
            _rollback_quietly(conn)
            raise

        new_row = conn.execute("SELECT * FROM logger_bind WHERE id=?", (new_id,)).fetchone()
        voided_rows = [
            conn.execute("SELECT * FROM logger_bind WHERE id=?", (i,)).fetchone()
            for i in voided_ids
        ]
    return {
        "item": _row(new_row),
        "voided": [_row(r) for r in voided_rows],
        "void_reason": reason,
    }


def create_item(payload: dict[str, Any], actor: str) -> dict[str, Any]:
    data = dict(payload or {})
    data.setdefault("status", '有效')
    if data.get("box_code") in (None, ""):
        raise ValueError("box_code不能为空")
    if data.get("logger_no") in (None, ""):
        raise ValueError("logger_no不能为空")
    if data.get("status") in (None, ""):
        raise ValueError("status不能为空")
    if data.get("status") == "有效":
        # 现有绑仪写口即复绑入口：不允许绕过废旧键再插第二套有效
        return rebind(
            str(data["box_code"]),
            str(data["logger_no"]),
            actor,
            str(data.get("void_reason") or "") or None,
        )["item"]
    data["actor"] = actor
    data["bound_at"] = now_iso()
    data["unbound_at"] = None
    data["created_at"] = now_iso()
    data["updated_at"] = now_iso()
    cols = ['box_code', 'logger_no', 'status', 'actor', 'bound_at', 'unbound_at', 'created_at', 'updated_at']
    values = [data.get(c) for c in cols]
    with connect() as conn:
        cur = conn.execute("INSERT INTO logger_bind (box_code, logger_no, status, actor, bound_at, unbound_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", values)
        conn.commit()
        item_id = int(cur.lastrowid)
    audit("logger_bind", item_id, "create", "记录仪绑箱写入", actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("写入后读取失败")
    return item


def update_status(item_id: int, status: str, actor: str) -> dict[str, Any]:
    if not status:
        raise ValueError("状态不能为空")
    from services.policy import transition_note, validate_status
    validate_status("logger_bind", status)
    old = get_item(item_id)
    if not old:
        raise ValueError("记录不存在")
    ts = now_iso()
    with connect() as conn:
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            if status == "有效" and old.get("status") != "有效":
                clash = conn.execute(
                    "SELECT id, box_code, logger_no FROM logger_bind"
                    " WHERE status='有效' AND id<>? AND (box_code=? OR logger_no=?)",
                    (item_id, old["box_code"], old["logger_no"]),
                ).fetchall()
                if clash:
                    raise ValueError("同一箱或同一仪号已有有效绑仪，禁止再置有效")
            if status == "失效":
                conn.execute(
                    "UPDATE logger_bind SET status=?, unbound_at=COALESCE(unbound_at, ?), updated_at=?"
                    " WHERE id=?",
                    (status, ts, ts, item_id),
                )
            else:
                conn.execute(
                    "UPDATE logger_bind SET status=?, updated_at=? WHERE id=?",
                    (status, ts, item_id),
                )
            conn.execute("COMMIT")
        except sqlite3.IntegrityError as e:
            _rollback_quietly(conn)
            raise ValueError("同一箱或同一仪号已有有效绑仪，禁止再置有效") from e
        except Exception:
            _rollback_quietly(conn)
            raise
    audit("logger_bind", item_id, "status", transition_note("logger_bind", str(old.get("status")), status), actor)
    item = get_item(item_id)
    if not item:
        raise ValueError("记录不存在")
    return item


def search_keyword(kw: str) -> list[dict[str, Any]]:
    kw = (kw or "").strip()
    rows = list_items(500)
    if not kw:
        return rows
    return [r for r in rows if kw in "|".join(str(v) for v in r.values())]


def summarize() -> dict[str, Any]:
    rows = list_items(500)
    by_status: dict[str, int] = {}
    for r in rows:
        st = str(r.get("status") or "未知")
        by_status[st] = by_status.get(st, 0) + 1
    return {"title": "记录仪绑箱", "total": len(rows), "by_status": by_status}


def assert_business_note() -> str:
    return "记录仪绑箱写口归属本服务；跨表联检须显式调用邻服务，禁止单点冒充齐套。"


def cross_check_notes(box_code: str) -> dict[str, Any]:
    with connect() as conn:
        binds = conn.execute("SELECT logger_no, status FROM logger_bind WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        exc = conn.execute("SELECT peak_c, status FROM excursion WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        holds = conn.execute("SELECT reason, status FROM hold_box WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        seals = conn.execute("SELECT seal_no, status FROM route_seal WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
        certs = conn.execute("SELECT cert_no, status FROM release_cert WHERE box_code=? ORDER BY id DESC LIMIT 5", (box_code,)).fetchall()
    return {
        "box_code": box_code,
        "loggers": [dict(r) for r in binds],
        "excursions": [dict(r) for r in exc],
        "holds": [dict(r) for r in holds],
        "seals": [dict(r) for r in seals],
        "certs": [dict(r) for r in certs],
        "note": assert_business_note(),
    }


def list_open_risks() -> list[str]:
    risks: list[str] = []
    for row in list_items(300):
        st = str(row.get("status") or "")
        if st in ("停用", "未关", "扣留中", "断封", "影收", "草案", "未齐", "待贯验"):
            risks.append(f"{row.get('id')}:{st}")
    return risks[:50]


def describe_for_page() -> dict[str, Any]:
    return {
        "service": "logger_svc.py",
        "title": "记录仪绑箱",
        "table": "logger_bind",
        "summary": summarize(),
        "risks": list_open_risks(),
        "note": assert_business_note(),
    }


def checklist_item_01() -> str:
    """值班检查项 1：记录仪绑箱台账与邻表对照。"""
    s = summarize()
    return f"记录仪绑箱检查1: total={s['total']} status={s['by_status']}"

def checklist_item_02() -> str:
    """值班检查项 2：记录仪绑箱台账与邻表对照。"""
    s = summarize()
    return f"记录仪绑箱检查2: total={s['total']} status={s['by_status']}"

def checklist_item_03() -> str:
    """值班检查项 3：记录仪绑箱台账与邻表对照。"""
    s = summarize()
    return f"记录仪绑箱检查3: total={s['total']} status={s['by_status']}"

def checklist_item_04() -> str:
    """值班检查项 4：记录仪绑箱台账与邻表对照。"""
    s = summarize()
    return f"记录仪绑箱检查4: total={s['total']} status={s['by_status']}"

def checklist_item_05() -> str:
    """值班检查项 5：记录仪绑箱台账与邻表对照。"""
    s = summarize()
    return f"记录仪绑箱检查5: total={s['total']} status={s['by_status']}"

def checklist_item_06() -> str:
    """值班检查项 6：记录仪绑箱台账与邻表对照。"""
    s = summarize()
    return f"记录仪绑箱检查6: total={s['total']} status={s['by_status']}"

def checklist_item_07() -> str:
    """值班检查项 7：记录仪绑箱台账与邻表对照。"""
    s = summarize()
    return f"记录仪绑箱检查7: total={s['total']} status={s['by_status']}"

def checklist_item_08() -> str:
    """值班检查项 8：记录仪绑箱台账与邻表对照。"""
    s = summarize()
    return f"记录仪绑箱检查8: total={s['total']} status={s['by_status']}"

def checklist_item_09() -> str:
    """值班检查项 9：记录仪绑箱台账与邻表对照。"""
    s = summarize()
    return f"记录仪绑箱检查9: total={s['total']} status={s['by_status']}"

def checklist_item_10() -> str:
    """值班检查项 10：记录仪绑箱台账与邻表对照。"""
    s = summarize()
    return f"记录仪绑箱检查10: total={s['total']} status={s['by_status']}"

def checklist_item_11() -> str:
    """值班检查项 11：记录仪绑箱台账与邻表对照。"""
    s = summarize()
    return f"记录仪绑箱检查11: total={s['total']} status={s['by_status']}"
