"""v2 新车情报简报的数据结构。

研究员交的是事实表（一行一条可核对的事实），不是成段文字。
这样代码才能逐条检查：链接是否真的打开过、摘录是否真的在页面里、数字是否出自摘录。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class Dimension(BaseModel):
    """一个调研维度，对应一个并行研究员。"""

    key: str
    name: str
    questions: list[str] = Field(default_factory=list)
    site_hints: list[str] = Field(default_factory=list, description="优先检索的站点，如 dongchedi.com")
    need_metrics: list[str] = Field(default_factory=list, description="要给代码做对比表的指标，见 compare.METRICS")
    need_lineup: bool = Field(default=False, description="这个维度要不要交每个车型的在售版本清单")


class Market(BaseModel):
    """搜索时优先哪个国家、哪种语言的结果。"""

    country: str = Field(default="cn", description="两位国家代码，如 cn、th、gb")
    language: str = Field(default="zh-cn", description="语言代码，如 zh-cn、th、en")
    only_language: bool = Field(default=False, description="只要这种语言的网页。只有 Tavily 支持。小语种市场建议打开")


class BriefingBrief(BaseModel):
    """输入：一款新车加上固定的对比范围。范围由人定，模型不能改。"""

    case_id: str
    target: str
    launch_date: str
    competitors: list[str]
    vw_reference: list[str] = Field(default_factory=list, description="大众体系内的对标或相关车型")
    audience: str = "Volkswagen Group China product strategy team"
    output_language: Literal["en", "zh"] = "en"
    dimensions: list[Dimension]
    notes: str = ""
    market: Market = Field(default_factory=Market)
    names_en: dict[str, str] = Field(default_factory=dict, description="车型的英文显示名，代码生成的表格用")

    @property
    def entities(self) -> list[str]:
        seen: list[str] = []
        for name in [self.target, *self.competitors, *self.vw_reference]:
            if name not in seen:
                seen.append(name)
        return seen

    @classmethod
    def load(cls, path: Path) -> "BriefingBrief":
        return cls.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


class PlannedDimension(BaseModel):
    key: str
    questions: list[str]
    entities: list[str]


class ResearchPlan(BaseModel):
    """规划步骤的输出。entities 只能取 brief 里已有的车型，代码会校验。"""

    dimensions: list[PlannedDimension]


SourceType = Literal["official", "government", "media", "user_generated", "other"]


class Fact(BaseModel):
    entity: str = Field(description="车型名，必须是本维度列出的车型之一")
    attribute: str = Field(description="属性，如 指导价、CLTC续航、智驾芯片、政策名称、用户抱怨点")
    value: str = Field(description="值，数字要带单位")
    source_url: str = Field(description="具体页面的URL，必须是本次用 search_and_open 或 fetch_page 成功打开过的")
    quote: str = Field(description="页面原文摘录，逐字复制，30到200字")
    source_type: SourceType = "media"
    kind: Literal["fact", "lineup", "computed"] = Field(default="fact", description="lineup 表示在售版本清单里的一条，attribute 是版本名，value 是指导价。computed 只能由代码生成")
    metric: str = Field(default="", description="给代码做对比表的指标名，见任务说明，其他事实留空")
    needs_trade_in: bool = Field(default=False, description="限时价是否必须置换旧车才能享受")
    label_en: str = Field(default="", description="版本名的英文短名，只有 lineup 需要")

    @field_validator("metric", "label_en", "needs_trade_in", mode="before")
    @classmethod
    def _null_is_default(cls, v, info):
        """研究员偶尔会把不适用的字段写成 null，不值得为这个作废整张表。"""
        return ("" if info.field_name != "needs_trade_in" else False) if v is None else v


class FactTable(BaseModel):
    dimension: str
    facts: list[Fact] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list, description="查不到的内容，写明是哪个车型的哪项")
