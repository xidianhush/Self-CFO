"""大件采购持有成本模型（S3 核心差异化）。

年化净持有成本 C = 折旧(P-R) + 资金占用机会成本(P·r·H/12) + 维护费(M)
                  − 预期涨价收益(P·((1+g)^(H/12)−1))
其中 R = 市场残值曲线给出的持有期末二手残值（决策轨，非账面折旧）。

口径与保守性：
- r 默认实际无风险利率（Fisher），机会成本统一实际口径；
- 资金占用按「全额 P 占用整个持有期」计（单利），是上界近似，偏保守；
  敏感性中给出「平均占用 (P+R)/2」对照；
- g（预期价格涨幅）默认 0：不为「以后会涨价」的乐观叙事买单；
- 残值曲线是经验假设，可自定义；所有假设随结论输出并留痕。

固定决策阶梯（阈值见 config.SETTINGS，可复现）：
1. 若提供可用资金且 price > available_cash        → 不建议买（超出可用资金）
2. 年化成本率 c = C年化/P < 0                     → 现在买（涨价收益覆盖持有成本）
3. c <= holding_accept_rate(默认20%)              → 现在买（成本可接受）
4. 刚需 need_now 且 c <= holding_tolerate_rate(35%) → 现在买（刚需容忍带，附高成本提示）
5. c <= holding_tolerate_rate                     → 延迟买（等降价/二手/促销）
6. 其余                                           → 不建议买（年化持有成本过高）
"""
from __future__ import annotations

from .. import behavior
from ..accounting.inflation import real_rate_for
from ..config import SETTINGS
from .depreciation_dict import DEFAULT_HOLD_MONTHS, MARKET_CURVES, market_value
from .log import log_decision
from .npv import _resolve_rate


def _components(price: float, hold_months: int, growth: float, maintenance: float,
                rate: float, resale: float) -> dict:
    years = hold_months / 12.0
    dep = price - resale
    opp = price * rate * years
    gain = price * ((1.0 + growth) ** years - 1.0)
    net = dep + opp + maintenance - gain
    annual = net / years
    return {
        "hold_months": hold_months, "hold_years": round(years, 4),
        "resale_value": round(resale, 2),
        "depreciation_cost": round(dep, 2),
        "opportunity_cost": round(opp, 2),
        "maintenance_cost": round(maintenance, 2),
        "price_growth_benefit": round(gain, 2),
        "net_holding_cost": round(net, 2),
        "annualized_net_holding_cost": round(annual, 2),
        "annualized_cost_ratio": round(annual / price, 6),
    }


def _conclude(ratio: float, need_now: bool, affordable: bool) -> tuple[str, str]:
    accept, tolerate = SETTINGS.holding_accept_rate, SETTINGS.holding_tolerate_rate
    if not affordable:
        return "不建议买", "价格超出提供的可用资金；先储蓄或下调预算，避免负债消费"
    if ratio < 0:
        return "现在买", "预期涨价收益覆盖折旧与资金成本，晚买反而更贵（注意涨价假设是否可靠）"
    if ratio <= accept:
        return "现在买", f"年化净持有成本率{ratio:.2%}≤{accept:.0%}，成本可接受"
    if need_now and ratio <= tolerate:
        return "现在买", (f"年化成本率{ratio:.2%}处于刚需容忍带({accept:.0%}~{tolerate:.0%})，"
                          f"因当前必需而接受；附高成本提示")
    if ratio <= tolerate:
        return "延迟买", (f"年化成本率{ratio:.2%}偏高（>{accept:.0%}）且非刚需，"
                          f"建议等待降价/促销/二手，或下调品类预算")
    return "不建议买", f"年化净持有成本率{ratio:.2%}>{tolerate:.0%}，持有代价过高"


def decide_holding(conn=None, *, name: str, category: str, price: float,
                   hold_months: int | None = None,
                   expected_price_growth: float | None = None,
                   maintenance: float = 0.0, rate_annual: float | None = None,
                   need_now: bool = False, available_cash: float | None = None,
                   anchor_price: float | None = None, month: str | None = None,
                   custom_curve: tuple | None = None, log: bool = True) -> dict:
    if price <= 0:
        raise ValueError("price 必须为正")
    hold = int(hold_months if hold_months is not None
               else DEFAULT_HOLD_MONTHS.get(category, 36))
    if hold < 1:
        raise ValueError("hold_months 必须 >= 1")
    g = float(expected_price_growth if expected_price_growth is not None
              else SETTINGS.expected_price_growth_default)
    if g <= -1:
        raise ValueError("预期价格涨幅须 > -100%")
    r, r_src = _resolve_rate(conn, month, rate_annual)
    curve = custom_curve if custom_curve is not None else MARKET_CURVES.get(
        category, MARKET_CURVES["other"])

    resale = market_value(price, category, hold, custom_curve)
    base = _components(price, hold, g, maintenance, r, resale)
    affordable = available_cash is None or price <= float(available_cash)
    conclusion, reason = _conclude(base["annualized_cost_ratio"], need_now, affordable)

    warnings = []
    if g > 0:
        warnings.append(f"预期涨幅{g:.1%}为乐观假设（系统默认0）；请核实依据，勿为涨价叙事买单")
    if need_now and base["annualized_cost_ratio"] > SETTINGS.holding_accept_rate:
        warnings.append("刚需容忍带内购买：成本偏高，建议同时比较二手/租赁/降配方案")

    # 单因素敏感性（其余参数保持基准）
    sens = []
    for gg in sorted({0.0, 0.05, 0.10, g}):
        c = _components(price, hold, gg, maintenance, r, resale)
        cc, _ = _conclude(c["annualized_cost_ratio"], need_now, affordable)
        sens.append({"vary": f"预期涨幅={gg:.0%}", "cost_ratio": c["annualized_cost_ratio"],
                     "annualized_cost": c["annualized_net_holding_cost"], "conclusion": cc})
    for dr in (-0.01, 0.01):
        c = _components(price, hold, g, maintenance, r + dr, resale)
        cc, _ = _conclude(c["annualized_cost_ratio"], need_now, affordable)
        sens.append({"vary": f"实际利率{dr:+.0%}", "cost_ratio": c["annualized_cost_ratio"],
                     "annualized_cost": c["annualized_net_holding_cost"], "conclusion": cc})
    for scale in (0.9, 1.1):
        c = _components(price, hold, g, maintenance, r, resale * scale)
        cc, _ = _conclude(c["annualized_cost_ratio"], need_now, affordable)
        sens.append({"vary": f"残值×{scale:.1f}", "cost_ratio": c["annualized_cost_ratio"],
                     "annualized_cost": c["annualized_net_holding_cost"], "conclusion": cc})
    avg_opp = (price + resale) / 2.0 * r * hold / 12.0
    avg_net = (base["depreciation_cost"] + avg_opp + maintenance
               - base["price_growth_benefit"])

    inputs = {"name": name, "category": category, "price": price, "hold_months": hold,
              "expected_price_growth": g, "maintenance": maintenance, "rate_annual": r,
              "need_now": need_now, "available_cash": available_cash,
              "anchor_price": anchor_price, "month": month,
              "custom_curve": list(map(list, custom_curve)) if custom_curve else None}
    result = {
        "name": name, "conclusion": conclusion, "reason": reason,
        "inputs": inputs,
        "formula": ("C = (P-R) + P·r·H/12 + M - P·((1+g)^(H/12)-1)；"
                    "年化 = C/(H/12)；成本率 c = 年化/P"),
        "steps": base,
        "capital_occupation_variant": {
            "note": "平均占用(P+R)/2口径对照（基准用全额P，偏保守）",
            "opportunity_cost": round(avg_opp, 2),
            "annualized_net_holding_cost": round(avg_net / (hold / 12.0), 2)},
        "sensitivity": sens,
        "warnings": warnings,
        "assumptions": [
            f"残值曲线：{category}（{'自定义' if custom_curve else '内置经验锚点'}）"
            f"={list(map(list, curve))}；月度分段线性插值，末锚点托底",
            f"折现/机会成本率来源：{r_src}（r={r:.6f}，实际口径）",
            "资金占用按全额P单利计（保守上界）；维护费为持有期合计",
            f"预期价格涨幅 g={g:.4f}（默认0，保守）",
            f"决策阶梯阈值：可接受{SETTINGS.holding_accept_rate:.0%}/"
            f"容忍{SETTINGS.holding_tolerate_rate:.0%}（config可改，改后口径变化）",
            "结论仅基于输入假设，不构成对二手市场价格的保证",
        ],
    }
    if log and conn is not None:
        did = log_decision(conn, "holding_cost", inputs, result, conclusion)
        result["decision_id"] = did
        if anchor_price is not None:
            flag = behavior.detect_anchor(conn, did, inputs)
            if flag:
                result["behavior_flag"] = flag
    return result
