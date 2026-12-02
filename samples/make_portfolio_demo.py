"""S4 演示数据：注入演示持仓 + 合成日频收益序列（明确标注 synthetic_demo）。

- 持仓：独立组合视图（与 S2 账户快照口径分开，演示用），as_of 2024-03-31，总市值 80000。
- 收益：250 个交易日（截至 2024-03-29），按默认资产池参数 + Cholesky 相关结构生成，
  固定 seed=42 → 完全可复现。合成数据仅用于跑通流程，不代表任何真实市场。
幂等：重复运行结果一致（DELETE+INSERT）。
运行：.venv\\Scripts\\python.exe samples\\make_portfolio_demo.py [--db PATH]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import pandas as pd

from selfcfo.config import SETTINGS
from selfcfo.db import connect, init_db
from selfcfo.portfolio.mpt import DEFAULT_ASSET_POOL, DEFAULT_CORR_PAIRS, seed_defaults

DEMO_HOLDINGS = {"A股": 30000.0, "海外股票": 10000.0, "债券": 20000.0,
                 "黄金": 5000.0, "现金": 15000.0}
AS_OF = "2024-03-31"
N_DAYS = 250


def make_demo(conn) -> dict:
    seed_defaults(conn)
    classes = sorted(DEMO_HOLDINGS)
    # 持仓（确定性 id，幂等）
    for c in classes:
        hid = f"h_demo_{c}"
        conn.execute("DELETE FROM holdings WHERE holding_id=?", [hid])
        conn.execute("INSERT INTO holdings VALUES (?,?,?,?,?,?)",
                     [hid, c, DEMO_HOLDINGS[c], AS_OF, None, "合成演示数据"])
    # 合成收益
    pool = {a["asset_class"]: a for a in DEFAULT_ASSET_POOL}
    mu_d = np.array([pool[c]["exp_return_annual"] / 250 for c in classes])
    sig_d = np.array([pool[c]["vol_annual"] / np.sqrt(250) for c in classes])
    corr = np.array([[1.0 if a == b else
                      DEFAULT_CORR_PAIRS.get((a, b), DEFAULT_CORR_PAIRS.get((b, a), 0.0))
                      for b in classes] for a in classes])
    L = np.linalg.cholesky(corr)
    rng = np.random.default_rng(SETTINGS.random_seed)
    R = mu_d + (rng.standard_normal((N_DAYS, len(classes))) @ L.T) * sig_d
    periods = [d.strftime("%Y-%m-%d")
               for d in pd.bdate_range(end="2024-03-29", periods=N_DAYS)]
    conn.execute("DELETE FROM asset_returns WHERE source='synthetic_demo'")
    for i, p in enumerate(periods):
        for j, c in enumerate(classes):
            conn.execute("INSERT INTO asset_returns VALUES (?,?,?,?)",
                         [p, c, float(R[i, j]), "synthetic_demo"])
    return {"holdings": DEMO_HOLDINGS, "total": sum(DEMO_HOLDINGS.values()),
            "return_periods": [periods[0], periods[-1]], "n_days": N_DAYS,
            "note": "合成演示数据（seed=42），非真实市场数据"}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    args = ap.parse_args()
    conn = connect(args.db)
    init_db(conn)
    try:
        import json
        print(json.dumps(make_demo(conn), ensure_ascii=False, indent=2))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
