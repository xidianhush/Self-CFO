"""按月输出支出分类构成与收入明细（真实数据核查用）。用法: python scripts/month_categories.py 2026-11"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from selfcfo.db import connect, query_df  # noqa: E402

month = sys.argv[1] if len(sys.argv) > 1 else "2026-11"
conn = connect()
print(query_df(
    "SELECT category, COUNT(*) n, ROUND(SUM(amount),2) amt FROM transactions "
    "WHERE direction='EXPENSE' AND strftime(trade_time,'%Y-%m')=? "
    "GROUP BY 1 ORDER BY amt DESC", [month], conn=conn).to_string(index=False))
print(query_df(
    "SELECT counterparty, goods, ROUND(amount,2) amt FROM transactions "
    "WHERE direction='INCOME' AND strftime(trade_time,'%Y-%m')=? ORDER BY amt DESC",
    [month], conn=conn).to_string(index=False))
print(query_df(
    "SELECT counterparty, goods, ROUND(amount,2) amt FROM transactions "
    "WHERE direction='EXPENSE' AND strftime(trade_time,'%Y-%m')=? ORDER BY amt DESC LIMIT 8",
    [month], conn=conn).to_string(index=False))
conn.close()