from __future__ import annotations

import pytest

from experiments.landed_price import compute, purchase_tax, subsidy
from tests.test_briefing_flow import _fact

FACTS = [_fact(value="22.60万元", quote="指导价22.60万元"), _fact(value="增值税13%", quote="税率为13%"),
         _fact(value="税率10%", quote="车辆购置税的税率为百分之十，即10%"),
         _fact(value="减半，上限1.5万元", quote="减半征收，减税额不超过1.5万元"), _fact(value="8%，最高1.5万元", quote="按8%补贴，最高1.5万元")]
POLICY = {"vat_pct": {"value": 13, "fact": 2}, "tax_rate_pct": {"value": 10, "fact": 3},
          "relief_share": {"value": 0.5, "fact": 4, "word": "减半"}, "relief_cap": {"value": 1.5, "fact": 4},
          "subsidy_pct": {"value": 8, "fact": 5}, "subsidy_cap": {"value": 1.5, "fact": 5}}


def test_formula():
    assert purchase_tax(22.6, 0.13, 0.10, 0.5, 1.5) == pytest.approx(1.0)  # 20*10%=2，减半
    assert purchase_tax(45.2, 0.13, 0.10, 0.5, 1.5) == pytest.approx(2.5)  # 40*10%=4，减半是2，封顶减1.5
    assert subsidy(10, 0.08, 1.5) == pytest.approx(0.8) and subsidy(30, 0.08, 1.5) == 1.5


def test_compute_with_and_without_trade_in():
    car = {"name": "x", "price": {"value": 22.6, "fact": 1}}
    rows = compute({"policy": POLICY, "cars": [{**car, "trade_in": False}, {**car, "trade_in": True}]}, FACTS)
    assert [r["net"] for r in rows] == [23.6, 22.1]


def test_number_must_come_from_the_named_fact():
    car = {"name": "x", "trade_in": False, "price": {"value": 21.6, "fact": 1}}
    with pytest.raises(ValueError, match="F1"):
        compute({"policy": POLICY, "cars": [car]}, FACTS)
    with pytest.raises(ValueError, match="减半"):
        compute({"policy": {**POLICY, "relief_share": {"value": 0.5, "fact": 1, "word": "减半"}}, "cars": []}, FACTS)
