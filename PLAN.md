# Self CFO · 第一阶段执行计划（财务管理 MVP）

> 版本：v1.0 ｜ 状态：待用户确认关键选型后开工
> 红线：100% 本地数据；密钥仅环境变量；只做分析决策辅助，不自动交易、不荐股；所有结论附假设前提，不用绝对化表述。

## 0. 总体架构

```
账单文件(支付宝/微信) ──► 接入清洗层 ──► DuckDB(data/selfcfo.duckdb)
                                          │
              ┌───────────────┬───────────┼──────────────┬─────────────┐
              ▼               ▼           ▼              ▼             ▼
        三表核算引擎     采购决策引擎   配置与风险引擎   行为纠偏      工具封装层
        (折旧/CPI)      (NPV/持有成本) (MPT/VaR/压力)  (规则检测)   (JSON工具+Text-to-SQL)
              └───────────────┴───────────┴──────────────┴─────────────┘
                                          │
                                    Streamlit 看板 (app.py)
                                          │
                              DeepSeek API（可选增强，离线可降级）
```

- 语言：Python 3.11 全栈；数据库：DuckDB 单文件；前端：Streamlit。
- LLM 定位：**增强件而非必需件**。规则引擎保证离线可复现；DeepSeek 只做分类修正、Text-to-SQL、报告润色。无 `DEEPSEEK_API_KEY` 时全部核心功能照常运行。
- 可复现性：所有随机过程固定 seed；决策规则版本化写入 `decision_log`；相同输入→相同输出。

## 1. 目录结构（交付物落点）

```
Self CFO/
├── PLAN.md / README.md / requirements.txt / .env.example(仅说明,不含密钥)
├── app.py                      # Streamlit 看板（S6）
├── selfcfo/
│   ├── config.py               # 环境变量与默认参数（S0）
│   ├── db.py + schema.sql      # DuckDB 连接与表结构（S0）
│   ├── ingest/                 # S1: alipay.py wechat.py normalize.py classify.py cli.py
│   ├── accounting/             # S2: assets.py statements.py metrics.py inflation.py
│   ├── decision/               # S3: npv.py holding_cost.py depreciation_dict.py
│   ├── portfolio/              # S4: mpt.py var.py stress.py rebalance.py
│   ├── behavior.py             # 行为偏差检测（S2 起逐步挂接）
│   ├── llm.py                  # DeepSeek OpenAI 兼容客户端（S1 起）
│   ├── tools.py                # Harness 工具封装 + 只读 Text-to-SQL（S5）
│   └── report.py               # 自然语言报告生成（S5）
├── data/                       # selfcfo.duckdb + 原始账单归档（本地，不上传）
├── samples/                    # 脱敏合成样例账单（S1）
└── tests/                      # 每模块验证脚本（pytest 风格，可直接 python 运行）
```

## 2. 数据库核心表（S0 交付 schema.sql）

| 表 | 用途 | 关键字段 |
|---|---|---|
| import_batch | 导入批次审计 | file_sha256（整文件去重）、platform、行数/去重数/过滤数 |
| transactions | 标准账单 | txn_id、trade_time、direction(收入/支出/转账/已过滤)、amount DECIMAL(18,2)、category、category_source(platform/rule/llm/manual)、counterparty、note、channel、platform_order_no、dedup_key |
| accounts / account_snapshots | 账户与月度余额快照 | 类型：现金/银行/投资/应收/应付；资产负债表数据来源 |
| fixed_assets / depreciation_schedule | 固定资产台账与月度折旧 | cost、salvage_rate、life_months、method；每月折旧额/累计/净值 |
| cpi | 通胀数据 | month、cpi_yoy；实际利率 Fisher: (1+i)/(1+π)−1 |
| statement_lines | 三表生成结果 | statement_type、month、line_item、amount、detail_json（可追溯） |
| decision_log | 决策留痕 | kind(npv/irr/holding)、inputs_json、assumptions_json、result_json、conclusion |
| asset_pool / corr_matrix / holdings | 大类资产参数与当前仓位 | 年化收益/波动（保守默认）、相关系数、市值 |
| stress_scenarios | 压力场景 | 股市暴跌/收入中断/高通胀 shocks_json |
| behavior_flags | 行为偏差提示 | kind、evidence_json、advice |
| settings | 参数覆盖 | 风险利率、CPI、再平衡阈值等，默认值见 config.py |

## 3. 分步交付计划（严格按此顺序）

### S0 环境与骨架（第 1 轮）
- 步骤：建 `.venv`（待确认）→ requirements.txt → config.py（env 读取）→ db.py + schema.sql 初始化。
- 交付物：可运行 `python -m selfcfo.db --init`；空库建表成功。
- 验证：DuckDB 文件生成、`SHOW TABLES` 全表齐、重复 init 幂等。

### S1 数据接入与清洗层（第 2 轮）
- 步骤：
  1. alipay.py：GBK/GB18030 编码探测、表头偏移自动定位（跳过导出说明行）、官方 CSV 字段映射；
  2. wechat.py：UTF-8-BOM CSV / xlsx，表头行自动定位（微信支付账单前 16 行左右为说明）、字段映射；
  3. normalize.py：统一标准表；三级去重（文件 sha256 → 平台+交易单号 → 时间+金额+对方指纹）；内部转账/理财申赎/信用卡还款过滤（标记 direction=转账，不计收支）；
  4. classify.py：规则分类字典优先（关键词→分类，确定性）；低置信度条目批量送 DeepSeek 修正（JSON 输出、温度 0、失败自动降级回规则结果）；
  5. cli.py：`python -m selfcfo.ingest.cli <文件...>` 一条命令入库。
- 交付物：ingest 包 + samples/ 合成样例（按官方格式构造，含内部转账/退款/重复行）+ tests/test_ingest.py。
- 验证：样例导入行数/去重数/过滤数与手工预期一致；同一文件二次导入新增 0 行；断网/无密钥时分类仍可用。
- 待办：拿到用户真实脱敏账单后校准字段映射（官方格式可能随版本变化）。

### S2 三表核算引擎 + 固定资产折旧（第 3 轮）
- 步骤：assets.py 直线法按月计提（待确认方法）→ statements.py 利润表（收支分类汇总）、现金流量表（直接法：经营/投资/筹资）、资产负债表（账户快照+固定资产净值+负债）→ metrics.py 净资产/净储蓄率/资产收益率/现金流缺口 → inflation.py CPI 接入与实际利率。
- 交付物：accounting 包 + 月度自动生成入口 + tests/test_accounting.py（含手工算例对照）。
- 验证：合成 3 个月数据，三表勾稽（资产=负债+净资产；净利润与储蓄率一致；现金流与账户变动一致），折旧表手算对照误差 0。

### S3 消费与采购量化决策引擎（第 4 轮，核心差异化）
- 步骤：npv.py（NPV/IRR，实际利率折现，IRR 用二分法保证唯一根区间、多根时显式报告）→ depreciation_dict.py（笔记本/手机/显示器/家电等残值曲线，可自定义）→ holding_cost.py（年化净持有成本 = 折旧 + 资金占用机会成本(实际利率) + 维护费 − 预期价格涨幅(保守默认 0)；输出 现在买/延迟买/不建议买 + 敏感性分析）→ 全部写入 decision_log。
- 交付物：decision 包 + tests/test_decision.py（已知答案算例）+ 每个结论附公式/参数/假设文本。
- 验证：手算 NPV 算例误差 <0.01；持有成本模型三档结论边界用例；相同输入重复调用结果逐字节一致。

### S4 资产配置与风险管理引擎（第 5 轮）
- 步骤：mpt.py（仅做多约束有效前沿；最大夏普/最小方差；scipy SLSQP 或 numpy 采样+细化，待确认）→ var.py（历史模拟法 95%/99% VaR + ES，固定样本窗）→ stress.py（股市暴跌/收入中断 6 个月/高通胀三预设，测算净资产与现金流冲击）→ rebalance.py（偏离阈值默认 5 个百分点，触发建议）。
- 交付物：portfolio 包 + tests/test_portfolio.py。
- 验证：两资产情形与解析解对照；VaR 小样本手算对照；压力场景冲击数可复算。

### S5 Harness 工具封装 + 自然语言交互（第 6 轮）
- 步骤：tools.py 六大工具（账单导入/财务查询/NPV决策/配置优化/VaR风险/报表生成），统一 JSON Schema 输入输出 + 可选自然语言解读 → llm.py（OpenAI 兼容，env：DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL / DEEPSEEK_MODEL，默认 deepseek-chat）→ Text-to-SQL 安全闸：仅单条 SELECT、表 whitelist、禁 ATTACH/COPY/EXPORT/INSTALL/写 PRAGMA、强制 LIMIT、先 EXPLAIN 校验再执行。
- 交付物：tools.py + llm.py + report.py + tests/test_tools.py。
- 验证：离线模式六工具全部可调用且输出结构化；注入恶意 SQL（DROP/ATTACH/多语句）全部被拒；配置密钥后演示 3 个自然语言问题→SQL→结果。

### S6 Streamlit 交互看板（第 7 轮，MVP 闭环）
- 步骤：app.py 四区：账单上传（拖拽→入库统计）、财务概览（指标卡+收支趋势+分类占比+净资产走势）、消费决策计算器（表单→结论+计算过程展开）、资产配置分析（前沿图+最优权重+VaR+压力测试+再平衡提示）。
- 交付物：app.py + README 使用手册。
- 验证：`streamlit run app.py` 本地打开，上传样例账单→看板刷新→做一次 NPV 决策→跑一次配置优化，全流程无报错。

## 4. 设计原则落地方式
- 可复现：规则优先、温度 0、固定 seed、决策参数版本化留痕。
- 透明：每个结论对象必含 `formula / inputs / assumptions / steps` 四段。
- 保守：预期涨幅默认 0、收益预测默认取历史保守分位、折旧宁快勿慢（待确认）。
- 行为纠偏：behavior.py 规则检测冲动消费（深夜高频小额、同日多笔同类）、追涨杀跌（大涨后加仓/大跌后减仓，需仓位记录）、锚定效应（决策输入仅围绕"原价/折扣"）→ behavior_flags + 看板提示。
- MVP 优先：每轮交付即可运行验证，不做过度美化。

## 5. 待用户确认的选型（见会话提问）
1. LLM 降级策略（推荐：规则优先+LLM增强，离线全功能）
2. 是否允许 scipy（推荐：允许，MPT 精确优化；否则纯 numpy 采样近似）
3. 折旧方法（推荐：账面直线法 + 决策用市场残值曲线双轨）
4. 默认宏观参数（名义无风险利率 1.5%/年、CPI 2.0%/年，可被真实数据覆盖）
5. 账单样例（推荐：先合成样例跑通，真实脱敏文件后补校准）
6. Python 环境（推荐：项目内 .venv 隔离）
