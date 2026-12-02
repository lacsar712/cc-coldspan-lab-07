# -*- coding: utf-8 -*-
"""CS-F07-A · 绑仪席写口：复绑必须废止旧有效绑仪。

夹具刻意让旧仪赖在有效列，先跑红，见红后才允许改 logger_svc。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from db import connect, ensure_db
from services import logger_svc

BOX = "辽冷匣19-A"
OLD = "LOG-OLD-19A"
NEW = "LOG-NEW-19A"
OTHER_BOX = "辽冷匣19-A2"


def _reset() -> None:
    ensure_db()
    with connect() as conn:
        for logger_no in (OLD, NEW):
            conn.execute("DELETE FROM logger_bind WHERE logger_no=?", (logger_no,))
        conn.execute("DELETE FROM logger_bind WHERE box_code IN (?, ?)", (BOX, OTHER_BOX))
        conn.commit()


def _bind_old() -> dict:
    """夹具：旧仪以有效状态挂在辽冷匣19上。"""
    return logger_svc.create_item(
        {"box_code": BOX, "logger_no": OLD, "status": "有效"}, "fixture"
    )


def _active(box: str = BOX) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM logger_bind WHERE box_code=? AND status='有效' ORDER BY id DESC",
            (box,),
        ).fetchall()
    return [dict(r) for r in rows]


def test_a1_bind_write_port_rebind_voids_old() -> None:
    """绑仪席走现有写口提交复绑，旧仪须退出有效列。"""
    _reset()
    old = _bind_old()

    # 现有写口即 POST /api/loggers（create_item，status=有效）；复绑就是再提交一只仪
    logger_svc.create_item(
        {"box_code": BOX, "logger_no": NEW, "status": "有效"}, "desk-a"
    )

    old_after = logger_svc.get_item(old["id"])
    assert old_after is not None
    assert old_after["status"] == "失效", "复绑后旧仪仍挂在有效列"
    assert old_after["unbound_at"], "旧仪未写解绑时刻"

    active = _active()
    assert len(active) == 1, f"复绑后出现双有效：{[r['logger_no'] for r in active]}"
    assert active[0]["logger_no"] == NEW


def test_a2_rebind_port_records_void_reason_and_timestamps() -> None:
    """复绑写口：旧仪详情有废止原因，旧解绑时刻与新绑定时刻对齐。"""
    _reset()
    old = _bind_old()

    result = logger_svc.rebind(BOX, NEW, "desk-a")
    assert result["item"]["status"] == "有效"
    assert result["item"]["logger_no"] == NEW
    assert [x["logger_no"] for x in result["voided"]] == [OLD]

    old_after = logger_svc.get_item(old["id"])
    assert old_after is not None
    assert old_after["status"] == "失效", "旧仪未退出有效"
    assert NEW in (old_after.get("void_reason") or ""), "绑箱详情未写废止原因"
    assert old_after["unbound_at"] == result["item"]["bound_at"], "新旧绑时刻不一致"
    assert old_after["unbound_at"] >= old_after["bound_at"]

    active = _active()
    assert len(active) == 1 and active[0]["logger_no"] == NEW


def test_a3_same_logger_rebind_twice_rejected_no_double_active() -> None:
    """同一仪号重复复绑必须被拒，不得留下双有效。"""
    _reset()
    _bind_old()
    logger_svc.rebind(BOX, NEW, "desk-a")

    with pytest.raises(ValueError) as exc:
        logger_svc.rebind(BOX, NEW, "desk-b")
    assert str(exc.value)

    active = _active()
    assert len(active) == 1 and active[0]["logger_no"] == NEW


def test_a4_same_logger_cannot_be_active_on_two_boxes() -> None:
    """同一仪号不得同时挂在两只箱上。"""
    _reset()
    _bind_old()
    logger_svc.rebind(BOX, NEW, "desk-a")

    with pytest.raises(ValueError):
        logger_svc.rebind(OTHER_BOX, NEW, "desk-b")

    assert _active(OTHER_BOX) == []
    assert [r["logger_no"] for r in _active(BOX)] == [NEW]
