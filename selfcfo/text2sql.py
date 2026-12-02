"""自然语言 → 只读 SQL → 结构化结果（Text-to-SQL）。

策略（用户已确认：规则优先 + LLM 增强，离线全功能）：
- 有 DEEPSEEK_API_KEY：LLM 生成 SQL（温度0）→ sql_guard 安全闸 → 只读执行；
  生成失败/被安全闸拒绝 → 自动降级离线路径。
- 离线：确定性规则匹配常见问题（分类占比/月度收支/净资产/工资/最大支出/决策/持仓/行为提示），
  直接给出固定 SQL；无法匹配时明确告知并列出可回答的问题类型。
- 所有路径的 SQL 都经过同一个安全闸；结果附 SQL 原文，可人工复核。
"""
from __future__ import annotations

import re

from . import llm
from .sql_guard import SQLGuardError, run_guarded

SCHEMA_CONTEXT = """本地 DuckDB 财务库（只读）。核心表与字段：
- transactions(txn_id, trade_time TIMESTAMP, direction['INCOME','EXPENSE','TRANSFER','FILTERED'],
  flow_activity['operating','investing','financing','none'], amount DECIMAL, gross_amount, refund_amount,
  category, category_source, counterparty, goods, note, channel['alipay','wechat'], platform_order_no, raw_status)
  口径：收支统计只用 direction IN ('INCOME','EXPENSE')；TRANSFER 是内部划转不计收支；FILTERED 已剔除。
  退款调整：category='退款调整' 的 INCOME 行是退款，冲减支出而非收入。
- statement_lines(statement_type['income','cashflow','balance'], month 'YYYY-MM', line_item, amount, detail_json)
  常用 line_item：'总收入','总支出(净额)','净利润(现金口径)','净利润(含折旧)','净资产','总资产','总负债',
  '经营活动净现金流','投资活动净现金流','筹资活动净现金流','现金净增加额'。
- fixed_assets(asset_id,name,category,purchase_date,cost,salvage_rate,life_months,status)
- depreciation_schedule(asset_id,month,dep_amount,accum_dep,net_value)
- accounts(account_id,name,kind['cash','bank','investment','receivable','payable','credit'])
- account_snapshots(account_id,month,balance)
- cpi(month,cpi_yoy) / decision_log(decision_id,created_at,kind,inputs_json,result_json,conclusion)
- holdings(holding_id,asset_class,market_value,as_of_date) / asset_returns(period,asset_class,return_rate)
- asset_pool(asset_class,exp_return_annual,vol_annual) / behavior_flags(flag_id,detected_at,kind,severity,advice,resolved)
月份过滤统一用 strftime(trade_time,'%Y-%m')='YYYY-MM'。金额单位：元。"""

_SYSTEM = ("你是严谨的财务数据查询助手。把用户问题翻译成一条 DuckDB SELECT 语句。"
           "只输出 SQL 本身（可用```sql代码块），不要解释。只读查询，禁止任何写操作。"
           "只使用给出的表和字段；收支统计排除 TRANSFER/FILTERED；退款调整冲减支出。")


def _extract_sql(text: str) -> str:
    m = re.search(r"```(?:sql)?\s*(.+?)```", text, re.S | re.I)
    return (m.group(1) if m else text).strip()


def _latest_month(conn) -> str | None:
    row = conn.execute("SELECT max(strftime(trade_time,'%Y-%m')) FROM transactions").fetchone()
    return row[0]


def _month_in(question: str, conn) -> str | None:
    m = re.search(r"(\d{4})\s*[-年/\.]\s*(\d{1,2})", question)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    return _latest_month(conn)


def offline_sql(question: str, conn) -> dict | None:
    """确定性规则匹配：返回 {'sql','explanation'} 或 None。"""
    q = question
    month = _month_in(q, conn)
    mf = f"strftime(trade_time,'%Y-%m')='{month}'" if month else "1=1"
    mtxt = f"{month} " if month else ""

    if re.search(r"分类.*(占比|构成|分布)|占比.*分类|消费结构|支出结构", q):
        return {"sql": (
            "SELECT category AS 分类, ROUND(SUM(amount),2) AS 金额, "
            "ROUND(SUM(amount)*100.0/SUM(SUM(amount)) OVER (),2) AS 占比pct "
            f"FROM transactions WHERE direction='EXPENSE' AND {mf} "
            "GROUP BY category ORDER BY 金额 DESC"),
            "explanation": f"{mtxt}支出按分类汇总（净额口径，退款已冲减）"}
    if re.search(r"工资|薪酬", q):
        return {"sql": (
            "SELECT strftime(trade_time,'%Y-%m') AS 月份, ROUND(SUM(amount),2) AS 工资收入 "
            "FROM transactions WHERE direction='INCOME' AND category='工资薪酬' "
            "GROUP BY 1 ORDER BY 1"),
            "explanation": "工资薪酬类收入按月汇总"}
    if re.search(r"净资产|身家|总资产|总负债", q):
        item = "总负债" if "总负债" in q else ("总资产" if "总资产" in q else "净资产")
        return {"sql": (
            f"SELECT month AS 月份, amount AS {item} FROM statement_lines "
            f"WHERE statement_type='balance' AND line_item='{item}' ORDER BY month DESC LIMIT 12"),
            "explanation": f"资产负债表 {item}（最近12个月，需先生成报表）"}
    if re.search(r"(最大|最多|最高|top).*(支出|消费|花费)|大额支出", q, re.I):
        return {"sql": (
            "SELECT trade_time AS 时间, category AS 分类, counterparty AS 对方, goods AS 商品, "
            f"amount AS 金额 FROM transactions WHERE direction='EXPENSE' AND {mf} "
            "ORDER BY amount DESC LIMIT 10"),
            "explanation": f"{mtxt}金额最大的10笔支出"}
    if re.search(r"多少笔|笔数|交易次数", q):
        return {"sql": (
            "SELECT direction AS 方向, COUNT(*) AS 笔数, ROUND(SUM(amount),2) AS 金额 "
            f"FROM transactions WHERE {mf} GROUP BY direction ORDER BY direction"),
            "explanation": f"{mtxt}各方向交易笔数与金额"}
    if re.search(r"收入|支出|收支|花了|花销|赚|结余", q):
        return {"sql": (
            "SELECT direction AS 方向, ROUND(SUM(amount),2) AS 金额 "
            f"FROM transactions WHERE direction IN ('INCOME','EXPENSE') AND {mf} "
            "GROUP BY direction ORDER BY direction"),
            "explanation": f"{mtxt}收入/支出总额（TRANSFER/FILTERED 不计；退款调整含在 INCOME 中需留意）"}
    if re.search(r"决策|购买|买过|NPV|持有成本", q, re.I):
        return {"sql": (
            "SELECT decision_id, kind AS 类型, conclusion AS 结论, created_at AS 时间 "
            "FROM decision_log ORDER BY created_at DESC, decision_id LIMIT 20"),
            "explanation": "最近的量化决策留痕"}
    if re.search(r"持仓|仓位|配置", q):
        return {"sql": (
            "SELECT asset_class AS 资产类别, market_value AS 市值, as_of_date AS 日期 "
            "FROM holdings WHERE as_of_date=(SELECT max(as_of_date) FROM holdings) "
            "ORDER BY market_value DESC"),
            "explanation": "最新持仓快照"}
    if re.search(r"行为|偏差|冲动|提示|警告", q):
        return {"sql": (
            "SELECT kind AS 类型, severity AS 级别, advice AS 建议, detected_at AS 时间 "
            "FROM behavior_flags WHERE resolved=FALSE ORDER BY detected_at DESC LIMIT 20"),
            "explanation": "未处理的行为偏差提示"}
    if re.search(r"折旧|净值.*资产|资产.*净值", q):
        return {"sql": (
            "SELECT d.asset_id, f.name AS 资产, d.month AS 月份, d.dep_amount AS 月折旧, "
            "d.net_value AS 账面净值 FROM depreciation_schedule d "
            "JOIN fixed_assets f ON f.asset_id=d.asset_id ORDER BY d.month DESC, d.asset_id LIMIT 50"),
            "explanation": "固定资产折旧与账面净值（最近记录）"}
    return None


_OFFLINE_HELP = ("离线规则暂无法理解该问题。可尝试：某月支出分类占比 / 某月收入支出 / 净资产 / "
                 "工资 / 最大支出 / 交易笔数 / 决策记录 / 持仓 / 行为提示 / 折旧。"
                 "设置 DEEPSEEK_API_KEY 后可支持任意自然语言查询。")


def ask(question: str, conn=None, db_path=None, use_llm: bool = True,
        max_rows: int = 500) -> dict:
    """自然语言查询入口。返回结构化结果 + 所用 SQL + 来源 + 解读。"""
    from .db import connect
    own = conn is None
    if own:
        conn = connect(db_path, read_only=True)
    try:
        sql, source, explanation = None, None, None
        if use_llm and llm.available():
            try:
                prompt = f"{SCHEMA_CONTEXT}\n\n用户问题：{question}"
                candidate = _extract_sql(llm.chat(prompt, system=_SYSTEM))
                run_guarded(candidate, conn=conn, max_rows=max_rows)  # 先过闸再采纳
                sql, source = candidate, "llm"
                explanation = "DeepSeek 生成 SQL（已过只读安全闸，可复核）"
            except Exception:
                sql = None  # LLM 失败/被安全闸拒绝 → 降级离线
        if sql is None:
            hit = offline_sql(question, conn)
            if hit is None:
                return {"ok": False, "question": question, "source": "offline_rule",
                        "error": _OFFLINE_HELP, "assumptions": ["离线模式仅覆盖固定问题模式"]}
            sql, source, explanation = hit["sql"], "offline_rule", hit["explanation"]
        result = run_guarded(sql, conn=conn, max_rows=max_rows)
        interp = f"{explanation}；返回 {result['row_count']} 行。"
        if result["rows"]:
            interp += f"首行：{result['rows'][0]}"
        return {"ok": True, "question": question, "source": source,
                "explanation": explanation, "interpretation": interp,
                "assumptions": ["SQL 经只读安全闸（单条SELECT/表白名单/行数上限）",
                                "收支口径排除内部划转与已过滤流水"],
                **result}
    finally:
        if own:
            conn.close()
