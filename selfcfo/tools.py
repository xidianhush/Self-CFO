"""S5 · Harness 工具封装层。

把全部核心能力封装为标准工具函数，供 DeepSeek Harness / 任意 Agent 调度：
- 每个工具：JSON Schema 参数描述 + 结构化输出 {ok, tool, data, interpretation}；
- interpretation 为确定性模板生成的自然语言解读（离线可用）；
- 所有 SQL 路径经 sql_guard 只读安全闸；所有决策附公式/参数/假设；
- 红线：不执行交易、不推荐标的、密钥仅环境变量。

用法：
    python -m selfcfo.tools --list
    python -m selfcfo.tools --call query_finance --params '{"question":"2024年3月支出分类占比"}'
    python -m selfcfo.tools --ask "上个月净资产多少"
"""
from __future__ import annotations

import json

from .db import connect
from .sql_guard import run_guarded

# ---------------------------------------------------------------- 工具实现


def _import_bills(paths, use_llm=True, db_path=None):
    from .ingest.cli import import_files
    stats = import_files(paths, use_llm=use_llm, db_path=db_path)
    ins = sum(s.get("rows_inserted", 0) for s in stats)
    dup = sum(s.get("rows_dup", 0) for s in stats)
    flt = sum(s.get("rows_filtered", 0) for s in stats)
    return {"data": {"files": stats},
            "interpretation": f"导入 {len(stats)} 个文件：新增 {ins} 行，去重跳过 {dup} 行，"
                              f"过滤无效/全额退款 {flt} 行。内部转账不计收支。"}


def _query_finance(question=None, sql=None, month=None, use_llm=True, db_path=None):
    if sql:
        res = run_guarded(sql, db_path=db_path)
        return {"data": res, "interpretation": f"只读 SQL 返回 {res['row_count']} 行（已过安全闸）。"}
    if question:
        from .text2sql import ask
        res = ask(question, db_path=db_path, use_llm=use_llm)
        if not res.get("ok"):
            raise ValueError(res.get("error", "查询失败"))
        return {"data": res, "interpretation": res["interpretation"]}
    from .accounting import latest_month, summary
    conn = connect(db_path)
    try:
        m = month or latest_month(conn)
        if m is None:
            raise ValueError("库中无交易数据，请先导入账单")
        s = summary(conn, m)
        return {"data": s,
                "interpretation": f"{m}：净资产 {s['net_worth']:,.2f} 元，净储蓄率 "
                                  f"{s['net_savings_rate'] if s['net_savings_rate'] is not None else '—'}，"
                                  f"经营净现金流 {s['operating_net_cashflow']:,.2f} 元。"}
    finally:
        conn.close()


def _npv_decision(name, cashflows, rate_annual=None, month=None, db_path=None):
    from .decision import decide_npv
    cfs = [(float(t), float(a)) for t, a in cashflows]
    conn = connect(db_path)
    try:
        res = decide_npv(conn, name=name, cashflows=cfs, rate_annual=rate_annual, month=month)
        return {"data": res, "interpretation": res["conclusion"]}
    finally:
        conn.close()


def _holding_decision(name, category, price, hold_months=None, expected_price_growth=None,
                      maintenance=0.0, rate_annual=None, need_now=False, available_cash=None,
                      anchor_price=None, month=None, db_path=None):
    from .decision import decide_holding
    conn = connect(db_path)
    try:
        res = decide_holding(conn, name=name, category=category, price=float(price),
                             hold_months=hold_months, expected_price_growth=expected_price_growth,
                             maintenance=float(maintenance), rate_annual=rate_annual,
                             need_now=need_now, available_cash=available_cash,
                             anchor_price=anchor_price, month=month)
        return {"data": res, "interpretation": res["conclusion"]}
    finally:
        conn.close()


def _portfolio_optimize(db_path=None):
    from .portfolio import optimize_from_db, seed_defaults
    conn = connect(db_path)
    try:
        seed_defaults(conn)
        res = optimize_from_db(conn)
        ms = res["max_sharpe"]
        wtxt = "、".join(f"{k} {v * 100:.1f}%" for k, v in ms["weights_by_class"].items() if v > 0.001)
        return {"data": res,
                "interpretation": f"最大夏普组合（夏普 {ms['sharpe']}）：{wtxt}。"
                                  f"最小方差组合年化波动 {res['min_variance']['vol_annual'] * 100:.2f}%。"
                                  "参数为保守假设，仅为大类配置参考，不构成投资建议。"}
    finally:
        conn.close()


def _var_risk(classes=None, portfolio_value=None, db_path=None):
    from .portfolio import var_from_db
    conn = connect(db_path, read_only=True)
    try:
        kwargs = {}
        if classes is not None:
            kwargs["classes"] = classes
        if portfolio_value is not None:
            kwargs["portfolio_value"] = float(portfolio_value)
        res = var_from_db(conn, **kwargs)
        r95 = res["results"]["95%"]
        return {"data": res,
                "interpretation": f"历史模拟法（{res['n_obs']} 期样本）：95% 置信度单期 VaR "
                                  f"{r95['var_amount']:,.2f} 元（{r95['var_rate'] * 100:.2f}%），"
                                  f"99% 为 {res['results']['99%']['var_amount']:,.2f} 元。"
                                  "VaR 非最大可能损失，尾部均值见 ES。"}
    except ValueError as exc:
        raise ValueError(f"{exc}。提示：先录入 holdings 与 asset_returns"
                         "（演示可运行 samples/make_portfolio_demo.py）") from exc
    finally:
        conn.close()


def _stress_test(month=None, scenarios=None, db_path=None):
    from .portfolio import run_stress, seed_scenarios
    conn = connect(db_path)
    try:
        seed_scenarios(conn)
        res = run_stress(conn, month=month, scenarios=scenarios)
        parts = []
        for name, sc in res["scenarios"].items():
            if "net_worth_impact" in sc:
                parts.append(f"{name}：净资产冲击 {sc['net_worth_impact']:,.2f} 元")
            elif "cash_gap" in sc:
                parts.append(f"{name}：现金缺口 {sc['cash_gap']:,.2f} 元，流动性可撑 {sc['runway_months']} 个月")
            elif "purchasing_power_loss" in sc:
                parts.append(f"{name}：购买力损失 {sc['purchasing_power_loss']:,.2f} 元")
        return {"data": res, "interpretation": "；".join(parts) + "。均为情景假设测算，非预测。"}
    finally:
        conn.close()


def _rebalance_check(target_weights=None, threshold_pp=None, db_path=None):
    from .portfolio import check_rebalance
    conn = connect(db_path)
    try:
        res = check_rebalance(conn, target_weights=target_weights, threshold_pp=threshold_pp)
        return {"data": res, "interpretation": res["advice"]}
    finally:
        conn.close()


def _generate_report(month=None, use_llm=False, db_path=None):
    from .report import build_report
    conn = connect(db_path)
    try:
        res = build_report(conn, month=month, use_llm=use_llm)
        if not res.get("ok"):
            raise ValueError(res.get("error", "报告生成失败"))
        s = res["metrics"]
        return {"data": res,
                "interpretation": f"{res['month']} 报告已生成：净资产 {s['net_worth']:,.2f} 元，"
                                  f"净储蓄率 {s['net_savings_rate'] if s['net_savings_rate'] is not None else '—'}。"
                                  "完整 Markdown 见 data.markdown。"}
    finally:
        conn.close()


# ---------------------------------------------------------------- 注册表

_STR = {"type": "string"}
_NUM = {"type": "number"}
_BOOL = {"type": "boolean"}

TOOL_SPECS = [
    {"name": "import_bills", "description": "导入支付宝/微信账单文件（自动识别平台、清洗、去重、过滤内部转账、规则+LLM分类）",
     "parameters": {"type": "object", "properties": {
         "paths": {"type": "array", "items": _STR, "description": "账单文件路径列表(CSV/xlsx)"},
         "use_llm": _BOOL, "db_path": _STR}, "required": ["paths"]},
     "handler": _import_bills},
    {"name": "query_finance", "description": "财务数据查询：自然语言(Text-to-SQL,只读安全闸) / 显式SQL / 月度指标摘要",
     "parameters": {"type": "object", "properties": {
         "question": _STR, "sql": _STR, "month": {"type": "string", "description": "YYYY-MM"},
         "use_llm": _BOOL, "db_path": _STR}},
     "handler": _query_finance},
    {"name": "npv_decision", "description": "NPV/IRR 量化决策（实际利率折现，附完整计算过程与假设，留痕 decision_log）",
     "parameters": {"type": "object", "properties": {
         "name": _STR,
         "cashflows": {"type": "array", "items": {"type": "array", "items": _NUM},
                       "description": "[[t年, 金额(支出负/收入正)], ...]"},
         "rate_annual": _NUM, "month": _STR, "db_path": _STR}, "required": ["name", "cashflows"]},
     "handler": _npv_decision},
    {"name": "holding_decision", "description": "大件采购持有成本决策：现在买/延迟买/不建议买（折旧+机会成本-预期涨幅，含敏感性分析）",
     "parameters": {"type": "object", "properties": {
         "name": _STR, "category": {"type": "string", "description": "laptop/phone/monitor/appliance等"},
         "price": _NUM, "hold_months": {"type": "integer"}, "expected_price_growth": _NUM,
         "maintenance": _NUM, "rate_annual": _NUM, "need_now": _BOOL,
         "available_cash": _NUM, "anchor_price": _NUM, "month": _STR, "db_path": _STR},
         "required": ["name", "category", "price"]},
     "handler": _holding_decision},
    {"name": "portfolio_optimize", "description": "MPT 资产配置优化：有效前沿/最大夏普/最小方差（仅做多，大类资产，不荐标的）",
     "parameters": {"type": "object", "properties": {"db_path": _STR}},
     "handler": _portfolio_optimize},
    {"name": "var_risk", "description": "历史模拟法 VaR/ES（95%/99%），基于 holdings 权重与 asset_returns 样本",
     "parameters": {"type": "object", "properties": {
         "classes": {"type": "array", "items": _STR}, "portfolio_value": _NUM, "db_path": _STR}},
     "handler": _var_risk},
    {"name": "stress_test", "description": "压力测试：股市暴跌/收入中断6个月/高通胀，测算净资产与现金流冲击",
     "parameters": {"type": "object", "properties": {
         "month": _STR, "scenarios": {"type": "array", "items": _STR}, "db_path": _STR}},
     "handler": _stress_test},
    {"name": "rebalance_check", "description": "再平衡偏离检查（默认阈值5pp），输出建议金额（只建议不执行）",
     "parameters": {"type": "object", "properties": {
         "target_weights": {"type": "object"}, "threshold_pp": _NUM, "db_path": _STR}},
     "handler": _rebalance_check},
    {"name": "generate_report", "description": "月度财务报告：三表+核心指标+行为提示+假设口径（Markdown，可选LLM解读）",
     "parameters": {"type": "object", "properties": {
         "month": _STR, "use_llm": _BOOL, "db_path": _STR}},
     "handler": _generate_report},
]

_REGISTRY = {t["name"]: t for t in TOOL_SPECS}


def list_tools() -> list[dict]:
    """工具清单（JSON Schema 描述，供 Harness 注册调度）。"""
    return [{k: t[k] for k in ("name", "description", "parameters")} for t in TOOL_SPECS]


def call_tool(name: str, params: dict | None = None) -> dict:
    """统一调度入口。任何异常都包装为 {ok:False,error}，不向调度方抛栈。"""
    spec = _REGISTRY.get(name)
    if spec is None:
        return {"ok": False, "tool": name, "error": f"未知工具: {name}（可用: {', '.join(_REGISTRY)}）"}
    params = params or {}
    required = spec["parameters"].get("required", [])
    missing = [k for k in required if k not in params]
    if missing:
        return {"ok": False, "tool": name, "error": f"缺少必填参数: {missing}"}
    try:
        out = spec["handler"](**params)
        return {"ok": True, "tool": name, **out}
    except Exception as exc:
        return {"ok": False, "tool": name, "error": f"{type(exc).__name__}: {exc}"}


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="Self CFO 工具层 CLI")
    ap.add_argument("--list", action="store_true", help="列出工具清单")
    ap.add_argument("--call", help="工具名")
    ap.add_argument("--params", default="{}", help="JSON 参数")
    ap.add_argument("--ask", help="自然语言财务查询（query_finance 快捷方式）")
    ap.add_argument("--db", default=None)
    args = ap.parse_args()
    if args.list:
        print(json.dumps(list_tools(), ensure_ascii=False, indent=2))
        return
    if args.ask:
        out = call_tool("query_finance", {"question": args.ask, "db_path": args.db})
    elif args.call:
        params = json.loads(args.params)
        if args.db:
            params.setdefault("db_path", args.db)
        out = call_tool(args.call, params)
    else:
        ap.print_help()
        return
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
