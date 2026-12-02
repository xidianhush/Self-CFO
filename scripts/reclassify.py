"""规则校准后对存量账单重分类（确定性、幂等）。

只重算 category_source 为 platform/rule 的行；llm/manual 人工与模型结论不动。
支付宝新版「交易分类」即入库时的 platform_category（存于 raw_type 列），
旧版与微信无平台分类，传空串。重分类后重生成受影响月份报表。

用法：python scripts/reclassify.py [--db PATH] [--no-regen]
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from selfcfo.db import connect, init_db  # noqa: E402
from selfcfo.ingest.classify import classify_row  # noqa: E402


def reclassify(conn) -> Counter:
    rows = conn.execute(
        "SELECT txn_id, counterparty, goods, note, raw_type, direction, channel, category "
        "FROM transactions WHERE category_source IN ('platform','rule') "
        "AND direction IN ('INCOME','EXPENSE')").fetchall()
    changes: Counter = Counter()
    for txn_id, cp, goods, note, raw_type, direction, channel, old_cat in rows:
        pc = raw_type if channel == "alipay" else ""
        cat, source, _conf = classify_row(cp or "", goods or "", note or "",
                                          raw_type or "", direction, pc)
        if cat != old_cat:
            conn.execute(
                "UPDATE transactions SET category=?, category_source=? WHERE txn_id=?",
                [cat, source, txn_id])
            changes[f"{old_cat} -> {cat}"] += 1
    return changes


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--no-regen", action="store_true")
    args = ap.parse_args()
    conn = connect(args.db)
    init_db(conn)
    changes = reclassify(conn)
    print("重分类变更:", dict(changes) or "无")
    if not args.no_regen:
        months = [r[0] for r in conn.execute(
            "SELECT DISTINCT strftime(trade_time,'%Y-%m') m FROM transactions "
            "WHERE direction IN ('INCOME','EXPENSE') ORDER BY m").fetchall()]
        if months:
            from selfcfo.accounting import generate_range
            generate_range(conn, months[0], months[-1])
            print("已重生成报表月份:", months[0], "..", months[-1])
    conn.close()


if __name__ == "__main__":
    main()