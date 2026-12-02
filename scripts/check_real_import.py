"""临时核查脚本：真实账单导入后的月度指标与分类质量（用完可删）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from selfcfo.db import connect, query_df
from selfcfo.accounting import generate_range, summary

conn = connect()
generate_range(conn, "2026-09", "2026-11")
for m in ["2026-09", "2026-10", "2026-11"]:
    s = summary(conn, m)
    print(m, "net_worth=", s["net_worth"], "save_rate=", s["net_savings_rate"],
          "opCF=", s["operating_net_cashflow"], "gap=", s["cashflow_gap"])
print(query_df(
    "SELECT strftime(trade_time,'%Y-%m') m, direction, COUNT(*) n, ROUND(SUM(amount),2) amt "
    "FROM transactions WHERE trade_time >= '2026-09-01' GROUP BY 1,2 ORDER BY 1,2",
    conn=conn).to_string(index=False))
print(query_df(
    "SELECT category, COUNT(*) n, ROUND(SUM(amount),2) amt FROM transactions "
    "WHERE direction='EXPENSE' AND trade_time>='2026-09-01' GROUP BY 1 ORDER BY amt DESC",
    conn=conn).to_string(index=False))
print(query_df(
    "SELECT category_source, COUNT(*) n FROM transactions "
    "WHERE trade_time>='2026-09-01' GROUP BY 1", conn=conn).to_string(index=False))
print(query_df(
    "SELECT counterparty, goods, raw_type, category FROM transactions "
    "WHERE trade_time>='2026-09-01' AND category IN ('未分类','其他支出','其他收入') LIMIT 20",
    conn=conn).to_string(index=False))
print(query_df(
    "SELECT counterparty, goods, COUNT(*) n, ROUND(SUM(amount),2) amt FROM transactions "
    "WHERE category='教育学习' AND trade_time>='2026-09-01' GROUP BY 1,2 ORDER BY amt DESC LIMIT 12",
    conn=conn).to_string(index=False))
print(query_df(
    "SELECT raw_type, COUNT(*) n FROM transactions WHERE trade_time>='2026-09-01' "
    "GROUP BY 1 ORDER BY n DESC", conn=conn).to_string(index=False))
conn.close()
