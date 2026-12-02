"""S1/S6 回归：DuckDB 连接瞬态配置冲突重试。

背景（真实事故）：看板上传导入时报
_duckdb.ConnectionException: Can't open a connection to same database file
with a different configuration than existing connections
——多线程 rerun 下只读连接与读写连接短暂重叠所致。
connect() 现对瞬态冲突重试等待；本测试验证该行为。
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import duckdb

from selfcfo import db
from selfcfo.db import connect, init_db


def test_connect_retries_transient_config_conflict(tmp_path, monkeypatch):
    path = tmp_path / "t.duckdb"
    init_db(db_path=path)
    ro = connect(path, read_only=True)          # 模拟另一线程持有的只读连接
    released = threading.Event()

    def release_later():
        time.sleep(0.3)
        ro.close()
        released.set()

    t = threading.Thread(target=release_later)
    t.start()
    try:
        rw = connect(path)                      # 修复前：立即 ConnectionException
        rw.execute("SELECT 1").fetchone()
        rw.close()
    finally:
        t.join(timeout=5)
        if not released.is_set():
            ro.close()
    assert released.is_set()


def test_connect_persistent_conflict_still_raises(tmp_path, monkeypatch):
    path = tmp_path / "t.duckdb"
    init_db(db_path=path)
    monkeypatch.setattr(db, "CONNECT_RETRY_SECONDS", 0.3)
    ro = connect(path, read_only=True)
    try:
        with pytest.raises(duckdb.ConnectionException, match="different configuration"):
            connect(path)                       # 长生命周期冲突：超时后如实抛错
    finally:
        ro.close()


def test_connect_same_config_multiple_ok(tmp_path):
    path = tmp_path / "t.duckdb"
    init_db(db_path=path)
    a = connect(path)
    b = connect(path)                           # 同配置多连接：DuckDB 允许
    try:
        b.execute("SELECT 1").fetchone()
    finally:
        a.close()
        b.close()
