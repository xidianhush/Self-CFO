"""核心财务指标：净资产 / 净储蓄率 / 资产收益率 / 现金流缺口 / 实际利率。

口径（全部附假设）：
- 净储蓄率 = (总收入 - 总支出净额) / 总收入（现金口径，不含折旧）；
- 资产收益率(月) = 净利润(含折旧) / 平均总资产（期初期末平均；期初无数据用期末）；
  年化 = 月×12（单利简化，非复利）；
- 现金流缺口 = max(0, -经营净现金流)；应急资金可撑月数 = 流动性快照合计 / 近3月平均支出。
指标直接由报表函数现算（与生成顺序无关，确定性）。
"""
from __future__ import annotations

from .assets import add_months
from .inflation import real_rate_for
from .statements import balance_sheet, cashflow_statement, income_statement


def _line(stmt: dict, key: str, default: float = 0.0) -> float:
    return float(stmt["lines"].get(key, default))


def _month_has_txns(conn, month: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM transactions WHERE strftime(trade_time,'%Y-%m')=? "
        "AND direction IN ('INCOME','EXPENSE') LIMIT 1", [month]).fetchone()
    return row is not None


def summary(conn, month: str) -> dict:
    inc = income_statement(conn, month)
    cf = cashflow_statement(conn, month)
    bal = balance_sheet(conn, month)

    total_income = _line(inc, "总收入")
    total_expense = _line(inc, "总支出(净额)")
    net_worth = _line(bal, "净资产")
    total_assets = _line(bal, "总资产")
    net_profit = _line(inc, "净利润(含折旧)")
    op_net = _line(cf, "经营活动净现金流")

    savings_rate = round((total_income - total_expense) / total_income, 6) if total_income > 0 else None

    # 期初总资产：上月存在快照或已购入固定资产时才取平均，否则用期末
    prev_month = add_months(month, -1)
    prev_exists = conn.execute(
        "SELECT 1 FROM account_snapshots WHERE month=? LIMIT 1", [prev_month]).fetchone()
    if not prev_exists:
        prev_exists = conn.execute(
            "SELECT 1 FROM fixed_assets WHERE status='active' "
            "AND strftime(purchase_date,'%Y-%m') <= ? LIMIT 1", [prev_month]).fetchone()
    if prev_exists:
        prev_assets = _line(balance_sheet(conn, prev_month), "总资产")
        avg_assets = (prev_assets + total_assets) / 2
    else:
        avg_assets = total_assets
    roa_m = round(net_profit / avg_assets, 6) if avg_assets > 0 else None
    roa_a = round(roa_m * 12, 6) if roa_m is not None else None

    # 近3月平均支出（仅统计有收支交易的月份）
    exps = []
    for k in range(3):
        m = add_months(month, -k)
        if _month_has_txns(conn, m):
            exps.append(_line(income_statement(conn, m), "总支出(净额)"))
    avg_exp = round(sum(exps) / len(exps), 2) if exps else None
    cash_like = sum(v for k, v in bal["lines"].items() if k.startswith("资产·"))
    emergency_months = round(cash_like / avg_exp, 2) if avg_exp and avg_exp > 0 else None

    r, r_assump = real_rate_for(conn, month)
    return {
        "month": month,
        "net_worth": net_worth,
        "total_assets": total_assets,
        "net_savings_rate": savings_rate,
        "roa_monthly": roa_m,
        "roa_annualized_simple": roa_a,
        "operating_net_cashflow": op_net,
        "cashflow_gap": round(max(0.0, -op_net), 2),
        "emergency_fund_months": emergency_months,
        "real_risk_free_annual": round(r, 6),
        "assumptions": [
            "净储蓄率=(总收入-总支出净额)/总收入,现金口径",
            "ROA月=净利润(含折旧)/平均总资产;年化=月×12单利简化",
            "现金流缺口=max(0,-经营净现金流)",
            "应急月数=流动性快照合计/近3月平均支出(流动性全部视为现金类)",
            "实际利率Fisher口径",
        ],
        "real_rate_detail": r_assump,
    }
