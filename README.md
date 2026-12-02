# Self CFO —— 本地量化财务决策系统（第一阶段 MVP）

100% 本地运行：DuckDB 单文件数据库 + Python 全栈 + Streamlit 看板。
DeepSeek API 为**可选增强**（分类修正/Text-to-SQL/报告润色），无密钥时全部核心功能离线可用。

> 红线：数据不上传任何第三方服务；密钥仅环境变量；只做分析决策辅助，不自动交易、不荐股；
> 所有结论附公式/参数/假设前提。

## 快速开始

```powershell
# 1) 环境（已完成可跳过）
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2) 初始化数据库（幂等）
.\.venv\Scripts\python.exe -m selfcfo.db --init

# 3) 生成脱敏合成样例（有真实账单可跳过）
.\.venv\Scripts\python.exe -m samples.make_samples samples

# 4) 导入账单（一条命令：解析→清洗→去重→入库）
.\.venv\Scripts\python.exe -m selfcfo.ingest.cli samples\alipay_new.csv samples\wechat.csv --no-llm
#    真实账单：把支付宝/微信官方导出的 csv/xlsx 路径传进去即可，自动识别平台与编码

# 5) 验证
.\.venv\Scripts\python.exe -m pytest tests/ -v
```

可选：设置环境变量 `DEEPSEEK_API_KEY` 后去掉 `--no-llm`，低置信度分类自动送 DeepSeek 修正
（温度 0、封闭类别集、失败自动降级回规则结果）。见 `.env.example`。

## 已交付模块

| 模块 | 状态 | 入口 | 验证 |
|---|---|---|---|
| S0 数据库骨架 | ✅ | `python -m selfcfo.db --init` | `tests/test_ingest.py::test_schema_idempotent` |
| S1 账单接入清洗 | ✅ | `python -m selfcfo.ingest.cli <文件>` | `tests/test_ingest.py`（9 用例，含真实账单校准回归） |
| S2 三表核算+折旧 | ✅ | `python -m selfcfo.accounting --month 2024-03`（或 `--range 起 止` / `--latest`） | `tests/test_accounting.py`（8 用例，手工算例对照） |
| S3 采购决策引擎 | ✅ | `python -m selfcfo.decision --demo` | `tests/test_decision.py`（11 用例，手工算例对照） |
| S4 MPT/VaR/压力测试 | ✅ | `python -m selfcfo.portfolio --demo`（先跑 `samples\make_portfolio_demo.py`） | `tests/test_portfolio.py`（11 用例，解析解/手算对照） |
| S5 工具封装+Text-to-SQL | ✅ | `python -m selfcfo.tools --list` / `--ask "2024年3月支出分类占比"` | `tests/test_tools.py`（28 用例，含 SQL 安全闸攻防） |
| S6 Streamlit 看板 | ✅ | `.\.venv\Scripts\streamlit.exe run app.py` | `tests/test_app.py`（7 用例，AppTest 无头冒烟） |

## S1 清洗口径（重要）

- **方向**：`INCOME`/`EXPENSE` 计入收支；`TRANSFER`（余额宝/零钱通申赎、花呗/信用卡还款、
  提现充值等内部划转）不计收支；`FILTERED`（交易关闭/全额退款）忽略。
- **退款**：部分退款按净额入库（`amount = gross - refund`）；微信「退款」收入行标记
  `退款调整`，核算时冲减支出而非虚增收入。
- **收益**：余额宝/零钱通收益发放是真实收入 → `INCOME`（投资收益，投资活动现金流）。
- **去重三级**：整文件 sha256 → 平台+交易单号 → 时间+金额+对方+备注指纹。
  `txn_id` 由去重键确定性派生，重复导入/重算结果完全一致。
- **真实账单校准（2026-12）**：支付宝泛类目「教育培训/生活服务/商业服务」降为低优先
  （校内食堂曾被平台标为「教育培训」），关键词规则优先；新增校园点餐/水控直饮/
  礼品卡/门票/通訊等规则。存量数据用 `python scripts/reclassify.py` 确定性重分类
  （只动 platform/rule 来源，llm/manual 不动）并重生成报表。
- **文件归位**：手工下载的账单放 `data/inbox/`；导入时自动归档到 `data/raw_bills/`
  （sha256 前缀命名），inbox 可清空。
- **分类**：平台分类映射 → 关键词规则（固定顺序）→ DeepSeek 修正（仅低置信度，可选）。
- 原始文件自动归档到 `data/raw_bills/`（仅本地），导入批次统计存 `import_batch` 表。

## S2 核算口径（重要）

- **折旧双轨制**：账面直线法（购入当月起提，末月补差，期末净值=残值）；字典在
  `selfcfo/accounting/assets.py::BOOK_DEPRECIATION`（笔记本36月/手机24月/显示器48月/家电60月…残值率5%，可自定义）。
  决策用市场残值曲线在 S3 交付。
- **利润表**：收入不含「退款调整」（微信退款行冲减支出）；净利润分现金口径与含折旧口径。
- **现金流量表**：直接法经营/投资/筹资；理财申赎按关键词定符号；提现/充值等内部搬家净影响 0 不列示。
- **资产负债表**：流动性取 `account_snapshots` 月末手工快照 + 固定资产账面净值；净资产=资产-负债。
- **指标**：净储蓄率、ROA（月×12 单利年化）、现金流缺口、应急资金月数、Fisher 实际利率。
- **行为纠偏**：深夜(0-5点)支出≥3笔、同日同类支出≥3笔 → `behavior_flags` 提示（确定性、不重复）。
- 演示台账：`python -m samples.make_ledger_demo`（账户/快照/固定资产/合成CPI，幂等；真实使用请手工录入）。

## S3 决策口径（重要）

- **NPV/IRR**：`selfcfo/decision/npv.py`。折现率默认实际无风险利率（Fisher）；IRR 网格扫描+二分法，
  多根全部报告并提示「以 NPV 为准」。分期分析把分期视为贷款求真实年化融资成本（示例：6000元12期每期费30 → 约11.46%/年）。
- **持有成本模型**：`C = (P−R) + P·r·H/12 + M − P·((1+g)^(H/12)−1)`，年化后除以价格得成本率 c。
  R 用市场残值曲线（`decision/depreciation_dict.py`，经验假设可自定义）；g 默认 0（保守）；资金占用按全额 P 单利（保守上界，附平均占用对照）。
- **固定决策阶梯**：超可用资金→不建议买；c<0→现在买；c≤20%→现在买；刚需且c≤35%→现在买(附提示)；c≤35%→延迟买；其余→不建议买。阈值在 `config.py`。
- **可追溯**：每次决策写 `decision_log`（公式/输入/假设/过程/结论/规则版本 s3-v1）；decision_id 由输入确定性派生，重复决策幂等。
- **行为纠偏**：输入锚定价且折扣深度≥30% → `anchoring_discount` 提示（不改变结论本身）。

## S4 配置与风险口径（重要）

- **MPT**：`selfcfo/portfolio/mpt.py`。仅做多（0≤w≤1，Σw=1），scipy SLSQP 固定多起点 → 可复现。
  默认资产池（现金/债券/A股/海外股票/黄金）为保守经验假设，可在 `asset_pool`/`corr_matrix` 表覆盖；
  夏普用名义无风险利率（惯例），输出最小方差/最大夏普/25点有效前沿。只到大类资产，不涉及具体标的。
- **VaR/ES**：历史模拟法，线性插值分位数；`asset_returns` 表存日频收益（演示数据为 seed=42 合成，明确标注）。
  持有期=1样本期，不自动√t外推；VaR 非最大可能损失，ES 给尾部均值。
- **压力测试**：股市暴跌（A股-40%/海外-35%/债+2%/金+5%）、收入中断6个月（近3月均支出×流动性跑道）、
  高通胀（CPI+5pp 持续1年，现金/债券购买力损失）。参数可在 `stress_scenarios` 表覆盖。
- **再平衡**：目标=显式传入 > settings.target_weights > 最大夏普组合；偏离≥5pp 触发建议金额（买卖守恒）；
  偏离≥2×阈值 → `allocation_drift` 行为提示（追涨杀跌的简化代理指标）。**只建议，绝不执行交易。**

## S5 工具层与 Text-to-SQL 口径

- **9 个标准工具**（`selfcfo/tools.py`，JSON Schema 描述，供 Harness/Agent 调度）：
  `import_bills / query_finance / npv_decision / holding_decision / portfolio_optimize /
  var_risk / stress_test / rebalance_check / generate_report`。
  统一输出 `{ok, tool, data, interpretation}`；interpretation 为确定性模板解读（离线可用）。
  调度入口 `call_tool(name, params)`；清单 `list_tools()`。
- **Text-to-SQL 双路径**：有密钥→LLM 生成 SQL（温度0）；无密钥/失败→离线规则匹配常见问题
  （分类占比/月度收支/净资产/工资/最大支出/笔数/决策/持仓/行为提示/折旧）。
- **只读安全闸**（`selfcfo/sql_guard.py`，五层）：单条 SELECT/WITH → 去注释去字符串后禁关键字扫描 →
  FROM/JOIN 表白名单（拒绝 read_csv 等表函数，允许 CTE 名）→ 强制 LIMIT≤500 → EXPLAIN 校验 +
  read_only 连接执行。14 个注入用例全部被拒。
- **报告**（`selfcfo/report.py`）：确定性 Markdown 模板（指标/支出Top5/现金流/行为提示/假设口径），
  可选 LLM 追加解读（不改数字）。

## S6 看板使用（MVP 闭环）

```powershell
.\.venv\Scripts\streamlit.exe run app.py --server.port 8501
# 浏览器打开 http://127.0.0.1:8501
```

- **📥 账单上传**：多选支付宝/微信 csv/xlsx → 自动识别平台/编码/表头偏移 → 清洗去重入库，
  显示逐文件统计（新增/重复/过滤/内部划转/LLM修正）。
- **📊 财务概览**：选月份 → 五指标卡（净资产/净储蓄率/经营净现金流/应急月数/实际利率）+
  收支趋势/分类占比/净资产走势三图 + 行为偏差提示 + 三表明细 + 月度报告下载。
- **🧮 消费决策计算器**：NPV/IRR 现金流编辑器；分期 vs 全款；持有成本模型
  （品类/价格/持有月/预期涨幅/维护费/刚需/可用资金/锚定价）→ 结论 + 敏感性分析 + 公式假设。
- **📈 资产配置分析**：MPT 有效前沿散点图（标记最小方差/最大夏普）+ 权重表；
  VaR 95%/99% + ES；三预设压力场景；再平衡偏离检查（只建议不执行）。
- **侧栏**：数据库路径切换、LLM 状态、一键注入演示数据、自然语言查询（离线规则/LLM 双路径）。
- 图表用 Streamlit 原生组件（bar/line/scatter），**零额外前端依赖**；每次操作独立 DuckDB 连接。

## 目录

```
app.py            Streamlit 看板入口（S6）
selfcfo/          核心包（config/db/schema.sql/ingest/accounting/decision/portfolio/tools/...）
samples/          脱敏合成样例生成器（含手工核算期望值 EXPECTED）
tests/            各模块验证（73 用例）
data/             selfcfo.duckdb + 原始账单归档（本地，勿上传）
PLAN.md           第一阶段完整执行计划
```

## 已确认的默认参数（可在 settings 表覆盖）

- 名义无风险利率 1.5%/年，CPI 2.0%/年 → 实际利率 Fisher ≈ -0.49%（机会成本统一口径）
- 折旧双轨制：账面直线法 + 决策用市场残值曲线
- 预期价格涨幅默认 0（保守）；再平衡阈值 5 个百分点；随机 seed=42
