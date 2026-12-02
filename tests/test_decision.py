"""S3 验证：全部关键数值与手工算例对照（误差<0.01 / 利率<1e-4）。

运行：.venv\\Scripts\\python.exe -m pytest tests/test_decision.py -v
"""
from __future__ import annotations

import pytest

from selfcfo.db import connect, init_db
from selfcfo.decision import (decide_holding, decide_npv, installment_analysis,
                              irr, market_value, npv)


@pytest.fixture()
def conn(tmp_path):
    c = connect(tmp_path / "t.duckdb")
    init_db(c)
    yield c
    c.close()


# ---------- NPV / IRR 手算 ----------

def test_npv_hand_calc():
    # -1000 + 600/1.1 + 600/1.21 = 41.3223 → 41.32
    r = npv([(0, -1000), (1, 600), (2, 600)], 0.10)
    assert r["npv"] == 41.32
    assert r["steps"][1]["discount_factor"] == pytest.approx(0.909091, abs=1e-6)
    assert r["steps"][2]["present_value"] == pytest.approx(495.867769, abs=1e-4)


def test_irr_hand_calc():
    # 600x²+600x-1000=0, x=1/(1+r) → r≈0.130662
    r = irr([(0, -1000), (1, 600), (2, 600)])
    assert len(r["irrs"]) == 1
    assert r["irrs"][0] == pytest.approx(0.130662, abs=1e-4)
    assert not r["multiple_roots"]


def test_irr_multiple_roots():
    # -100 +230/(1+r) -132/(1+r)² 在 r=10% 与 20% 处均为 0
    r = irr([(0, -100), (1, 230), (2, -132)])
    assert r["multiple_roots"]
    assert r["irrs"][0] == pytest.approx(0.10, abs=1e-4)
    assert r["irrs"][1] == pytest.approx(0.20, abs=1e-4)


def test_real_rate_default_discounting():
    # 默认实际利率 = 1.015/1.02-1 ≈ -0.4902%
    # NPV(-1000, +1000@1y) = 1000*(1.02/1.015-1) = 4.9261 → 4.93
    r = decide_npv(name="实际口径", cashflows=[(0, -1000), (1, 1000)], log=False)
    assert r["rate_annual"] == pytest.approx(1.015 / 1.02 - 1, abs=1e-9)
    assert r["npv"] == 4.93
    assert "NPV" in r["conclusion"]


# ---------- 市场残值曲线 ----------

def test_market_curve_hand_calc():
    assert market_value(6000, "phone", 0) == 6000.0
    assert market_value(6000, "phone", 6) == 4800.0    # 1.0→0.60 线性中点 0.80
    assert market_value(6000, "phone", 12) == 3600.0   # 0.60
    assert market_value(6000, "phone", 24) == 2520.0   # 0.42
    assert market_value(6000, "phone", 60) == 900.0    # 0.15
    assert market_value(6000, "phone", 120) == 900.0   # 末锚点托底
    assert market_value(8000, "laptop", 24) == 4000.0  # 0.50


# ---------- 持有成本模型 手算 ----------

def test_holding_cost_hand_calc():
    # laptop 8000, 24月, r=0, g=0, M=0 → R=4000, 折旧4000, 年化2000, c=25%
    base = decide_holding(name="笔记本", category="laptop", price=8000,
                          hold_months=24, rate_annual=0.0, log=False)
    s = base["steps"]
    assert s["resale_value"] == 4000.0
    assert s["depreciation_cost"] == 4000.0
    assert s["opportunity_cost"] == 0.0
    assert s["net_holding_cost"] == 4000.0
    assert s["annualized_net_holding_cost"] == 2000.0
    assert s["annualized_cost_ratio"] == 0.25
    assert base["conclusion"] == "延迟买"          # 25% ∈ (20%,35%] 非刚需
    urgent = decide_holding(name="笔记本", category="laptop", price=8000,
                            hold_months=24, rate_annual=0.0, need_now=True, log=False)
    assert urgent["conclusion"] == "现在买"        # 刚需容忍带
    assert urgent["warnings"]


def test_holding_cost_growth_and_affordability():
    # g=30%: 涨价收益 8000*(1.3²-1)=5520 → 净成本 4000-5520=-1520 → c<0 → 现在买
    g = decide_holding(name="涨价品", category="laptop", price=8000, hold_months=24,
                       rate_annual=0.0, expected_price_growth=0.30, log=False)
    assert g["steps"]["price_growth_benefit"] == 5520.0
    assert g["steps"]["net_holding_cost"] == -1520.0
    assert g["conclusion"] == "现在买"
    assert g["warnings"]  # 乐观假设提示
    # 可用资金不足 → 不建议买（优先级最高）
    poor = decide_holding(name="超预算", category="laptop", price=8000, hold_months=24,
                          rate_annual=0.0, available_cash=3000, log=False)
    assert poor["conclusion"] == "不建议买"


def test_holding_cost_default_real_rate():
    # 默认实际利率 r=1.015/1.02-1：机会成本 8000*r*2=-78.43 → 净3921.57 年化1960.78
    d = decide_holding(name="默认口径", category="laptop", price=8000,
                       hold_months=24, log=False)
    r = 1.015 / 1.02 - 1
    assert d["steps"]["opportunity_cost"] == pytest.approx(8000 * r * 2, abs=0.01)
    assert d["steps"]["annualized_net_holding_cost"] == pytest.approx(1960.78, abs=0.01)
    assert d["steps"]["annualized_cost_ratio"] == pytest.approx(0.245098, abs=1e-5)


# ---------- 分期 vs 全款 ----------

def test_installment_hand_calc():
    # 6000元12期每期手续费30：月供530，名义总6360；r=0时现值差360
    d = installment_analysis(name="手机分期", price=6000, n_periods=12,
                             fee_per_period=30, rate_annual=0.0, log=False)
    assert d["payment_per_period"] == 530.0
    assert d["nominal_total"] == 6360.0
    assert d["pv_difference"] == 360.0
    assert "全款" in d["conclusion"]
    # 真实年化融资成本 ≈ 11.4%（月IRR≈0.905%复利年化）
    assert 0.11 < d["effective_annual_financing_cost"] < 0.12


# ---------- 留痕 / 可复现 / 行为纠偏 ----------

def test_decision_log_deterministic(conn):
    kw = dict(name="确定性", category="phone", price=5000, hold_months=24,
              rate_annual=0.0)
    a = decide_holding(conn=conn, **kw)
    b = decide_holding(conn=conn, **kw)
    assert a == b                                   # 相同输入 → 逐字段相同输出
    assert a["decision_id"] == b["decision_id"]
    n = conn.execute("SELECT COUNT(*) FROM decision_log").fetchone()[0]
    assert n == 1                                   # 幂等留痕
    row = conn.execute("SELECT kind, conclusion, rule_version FROM decision_log").fetchone()
    assert row[0] == "holding_cost" and row[2] == "s3-v1"


def test_anchor_flag(conn):
    kw = dict(name="锚定测试", category="laptop", price=8000, hold_months=24,
              rate_annual=0.0, anchor_price=12000)   # 折扣深度 33% ≥ 30%
    a = decide_holding(conn=conn, **kw)
    assert a["behavior_flag"]["kind"] == "anchoring_discount"
    decide_holding(conn=conn, **kw)
    n = conn.execute("SELECT COUNT(*) FROM behavior_flags "
                     "WHERE kind='anchoring_discount'").fetchone()[0]
    assert n == 1                                   # 不重复报警
