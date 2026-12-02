-- Self CFO 数据库表结构（DuckDB，单文件本地存储）
-- 幂等：全部 IF NOT EXISTS，可重复执行。

-- ========== S1 数据接入 ==========
CREATE TABLE IF NOT EXISTS import_batch (
    batch_id      VARCHAR PRIMARY KEY,
    file_name     VARCHAR NOT NULL,
    file_sha256   VARCHAR NOT NULL,          -- 整文件去重
    platform      VARCHAR NOT NULL,          -- alipay / wechat
    file_format   VARCHAR,                   -- csv / xlsx
    imported_at   TIMESTAMP DEFAULT current_timestamp,
    rows_total    INTEGER,
    rows_inserted INTEGER,
    rows_dup      INTEGER,
    rows_filtered INTEGER,
    notes         VARCHAR
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_batch_sha ON import_batch(file_sha256);

CREATE TABLE IF NOT EXISTS transactions (
    txn_id            VARCHAR PRIMARY KEY,   -- 由 dedup_key 确定性派生，可复现
    dedup_key         VARCHAR NOT NULL,
    trade_time        TIMESTAMP NOT NULL,
    direction         VARCHAR NOT NULL,      -- INCOME / EXPENSE / TRANSFER / FILTERED
    flow_activity     VARCHAR,               -- operating / investing / financing / none
    gross_amount      DECIMAL(18,2) NOT NULL,
    refund_amount     DECIMAL(18,2) DEFAULT 0,
    amount            DECIMAL(18,2) NOT NULL,-- 净额 = gross - refund（利润表口径）
    category          VARCHAR NOT NULL,
    category_source   VARCHAR NOT NULL,      -- platform / rule / llm / manual
    counterparty      VARCHAR,
    goods             VARCHAR,
    note              VARCHAR,
    channel           VARCHAR NOT NULL,      -- alipay / wechat
    payment_method    VARCHAR,
    platform_order_no VARCHAR,
    merchant_order_no VARCHAR,
    raw_type          VARCHAR,
    raw_status        VARCHAR,
    filter_reason     VARCHAR,
    batch_id          VARCHAR,
    created_at        TIMESTAMP DEFAULT current_timestamp
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_txn_dedup ON transactions(dedup_key);
CREATE INDEX IF NOT EXISTS ix_txn_time ON transactions(trade_time);

-- ========== S2 核算底座 ==========
CREATE TABLE IF NOT EXISTS accounts (
    account_id  VARCHAR PRIMARY KEY,
    name        VARCHAR NOT NULL,
    kind        VARCHAR NOT NULL,            -- cash / bank / investment / receivable / payable / credit
    note        VARCHAR,
    created_at  TIMESTAMP DEFAULT current_timestamp
);

CREATE TABLE IF NOT EXISTS account_snapshots (
    account_id VARCHAR NOT NULL,
    month      VARCHAR NOT NULL,             -- YYYY-MM，月末余额
    balance    DECIMAL(18,2) NOT NULL,
    source     VARCHAR DEFAULT 'manual',     -- manual / derived
    PRIMARY KEY (account_id, month)
);

CREATE TABLE IF NOT EXISTS fixed_assets (
    asset_id      VARCHAR PRIMARY KEY,
    name          VARCHAR NOT NULL,
    category      VARCHAR NOT NULL,          -- 折旧字典 key：laptop/phone/monitor/appliance...
    purchase_date DATE NOT NULL,
    cost          DECIMAL(18,2) NOT NULL,
    salvage_rate  DOUBLE NOT NULL,           -- 账面残值率（直线法）
    life_months   INTEGER NOT NULL,
    method        VARCHAR DEFAULT 'straight_line',  -- 账面：直线法（双轨制之一）
    market_curve  VARCHAR,                   -- 决策：市场残值曲线 key（双轨制之二）
    status        VARCHAR DEFAULT 'active',  -- active / disposed
    note          VARCHAR,
    created_at    TIMESTAMP DEFAULT current_timestamp
);

CREATE TABLE IF NOT EXISTS depreciation_schedule (
    asset_id   VARCHAR NOT NULL,
    month      VARCHAR NOT NULL,             -- YYYY-MM
    dep_amount DECIMAL(18,2) NOT NULL,
    accum_dep  DECIMAL(18,2) NOT NULL,
    net_value  DECIMAL(18,2) NOT NULL,
    PRIMARY KEY (asset_id, month)
);

CREATE TABLE IF NOT EXISTS cpi (
    month   VARCHAR PRIMARY KEY,             -- YYYY-MM
    cpi_yoy DOUBLE NOT NULL,                 -- 同比涨幅，如 0.02
    source  VARCHAR DEFAULT 'manual',
    note    VARCHAR
);

CREATE TABLE IF NOT EXISTS statement_lines (
    statement_type VARCHAR NOT NULL,         -- balance / income / cashflow
    month          VARCHAR NOT NULL,
    line_item      VARCHAR NOT NULL,
    amount         DECIMAL(18,2) NOT NULL,
    detail_json    VARCHAR,                  -- 计算过程/构成，可追溯
    generated_at   TIMESTAMP DEFAULT current_timestamp,
    PRIMARY KEY (statement_type, month, line_item)
);

-- ========== S3 决策留痕 ==========
CREATE TABLE IF NOT EXISTS decision_log (
    decision_id     VARCHAR PRIMARY KEY,
    created_at      TIMESTAMP DEFAULT current_timestamp,
    kind            VARCHAR NOT NULL,        -- npv / irr / holding_cost
    inputs_json     VARCHAR NOT NULL,
    assumptions_json VARCHAR NOT NULL,
    result_json     VARCHAR NOT NULL,
    conclusion      VARCHAR NOT NULL,
    rule_version    VARCHAR DEFAULT 'v1'
);

-- ========== S4 配置与风险 ==========
CREATE TABLE IF NOT EXISTS asset_pool (
    asset_class       VARCHAR PRIMARY KEY,   -- 大类资产（不指向具体标的）
    exp_return_annual DOUBLE NOT NULL,
    vol_annual        DOUBLE NOT NULL,
    note              VARCHAR,
    updated_at        TIMESTAMP DEFAULT current_timestamp
);

CREATE TABLE IF NOT EXISTS corr_matrix (
    asset_a VARCHAR NOT NULL,
    asset_b VARCHAR NOT NULL,
    corr    DOUBLE NOT NULL,
    PRIMARY KEY (asset_a, asset_b)
);

CREATE TABLE IF NOT EXISTS holdings (
    holding_id   VARCHAR PRIMARY KEY,
    asset_class  VARCHAR NOT NULL,
    market_value DECIMAL(18,2) NOT NULL,
    as_of_date   DATE NOT NULL,
    account_id   VARCHAR,
    note         VARCHAR
);

CREATE TABLE IF NOT EXISTS stress_scenarios (
    scenario_id VARCHAR PRIMARY KEY,
    name        VARCHAR NOT NULL,
    shocks_json VARCHAR NOT NULL,
    description VARCHAR
);

CREATE TABLE IF NOT EXISTS asset_returns (
    period      VARCHAR NOT NULL,             -- YYYY-MM-DD（日频）或其他频率标签
    asset_class VARCHAR NOT NULL,
    return_rate DOUBLE NOT NULL,              -- 期间收益率（小数）
    source      VARCHAR DEFAULT 'manual',     -- manual / synthetic_demo
    PRIMARY KEY (period, asset_class)
);

-- ========== 行为纠偏 / 参数 ==========
CREATE TABLE IF NOT EXISTS behavior_flags (
    flag_id      VARCHAR PRIMARY KEY,
    detected_at  TIMESTAMP DEFAULT current_timestamp,
    kind         VARCHAR NOT NULL,           -- impulse / chase_sell / anchoring ...
    severity     VARCHAR DEFAULT 'info',
    evidence_json VARCHAR,
    advice       VARCHAR,
    resolved     BOOLEAN DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS settings (
    key        VARCHAR PRIMARY KEY,
    value      VARCHAR NOT NULL,
    updated_at TIMESTAMP DEFAULT current_timestamp
);
