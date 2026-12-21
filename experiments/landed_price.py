"""用已核对的事实估算消费者实付价。不联网、不调模型，公式固定，数字全部来自事实表。

    PYTHONPATH=. python experiments/landed_price.py <run目录> <输入.json>

输入里每个数字都要写明出自哪条事实（F编号），数字在那条事实里找不到就报错，不猜、不补。
实付价 = 开票价 + 购置税 - 全国置换补贴。不含保险、上牌和地方补贴。单位都是万元。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from src.briefing_flow.checks import numbers_in
from src.briefing_flow.models import Fact


def sourced(item: dict, facts: list[Fact]) -> float:
    """item = {"value": 10.99, "fact": 8}。word 用于“减半”这类没有数字的说法。"""
    fact = facts[item["fact"] - 1]
    text = f"{fact.value} {fact.quote}"
    if "word" in item:
        if item["word"] not in text:
            raise ValueError(f"F{item['fact']} 里没有“{item['word']}”")
    elif not numbers_in(str(item["value"])) <= numbers_in(text):
        raise ValueError(f"{item['value']} 不在 F{item['fact']} 里：{fact.value}")
    return float(item["value"])


def purchase_tax(price: float, vat: float, rate: float, relief_share: float, relief_cap: float) -> float:
    full = price / (1 + vat) * rate
    return full - min(full * relief_share, relief_cap)


def subsidy(price: float, share: float, cap: float) -> float:
    return min(price * share, cap)


def compute(spec: dict, facts: list[Fact]) -> list[dict]:
    p = {k: sourced(v, facts) for k, v in spec["policy"].items()}
    rows = []
    for car in spec["cars"]:
        price = sourced(car["price"], facts)
        tax = purchase_tax(price, p["vat_pct"] / 100, p["tax_rate_pct"] / 100, p["relief_share"], p["relief_cap"])
        sub = subsidy(price, p["subsidy_pct"] / 100, p["subsidy_cap"]) if car["trade_in"] else 0.0
        rows.append({"name": car["name"], "trade_in": car["trade_in"], "invoice": price, "tax": round(tax, 2),
                     "subsidy": round(sub, 2), "net": round(price + tax - sub, 2), "facts": [car["price"]["fact"]]})
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("spec")
    args = ap.parse_args()
    facts = [Fact(**x) for x in json.loads((Path(args.run) / "verified_facts.json").read_text(encoding="utf-8"))]
    for r in compute(json.loads(Path(args.spec).read_text(encoding="utf-8")), facts):
        print(f"{r['name']:<34} 置换={'是' if r['trade_in'] else '否'} 开票{r['invoice']:.2f} 购置税{r['tax']:.2f} 补贴{r['subsidy']:.2f} 实付{r['net']:.2f} F{r['facts']}")


if __name__ == "__main__":
    main()
