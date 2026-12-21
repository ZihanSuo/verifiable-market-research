"""v2 市场简报的数据结构。

研究员交的是事实表（一行一条可核对的事实），不是成段文字。
这样代码才能逐条检查：链接是否真的打开过、摘录是否真的在页面里、数字是否出自摘录。

行业内容（身份、用词、对比哪些指标、报告分哪几节）全部写在 brief 里，代码和提示词里不写死。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator


class Dimension(BaseModel):
    """一个调研维度，对应一个并行研究员。"""

    key: str
    name: str
    questions: list[str] = Field(default_factory=list)
    site_hints: list[str] = Field(default_factory=list, description="优先检索的站点，如 gov.cn")
    need_metrics: list[str] = Field(default_factory=list, description="要给代码做对比表的指标，填 brief.metrics 里的 name")
    need_lineup: bool = Field(default=False, description="这个维度要不要交每个对象的在售版本清单")


class MetricSpec(BaseModel):
    """一项要进对比表的指标。研究员按 how 去查并打标记，代码按 unit 读数、按 display 摆进表格。"""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$", description="标记名，只在程序里用")
    label: str = Field(description="中文名，查不到时写进 gaps")
    label_en: str = Field(default="", description="表格里的英文行名")
    how: str = Field(description="写给研究员的说明")
    unit: Literal["money", "pct", "num", "text"] = "text"
    per_entity: bool = Field(default=True, description="false 表示全表一条就行，比如政策")
    versioned: bool = Field(default=False, description="attribute 必须是在售版本清单里的版本名")
    display: Literal["range", "cheapest_version", "list", "monthly", "hidden"] = Field(
        default="list", description="range 最低到最高；cheapest_version 有这项的最便宜版本；list 逐条列出；monthly 月度表；hidden 只参与计算")
    suffix: str = Field(default="", description="数字后面的单位，如 km、ml")
    decimals: int = 0

    @model_validator(mode="after")
    def _display_fits_unit(self):
        if self.display in ("range", "monthly") and self.unit == "text":
            raise ValueError(f"指标 {self.name}：文字类不能用 display={self.display}")
        if self.display == "cheapest_version" and not self.versioned:
            raise ValueError(f"指标 {self.name}：display=cheapest_version 需要 versioned=true")
        return self


class Money(BaseModel):
    """金额怎么读、怎么写。wan 把“元”和“万元”统一成万元；plain 直接用原数字。"""

    label: str = Field(default="local currency", description="表头里的货币单位，如 RMB 10k、THB")
    unit: Literal["wan", "plain"] = "plain"
    decimals: int = 0


class Wording(BaseModel):
    """填进提示词和表头的用词。默认值对哪个行业都说得通，brief 里按行业改。"""

    object: str = Field(default="产品", description="研究对象叫什么，如 车型、品牌")
    object_en: str = "product"
    price: str = Field(default="官方售价", description="版本清单里填哪种价格")
    price_en: str = "List price"
    version_fields: str = Field(default="规格、容量或型号", description="版本全名包含哪几项")
    version_label_example: str = Field(default="", description="中文版本名写成英文短名的例子，整句")
    price_pages: str = Field(default="销售平台或官网的商品页", description="去哪类页面核对在售版本")


class Market(BaseModel):
    """搜索时优先哪个国家、哪种语言的结果。"""

    country: str = Field(default="cn", description="两位国家代码，如 cn、th、gb")
    language: str = Field(default="zh-cn", description="语言代码，如 zh-cn、th、en")
    only_language: bool = Field(default=False, description="只要这种语言的网页。只有 Tavily 支持。小语种市场建议打开")


FIRST_SECTION = "Key Takeaways"
LAST_SECTIONS = ["Data Gaps", "Recommendations"]


class BriefingBrief(BaseModel):
    """输入：一个研究对象加上固定的对比范围。范围由人定，模型不能改。"""

    case_id: str
    target: str
    launch_date: str = Field(default="", description="目标是新品时填上市日期")
    competitors: list[str]
    references: list[str] = Field(default_factory=list, validation_alias=AliasChoices("references", "vw_reference"),
                                  description="读者自家体系内的对照对象")
    industry: str = Field(default="", description="行业和市场，如 中国汽车行业、泰国彩妆市场")
    audience: str = Field(default="management", description="报告给谁看")
    analyst_role: str = Field(default="a senior market analyst", description="成稿模型的身份，英文")
    task_en: str = Field(default="a one-page management briefing", description="写什么，英文")
    report_title: str = Field(default="{target}: market briefing", description="Word 标题，{target} 会换成英文名")
    output_language: Literal["en", "zh"] = "en"
    wording: Wording = Field(default_factory=Wording)
    money: Money = Field(default_factory=Money)
    sections: list[str] = Field(default_factory=lambda: ["Core Comparison", "Market and Sales"],
                                description="中间几节的标题。Key Takeaways、Data Gaps、Recommendations 固定有，不用写")
    comparison_section: str = Field(default="Core Comparison", description="对比表插在哪一节")
    series_section: str = Field(default="Market and Sales", description="月度表插在哪一节")
    metrics: list[MetricSpec] = Field(default_factory=list)
    calculator: Literal["", "cn_nev_price_paid"] = Field(default="", description="可选的专用计算，见 calculators.py")
    dimensions: list[Dimension]
    notes: str = ""
    market: Market = Field(default_factory=Market)
    names_en: dict[str, str] = Field(default_factory=dict, description="对象的英文显示名，代码生成的表格用")

    @model_validator(mode="after")
    def _config_is_consistent(self):
        """配置写错要在花钱之前报出来。"""
        names = [m.name for m in self.metrics]
        if len(names) != len(set(names)):
            raise ValueError("metrics 里有重名的指标")
        for d in self.dimensions:
            if unknown := set(d.need_metrics) - set(names):
                raise ValueError(f"维度 {d.key} 用了没定义的指标 {sorted(unknown)}")
        if any(m.versioned for m in self.metrics) and not any(d.need_lineup for d in self.dimensions):
            raise ValueError("有 versioned 的指标，就要有一个维度打开 need_lineup")
        if self.calculator:
            from .calculators import CALCULATORS
            if lack := set(CALCULATORS[self.calculator].needs) - set(names):
                raise ValueError(f"calculator={self.calculator} 还需要这些指标：{sorted(lack)}")
        used_tables = self.metrics or any(d.need_lineup for d in self.dimensions)
        for s in (self.comparison_section, self.series_section):
            if used_tables and s not in self.sections:
                raise ValueError(f"表格要插进“{s}”，但 sections 里没有这一节")
        return self

    @property
    def entities(self) -> list[str]:
        seen: list[str] = []
        for name in [self.target, *self.competitors, *self.references]:
            if name not in seen:
                seen.append(name)
        return seen

    @property
    def required_sections(self) -> list[str]:
        return [FIRST_SECTION, *self.sections, *LAST_SECTIONS]

    @property
    def title(self) -> str:
        return self.report_title.replace("{target}", self.names_en.get(self.target, self.target))

    def metric(self, name: str) -> MetricSpec | None:
        return next((m for m in self.metrics if m.name == name), None)

    @classmethod
    def load(cls, path: Path) -> "BriefingBrief":
        """brief 可以写 "extends": "profiles/xx.json" 沿用一份行业配置，自己写了的字段以自己的为准。"""
        return cls.model_validate(_read_with_base(Path(path)))


def _read_with_base(path: Path, seen: tuple[Path, ...] = ()) -> dict:
    path = path.resolve()
    if path in seen:
        raise ValueError(f"extends 循环引用：{path.name}")
    data = json.loads(path.read_text(encoding="utf-8"))
    base = data.pop("extends", None)
    return {**_read_with_base(path.parent / base, (*seen, path)), **data} if base else data


class PlannedDimension(BaseModel):
    key: str
    questions: list[str]
    entities: list[str]


class ResearchPlan(BaseModel):
    """规划步骤的输出。entities 只能取 brief 里已有的对象，代码会校验。"""

    dimensions: list[PlannedDimension]


SourceType = Literal["official", "government", "media", "user_generated", "other"]


class Fact(BaseModel):
    entity: str = Field(description="研究对象的名字，必须是本维度列出的之一")
    attribute: str = Field(description="属性，如 售价、规格、政策名称、用户抱怨点")
    value: str = Field(description="值，数字要带单位")
    source_url: str = Field(description="具体页面的URL，必须是本次用 search_and_open 或 fetch_page 成功打开过的")
    quote: str = Field(description="页面原文摘录，逐字复制，30到200字")
    source_type: SourceType = "media"
    kind: Literal["fact", "lineup", "computed"] = Field(default="fact", description="lineup 表示在售版本清单里的一条，attribute 是版本名，value 是价格。computed 只能由代码生成")
    metric: str = Field(default="", description="给代码做对比表的指标名，见任务说明，其他事实留空")
    needs_trade_in: bool = Field(default=False, description="优惠价是否必须用旧的换购才能享受")
    label_en: str = Field(default="", description="英文短名，版本清单和文字类指标需要")

    @field_validator("metric", "label_en", "needs_trade_in", mode="before")
    @classmethod
    def _null_is_default(cls, v, info):
        """研究员偶尔会把不适用的字段写成 null，不值得为这个作废整张表。"""
        return ("" if info.field_name != "needs_trade_in" else False) if v is None else v


class FactTable(BaseModel):
    dimension: str
    facts: list[Fact] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list, description="查不到的内容，写明是哪个对象的哪项")
