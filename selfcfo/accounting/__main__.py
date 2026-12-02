"""核算 CLI：
    python -m selfcfo.accounting --month 2024-03        # 生成单月三表+指标
    python -m selfcfo.accounting --range 2024-01 2024-03
    python -m selfcfo.accounting --latest               # 最新交易月
"""
from __future__ import annotations

import argparse
import json

from ..db import connect, init_db
from .metrics import summary
from .statements import generate_month, generate_range, latest_month


def main() -> None:
    ap = argparse.ArgumentParser(description="Self CFO 三表核算")
    ap.add_argument("--month", help="YYYY-MM")
    ap.add_argument("--range", nargs=2, metavar=("START", "END"))
    ap.add_argument("--latest", action="store_true")
    ap.add_argument("--db", default=None)
    args = ap.parse_args()

    conn = connect(args.db)
    init_db(conn)
    try:
        if args.range:
            months = generate_range(conn, args.range[0], args.range[1])
            out = {m: summary(conn, m) for m in months}
        else:
            month = args.month or (latest_month(conn) if args.latest else None)
            if not month:
                raise SystemExit("请指定 --month / --range / --latest（库内无交易）")
            generate_month(conn, month)
            out = summary(conn, month)
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
