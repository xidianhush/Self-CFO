"""只读 SQL 安全闸（Text-to-SQL 的核心防线）。

多层防御（全部通过才执行）：
1. 仅允许单条 SELECT / WITH...SELECT 语句；
2. 去除注释与字符串字面量后扫描危险关键字（INSERT/UPDATE/DELETE/DROP/ATTACH/COPY/
   EXPORT/INSTALL/PRAGMA/CALL 等一律拒绝）；
3. FROM/JOIN 引用的表必须在白名单内（同时天然拒绝 read_csv 等表函数）；
4. 强制行数上限：无 LIMIT 自动追加，超限改写为上限；
5. 执行前先 EXPLAIN 校验，且只在 read_only=True 的 DuckDB 连接上执行（物理兜底）。
"""
from __future__ import annotations

import re
from decimal import Decimal

import pandas as pd

ALLOWED_TABLES = frozenset({
    "transactions", "import_batch", "accounts", "account_snapshots",
    "fixed_assets", "depreciation_schedule", "cpi", "statement_lines",
    "decision_log", "asset_pool", "corr_matrix", "holdings", "asset_returns",
    "stress_scenarios", "behavior_flags", "settings",
})

DEFAULT_MAX_ROWS = 500


class SQLGuardError(ValueError):
    """SQL 未通过安全闸。消息面向用户，不含敏感信息。"""


_FORBIDDEN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|ATTACH|DETACH|COPY|EXPORT|IMPORT|"
    r"INSTALL|LOAD|PRAGMA|CALL|SET|VACUUM|CHECKPOINT|TRUNCATE|GRANT|REVOKE|"
    r"MERGE|EXECUTE|PREPARE|BEGIN|COMMIT|ROLLBACK|USE|SUMMARIZE)\b", re.I)
_COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
_STRING = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"")
_TABLE_REF = re.compile(r"\b(?:FROM|JOIN)\s+([A-Za-z_][A-Za-z0-9_.]*)", re.I)
_CTE_DEF = re.compile(r"\b([A-Za-z_]\w*)\s+AS\s*\(", re.I)
_LIMIT = re.compile(r"\bLIMIT\s+(\d+)", re.I)


def guard_select(sql: str, max_rows: int = DEFAULT_MAX_ROWS) -> str:
    """校验并返回可安全执行的 SQL；不通过抛 SQLGuardError。"""
    if not sql or not sql.strip():
        raise SQLGuardError("SQL 为空")
    # 去注释、去字符串字面量（双引号标识符一并置空，防止藏关键字）
    stripped = _COMMENT.sub(" ", sql)
    stripped = _STRING.sub(" ", stripped)
    # 单语句：去掉末尾分号后不得再出现分号
    body = stripped.strip().rstrip(";").strip()
    if ";" in body:
        raise SQLGuardError("仅允许单条 SQL 语句")
    if not re.match(r"^(SELECT|WITH)\b", body, re.I):
        raise SQLGuardError("仅允许 SELECT 查询（含 WITH...SELECT）")
    m = _FORBIDDEN.search(body)
    if m:
        raise SQLGuardError(f"检测到禁止的关键字: {m.group(1).upper()}（本系统只读）")
    cte_names = {m.lower() for m in _CTE_DEF.findall(body)}   # WITH 定义的临时名
    for ref in _TABLE_REF.findall(body):
        name = ref.strip('"').lower()
        if "." in name or (name not in ALLOWED_TABLES and name not in cte_names):
            raise SQLGuardError(f"表/函数不在白名单: {ref}")
    # 行数上限
    clean = sql.strip().rstrip(";").strip()
    lm = _LIMIT.search(_STRING.sub(" ", clean))
    if lm is None:
        clean = f"{clean} LIMIT {max_rows}"
    elif int(lm.group(1)) > max_rows:
        clean = _LIMIT.sub(f"LIMIT {max_rows}", clean, count=1)
    return clean


def df_to_records(df: pd.DataFrame) -> list[dict]:
    """DataFrame → JSON 可序列化记录（Decimal→float，时间→ISO 字符串，NaN→None）。"""
    out = []
    for rec in df.to_dict(orient="records"):
        row = {}
        for k, v in rec.items():
            if isinstance(v, Decimal):
                row[k] = float(v)
            elif isinstance(v, (pd.Timestamp,)):
                row[k] = v.isoformat()
            elif v is None or (isinstance(v, float) and pd.isna(v)):
                row[k] = None
            else:
                row[k] = v
        out.append(row)
    return out


def run_guarded(sql: str, conn=None, db_path=None,
                max_rows: int = DEFAULT_MAX_ROWS) -> dict:
    """安全闸 → EXPLAIN 校验 → 只读连接执行 → 结构化结果。

    conn 仅供测试注入（调用方保证只读语义）；生产路径自动开 read_only 连接。
    """
    from .db import connect
    safe = guard_select(sql, max_rows)
    own = conn is None
    if own:
        conn = connect(db_path, read_only=True)
    try:
        conn.execute(f"EXPLAIN {safe}")          # 先校验语法/语义，不执行
        df = conn.execute(safe).df()
        return {"sql": safe, "columns": list(df.columns),
                "rows": df_to_records(df), "row_count": len(df)}
    finally:
        if own:
            conn.close()
