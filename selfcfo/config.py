"""Self CFO 全局配置。

红线：
- API 密钥只从环境变量读取，绝不硬编码、绝不写入数据库/日志。
- 所有默认参数集中在此，可被 settings 表覆盖；默认值偏保守。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

# 项目根目录（selfcfo 包的上一级）
PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    # ---- 路径（全部本地） ----
    db_path: Path = field(default_factory=lambda: Path(
        os.environ.get("SELFCFO_DB", str(PROJECT_ROOT / "data" / "selfcfo.duckdb"))))
    raw_archive_dir: Path = field(default_factory=lambda: Path(
        os.environ.get("SELFCFO_RAW_DIR", str(PROJECT_ROOT / "data" / "raw_bills"))))

    # ---- DeepSeek（OpenAI 兼容；无密钥时系统离线全功能） ----
    deepseek_api_key: str = field(default_factory=lambda: os.environ.get("DEEPSEEK_API_KEY", ""))
    deepseek_base_url: str = field(default_factory=lambda: os.environ.get(
        "DEEPSEEK_BASE_URL", "https://api.deepseek.com"))
    deepseek_model: str = field(default_factory=lambda: os.environ.get(
        "DEEPSEEK_MODEL", "deepseek-chat"))
    llm_timeout_sec: float = field(default_factory=lambda: _env_float("DEEPSEEK_TIMEOUT", 60.0))

    # ---- 宏观默认参数（用户已确认；可被 settings 表 / CPI 真实数据覆盖） ----
    nominal_risk_free_annual: float = 0.015   # 名义无风险利率 1.5%/年
    cpi_annual: float = 0.020                 # 默认通胀 2.0%/年
    # 实际利率 Fisher: (1+i)/(1+pi)-1 ≈ -0.49%

    # ---- 决策与风险默认 ----
    expected_price_growth_default: float = 0.0  # 保守：预期价格涨幅默认 0
    holding_accept_rate: float = 0.20           # 年化净持有成本/价格 <=20% → 成本可接受
    holding_tolerate_rate: float = 0.35         # 20%~35% → 刚需容忍带/非刚需延迟；>35% 不建议
    rebalance_threshold_pp: float = 0.05        # 再平衡触发：偏离 5 个百分点
    var_confidences: tuple = (0.95, 0.99)
    random_seed: int = 42                       # 可复现性：固定 seed

    # ---- 行为纠偏默认 ----
    impulse_late_hour_range: tuple = (0, 5)     # 深夜 0-5 点
    impulse_same_day_count: int = 3             # 同日同类 >=3 笔提示

    @property
    def real_risk_free_annual(self) -> float:
        """实际无风险利率（Fisher 方程），机会成本统一口径。"""
        return (1.0 + self.nominal_risk_free_annual) / (1.0 + self.cpi_annual) - 1.0

    @property
    def llm_enabled(self) -> bool:
        return bool(self.deepseek_api_key)


SETTINGS = Settings()

# 标准分类字典（规则分类与 LLM 分类共用同一封闭集合，保证可复现）
CATEGORIES: tuple[str, ...] = (
    "餐饮美食", "交通出行", "日用百货", "服饰美妆", "数码家电",
    "居住物业", "通讯网络", "医疗健康", "教育学习", "文化娱乐",
    "人情往来", "金融费用", "工资薪酬", "投资收益", "经营收入",
    "退款调整", "其他支出", "其他收入", "未分类",
)
