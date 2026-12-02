"""S4 演示 CLI：python -m selfcfo.portfolio --demo
对真实库：注入默认资产池（若空）→ MPT 优化 → 历史 VaR → 压力测试 → 再平衡检查。
需先运行 samples/make_portfolio_demo.py 生成演示持仓与收益序列。
"""
from __future__ import annotations

import argparse
import json

from ..db import connect, init_db
from . import check_rebalance, optimize_from_db, run_stress, seed_defaults, var_from_db


def main() -> None:
    ap = argparse.ArgumentParser(description="Self CFO 配置与风险演示")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--db", default=None)
    args = ap.parse_args()
    if not args.demo:
        ap.print_help()
        return
    conn = connect(args.db)
    init_db(conn)
    try:
        seed_defaults(conn)
        opt = optimize_from_db(conn)
        out = {
            "资产池": opt["assets"],
            "最小方差": opt["min_variance"],
            "最大夏普": opt["max_sharpe"],
            "前沿点数": len(opt["frontier"]),
        }
        try:
            v = var_from_db(conn)
            out["VaR"] = {"样本区间": v["sample_range"], "样本数": v["n_obs"],
                          "组合价值": v["portfolio_value"], "结果": v["results"]}
        except ValueError as e:
            out["VaR"] = {"skipped": str(e)}
        out["压力测试"] = run_stress(conn)["scenarios"]
        try:
            rb = check_rebalance(conn)
            out["再平衡"] = {k: rb[k] for k in
                             ("current_weights", "target_source", "max_abs_deviation",
                              "triggered", "suggested_trades", "advice")}
        except ValueError as e:
            out["再平衡"] = {"skipped": str(e)}
        print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
