"""DuckDB 连接与初始化。单文件本地库，无需任何服务。

用法：
    python -m selfcfo.db --init          # 建表（幂等）
    python -m selfcfo.db --tables        # 列出所有表
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

import duckdb

from .config import SETTINGS

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

# DuckDB 同一进程内不允许对同一文件混开 read_only 与读写连接
# （"Can't open a connection to same database file with a different configuration"）。
# 看板多线程 rerun 时读写/只读连接可能短暂重叠；本系统所有连接都是短生命周期
# （contextmanager 管理），故冲突是瞬态的：重试等待对方关闭即可。
CONNECT_RETRY_SECONDS = 10.0


def connect(db_path: str | Path | None = None, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """打开本地 DuckDB。查询场景建议 read_only=True（允许多进程并发读）。

    遇到瞬态配置冲突（另一线程/进程短暂持有相反配置的连接）时重试等待，
    超过 CONNECT_RETRY_SECONDS 仍冲突才抛错（提示存在长生命周期连接）。
    """
    path = Path(db_path) if db_path else SETTINGS.db_path
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + CONNECT_RETRY_SECONDS
    while True:
        try:
            return duckdb.connect(str(path), read_only=read_only)
        except duckdb.ConnectionException as e:
            if "different configuration" not in str(e) or time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def init_db(conn: duckdb.DuckDBPyConnection | None = None,
            db_path: str | Path | None = None) -> None:
    """执行 schema.sql（幂等）。传入 conn 时由调用方负责关闭。"""
    own = conn is None
    if own:
        conn = connect(db_path)
    try:
        conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
    finally:
        if own:
            conn.close()


def query_df(sql: str, params: list | None = None,
             conn: duckdb.DuckDBPyConnection | None = None):
    """只读查询 → pandas.DataFrame（自动开只读连接）。"""
    own = conn is None
    if own:
        conn = connect(read_only=True)
    try:
        return conn.execute(sql, params or []).df()
    finally:
        if own:
            conn.close()


def get_setting(conn, key: str, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", [key]).fetchone()
    return row[0] if row else default


def main() -> None:
    ap = argparse.ArgumentParser(description="Self CFO 数据库工具")
    ap.add_argument("--init", action="store_true", help="初始化表结构（幂等）")
    ap.add_argument("--tables", action="store_true", help="列出所有表")
    ap.add_argument("--db", default=None, help="覆盖数据库文件路径")
    args = ap.parse_args()

    if args.init:
        init_db(db_path=args.db)
        print(f"OK: schema initialized at {args.db or SETTINGS.db_path}")
    if args.tables or not (args.init or args.tables):
        conn = connect(args.db)
        try:
            rows = conn.execute("SHOW TABLES").fetchall()
            print("tables:", ", ".join(r[0] for r in rows))
        finally:
            conn.close()


if __name__ == "__main__":
    main()
