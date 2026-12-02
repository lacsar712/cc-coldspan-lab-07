# -*- coding: utf-8 -*-
"""CS-F07-C2 · API 层争用：uvicorn 真起服务，两台席 HTTP 并发复绑同一仪号。

与 test_cs_f07_c.py 的区别：这条走路由与服务栈的真实并发，不是进程内线程。
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from db import connect, ensure_db

BOX = "辽冷匣19-R"
OLD = "LOG-OLD-19R"
NEW = "LOG-NEW-19R"
TS = "2026-12-01T00:00:00Z"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _seed() -> None:
    ensure_db()
    with connect() as conn:
        conn.execute("DELETE FROM logger_bind WHERE box_code=?", (BOX,))
        conn.execute(
            "INSERT INTO logger_bind(box_code, logger_no, status, bound_at, unbound_at, actor, created_at, updated_at)"
            " VALUES (?,?,?,?,NULL,?,?,?)",
            (BOX, OLD, "有效", TS, "fixture", TS, TS),
        )
        conn.commit()


def _post(base: str, cookie: str, path: str, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        base + path,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "Cookie": cookie},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


@pytest.fixture()
def live_server(tmp_path, monkeypatch):
    monkeypatch.setenv("COLDSPAN_DATA", str(tmp_path))
    port = _free_port()
    monkeypatch.setenv("COLDSPAN_PORT", str(port))
    monkeypatch.setenv("PYTHONPATH", str(BACKEND))
    _seed()

    import uvicorn

    os.chdir(BACKEND)
    sys.path.insert(0, str(BACKEND))
    from main import app  # noqa: E402  (env 已在上面就位)

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 20
    base = f"http://127.0.0.1:{port}"
    while time.time() < deadline:
        try:
            urllib.request.urlopen(base + "/login", timeout=1)
            break
        except Exception:
            time.sleep(0.1)
    else:
        pytest.fail("服务未在 20 秒内就绪")
    yield base
    server.should_exit = True
    thread.join(timeout=10)


def test_c2_api_concurrent_same_logger_one_winner(live_server) -> None:
    base = live_server
    req = urllib.request.Request(
        base + "/api/login",
        data=json.dumps({"username": "dispatcher", "password": "coldspan"}).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        cookie = resp.headers.get("Set-Cookie", "").split(";", 1)[0]

    out: list[tuple[int, dict]] = []
    lock = threading.Lock()
    barrier = threading.Barrier(2)

    def worker(desk: str) -> None:
        barrier.wait()
        res = _post(base, cookie, "/api/loggers/rebind", {"box_code": BOX, "logger_no": NEW})
        with lock:
            out.append(res)

    threads = [threading.Thread(target=worker, args=(f"desk-{i}",)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    codes = sorted(c for c, _ in out)
    assert len(out) == 2
    ok = [r for r in out if r[0] in (200, 201)]
    err = [r for r in out if r[0] == 400]
    assert len(ok) == 1 and len(err) == 1, f"双请求结果异常：{out}"

    with connect() as conn:
        active = conn.execute(
            "SELECT logger_no FROM logger_bind WHERE box_code=? AND status='有效'", (BOX,)
        ).fetchall()
        old = conn.execute(
            "SELECT status FROM logger_bind WHERE box_code=? AND logger_no=?", (BOX, OLD)
        ).fetchone()
    assert [r["logger_no"] for r in active] == [NEW]
    assert old is not None and old["status"] == "失效"
