"""月度财务报告生成（确定性模板 + 可选 LLM 润色）。

核心报告完全由规则模板生成（离线可用、可复现）；
设置 DEEPSEEK_API_KEY 且 use_llm=True 时，追加一段"AI 解读"（仅供参考，不改数字）。
"""
from __future__ import annotations

import json

from . import llm
from .accounting import generate_month, get_statement, latest_month, summary
from .db import query_df


def _fmt_pct(x) -> str:
    return f"{x * 100:.2f}%" if x is not None else "—（收入为0）"


def build_report(conn, month: str | None = None, use_llm: bool = False) -> dict:
    """生成某月完整报告：结构化数据 + Markdown 文本。幂等（三表重算覆盖）。"""
    month = month or latest_month(conn)
    if month is None:
        return {"ok": False, "error": "库中无交易数据，请先导入账单"}
    gen = generate_month(conn, month)
    s = summary(conn, month)
    inc = get_statement(conn, "income", month)
    cf = get_statement(conn, "cashflow", month)
    bal = get_statement(conn, "balance", month)
    flags = query_df(
        "SELECT kind, severity, advice FROM behavior_flags "
        "WHERE strftime(detected_at,'%Y-%m')=? AND resolved=FALSE ORDER BY kind",
        [month], conn=conn).to_dict(orient="records")

    lines = inc["lines"]
    top_exp = sorted(((k, v) for k, v in lines.items() if k.startswith("支出·")),
                     key=lambda kv: -kv[1])[:5]
    md = [f"# Self CFO 月度财务报告 · {month}", "",
          "> 本报告由确定性规则生成，全部数字可追溯至 statement_lines / transactions；"
          "结论均为分析辅助，非投资建议。", "",
          "## 一、核心指标",
          f"- 净资产：**{s['net_worth']:,.2f} 元**（总资产 {s['total_assets']:,.2f} − 总负债 "
          f"{bal['lines'].get('总负债', 0):,.2f}）",
          f"- 总收入：{lines.get('总收入', 0):,.2f} 元；总支出(净额)：{lines.get('总支出(净额)', 0):,.2f} 元",
          f"- 净储蓄率：{_fmt_pct(s['net_savings_rate'])}",
          f"- 净利润(现金口径)：{lines.get('净利润(现金口径)', 0):,.2f} 元；"
          f"含折旧：{lines.get('净利润(含折旧)', 0):,.2f} 元",
          f"- 经营净现金流：{s['operating_net_cashflow']:,.2f} 元；现金流缺口：{s['cashflow_gap']:,.2f} 元",
          f"- 应急资金可撑：{s['emergency_fund_months'] if s['emergency_fund_months'] is not None else '—'} 个月",
          f"- 实际无风险利率(年化)：{_fmt_pct(s['real_risk_free_annual'])}（Fisher 口径）", "",
          "## 二、支出结构（Top5）"]
    md += [f"- {k[3:]}：{v:,.2f} 元" for k, v in top_exp] or ["- （本月无支出）"]
    md += ["", "## 三、现金流量（直接法）",
           f"- 经营净额 {cf['lines'].get('经营活动净现金流', 0):,.2f} ／ "
           f"投资净额 {cf['lines'].get('投资活动净现金流', 0):,.2f} ／ "
           f"筹资净额 {cf['lines'].get('筹资活动净现金流', 0):,.2f}",
           f"- 现金净增加额：{cf['lines'].get('现金净增加额', 0):,.2f} 元", "",
           "## 四、行为偏差提示"]
    if flags:
        md += [f"- [{f['severity']}] {f['kind']}：{f['advice']}" for f in flags]
    else:
        md.append("- 本月未触发行为偏差规则（冲动消费/锚定/配置偏离）")
    md += ["", "## 五、假设与口径"]
    md += [f"- {a}" for a in s["assumptions"]]
    md += [f"- {a}" for a in inc["detail"].get("assumptions", [])]
    md += ["- 固定资产为账面直线法净值（非市价）；流动性余额为月末手工快照", ""]
    markdown = "\n".join(md)

    ai_note = None
    if use_llm and llm.available():
        try:
            payload = {"month": month, "metrics": {k: v for k, v in s.items()
                                                    if k not in ("assumptions", "real_rate_detail")},
                       "top_expenses": top_exp, "behavior_flags": flags}
            ai_note = llm.chat(
                "基于以下个人财务月度数据，写一段150字以内的中文解读与建议（保守、不绝对化、"
                "不推荐具体投资标的，只谈储蓄/消费/现金流习惯）：\n"
                + json.dumps(payload, ensure_ascii=False),
                system="你是谨慎的个人财务分析助手。")
        except llm.LLMError:
            ai_note = None
    if ai_note:
        markdown += f"\n## 六、AI 解读（仅供参考，不改数字）\n{ai_note}\n"

    return {"ok": True, "month": month, "metrics": s,
            "statements": {"income": inc, "cashflow": cf, "balance": bal},
            "behavior_flags": flags, "markdown": markdown,
            "ai_note": ai_note,
            "assumptions": s["assumptions"] + ["报告模板确定性生成；LLM 仅润色不改数字"]}
