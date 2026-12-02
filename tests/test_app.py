"""S6 验证：Streamlit 看板无头冒烟测试（streamlit.testing.v1.AppTest）。

不启动浏览器即可验证：页面渲染无异常、指标卡数值正确、决策/风险按钮可交互。
运行：.venv\\Scripts\\python.exe -m pytest tests/test_app.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from streamlit.testing.v1 import AppTest

from samples.make_ledger_demo import seed as seed_ledger
from samples.make_portfolio_demo import make_demo as seed_portfolio
from samples.make_samples import make_all
from selfcfo.db import connect, init_db
from selfcfo.ingest.cli import import_files

APP = str(Path(__file__).resolve().parents[1] / "app.py")


@pytest.fixture()
def demo_db(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    path = tmp_path / "app.duckdb"
    conn = connect(path)
    init_db(conn)
    files = make_all(tmp_path / "samples")
    import_files([str(files["alipay_new"]), str(files["alipay_old"]), str(files["wechat"])],
                 conn=conn, use_llm=False)
    seed_ledger(conn)
    seed_portfolio(conn)
    conn.close()
    return str(path)


def _app(db_path: str) -> AppTest:
    at = AppTest.from_file(APP, default_timeout=120)
    at.session_state["db_path"] = db_path
    return at


def _btn(at: AppTest, label: str):
    return next(b for b in at.button if b.label == label)


def test_app_empty_db_renders(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    path = tmp_path / "empty.duckdb"
    conn = connect(path)
    init_db(conn)
    conn.close()
    at = _app(str(path)).run()
    assert not at.exception
    # 空库时概览页给出引导而非崩溃
    assert any("还没有数据" in str(x.value) for x in at.info)


def test_app_overview_metrics(demo_db):
    at = _app(demo_db).run()
    assert not at.exception
    vals = {m.label: m.value for m in at.metric}
    assert vals.get("净资产") == "44,835.65 元"
    assert vals.get("净储蓄率") == "71.7%"
    assert "应急资金可撑" in vals


def test_app_npv_button(demo_db):
    at = _app(demo_db).run()
    _btn(at, "计算 NPV / IRR").click().run()
    assert not at.exception
    assert any("NPV" in str(x.value) for x in list(at.success) + list(at.warning))


def test_app_holding_button(demo_db):
    at = _app(demo_db).run()
    _btn(at, "计算持有成本并给出结论").click().run()
    assert not at.exception
    texts = [str(x.value) for x in list(at.success) + list(at.warning) + list(at.error)]
    assert any(("现在买" in t or "延迟买" in t or "不建议买" in t) for t in texts)


def test_app_installment_button(demo_db):
    at = _app(demo_db).run()
    _btn(at, "比较分期与全款").click().run()
    assert not at.exception
    assert any("分期" in str(x.value) or "全款" in str(x.value) for x in at.info)


def test_app_var_stress_rebalance_buttons(demo_db):
    at = _app(demo_db).run()
    _btn(at, "计算 VaR（95% / 99%）").click().run()
    assert not at.exception
    labels = [m.label for m in at.metric]
    assert any("VaR" in l for l in labels)
    _btn(at, "运行三预设场景").click().run()
    assert not at.exception
    _btn(at, "检查偏离（目标=最大夏普组合）").click().run()
    assert not at.exception
    texts = [str(x.value) for x in list(at.warning) + list(at.success)]
    assert any("再平衡" in t or "偏离" in t for t in texts)


def test_app_sidebar_nl_query(demo_db):
    at = _app(demo_db).run()
    at.sidebar.text_input[1].set_value("2024年3月支出分类占比").run()
    next(b for b in at.sidebar.button if b.label == "查询").click().run()
    assert not at.exception
    assert any("offline_rule" in str(x.value) for x in at.sidebar.caption)
