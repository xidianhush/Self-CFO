"""S4 验证：两资产解析解对照、VaR/压力/再平衡手算对照、可复现性。

运行：.venv\\Scripts\\python.exe -m pytest tests/test_portfolio.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from samples.make_portfolio_demo import make_demo
from selfcfo.db import connect, init_db
from selfcfo.portfolio import (check_rebalance, historical_var, optimize,
                               run_stress, var_from_db)


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.duckdb")
    init_db(c)
    yield c
    c.close()


# ---------- MPT 两资产解析解 ----------

def test_min_variance_analytic():
    # ρ=0 时解析解 w1=σ2²/(σ1²+σ2²)=0.16/0.20=0.8；σp=√0.032≈0.178885
    out = optimize([0.08, 0.12], [0.2, 0.4], [[1, 0], [0, 1]], rf=0.015)
    w = out["min_variance"]["weights"]
    assert w[0] == pytest.approx(0.8, abs=1e-4)
    assert w[1] == pytest.approx(0.2, abs=1e-4)
    assert out["min_variance"]["vol_annual"] == pytest.approx(0.178885, abs=1e-4)


def test_max_sharpe_analytic():
    # ρ=0 时切点组合 w_i ∝ (μ_i-rf)/σ_i²：1.625 : 0.65625 → 0.712329 : 0.287671
    out = optimize([0.08, 0.12], [0.2, 0.4], [[1, 0], [0, 1]], rf=0.015)
    w = out["max_sharpe"]["weights"]
    assert w[0] == pytest.approx(0.712329, abs=1e-4)
    assert w[1] == pytest.approx(0.287671, abs=1e-4)


def test_frontier_shape_and_constraints():
    from selfcfo.portfolio.mpt import DEFAULT_ASSET_POOL, DEFAULT_CORR_PAIRS
    classes = [a["asset_class"] for a in DEFAULT_ASSET_POOL]
    mu = [a["exp_return_annual"] for a in DEFAULT_ASSET_POOL]
    vol = [a["vol_annual"] for a in DEFAULT_ASSET_POOL]
    corr = [[1.0 if a == b else DEFAULT_CORR_PAIRS.get((a, b), DEFAULT_CORR_PAIRS.get((b, a), 0.0))
             for b in classes] for a in classes]
    out = optimize(mu, vol, corr)
    f = out["frontier"]
    assert len(f) >= 20
    rets = [p["target_return"] for p in f]
    vols = [p["vol_annual"] for p in f]
    assert rets == sorted(rets)                       # 目标收益递增
    assert all(vols[i] <= vols[i + 1] + 1e-5 for i in range(len(vols) - 1))  # 前沿波动不减
    for p in f:
        assert sum(p["weights"]) == pytest.approx(1.0, abs=1e-5)
        assert all(w >= -1e-9 for w in p["weights"])  # 仅做多


def test_optimize_deterministic():
    a = optimize([0.05, 0.08, 0.03], [0.1, 0.2, 0.15],
                 [[1, 0.2, 0], [0.2, 1, 0.1], [0, 0.1, 1]])
    b = optimize([0.05, 0.08, 0.03], [0.1, 0.2, 0.15],
                 [[1, 0.2, 0], [0.2, 1, 0.1], [0, 0.1, 1]])
    assert a == b


# ---------- VaR 手算 ----------

def test_var_hand_calc():
    # n=10 单资产：95%分位 idx=0.45 → -0.10+0.45*0.05=-0.0775；99% idx=0.09 → -0.0955
    R = np.array([-0.10, -0.05, -0.02, 0.0, 0.01, 0.02, 0.03, 0.04, 0.05, 0.10]).reshape(-1, 1)
    out = historical_var(R, [1.0], portfolio_value=10000)
    r95, r99 = out["results"]["95%"], out["results"]["99%"]
    assert r95["var_rate"] == pytest.approx(0.0775, abs=1e-6)
    assert r95["var_amount"] == 775.0
    assert r95["es_rate"] == pytest.approx(0.10, abs=1e-6)   # 尾部仅 -0.10
    assert r99["var_rate"] == pytest.approx(0.0955, abs=1e-6)
    assert r99["var_amount"] == 955.0


def test_var_from_db_demo(conn):
    make_demo(conn)
    out = var_from_db(conn)
    assert out["n_obs"] == 250
    assert out["portfolio_value"] == 80000.0
    assert set(out["results"]) == {"95%", "99%"}
    assert out["results"]["95%"]["var_amount"] > 0
    assert out["results"]["99%"]["var_rate"] >= out["results"]["95%"]["var_rate"]


# ---------- 压力测试 手算 ----------

def test_stress_crash_hand_calc(conn):
    make_demo(conn)
    out = run_stress(conn, month="2024-03", scenarios=["股市暴跌"])["scenarios"]["股市暴跌"]
    # 30000*(-0.4)+10000*(-0.35)+20000*0.02+5000*0.05 = -14850
    assert out["net_worth_impact"] == -14850.0
    assert out["shocked_value"] == 65150.0
    assert out["impact_ratio"] == pytest.approx(-14850 / 80000, abs=1e-6)


def _insert_txn(conn, tid, when, amount):
    conn.execute(
        "INSERT INTO transactions(txn_id,dedup_key,trade_time,direction,gross_amount,"
        "amount,category,category_source,channel) VALUES (?,?,?,?,?,?,?,?,?)",
        [tid, tid, when, "EXPENSE", amount, amount, "餐饮美食", "rule", "alipay"])


def test_stress_income_interrupt_hand_calc(conn):
    for m in ("01", "02", "03"):
        _insert_txn(conn, f"t{m}", f"2024-{m}-15 12:00:00", 3000)
    conn.execute("INSERT INTO accounts VALUES ('cash','现金','cash',NULL,current_timestamp)")
    conn.execute("INSERT INTO accounts VALUES ('bank','银行','bank',NULL,current_timestamp)")
    conn.execute("INSERT INTO account_snapshots(account_id,month,balance) VALUES ('cash','2024-03',1000)")
    conn.execute("INSERT INTO account_snapshots(account_id,month,balance) VALUES ('bank','2024-03',9000)")
    out = run_stress(conn, month="2024-03", scenarios=["收入中断6个月"])["scenarios"]["收入中断6个月"]
    assert out["avg_monthly_expense"] == 3000.0
    assert out["liquid_assets"] == 10000.0
    assert out["runway_months"] == pytest.approx(3.33, abs=0.01)
    assert out["cash_gap"] == 8000.0                  # 6*3000-10000


def test_stress_inflation_hand_calc(conn):
    make_demo(conn)
    out = run_stress(conn, month="2024-03", scenarios=["高通胀"])["scenarios"]["高通胀"]
    # 无 CPI 记录 → 默认 2%；冲击后 7%；名义固定=现金15000+债券20000=35000
    assert out["cpi_base"] == 0.02
    assert out["cpi_shocked"] == 0.07
    assert out["nominal_fixed_assets"] == 35000.0
    expect = 35000 * (1 / 1.02 - 1 / 1.07)
    assert out["purchasing_power_loss"] == pytest.approx(expect, abs=0.01)
    assert out["real_rate_shocked"] == pytest.approx(1.015 / 1.07 - 1, abs=1e-6)


# ---------- 再平衡 ----------

def test_rebalance_trigger_and_drift_flag(conn):
    make_demo(conn)
    target = {"A股": 0.2, "海外股票": 0.1, "债券": 0.4, "黄金": 0.1, "现金": 0.2}
    out = check_rebalance(conn, target_weights=target)
    assert out["triggered"]
    assert out["max_abs_deviation"] == pytest.approx(0.175, abs=1e-6)  # A股 0.375→0.2
    buys = sum(t["amount"] for t in out["suggested_trades"] if t["action"] == "买入")
    sells = sum(t["amount"] for t in out["suggested_trades"] if t["action"] == "卖出")
    assert buys == pytest.approx(sells, abs=0.05)     # 买卖金额守恒
    assert buys == pytest.approx(16000.0, abs=0.05)
    assert out["behavior_flag"] is not None           # 0.175 ≥ 2×0.05 → 纪律偏离提示
    again = check_rebalance(conn, target_weights=target)
    assert again["behavior_flag"] is None             # 幂等不重复报警


def test_rebalance_default_target(conn):
    make_demo(conn)
    out = check_rebalance(conn)
    assert "最大夏普" in out["target_source"]
    assert sum(out["target_weights"].values()) == pytest.approx(1.0, abs=1e-5)
