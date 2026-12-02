"""Self CFO · Streamlit 交互看板（S6，第一阶段 MVP 闭环）

运行：.venv\\Scripts\\streamlit.exe run app.py
四个功能区：账单上传 / 财务概览 / 消费决策计算器 / 资产配置分析；侧栏含自然语言查询。
所有计算调用 selfcfo 引擎，结论附公式与假设；本看板不执行任何交易。
"""
from __future__ import annotations

import tempfile
from contextlib import contextmanager
from pathlib import Path

import pandas as pd
import streamlit as st

from selfcfo import text2sql
from selfcfo.accounting import balance_sheet, generate_month, summary
from selfcfo.config import SETTINGS
from selfcfo.db import connect, init_db, query_df
from selfcfo.decision import (DEFAULT_HOLD_MONTHS, MARKET_CURVES, decide_holding,
                              decide_npv, installment_analysis)
from selfcfo.ingest.cli import import_files
from selfcfo.portfolio import (check_rebalance, optimize_from_db, run_stress,
                               seed_defaults, seed_scenarios, var_from_db)
from selfcfo.report import build_report

st.set_page_config(page_title="Self CFO · 个人量化财务", page_icon="🧮", layout="wide")
# 指标卡数值完整显示（默认字号在窄列下会截断长金额，违背透明原则）
st.markdown(
    "<style>[data-testid='stMetricValue']{font-size:1.25rem;white-space:nowrap;}</style>",
    unsafe_allow_html=True,
)

CATEGORY_LABELS = {"laptop": "笔记本", "phone": "手机", "tablet": "平板", "monitor": "显示器",
                   "camera": "相机", "appliance": "家电", "furniture": "家具",
                   "digital_other": "其他数码", "other": "其他"}


@contextmanager
def db_conn(read_only: bool = False):
    """每次操作独立连接，避免跨 rerun 共享 DuckDB 连接。"""
    path = st.session_state.get("db_path") or SETTINGS.db_path
    conn = connect(path, read_only=read_only)
    try:
        if not read_only:
            init_db(conn)
        yield conn
    finally:
        conn.close()


def available_months(conn) -> list[str]:
    df = query_df("""
        SELECT DISTINCT m FROM (
            SELECT strftime(trade_time,'%Y-%m') AS m FROM transactions
            UNION SELECT month FROM account_snapshots
        ) ORDER BY m""", conn=conn)
    return df["m"].tolist()


def show_assumptions(result: dict):
    with st.expander("📐 公式 / 计算过程 / 假设前提（可追溯）"):
        if result.get("formula"):
            st.code(result["formula"], language="text")
        steps = result.get("steps")
        if isinstance(steps, list):
            st.dataframe(pd.DataFrame(steps), hide_index=True)
        elif isinstance(steps, dict):
            st.json(steps)
        for a in result.get("assumptions", []):
            st.caption(f"• {a}")


# ============================ 侧栏 ============================
with st.sidebar:
    st.title("🧮 Self CFO")
    st.caption("100% 本地 · DuckDB 单文件 · 规则优先，LLM 可选增强")
    st.text_input("数据库路径", value=SETTINGS.db_path, key="db_path")
    st.caption(f"DeepSeek API：{'✅ 已配置（分类修正/Text-to-SQL/报告解读）' if SETTINGS.llm_enabled else '⚪ 未配置（离线模式，全功能可用）'}")

    if st.button("🚀 注入演示数据（样例账单+台账+组合）", use_container_width=True):
        from samples.make_ledger_demo import seed as seed_ledger
        from samples.make_portfolio_demo import make_demo as seed_portfolio
        from samples.make_samples import make_all
        out = Path("data/demo_samples")
        files = make_all(out)
        stats = import_files([str(files["alipay_new"]), str(files["alipay_old"]),
                              str(files["wechat"])], use_llm=False,
                             db_path=st.session_state.get("db_path") or SETTINGS.db_path)
        with db_conn() as conn:
            seed_ledger(conn)
            seed_portfolio(conn)
        inserted = sum(s.get("rows_inserted", 0) for s in stats)
        st.success(f"演示数据就绪：新入库 {inserted} 行（重复文件自动跳过）")

    st.divider()
    st.subheader("🤖 自然语言查询")
    q = st.text_input("问一句话（离线走规则，配置密钥走 LLM）",
                      placeholder="例如：2024年3月支出分类占比")
    if st.button("查询", use_container_width=True) and q.strip():
        try:
            with db_conn(read_only=True) as conn:
                ans = text2sql.ask(q.strip(), conn=conn)
            if ans["ok"]:
                st.caption(f"路径：{ans['source']} ｜ {ans['explanation']}")
                st.code(ans["sql"], language="sql")
                st.dataframe(pd.DataFrame(ans["rows"]), hide_index=True)
            else:
                st.warning(ans.get("error", "无法回答"))
        except Exception as e:  # noqa: BLE001
            st.error(f"查询失败：{e}")

# ============================ 主区 ============================
tab_upload, tab_overview, tab_decision, tab_portfolio = st.tabs(
    ["📥 账单上传", "📊 财务概览", "🧮 消费决策计算器", "📈 资产配置分析"])

# ---------- Tab 1：账单上传 ----------
with tab_upload:
    st.subheader("支付宝 / 微信官方导出账单（CSV / Excel）")
    st.caption("自动识别平台与编码（支付宝GBK/微信UTF-8）、表头偏移；三级去重；"
               "内部转账/理财申赎不计收支；全额退款过滤、部分退款按净额。")
    ups = st.file_uploader("拖入账单文件（可多选）", type=["csv", "xlsx", "xls"],
                           accept_multiple_files=True)
    use_llm = st.checkbox("用 DeepSeek 修正低置信度分类（需已配置密钥，失败自动降级）",
                          value=False)
    if st.button("开始导入", type="primary") and ups:
        with tempfile.TemporaryDirectory() as td:
            paths = []
            for f in ups:
                p = Path(td) / f.name
                p.write_bytes(f.getvalue())
                paths.append(str(p))
            stats = import_files(paths, use_llm=use_llm,
                                 db_path=st.session_state.get("db_path") or SETTINGS.db_path)
        st.dataframe(pd.DataFrame(stats), hide_index=True)
        st.success("导入完成。切到「财务概览」查看结果。")
    elif ups:
        st.info(f"已选择 {len(ups)} 个文件，点击「开始导入」。")

    with st.expander("ℹ️ 清洗口径"):
        st.markdown(
            "- **去重**：文件SHA256 → 平台+交易单号 → 时间+金额+对方指纹；重复导入新增 0 行。\n"
            "- **过滤**：交易关闭/失败等无效状态；全额退款。\n"
            "- **内部划转**（不计收支）：余额宝/零钱通/理财通申赎、信用卡/花呗还款、提现/充值。\n"
            "- **退款**：部分退款按净额入账并冲减原支出分类。\n"
            "- **分类**：平台分类映射 → 关键词规则 →（可选）LLM 修正，来源逐行留痕。")

# ---------- Tab 2：财务概览 ----------
with tab_overview:
    with db_conn() as conn:
        months = available_months(conn)
    if not months:
        st.info("还没有数据：先在「账单上传」导入账单，或用侧栏「注入演示数据」。")
    else:
        month = st.selectbox("报表月份", months, index=len(months) - 1)
        with db_conn() as conn:
            generate_month(conn, month)          # 幂等：折旧+三表+行为检测
            s = summary(conn, month)
            flags = query_df(
                "SELECT kind, severity, advice FROM behavior_flags "
                "WHERE COALESCE(json_extract_string(evidence_json,'$.month'), "
                "      substr(json_extract_string(evidence_json,'$.date'),1,7))=? "
                "AND resolved=FALSE ORDER BY severity", [month], conn=conn)
            trend = query_df("""
                SELECT strftime(trade_time,'%Y-%m') AS 月份,
                       SUM(CASE WHEN direction='INCOME' THEN amount ELSE 0 END) AS 收入,
                       SUM(CASE WHEN direction='EXPENSE' THEN amount ELSE 0 END) AS 支出
                FROM transactions WHERE direction IN ('INCOME','EXPENSE')
                GROUP BY 1 ORDER BY 1""", conn=conn)
            cat = query_df("""
                SELECT category AS 分类, ROUND(SUM(amount),2) AS 金额
                FROM transactions WHERE direction='EXPENSE'
                  AND strftime(trade_time,'%Y-%m')=?
                GROUP BY 1 ORDER BY 金额 DESC""", [month], conn=conn)
            nw_rows = [{"月份": m, "净资产": balance_sheet(conn, m)["lines"].get("净资产", 0.0)}
                       for m in months]
            report = build_report(conn, month)

        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("净资产", f"{s['net_worth']:,.2f} 元")
        sr = s["net_savings_rate"]
        c2.metric("净储蓄率", f"{sr:.1%}" if sr is not None else "—")
        c3.metric("经营净现金流", f"{s['operating_net_cashflow']:,.2f} 元")
        em = s["emergency_fund_months"]
        c4.metric("应急资金可撑", f"{em:.1f} 个月" if em is not None else "—")
        c5.metric("实际无风险利率", f"{s['real_risk_free_annual']:.2%}")

        g1, g2 = st.columns(2)
        with g1:
            st.markdown("**收支趋势（月度）**")
            st.bar_chart(trend.set_index("月份")[["收入", "支出"]])
        with g2:
            st.markdown(f"**{month} 支出分类占比（金额）**")
            if not cat.empty:
                st.bar_chart(cat.set_index("分类")["金额"])
            else:
                st.caption("本月无支出记录")
        st.markdown("**净资产走势（含固定资产账面净值）**")
        st.line_chart(pd.DataFrame(nw_rows).set_index("月份"))

        if not flags.empty:
            st.markdown("**⚠️ 行为偏差提示**")
            for _, r in flags.iterrows():
                (st.warning if r["severity"] == "warn" else st.info)(
                    f"[{r['kind']}] {r['advice']}")

        with st.expander("📄 三表明细（利润表 / 现金流量表 / 资产负债表）"):
            t1, t2, t3 = st.tabs(["利润表", "现金流量表", "资产负债表"])
            with db_conn(read_only=True) as conn:
                for t, typ in ((t1, "income"), (t2, "cashflow"), (t3, "balance")):
                    with t:
                        df = query_df(
                            "SELECT line_item AS 项目, amount AS 金额 FROM statement_lines "
                            "WHERE statement_type=? AND month=? ORDER BY line_item",
                            [typ, month], conn=conn)
                        st.dataframe(df, hide_index=True)
        if report["ok"]:
            st.download_button("⬇️ 下载月度报告（Markdown）", report["markdown"],
                               file_name=f"selfcfo_report_{month}.md", mime="text/markdown")

# ---------- Tab 3：消费决策计算器 ----------
with tab_decision:
    d1, d2, d3 = st.tabs(["NPV / IRR", "分期 vs 全款", "大件持有成本"])

    with d1:
        name = st.text_input("项目名", "示例：培训课程", key="npv_name")
        cf_df = st.data_editor(pd.DataFrame({"时点t(年)": [0.0, 1.0, 2.0],
                                             "现金流(元)": [-5000.0, 3000.0, 3000.0]}),
                               num_rows="dynamic", key="npv_cfs", hide_index=True)
        rate_txt = st.text_input("年折现率（小数；填 auto 用默认实际利率）", "auto", key="npv_rate")
        if st.button("计算 NPV / IRR", type="primary", key="npv_go"):
            try:
                rate = None if rate_txt.strip().lower() == "auto" else float(rate_txt)
                cfs = [[float(r["时点t(年)"]), float(r["现金流(元)"])]
                       for _, r in cf_df.iterrows()]
                with db_conn() as conn:
                    res = decide_npv(conn, name=name, cashflows=cfs, rate_annual=rate)
                (st.success if res["npv"] > 0 else st.warning)(res["conclusion"])
                m1, m2, m3 = st.columns(3)
                m1.metric("NPV", f"{res['npv']:,.2f} 元")
                m2.metric("折现率(实际口径)", f"{res['rate_annual']:.4%}")
                m3.metric("IRR", ", ".join(f"{x:.2%}" for x in res["irrs"]) or "无实根")
                for w in res["warnings"]:
                    st.warning(w)
                show_assumptions(res)
            except Exception as e:  # noqa: BLE001
                st.error(f"计算失败：{e}")

    with d2:
        i1, i2 = st.columns(2)
        with i1:
            iname = st.text_input("商品名", "示例：手机", key="inst_name")
            price = st.number_input("价格(元)", 1.0, 1e7, 6000.0, key="inst_price")
            nper = st.number_input("期数", 1, 60, 12, key="inst_n")
        with i2:
            fee = st.number_input("每期手续费(元)", 0.0, 1e5, 30.0, key="inst_fee")
            down = st.number_input("首付(元)", 0.0, 1e7, 0.0, key="inst_down")
            pm = st.number_input("每期间隔(月)", 1, 12, 1, key="inst_pm")
        if st.button("比较分期与全款", type="primary", key="inst_go"):
            try:
                with db_conn() as conn:
                    res = installment_analysis(conn, name=iname, price=price, n_periods=int(nper),
                                               fee_per_period=fee, down_payment=down,
                                               period_months=int(pm))
                st.info(res["conclusion"])
                m1, m2, m3 = st.columns(3)
                m1.metric("每期还款", f"{res['payment_per_period']:,.2f} 元")
                ea = res["effective_annual_financing_cost"]
                m2.metric("真实年化融资成本", f"{ea:.2%}" if ea is not None else "多根/无根")
                m3.metric("分期现值 − 全款现值", f"{res['pv_difference']:,.2f} 元")
                show_assumptions(res)
            except Exception as e:  # noqa: BLE001
                st.error(f"计算失败：{e}")

    with d3:
        h1, h2 = st.columns(2)
        with h1:
            hname = st.text_input("商品名", "示例：笔记本", key="hold_name")
            cat_key = st.selectbox("品类（市场残值曲线）", list(MARKET_CURVES.keys()),
                                   format_func=lambda k: CATEGORY_LABELS.get(k, k), key="hold_cat")
            hprice = st.number_input("价格(元)", 1.0, 1e7, 8000.0, key="hold_price")
            hold_m = st.number_input("预期持有(月)", 1, 120,
                                     DEFAULT_HOLD_MONTHS.get(cat_key, 36), key="hold_m")
        with h2:
            g_pct = st.number_input("预期年涨幅%（保守默认0）", -50.0, 100.0, 0.0, key="hold_g")
            maint = st.number_input("持有期维护费合计(元)", 0.0, 1e6, 0.0, key="hold_maint")
            need = st.checkbox("当前刚需（启用容忍带）", key="hold_need")
            cash_txt = st.text_input("可用资金(元；留空=不限)", "", key="hold_cash")
            anchor_txt = st.text_input("锚定原价(元；留空=无，用于锚定效应检测)", "", key="hold_anchor")
        if st.button("计算持有成本并给出结论", type="primary", key="hold_go"):
            try:
                with db_conn() as conn:
                    res = decide_holding(
                        conn, name=hname, category=cat_key, price=hprice,
                        hold_months=int(hold_m), expected_price_growth=g_pct / 100.0,
                        maintenance=maint, need_now=need,
                        available_cash=float(cash_txt) if cash_txt.strip() else None,
                        anchor_price=float(anchor_txt) if anchor_txt.strip() else None)
                box = {"现在买": st.success, "延迟买": st.warning, "不建议买": st.error}
                box[res["conclusion"]](f"**{res['conclusion']}** ｜ {res['reason']}")
                b = res["steps"]
                m1, m2, m3, m4 = st.columns(4)
                m1.metric("期末残值", f"{b['resale_value']:,.2f} 元")
                m2.metric("年化净持有成本", f"{b['annualized_net_holding_cost']:,.2f} 元")
                m3.metric("年化成本率 c", f"{b['annualized_cost_ratio']:.2%}")
                m4.metric("折旧成本", f"{b['depreciation_cost']:,.2f} 元")
                for w in res["warnings"]:
                    st.warning(w)
                if res.get("behavior_flag"):
                    st.warning(f"🧠 行为提示：{res['behavior_flag'].get('advice', '')}")
                st.markdown("**单因素敏感性**")
                st.dataframe(pd.DataFrame(res["sensitivity"]), hide_index=True)
                show_assumptions(res)
            except Exception as e:  # noqa: BLE001
                st.error(f"计算失败：{e}")

# ---------- Tab 4：资产配置分析 ----------
with tab_portfolio:
    st.caption("仅做多、无杠杆、无交易成本的均值-方差框架；参数为保守假设而非预测。"
               "本页只输出配置建议，不执行任何交易。")
    p1, p2 = st.tabs(["有效前沿与最优组合", "VaR / 压力测试 / 再平衡"])

    with p1:
        if st.button("初始化/检查默认资产池", key="mpt_seed"):
            with db_conn() as conn:
                seed_defaults(conn)
            st.success("默认资产池就绪（可在 asset_pool/corr_matrix 表中覆盖为自己的假设）")
        try:
            with db_conn(read_only=True) as conn:
                opt = optimize_from_db(conn)
        except Exception as e:  # noqa: BLE001
            st.info(f"资产池为空或参数无效：{e}。点击上方按钮注入默认假设。")
            opt = None
        if opt:
            fr = pd.DataFrame(opt["frontier"])
            pts = fr[["vol_annual", "expected_return_annual"]].copy()
            pts["类型"] = "有效前沿"
            for key, label in (("min_variance", "最小方差"), ("max_sharpe", "最大夏普")):
                pt = opt[key]
                pts.loc[len(pts)] = [pt["vol_annual"], pt["expected_return_annual"], label]
            st.scatter_chart(pts, x="vol_annual", y="expected_return_annual", color="类型")
            st.caption("横轴：年化波动率 ｜ 纵轴：年化期望收益（原生图表，无额外依赖）")
            wdf = pd.DataFrame({"资产": opt["assets"],
                                "最小方差权重": opt["min_variance"]["weights"],
                                "最大夏普权重": opt["max_sharpe"]["weights"]})
            st.dataframe(wdf, hide_index=True)
            a, b = st.columns(2)
            a.metric("最小方差组合波动", f"{opt['min_variance']['vol_annual']:.2%}")
            b.metric("最大夏普比率", f"{opt['max_sharpe']['sharpe']:.4f}")
            show_assumptions(opt)

    with p2:
        v1, v2 = st.columns(2)
        with v1:
            st.markdown("**历史模拟 VaR**")
            pv = st.number_input("组合价值(元)", 0.0, 1e9, 80000.0, key="var_value")
            if st.button("计算 VaR（95% / 99%）", key="var_go"):
                try:
                    with db_conn(read_only=True) as conn:
                        vr = var_from_db(conn, portfolio_value=pv)
                    for conf, r in vr["results"].items():
                        st.metric(f"{conf} VaR（单期）",
                                  f"{r['var_amount']:,.2f} 元（{r['var_rate']:.2%}）")
                        st.caption(f"ES：{r['es_amount']:,.2f} 元 ｜ 样本 {vr['sample_range']}")
                    show_assumptions(vr)
                except Exception as e:  # noqa: BLE001
                    st.info(f"{e}（可先运行 samples/make_portfolio_demo.py 注入演示收益序列）")
        with v2:
            st.markdown("**压力测试**")
            if st.button("运行三预设场景", key="stress_go"):
                try:
                    with db_conn() as conn:
                        seed_scenarios(conn)
                        sr = run_stress(conn)
                    for name, sc in sr["scenarios"].items():
                        with st.expander(f"🌪️ {name}", expanded=True):
                            st.json({k: v for k, v in sc.items()
                                     if k not in ("formula", "assumptions")})
                            st.caption(sc.get("advice", ""))
                except Exception as e:  # noqa: BLE001
                    st.error(f"压力测试失败：{e}")

        st.divider()
        st.markdown("**再平衡检查**")
        th = st.number_input("偏离阈值（百分点，小数）", 0.01, 0.5,
                             SETTINGS.rebalance_threshold_pp, key="reb_th")
        if st.button("检查偏离（目标=最大夏普组合）", key="reb_go"):
            try:
                with db_conn() as conn:
                    rb = check_rebalance(conn, threshold_pp=th)
                (st.warning if rb["triggered"] else st.success)(rb["advice"])
                classes = sorted(set(rb["current_weights"]) | set(rb["target_weights"]))
                rdf = pd.DataFrame({"资产": classes,
                                    "当前权重": [rb["current_weights"].get(k, 0.0) for k in classes],
                                    "目标权重": [rb["target_weights"].get(k, 0.0) for k in classes],
                                    "偏离": [rb["deviations"].get(k, 0.0) for k in classes]})
                st.dataframe(rdf, hide_index=True)
                if rb["suggested_trades"]:
                    st.markdown("**建议调整金额（仅为建议，不执行）**")
                    st.dataframe(pd.DataFrame(rb["suggested_trades"]), hide_index=True)
                show_assumptions(rb)
            except Exception as e:  # noqa: BLE001
                st.error(f"再平衡检查失败：{e}")

st.divider()
st.caption("⚠️ 本系统仅提供财务分析与决策辅助：不构成投资建议，不推荐具体标的，不执行任何交易。"
           "所有结论基于界面与设置中列明的假设前提。")
