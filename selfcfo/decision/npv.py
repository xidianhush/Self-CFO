"""NPV / IRR 决策工具（实际利率口径，全程可追溯）。

约定：
- cashflows = [(t, amount), ...]，t 为距现在的年数（月数/12），amount 带符号
  （支出为负、收入为正）；
- 折现率默认「实际无风险利率」（Fisher），机会成本统一口径；可显式覆盖；
- NPV = Σ CF_t / (1+r)^t；IRR 用网格扫描+二分法求根，多根时全部报告并提示
  「IRR 判据失效，以 NPV 为准」（非常规现金流可能出现多根）。
所有输出附 formula / inputs / assumptions / steps，写入 decision_log。
"""
from __future__ import annotations

from ..accounting.inflation import real_rate_for
from ..config import SETTINGS
from .log import log_decision


def _validate(cashflows, rate_annual: float) -> list[tuple[float, float]]:
    cfs = [(float(t), float(a)) for t, a in cashflows]
    if not cfs:
        raise ValueError("现金流不能为空")
    if rate_annual <= -1.0:
        raise ValueError("折现率必须 > -100%")
    return cfs


def _npv_raw(cfs: list[tuple[float, float]], r: float) -> float:
    return sum(a * (1.0 + r) ** (-t) for t, a in cfs)


def npv(cashflows, rate_annual: float) -> dict:
    """净现值：返回数值 + 逐项折现过程。"""
    cfs = _validate(cashflows, rate_annual)
    steps = [{"t_years": t, "cashflow": round(a, 2),
              "discount_factor": round((1.0 + rate_annual) ** (-t), 6),
              "present_value": round(a * (1.0 + rate_annual) ** (-t), 6)}
             for t, a in sorted(cfs)]
    value = _npv_raw(cfs, rate_annual)
    return {
        "npv": round(value, 2),
        "rate_annual": rate_annual,
        "formula": "NPV = Σ CF_t / (1+r)^t",
        "steps": steps,
        "assumptions": [
            f"折现率 r={rate_annual:.6f}/年（连续复利口径的离散年折现）",
            "现金流时点按年计（月=1/12年），期中折现不做半月修正",
            "金额为实际购买力口径时，折现率须用实际利率（本系统默认）",
        ],
    }


def irr(cashflows, lo: float = -0.99, hi: float = 10.0, grid: int = 4001) -> dict:
    """内部收益率：网格扫描符号变化 + 二分法精化；报告全部根。"""
    cfs = _validate(cashflows, 0.0)
    xs = [lo + (hi - lo) * i / (grid - 1) for i in range(grid)]
    fs = [_npv_raw(cfs, x) for x in xs]
    roots: list[float] = []

    def bisect(a: float, b: float) -> float:
        fa = _npv_raw(cfs, a)
        for _ in range(200):
            m = (a + b) / 2.0
            fm = _npv_raw(cfs, m)
            if abs(fm) < 1e-12 or (b - a) < 1e-13:
                return m
            if (fa < 0) == (fm < 0):
                a, fa = m, fm
            else:
                b = m
        return (a + b) / 2.0

    for i in range(len(xs) - 1):
        if fs[i] == 0.0:
            roots.append(xs[i])
        elif (fs[i] < 0) != (fs[i + 1] < 0):
            roots.append(bisect(xs[i], xs[i + 1]))
    if fs[-1] == 0.0:
        roots.append(xs[-1])
    # 去重（1e-6 容差）
    uniq: list[float] = []
    for r in sorted(roots):
        if not uniq or abs(r - uniq[-1]) > 1e-6:
            uniq.append(r)
    return {
        "irrs": [round(r, 6) for r in uniq],
        "multiple_roots": len(uniq) > 1,
        "search_range": [lo, hi],
        "formula": "求 r 使 Σ CF_t/(1+r)^t = 0（网格扫描+二分法，容差1e-12）",
        "note": ("存在多个IRR，IRR判据不可靠，请以NPV为准" if len(uniq) > 1 else
                 ("搜索区间内未找到IRR（现金流可能不变号或根在区间外）" if not uniq else "")),
    }


def _resolve_rate(conn, month, rate_annual):
    if rate_annual is not None:
        return float(rate_annual), "用户显式指定"
    if conn is not None and month:
        r, detail = real_rate_for(conn, month)
        return r, f"实际利率(Fisher, {detail['cpi']['source']})"
    return SETTINGS.real_risk_free_annual, "默认实际无风险利率(名义1.5%/CPI2.0%)"


def decide_npv(conn=None, *, name: str, cashflows, rate_annual: float | None = None,
               month: str | None = None, log: bool = True) -> dict:
    """NPV+IRR 综合决策：输出结论与完整过程，可留痕。"""
    r, r_src = _resolve_rate(conn, month, rate_annual)
    cfs = [(float(t), float(a)) for t, a in cashflows]
    n = npv(cfs, r)
    i = irr(cfs)
    if n["npv"] > 0:
        conclusion = (f"「{name}」NPV={n['npv']:.2f}元>0：按给定折现率，收益现值高于成本，"
                      f"财务上可接受（前提见假设；不构成对未来的保证）")
    elif n["npv"] < 0:
        conclusion = (f"「{name}」NPV={n['npv']:.2f}元<0：按给定折现率，成本现值高于收益，"
                      f"财务上不划算（前提见假设）")
    else:
        conclusion = f"「{name}」NPV=0：财务上无差异，取决于非财务因素"
    warnings = []
    if i["multiple_roots"]:
        warnings.append("现金流非常规（符号多次变化），存在多个IRR，IRR判据失效，以NPV为准")
    result = {
        "name": name, "npv": n["npv"], "irrs": i["irrs"],
        "rate_annual": r, "rate_source": r_src,
        "formula": n["formula"], "steps": n["steps"],
        "irr_detail": i, "warnings": warnings,
        "assumptions": n["assumptions"] + [f"折现率来源：{r_src}",
                                           "结论仅基于输入的现金流与折现率假设"],
        "conclusion": conclusion,
    }
    if log and conn is not None:
        result["decision_id"] = log_decision(
            conn, "npv", {"name": name, "cashflows": cfs, "rate_annual": r,
                          "month": month}, result, conclusion)
    return result


def installment_analysis(conn=None, *, name: str, price: float, n_periods: int,
                         fee_per_period: float, down_payment: float = 0.0,
                         rate_annual: float | None = None, period_months: int = 1,
                         month: str | None = None, log: bool = True) -> dict:
    """分期 vs 全款：
    - 把分期视为一笔贷款（t0 拿到 price-down，此后每期还 (price-down)/n + 手续费），
      用 IRR 求其真实年化融资成本；
    - 同时按实际利率比较两种付款方式的现值。
    结论只比较财务成本，流动性约束需另行评估（附假设）。"""
    if price <= 0 or n_periods < 1 or period_months < 1:
        raise ValueError("price>0, n_periods>=1, period_months>=1")
    if not (0 <= down_payment < price):
        raise ValueError("首付须满足 0 <= down < price")
    loan = price - down_payment
    per = loan / n_periods + fee_per_period
    r, r_src = _resolve_rate(conn, month, rate_annual)

    loan_cfs = [(0.0, loan)] + [(k * period_months / 12.0, -per)
                                for k in range(1, n_periods + 1)]
    i = irr(loan_cfs)
    eff_annual = None
    if i["irrs"] and not i["multiple_roots"]:
        # 现金流时点以年计 → IRR 根即年有效利率，无需再年化
        eff_annual = round(i["irrs"][0], 6)

    pv_inst = down_payment + sum(per * (1.0 + r) ** (-k * period_months / 12.0)
                                 for k in range(1, n_periods + 1))
    pv_cash = price
    diff = round(pv_inst - pv_cash, 2)
    nominal_total = round(down_payment + per * n_periods, 2)
    if diff > 0:
        conclusion = (f"「{name}」分期现值比全款高{diff:.2f}元"
                      + (f"，真实年化融资成本约{eff_annual:.2%}" if eff_annual is not None else "")
                      + "：纯财务口径全款更划算；若流动性紧张，需另行评估保留应急资金的价值")
    elif diff < 0:
        conclusion = (f"「{name}」分期现值比全款低{-diff:.2f}元：按给定折现率分期不劣于全款"
                      f"（前提见假设；注意手续费与违约条款）")
    else:
        conclusion = f"「{name}」两种付款方式现值相同：财务上无差异"
    result = {
        "name": name, "price": price, "down_payment": down_payment,
        "n_periods": n_periods, "period_months": period_months,
        "fee_per_period": fee_per_period, "payment_per_period": round(per, 2),
        "nominal_total": nominal_total,
        "effective_annual_financing_cost": eff_annual,
        "pv_installment": round(pv_inst, 2), "pv_cash": pv_cash,
        "pv_difference": diff, "rate_annual": r, "rate_source": r_src,
        "formula": "贷款IRR: loan = Σ payment_k/(1+r)^(k·period_months/12)；现值比较: PV = Σ CF_t/(1+r)^t",
        "steps": {"loan_cashflows": [[t, round(a, 2)] for t, a in loan_cfs],
                  "irr_detail": i},
        "assumptions": [
            f"折现率来源：{r_src}（r={r:.6f}）",
            "每期等额本金+固定手续费；手续费不随本金递减（常见信用卡分期口径）",
            "IRR根即年有效利率（现金流时点以年计）；未计逾期罚息/提前还款违约金；未计流动性溢价",
        ],
        "conclusion": conclusion,
    }
    if log and conn is not None:
        result["decision_id"] = log_decision(
            conn, "irr", {"name": name, "price": price, "n_periods": n_periods,
                          "fee_per_period": fee_per_period, "down_payment": down_payment,
                          "period_months": period_months, "rate_annual": r,
                          "month": month}, result, conclusion)
    return result
