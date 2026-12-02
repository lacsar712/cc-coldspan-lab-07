# -*- coding: utf-8 -*-
"""CS-F07-B · 收口读口：绑箱列表/联检只认被选定的那套有效仪，详情不并列新旧两只。

失败测乙：绑箱列表把旧仪继续显示为有效。
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from db import connect, ensure_db
from services import linkage, logger_svc, release_svc, seal_svc

BOX = "辽冷匣19-B"
OLD = "LOG-OLD-19B"
NEW = "LOG-NEW-19B"
LANE = "L-A2"


def _reset() -> None:
    ensure_db()
    with connect() as conn:
        conn.execute("DELETE FROM logger_bind WHERE box_code=?", (BOX,))
        conn.execute("DELETE FROM intake_lot WHERE box_code=?", (BOX,))
        conn.execute("DELETE FROM release_cert WHERE box_code=?", (BOX,))
        conn.execute("DELETE FROM route_seal WHERE box_code=?", (BOX,))
        conn.execute("DELETE FROM excursion WHERE box_code=?", (BOX,))
        conn.execute("DELETE FROM hold_box WHERE box_code=?", (BOX,))
        conn.execute("DELETE FROM handoff_survey WHERE box_code=?", (BOX,))
        conn.execute("DELETE FROM lane_zone WHERE lane_code=?", (LANE,))
        ts = "2026-12-01T00:00:00Z"
        conn.execute(
            "INSERT INTO lane_zone(lane_code, zone_name, temp_set_c, status, note, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (LANE, "A2冷冻廊", -20.0, "启用", "", ts, ts),
        )
        conn.execute(
            "INSERT INTO intake_lot(lot_no, box_code, lane_code, product_sku, qty, status, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (f"LOT-{BOX}", BOX, LANE, "SKU-VAX-9", 10, "正式收货", "fixture", ts, ts),
        )
        conn.commit()


def _seed_rebind() -> dict:
    """夹具：旧仪先有效，再经复绑写口换新仪。"""
    logger_svc.create_item({"box_code": BOX, "logger_no": OLD, "status": "有效"}, "fixture")
    return logger_svc.rebind(BOX, NEW, "desk-b")


def test_b1_list_reads_only_active_set_after_rebind() -> None:
    _reset()
    _seed_rebind()

    items = [r for r in logger_svc.list_items(500) if r["box_code"] == BOX]
    statuses = {(r["logger_no"], r["status"]) for r in items}
    assert (OLD, "失效") in statuses, "绑箱列表仍把旧仪显示为有效"
    assert (NEW, "有效") in statuses

    active = logger_svc.active_bindings(BOX)
    assert [r["logger_no"] for r in active] == [NEW], "绑箱读集合未只认被选定的一套有效仪"


def test_b2_detail_does_not_put_old_and_new_side_by_side_as_active() -> None:
    _reset()
    outcome = _seed_rebind()

    detail = logger_svc.get_item(outcome["item"]["id"])
    assert detail is not None
    assert detail["logger_no"] == NEW
    assert detail["status"] == "有效"

    old_detail = logger_svc.get_item(outcome["voided"][0]["id"])
    assert old_detail is not None
    assert old_detail["status"] == "失效"
    assert old_detail.get("void_reason")

    # 绑箱详情读口：只列有效集合 + 废止留痕，不再把旧仪当在用
    view = logger_svc.bind_view(BOX)
    assert [r["logger_no"] for r in view["active"]] == [NEW]
    assert [r["logger_no"] for r in view["voided"]] == [OLD]


def test_b3_release_and_seal_read_effective_column_after_rebind() -> None:
    """release_svc / seal_svc 读到的有效列必须是新仪，不是旧的。"""
    _reset()
    _seed_rebind()

    rel = release_svc.cross_check_notes(BOX)
    rel_active = [x["logger_no"] for x in rel["loggers"] if x["status"] == "有效"]
    assert rel_active == [NEW], f"release_svc 仍读到旧有效仪 {rel_active}"

    seal = seal_svc.cross_check_notes(BOX)
    seal_active = [x["logger_no"] for x in seal["loggers"] if x["status"] == "有效"]
    assert seal_active == [NEW], f"seal_svc 仍读到旧有效仪 {seal_active}"


def test_b4_linkage_single_active_logger_after_rebind() -> None:
    _reset()
    _seed_rebind()

    assert linkage.has_active_logger(BOX) is True
    latest = linkage.latest_logger(BOX)
    assert latest is not None
    assert latest["logger_no"] == NEW
    assert latest["status"] == "有效"

    with connect() as conn:
        n = conn.execute(
            "SELECT COUNT(*) AS c FROM logger_bind WHERE box_code=? AND status='有效'",
            (BOX,),
        ).fetchone()["c"]
    assert n == 1, "同一箱有效仪不是唯一一条"


def test_b5_void_reason_readable_from_bind_box_detail() -> None:
    """绑箱详情能读到废止原因（验收：拒因写在绑箱详情）。"""
    _reset()
    outcome = _seed_rebind()
    old_id = outcome["voided"][0]["id"]

    view = logger_svc.bind_view(BOX)
    voided = {r["id"]: r for r in view["voided"]}
    assert old_id in voided
    assert voided[old_id]["void_reason"]
    assert voided[old_id]["unbound_at"]
