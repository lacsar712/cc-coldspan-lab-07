# -*- coding: utf-8 -*-
"""每个用例一个独立临时库，避免 /data 只读与用例间串库。"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_coldspan_data(tmp_path, monkeypatch):
    monkeypatch.setenv("COLDSPAN_DATA", str(tmp_path))
