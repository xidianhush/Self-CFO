"""S3 演示 CLI：python -m selfcfo.decision --demo
对真实库跑三个示例决策并留痕（NPV / 分期 / 持有成本），输出 JSON 摘要。
"""
from __future__ import annotations

import argparse
import json

from ..db import connect, init_db
from . import decide_holding, decide_npv, installment_analysis


def main() -> None:
    ap = argparse.ArgumentParser(description="Self CFO 决策引擎演示")
    ap.add_argument("--demo", action="store_true", help="运行三个示例决策")
    ap.add_argument("--db", default=None)
    args = ap.parse_args()
    if not args.demo:
        ap.print_help()
        return
    conn = connect(args.db)
    init_db(conn)
    try:
        out = {
            "npv_示例": decide_npv(
                conn, name="示例:培训投入", cashflows=[(0, -5000), (1, 3000), (2, 3000)]),
            "分期_示例": installment_analysis(
                conn, name="示例:手机分期", price=6000, n_periods=12, fee_per_period=30),
            "持有成本_示例": decide_holding(
                conn, name="示例:笔记本", category="laptop", price=8000, hold_months=24),
        }
        slim = {k: {"conclusion": v["conclusion"],
                    "decision_id": v.get("decision_id"),
                    "key_numbers": {kk: v.get(kk) for kk in
                                    ("npv", "irrs", "pv_difference",
                                     "effective_annual_financing_cost") if kk in v},
                    "steps": v.get("steps")} for k, v in out.items()}
        print(json.dumps(slim, ensure_ascii=False, indent=2, default=str))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
