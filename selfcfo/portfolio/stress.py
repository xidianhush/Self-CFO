"""S4 · 压力测试：股市暴跌 / 收入中断6个月 / 高通胀。

冲击参数为预设保守情景假设（可在 stress_scenarios 表覆盖），
测算对组合市值、净资产与现金流的冲击；只提示，不构成交易指令。
"""
from __future__ import annotations

import json

from ..accounting.inflation import get_cpi, real_rate
from ..config import SETTINGS

PRESET_SCENARIOS = {
    "股市暴跌": {
        "shocks": {"A股": -0.40, "海外股票": -0.35, "债券": 0.02, "黄金": 0.05, "现金": 0.0},
        "description": "权益类深度回撤、债券避险小涨、黄金小涨（历史极端情景的保守近似）",
    },
    "收入中断6个月": {
        "shocks": {"income_multiplier": 0.0, "months": 6},
        "description": "收入归零6个月，支出按近3个月均值延续，测算流动性跑道与缺口",
    },
    "高通胀": {
        "shocks": {"cpi_shock_pp": 0.05, "horizon_years": 1},
        "description": "CPI 在现有水平上再升5个百分点并持续1年，现金/债券类名义固定资产购买力受损",
    },
}


def seed_scenarios(conn) -> None:
    for name, s in PRESET_SCENARIOS.items():
        conn.execute("INSERT OR REPLACE INTO stress_scenarios VALUES (?,?,?,?)",
                     [f"sc_{name}", name, json.dumps(s["shocks"], ensure_ascii=False),
                      s["description"]])


def _latest_month(conn) -> str | None:
    row = conn.execute("SELECT MAX(month) FROM account_snapshots").fetchone()
    if row and row[0]:
        return row[0]
    row = conn.execute("SELECT strftime(MAX(trade_time),'%Y-%m') FROM transactions").fetchone()
    return row[0] if row else None


def _latest_holdings(conn):
    rows = conn.execute(
        "SELECT asset_class, SUM(market_value) FROM holdings "
        "WHERE as_of_date=(SELECT MAX(as_of_date) FROM holdings) "
        "GROUP BY asset_class ORDER BY asset_class").fetchall()
    return {r[0]: float(r[1]) for r in rows}


def run_stress(conn, month: str | None = None, scenarios=None) -> dict:
    month = month or _latest_month(conn)
    if month is None:
        raise ValueError("无快照/交易数据，无法确定压力测试基准月")
    seed_scenarios(conn)
    names = list(scenarios) if scenarios else list(PRESET_SCENARIOS)
    holdings = _latest_holdings(conn)
    total = sum(holdings.values())
    results = {}

    for name in names:
        row = conn.execute("SELECT shocks_json, description FROM stress_scenarios "
                           "WHERE name=?", [name]).fetchone()
        shocks = json.loads(row[0]) if row else PRESET_SCENARIOS[name]["shocks"]
        desc = row[1] if row else PRESET_SCENARIOS[name]["description"]
        assumptions = [f"情景：{desc}", "冲击参数为预设假设，非预测；负债假定不变"]

        if name == "股市暴跌":
            if not holdings:
                results[name] = {"skipped": "holdings 为空，无组合可冲击"}
                continue
            detail = {c: {"value": v, "shock": shocks.get(c, 0.0),
                          "shocked_value": round(v * (1 + shocks.get(c, 0.0)), 2)}
                      for c, v in holdings.items()}
            shocked = sum(d["shocked_value"] for d in detail.values())
            delta = round(shocked - total, 2)
            results[name] = {
                "portfolio_value": round(total, 2), "shocked_value": round(shocked, 2),
                "net_worth_impact": delta,
                "impact_ratio": round(delta / total, 6) if total else 0.0,
                "detail": detail,
                "formula": "冲击后市值=Σ v_i·(1+shock_i)；净资产冲击=冲击后市值-原市值（负债不变）",
                "assumptions": assumptions + ["未列入冲击表的大类资产按 0 冲击处理"],
                "advice": "若冲击后应急资金仍不足3个月支出，建议优先补充流动性缓冲（仅提示）",
            }

        elif name == "收入中断6个月":
            n_months = int(shocks.get("months", 6))
            exp_rows = conn.execute(
                "SELECT strftime(trade_time,'%Y-%m') m, SUM(amount) FROM transactions "
                "WHERE direction='EXPENSE' GROUP BY m ORDER BY m DESC LIMIT 3").fetchall()
            if not exp_rows:
                results[name] = {"skipped": "无支出记录，无法估算月度支出"}
                continue
            avg_exp = float(sum(float(r[1]) for r in exp_rows) / len(exp_rows))
            liquid = float(conn.execute(
                "SELECT COALESCE(SUM(s.balance),0) FROM account_snapshots s "
                "JOIN accounts a ON a.account_id=s.account_id "
                "WHERE s.month=? AND a.kind IN ('cash','bank')", [month]).fetchone()[0])
            runway = liquid / avg_exp if avg_exp > 0 else float("inf")
            gap = max(0.0, n_months * avg_exp - liquid)
            results[name] = {
                "avg_monthly_expense": round(avg_exp, 2),
                "liquid_assets": round(liquid, 2),
                "runway_months": round(runway, 2),
                "months_tested": n_months,
                "cash_gap": round(gap, 2),
                "formula": "跑道=流动性资产/近3月平均支出；缺口=max(0, n×月支出-流动性资产)",
                "assumptions": assumptions + [
                    f"支出按最近{len(exp_rows)}个有交易月份均值（不足3月按实际月数）",
                    "流动性口径=cash/bank 账户快照；投资资产变现未计入（保守）",
                    "未计中断期间的额外求职/应急开支"],
                "advice": ("流动性可覆盖中断期，保持应急金纪律即可（仅提示）" if gap == 0 else
                           f"存在 {gap:.2f} 元缺口，建议评估补充应急金或压缩弹性支出（仅提示）"),
            }

        elif name == "高通胀":
            pi_old, pi_src = get_cpi(conn, month)
            dpi = float(shocks.get("cpi_shock_pp", 0.05))
            horizon = float(shocks.get("horizon_years", 1))
            pi_new = pi_old + dpi
            nominal_fixed = sum(v for c, v in holdings.items() if c in ("现金", "债券"))
            if nominal_fixed == 0:
                snap = float(conn.execute(
                    "SELECT COALESCE(SUM(s.balance),0) FROM account_snapshots s "
                    "JOIN accounts a ON a.account_id=s.account_id "
                    "WHERE s.month=? AND a.kind IN ('cash','bank')", [month]).fetchone()[0])
                nominal_fixed = snap
                assumptions.append("holdings 无现金/债券类，改用 cash/bank 快照作为名义固定资产")
            erosion = nominal_fixed * ((1 + pi_old) ** -horizon - (1 + pi_new) ** -horizon)
            i_nom = SETTINGS.nominal_risk_free_annual
            results[name] = {
                "cpi_base": pi_old, "cpi_shocked": round(pi_new, 6),
                "nominal_fixed_assets": round(nominal_fixed, 2),
                "purchasing_power_loss": round(erosion, 2),
                "real_rate_base": round(real_rate(i_nom, pi_old), 6),
                "real_rate_shocked": round(real_rate(i_nom, pi_new), 6),
                "formula": "购买力损失=V·[(1+π_old)^-h-(1+π_new)^-h]；实际利率=(1+i)/(1+π)-1",
                "assumptions": assumptions + [
                    f"基准CPI来源：{pi_src}", "名义固定资产收益假定不变（现金/债券票息不随通胀即时调整）",
                    "权益/黄金等实物类资产未计通胀传导（简化）"],
                "advice": "高通胀侵蚀现金购买力；建议评估通胀挂钩类资产与支出弹性（仅大类提示，不构成标的推荐）",
            }
        else:
            results[name] = {"skipped": f"未知情景 {name}"}

    return {"month": month, "scenarios": results,
            "disclaimer": "压力测试为情景假设测算，非预测；所有建议仅为风险提示，不构成交易指令"}
