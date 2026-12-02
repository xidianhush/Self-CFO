"""账单导入命令行：导出文件 → 解析 → 清洗 → 去重 → 入库（一条命令）。

用法：
    python -m selfcfo.ingest.cli 账单1.csv 账单2.xlsx [--no-llm] [--db 路径]

去重三级：
1. 整文件 sha256（同一文件重复导入直接跳过）；
2. 平台+交易单号（跨文件/跨批次行级去重）；
3. 无单号行：时间+金额+对方+备注指纹。
"""
from __future__ import annotations

import argparse
import json
import shutil
import uuid
from pathlib import Path

from ..config import SETTINGS
from ..db import connect, init_db
from . import alipay, wechat
from .classify import llm_refine
from .common import read_rows, sha256_file
from .normalize import normalize

COLUMNS = ["txn_id", "dedup_key", "trade_time", "direction", "flow_activity",
           "gross_amount", "refund_amount", "amount", "category", "category_source",
           "counterparty", "goods", "note", "channel", "payment_method",
           "platform_order_no", "merchant_order_no", "raw_type", "raw_status",
           "filter_reason", "batch_id"]


def detect_platform(path: str | Path) -> str:
    """按文件内容嗅探平台（不依赖文件名）。"""
    rows = read_rows(path)
    head = "|".join("|".join(r) for r in rows[:40])
    if "支付宝" in head or "交易订单号" in head or "交易号" in head:
        return "alipay"
    if "微信" in head or "交易单号" in head:
        return "wechat"
    raise ValueError(f"无法识别账单平台: {path}")


def _existing_keys(conn, keys: list[str]) -> set[str]:
    found: set[str] = set()
    for i in range(0, len(keys), 500):
        chunk = keys[i:i + 500]
        ph = ",".join("?" * len(chunk))
        rows = conn.execute(
            f"SELECT dedup_key FROM transactions WHERE dedup_key IN ({ph})", chunk).fetchall()
        found.update(r[0] for r in rows)
    return found


def import_file(path: str | Path, conn, use_llm: bool = True,
                archive: bool = True) -> dict:
    path = Path(path)
    sha = sha256_file(path)
    dup_batch = conn.execute(
        "SELECT batch_id FROM import_batch WHERE file_sha256 = ?", [sha]).fetchone()
    if dup_batch:
        return {"file": path.name, "status": "skipped_duplicate_file",
                "existing_batch": dup_batch[0]}

    platform = detect_platform(path)
    parser = alipay if platform == "alipay" else wechat
    raw_rows = parser.parse(path)
    rows = normalize(raw_rows)

    # 行级去重：文件内 + 库内
    seen: set[str] = set()
    fresh, dup = [], 0
    existing = _existing_keys(conn, [r["dedup_key"] for r in rows])
    for r in rows:
        if r["dedup_key"] in seen or r["dedup_key"] in existing:
            dup += 1
            continue
        seen.add(r["dedup_key"])
        fresh.append(r)

    batch_id = "b_" + uuid.uuid4().hex[:16]
    for r in fresh:
        r["batch_id"] = batch_id

    if fresh:
        ph = ",".join("?" * len(COLUMNS))
        conn.executemany(
            f"INSERT INTO transactions ({','.join(COLUMNS)}) VALUES ({ph})",
            [[r[c] for c in COLUMNS] for r in fresh])

    # LLM 分类修正（可选增强；离线自动跳过）
    llm_fixed = 0
    counted = [r for r in fresh if r["direction"] in ("INCOME", "EXPENSE")]
    if use_llm and SETTINGS.llm_enabled and counted:
        llm_fixed = llm_refine(counted)
        for r in counted:
            if r["category_source"] == "llm":
                conn.execute(
                    "UPDATE transactions SET category=?, category_source='llm' WHERE txn_id=?",
                    [r["category"], r["txn_id"]])

    filtered = sum(1 for r in fresh if r["direction"] == "FILTERED")
    transferred = sum(1 for r in fresh if r["direction"] == "TRANSFER")
    conn.execute(
        "INSERT INTO import_batch (batch_id,file_name,file_sha256,platform,file_format,"
        "rows_total,rows_inserted,rows_dup,rows_filtered,notes) VALUES (?,?,?,?,?,?,?,?,?,?)",
        [batch_id, path.name, sha, platform, path.suffix.lstrip(".").lower(),
         len(rows), len(fresh), dup, filtered,
         f"internal_transfer={transferred};llm_fixed={llm_fixed}"])

    if archive:
        SETTINGS.raw_archive_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, SETTINGS.raw_archive_dir / f"{sha[:16]}_{path.name}")

    return {"file": path.name, "status": "imported", "batch_id": batch_id,
            "platform": platform, "rows_total": len(rows), "rows_inserted": len(fresh),
            "rows_dup": dup, "rows_filtered": filtered,
            "internal_transfer": transferred, "llm_fixed": llm_fixed}


def import_files(paths: list[str | Path], conn=None, use_llm: bool = True,
                 db_path=None) -> list[dict]:
    own = conn is None
    if own:
        conn = connect(db_path)
        init_db(conn)
    try:
        return [import_file(p, conn, use_llm=use_llm) for p in paths]
    finally:
        if own:
            conn.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Self CFO 账单导入")
    ap.add_argument("files", nargs="+", help="支付宝/微信官方导出账单（csv/xlsx）")
    ap.add_argument("--no-llm", action="store_true", help="禁用 LLM 分类修正（纯规则）")
    ap.add_argument("--db", default=None, help="覆盖数据库路径")
    args = ap.parse_args()
    stats = import_files(args.files, use_llm=not args.no_llm, db_path=args.db)
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
