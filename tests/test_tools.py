"""S5 验证：工具注册/调度、Text-to-SQL 离线降级、SQL 安全闸攻防、报告生成。

运行：.venv\\Scripts\\python.exe -m pytest tests/test_tools.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from samples.make_ledger_demo import seed as seed_ledger
from samples.make_portfolio_demo import make_demo as seed_portfolio
from samples.make_samples import make_all
from selfcfo.db import connect, init_db
from selfcfo.sql_guard import SQLGuardError, guard_select, run_guarded
from selfcfo.tools import call_tool, list_tools


@pytest.fixture()
def db(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)   # 强制离线路径
    path = tmp_path / "t.duckdb"
    conn = connect(path)
    init_db(conn)
    conn.close()
    return str(path)


@pytest.fixture()
def db_with_bills(db, tmp_path):
    files = make_all(tmp_path / "samples")
    out = call_tool("import_bills", {"paths": [str(files["alipay_new"]),
                                               str(files["wechat"])],
                                     "use_llm": False, "db_path": db})
    assert out["ok"], out
    return db


# ---------- 注册与调度 ----------

def test_required_tools_registered():
    names = {t["name"] for t in list_tools()}
    assert {"import_bills", "query_finance", "npv_decision",
            "portfolio_optimize", "var_risk", "generate_report"} <= names
    for t in list_tools():
        assert t["parameters"]["type"] == "object"


def test_unknown_tool_and_missing_params():
    assert call_tool("no_such_tool")["ok"] is False
    out = call_tool("npv_decision", {"name": "x"})
    assert out["ok"] is False and "cashflows" in out["error"]


# ---------- 各工具 ----------

def test_import_bills_tool(db, tmp_path):
    files = make_all(tmp_path / "s")
    out = call_tool("import_bills", {"paths": [str(files["alipay_new"])],
                                     "use_llm": False, "db_path": db})
    assert out["ok"]
    st = out["data"]["files"][0]
    assert st["rows_inserted"] == 12 and st["rows_dup"] == 1


def test_npv_tool_handcalc(db):
    out = call_tool("npv_decision", {"name": "培训", "cashflows": [[0, -1000], [1, 600], [2, 600]],
                                     "rate_annual": 0.10, "db_path": db})
    assert out["ok"]
    assert out["data"]["npv"] == pytest.approx(41.32, abs=0.01)
    assert "可接受" in out["interpretation"]


def test_holding_tool(db):
    out = call_tool("holding_decision", {"name": "笔记本", "category": "laptop", "price": 8000,
                                         "hold_months": 24, "rate_annual": 0.0, "db_path": db})
    assert out["ok"]
    assert out["data"]["conclusion"] == "延迟买"      # c=25% ∈ (20%,35%]，非刚需


def test_query_finance_summary(db_with_bills):
    out = call_tool("query_finance", {"db_path": db_with_bills})
    assert out["ok"]
    assert out["data"]["net_worth"] is not None
    assert "净资产" in out["interpretation"]


def test_text2sql_offline_category_share(db_with_bills):
    out = call_tool("query_finance", {"question": "2024年3月支出分类占比", "db_path": db_with_bills})
    assert out["ok"], out
    assert out["data"]["source"] == "offline_rule"
    rows = out["data"]["rows"]
    assert rows and sum(r["占比pct"] for r in rows) == pytest.approx(100.0, abs=0.1)
    assert "SELECT" in out["data"]["sql"]


def test_text2sql_unmatched_question(db_with_bills):
    out = call_tool("query_finance", {"question": "今天天气怎么样", "db_path": db_with_bills})
    assert out["ok"] is False
    assert "DEEPSEEK_API_KEY" in out["error"]


def test_portfolio_var_stress_rebalance_tools(db):
    conn = connect(db)
    seed_portfolio(conn)
    conn.close()
    opt = call_tool("portfolio_optimize", {"db_path": db})
    assert opt["ok"]
    assert sum(opt["data"]["max_sharpe"]["weights"]) == pytest.approx(1.0, abs=1e-5)
    var = call_tool("var_risk", {"db_path": db})
    assert var["ok"] and var["data"]["results"]["95%"]["var_amount"] > 0
    stress = call_tool("stress_test", {"month": "2024-03", "db_path": db})
    assert stress["ok"]
    assert stress["data"]["scenarios"]["股市暴跌"]["net_worth_impact"] == -14850.0
    reb = call_tool("rebalance_check", {"db_path": db})
    assert reb["ok"] and reb["data"]["triggered"]


def test_var_tool_without_data_guidance(db):
    out = call_tool("var_risk", {"db_path": db})
    assert out["ok"] is False and "make_portfolio_demo" in out["error"]


def test_report_tool(db_with_bills):
    conn = connect(db_with_bills)
    seed_ledger(conn)
    conn.close()
    out = call_tool("generate_report", {"month": "2024-03", "db_path": db_with_bills})
    assert out["ok"], out
    md = out["data"]["markdown"]
    assert "净资产" in md and "假设与口径" in md and "行为偏差提示" in md
    assert out["data"]["ai_note"] is None            # 离线无 LLM 解读


def test_tool_determinism(db):
    p = {"name": "x", "cashflows": [[0, -500], [1, 600]], "rate_annual": 0.05, "db_path": db}
    assert call_tool("npv_decision", p) == call_tool("npv_decision", p)


# ---------- SQL 安全闸攻防 ----------

@pytest.mark.parametrize("bad", [
    "DROP TABLE transactions",
    "SELECT 1; DELETE FROM transactions",
    "SELECT 1;DROP TABLE transactions;--",
    "ATTACH 'other.db' AS o",
    "COPY transactions TO 'out.csv'",
    "PRAGMA database_list",
    "INSERT INTO settings VALUES ('k','v')",
    "UPDATE transactions SET amount=0",
    "SELECT * FROM read_csv('x.csv')",
    "SELECT * FROM information_schema.tables",
    "WITH x AS (DELETE FROM transactions RETURNING *) SELECT * FROM x",
    "SELECT * FROM transactions WHERE 1=1 /*x*/; INSTALL httpfs",
    "EXPORT DATABASE 'dump'",
    "CALL pragma_version()",
])
def test_guard_rejects(bad):
    with pytest.raises(SQLGuardError):
        guard_select(bad)


def test_guard_accepts_and_caps():
    assert guard_select("SELECT * FROM transactions").endswith("LIMIT 500")
    assert "LIMIT 500" in guard_select("SELECT * FROM transactions LIMIT 99999")
    # 字符串字面量里的关键字不误伤
    ok = guard_select("SELECT * FROM transactions WHERE note='DROP TABLE x'")
    assert "DROP TABLE x" in ok
    # 合法 WITH...SELECT
    guard_select("WITH t AS (SELECT * FROM transactions) SELECT COUNT(*) FROM t")


def test_run_guarded_readonly(db_with_bills):
    res = run_guarded("SELECT COUNT(*) AS n FROM transactions", db_path=db_with_bills)
    assert res["rows"][0]["n"] == 24                 # 12 alipay + 12 wechat
    with pytest.raises(SQLGuardError):
        run_guarded("DELETE FROM transactions", db_path=db_with_bills)
