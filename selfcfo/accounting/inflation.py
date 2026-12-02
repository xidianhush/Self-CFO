"""通胀适配：CPI 接入、Fisher 实际利率、购买力折算。

口径（全系统统一）：
    实际利率 r = (1 + 名义利率 i) / (1 + 通胀率 π) - 1      （Fisher 方程，精确式）
    机会成本、NPV 折现一律使用实际利率口径（用户确认的保守中性默认：i=1.5%, π=2.0%）。
CPI 数据来源：cpi 表（手工录入/官方数据导入）；缺失时回退 SETTINGS.cpi_annual。
"""
from __future__ import annotations

from ..config import SETTINGS
from ..db import get_setting


def real_rate(nominal_annual: float, inflation_annual: float) -> float:
    """Fisher 精确式：(1+i)/(1+π)-1。输入为年化小数（0.015 = 1.5%）。"""
    return (1.0 + nominal_annual) / (1.0 + inflation_annual) - 1.0


def set_cpi(conn, month: str, cpi_yoy: float, source: str = "manual",
            note: str | None = None) -> None:
    """录入某月 CPI 同比（幂等 upsert）。month 格式 YYYY-MM。"""
    conn.execute("DELETE FROM cpi WHERE month = ?", [month])
    conn.execute("INSERT INTO cpi(month, cpi_yoy, source, note) VALUES (?,?,?,?)",
                 [month, float(cpi_yoy), source, note])


def get_cpi(conn, month: str | None = None) -> tuple[float, dict]:
    """取通胀率：指定月 → 该月之前最近一期 → settings 覆盖 → 全局默认。

    返回 (cpi_yoy, assumption) —— assumption 记录取值来源，保证可追溯。
    """
    override = get_setting(conn, "cpi_annual")
    if override is not None:
        return float(override), {"source": "settings.cpi_annual", "value": float(override)}
    if month:
        row = conn.execute(
            "SELECT month, cpi_yoy, source FROM cpi WHERE month <= ? "
            "ORDER BY month DESC LIMIT 1", [month]).fetchone()
        if row:
            return float(row[1]), {"source": f"cpi表({row[0]}, {row[2]})", "value": float(row[1])}
    return SETTINGS.cpi_annual, {"source": "默认假设(无CPI数据)", "value": SETTINGS.cpi_annual}


def real_rate_for(conn, month: str | None = None,
                  nominal: float | None = None) -> tuple[float, dict]:
    """某月实际无风险利率 + 完整假设（名义利率来源、CPI 来源、公式）。"""
    nominal_override = get_setting(conn, "nominal_risk_free_annual")
    i = float(nominal_override) if nominal_override is not None else (
        nominal if nominal is not None else SETTINGS.nominal_risk_free_annual)
    pi, cpi_assump = get_cpi(conn, month)
    r = real_rate(i, pi)
    return r, {
        "formula": "r = (1+i)/(1+π) - 1 (Fisher)",
        "nominal_annual": i,
        "nominal_source": "settings" if nominal_override is not None else (
            "参数传入" if nominal is not None else f"默认{SETTINGS.nominal_risk_free_annual}"),
        "inflation_annual": pi,
        "cpi": cpi_assump,
        "real_annual": r,
    }


def purchasing_power(amount: float, years: float,
                     inflation_annual: float | None = None) -> float:
    """未来金额折算为当前购买力：PV = FV / (1+π)^years。"""
    pi = SETTINGS.cpi_annual if inflation_annual is None else inflation_annual
    return amount / (1.0 + pi) ** years
