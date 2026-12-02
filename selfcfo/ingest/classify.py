"""账单智能分类：规则优先（确定性、离线可用）+ DeepSeek 低置信度修正（可选增强）。

可复现性保证：
- 规则字典按固定顺序匹配，第一个命中即返回；
- LLM 仅处理「未分类/其他」且温度 0、封闭类别集合、输出校验；
- LLM 失败/无密钥 → 原样保留规则结果，绝不阻塞入库。
"""
from __future__ import annotations

import json
import re

from ..config import CATEGORIES, SETTINGS

# ---- 平台自带分类 → 标准分类（支付宝新版「交易分类」列） ----
PLATFORM_CATEGORY_MAP: dict[str, str] = {
    "餐饮美食": "餐饮美食", "服饰装扮": "服饰美妆", "日用百货": "日用百货",
    "数码电器": "数码家电", "家居家装": "日用百货", "交通出行": "交通出行",
    "酒店旅游": "文化娱乐", "医疗健康": "医疗健康", "文教娱乐": "文化娱乐",
    "教育公益": "教育学习", "充值缴费": "通讯网络", "生活服务": "其他支出",
    "商业服务": "其他支出", "转账红包": "人情往来", "信用借还": "金融费用",
    "投资理财": "金融费用", "收入": "其他收入", "退款": "退款调整",
    # 2026-12 真实账单校准新增：
    "教育培训": "教育学习", "文化休闲": "文化娱乐",
}

# ---- 关键词规则（顺序即优先级；匹配 对方+商品+备注+交易类型 拼接文本） ----
RULES: tuple[tuple[str, str], ...] = (
    ("工资薪酬", r"工资|薪资|薪酬|奖金|绩效|劳务报酬"),
    ("投资收益", r"收益发放|利息收入|分红|余额宝-收益|零钱通收益|基金收益"),
    ("餐饮美食", r"美团|饿了么|外卖|餐厅|餐饮|饭店|食堂|咖啡|奶茶|星巴克|瑞幸|肯德基|麦当劳|海底捞|烧烤|面馆|小吃"
                 r"|点餐|丁香|水控|直饮|纯净水|矿泉水|怡宝"),
    ("交通出行", r"滴滴|出行|打车|地铁|公交|加油|中石化|中石油|停车|高铁|12306|铁路|航空|机票|携程|去哪儿|共享单车|哈啰|ETC|电动车|自行车"),
    ("数码家电", r"苹果|华为|小米|京东.*电器|苏宁|国美|电脑|手机|数码|家电|显示器|键盘|鼠标|耳机|路由器"),
    ("服饰美妆", r"服饰|服装|优衣库|耐克|阿迪|化妆品|美妆|丝芙兰|理发|美发"),
    ("日用百货", r"超市|便利店|沃尔玛|永辉|盒马|大润发|家乐福|淘宝|天猫|京东|拼多多|百货|商城"),
    ("居住物业", r"房租|租金|物业|水费|电费|燃气|暖气|供电|自来水|不动产"),
    ("通讯网络", r"话费|流量|手机充值|话费充值|中国移动|中国联通|中国电信|宽带|广电|通訊|通信"),
    ("医疗健康", r"医院|药房|药店|诊所|挂号|体检|医疗|卫生服务"),
    ("教育学习", r"学费|图书|书籍|书店|教材|课程|培训|教育|学校|大学|考试|网课|知识付费"),
    ("文化娱乐", r"电影|影院|游戏|视频会员|爱奇艺|腾讯视频|优酷|网易云|音乐|演出|旅游|景区|酒店|门票"
                 r"|Gift ?Card|App Store|iTunes|Google Play|Yuansfer|Pockyt|抖音"),
    ("人情往来", r"红包|转账|礼金|份子|群收款|亲情卡"),
    ("金融费用", r"手续费|服务费|利息|罚息|年费|账户管理|提现费"),
    ("经营收入", r"收款码|经营收款|二维码收款|商户收款"),
)
_COMPILED = tuple((cat, re.compile(pat)) for cat, pat in RULES)


def classify_row(counterparty: str, goods: str, note: str, raw_type: str,
                 direction: str, platform_category: str = "") -> tuple[str, str, float]:
    """返回 (category, category_source, confidence)。纯规则，确定性。"""
    # 1) 平台分类可信映射
    pc = PLATFORM_CATEGORY_MAP.get(platform_category.strip())
    if pc and direction in ("INCOME", "EXPENSE"):
        # 平台「转账红包/信用借还」等仍需关键词细化，先走低优先级。
        # 2026-12 校准：教育培训/生活服务/商业服务为平台泛类目（校内食堂也被标
        # 「教育培训」），必须让关键词规则优先，否则大面积误分。
        if platform_category not in ("转账红包", "信用借还", "投资理财", "收入", "退款",
                                     "教育培训", "生活服务", "商业服务"):
            return pc, "platform", 0.9
    # 2) 关键词规则
    text = f"{counterparty} {goods} {note} {raw_type}"
    for cat, pat in _COMPILED:
        if pat.search(text):
            return cat, "rule", 0.8
    # 3) 平台兜底映射
    if pc:
        return pc, "platform", 0.6
    # 4) 未命中
    if direction == "INCOME":
        return "其他收入", "rule", 0.3
    return "未分类", "rule", 0.0


# ---- DeepSeek 修正（可选增强） ----
_LLM_PROMPT = """你是个人账单分类器。把下列交易归入且仅归入这个封闭类别集合：
{categories}

规则：
1. 只输出 JSON 数组，每个元素 {{"id": <交易id>, "category": "<类别>", "reason": "<不超过20字>"}}；
2. 无法判断时 category 填 "其他支出"（支出）或 "其他收入"（收入）；
3. 不要输出任何额外文字、代码块标记。

交易列表（id | 收支 | 对方 | 商品 | 备注）：
{rows}"""


def llm_refine(rows: list[dict], client=None) -> int:
    """对低置信度行做 LLM 修正。rows 元素需含 txn_id/direction/counterparty/goods/note。

    返回成功修正的行数。无密钥/网络失败/输出非法 → 返回 0，不抛异常。
    """
    if not SETTINGS.llm_enabled or not rows:
        return 0
    targets = [r for r in rows if r.get("category") in ("未分类", "其他支出", "其他收入")
               and r.get("category_source") != "manual"]
    if not targets:
        return 0
    from ..llm import chat  # 延迟导入，离线场景零开销

    fixed = 0
    for i in range(0, len(targets), 40):  # 分批，控制 token
        batch = targets[i:i + 40]
        lines = "\n".join(
            f"{j} | {r['direction']} | {r.get('counterparty','')} | {r.get('goods','')} | {r.get('note','')}"
            for j, r in enumerate(batch))
        prompt = _LLM_PROMPT.format(categories="、".join(CATEGORIES), rows=lines)
        try:
            text = chat(prompt, temperature=0.0, client=client)
            text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
            arr = json.loads(text)
            for item in arr:
                j = int(item["id"])
                cat = str(item["category"]).strip()
                if 0 <= j < len(batch) and cat in CATEGORIES:
                    batch[j]["category"] = cat
                    batch[j]["category_source"] = "llm"
                    fixed += 1
        except Exception:
            continue  # 降级：保留规则结果
    return fixed
