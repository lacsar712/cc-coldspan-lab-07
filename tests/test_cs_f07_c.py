# -*- coding: utf-8 -*-
"""CS-F07-C · 争用与旁证：两台席同时复绑同一仪号，不得双成功；邻页押态不动。

并发脚本另见 scripts/race_cs_07.py。
"""
from __future__ import annotations

import sqlite3
import sys
import threading
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from db import connect, ensure_db, now_iso
from services import (
    excursion_svc,
    hold_svc,
    intake_svc,
    logger_svc,
    release_svc,
    seal_svc,
    survey_svc,
)

BOX = "辽冷匣19-C"
OLD = "LOG-OLD-19C"
NEW = "LOG-NEW-19C"
LANE = "L-A2"
TS = "2026-12-01T00:00:00Z"


def _reset() -> None:
    ensure_db()
    with connect() as conn:
        for table in (
            "logger_bind",
            "intake_lot",
            "release_cert",
            "route_seal",
            "excursion",
            "hold_box",
            "handoff_survey",
        ):
            conn.execute(f"DELETE FROM {table} WHERE box_code=?", (BOX,))
        conn.execute("DELETE FROM lane_zone WHERE lane_code=?", (LANE,))
        conn.execute(
            "INSERT INTO lane_zone(lane_code, zone_name, temp_set_c, status, note, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (LANE, "A2冷冻廊", -20.0, "启用", "", TS, TS),
        )
        conn.execute(
            "INSERT INTO intake_lot(lot_no, box_code, lane_code, product_sku, qty, status, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (f"LOT-{BOX}", BOX, LANE, "SKU-VAX-9", 10, "正式收货", "fixture", TS, TS),
        )
        conn.execute(
            "INSERT INTO excursion(box_code, peak_c, threshold_c, status, opened_at, closed_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (BOX, 12.5, 8.0, "未关", TS, None, "fixture", TS, TS),
        )
        conn.execute(
            "INSERT INTO hold_box(box_code, reason, status, placed_at, released_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (BOX, "到件温区可疑", "扣留中", TS, None, "fixture", TS, TS),
        )
        conn.execute(
            "INSERT INTO release_cert(cert_no, box_code, cert_kind, status, issued_at, void_reason, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (f"RC-{BOX}", BOX, "草案", "草案", None, None, "fixture", TS, TS),
        )
        conn.execute(
            "INSERT INTO handoff_survey(survey_no, box_code, kit_light, status, concluded_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (f"SV-{BOX}", BOX, "未齐", "待贯验", None, "fixture", TS, TS),
        )
        conn.commit()
    logger_svc.create_item({"box_code": BOX, "logger_no": OLD, "status": "有效"}, "fixture")


def _active() -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM logger_bind WHERE box_code=? AND status='有效' ORDER BY id DESC",
            (BOX,),
        ).fetchall()
    return [dict(r) for r in rows]


def test_c1_concurrent_rebind_same_logger_only_one_wins() -> None:
    """两台席同时把同一仪号复绑到同一箱：只允许一套有效，另一条须被拒。"""
    _reset()
    results: list[tuple[str, object]] = []
    barrier = threading.Barrier(2)

    def worker(desk: str) -> None:
        barrier.wait()
        try:
            out = logger_svc.rebind(BOX, NEW, desk)
            results.append(("ok", out))
        except (ValueError, sqlite3.IntegrityError, sqlite3.OperationalError) as exc:
            results.append(("err", exc))

    threads = [threading.Thread(target=worker, args=(f"desk-{i}",)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert len(results) == 2
    ok = [r for r in results if r[0] == "ok"]
    err = [r for r in results if r[0] == "err"]
    assert len(ok) == 1, f"同一仪号被两台席同时复绑都成功：{results}"
    assert len(err) == 1, f"应恰好一条被拒：{results}"

    active = _active()
    assert len(active) == 1 and active[0]["logger_no"] == NEW, "并发后出现双有效"
    with connect() as conn:
        old = conn.execute("SELECT status FROM logger_bind WHERE logger_no=?", (OLD,)).fetchone()
    assert old is not None and old["status"] == "失效", "并发复绑后旧仪未退有效"


def test_c2_failed_rebind_leaves_no_half_state() -> None:
    """复绑被拒时，事务回滚：不得只废了旧仪却没写上新仪。"""
    _reset()
    logger_svc.rebind(BOX, NEW, "desk-1")
    try:
        logger_svc.rebind(BOX, NEW, "desk-2")
    except ValueError:
        pass

    active = [r["logger_no"] for r in _active()]
    assert active == [NEW]
    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) AS c FROM logger_bind WHERE box_code=? AND status='有效'",
            (BOX,),
        ).fetchone()["c"]
    assert n == 1


def test_c3_neighbour_pages_state_unchanged_by_rebind() -> None:
    """复绑只动绑仪：扣留匣押态、超温事件、放行证、交班贯验、到件收货均不变。"""
    _reset()
    before = {
        "holds": hold_svc.cross_check_notes(BOX),
        "excursions": excursion_svc.cross_check_notes(BOX),
        "releases": release_svc.cross_check_notes(BOX),
        "surveys": survey_svc.cross_check_notes(BOX),
        "intake": intake_svc.cross_check_notes(BOX),
    }
    logger_svc.rebind(BOX, NEW, "desk-c")
    after = {
        "holds": hold_svc.cross_check_notes(BOX),
        "excursions": excursion_svc.cross_check_notes(BOX),
        "releases": release_svc.cross_check_notes(BOX),
        "surveys": survey_svc.cross_check_notes(BOX),
        "intake": intake_svc.cross_check_notes(BOX),
    }
    for key in ("holds", "excursions", "releases", "surveys", "intake"):
        b = {k: v for k, v in before[key].items() if k != "loggers"}
        a = {k: v for k, v in after[key].items() if k != "loggers"}
        assert a == b, f"复绑改动了 {key} 的邻表状态"

    assert hold_svc.list_items(500)
    holds = [r for r in hold_svc.list_items(500) if r["box_code"] == BOX]
    assert len(holds) == 1 and holds[0]["status"] == "扣留中"
    exc = [r for r in excursion_svc.list_items(500) if r["box_code"] == BOX]
    assert len(exc) == 1 and exc[0]["status"] == "未关"
    certs = [r for r in release_svc.list_items(500) if r["box_code"] == BOX]
    assert all(c["status"] == "草案" for c in certs), "放行证被复绑改出新证"
    surveys = [r for r in survey_svc.list_items(500) if r["box_code"] == BOX]
    assert all(s["status"] == "待贯验" for s in surveys), "交班贯验被复绑刷绿"


def test_c4_seal_never_bound_by_rebind_no_new_cert() -> None:
    """复绑不施封、不出新证：铅封与放行证行数不变。"""
    _reset()
    with connect() as conn:
        before_seals = conn.execute(
            "SELECT COUNT(*) AS c FROM route_seal WHERE box_code=?", (BOX,)
        ).fetchone()["c"]
        before_certs = conn.execute(
            "SELECT COUNT(*) AS c FROM release_cert WHERE box_code=?", (BOX,)
        ).fetchone()["c"]

    logger_svc.rebind(BOX, NEW, "desk-c")

    with connect() as conn:
        after_seals = conn.execute(
            "SELECT COUNT(*) AS c FROM route_seal WHERE box_code=?", (BOX,)
        ).fetchone()["c"]
        after_certs = conn.execute(
            "SELECT COUNT(*) AS c FROM release_cert WHERE box_code=?", (BOX,)
        ).fetchone()["c"]
    assert after_seals == before_seals == 0, "复绑不得施封"
    assert after_certs == before_certs == 1, "复绑不得出新证"


def test_c5_rebind_audit_trail_records_void() -> None:
    """同事务双写：audit_trail 必须留下旧仪废止与新增绑定的痕迹。"""
    _reset()
    logger_svc.rebind(BOX, NEW, "desk-c")
    with connect() as conn:
        rows = conn.execute(
            "SELECT action, detail FROM audit_trail WHERE entity='logger_bind' ORDER BY id DESC LIMIT 10"
        ).fetchall()
    actions = [r["action"] for r in rows]
    assert "rebind" in actions, f"复绑未写审计：{actions}"
    detail = " ".join(r["detail"] for r in rows)
    assert OLD in detail and NEW in detail, f"审计未同时记录新旧仪：{detail}"
