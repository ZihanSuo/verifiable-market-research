"""某个行业、某个市场专用的计算。通用流程不依赖它，brief 里写了 calculator 才会用。

要加新的：写一个有 needs、facts、table 的类，登记进 CALCULATORS，再把名字加进 models.BriefingBrief.calculator。
"""

from __future__ import annotations

from .compare import NOT_VERIFIED, View, full_name, label, md_table, version_key
from .models import Fact


def purchase_tax(price: float, vat: float, rate: float, relief_share: float, relief_cap: float) -> float:
    """价格含增值税，单位万元。先剔除增值税再乘税率，减免封顶。"""
    full = price / (1 + vat) * rate
    return full - min(full * relief_share, relief_cap)


def subsidy(price: float, share: float, cap: float) -> float:
    return min(price * share, cap)


class CnNevPricePaid:
    """中国买新能源乘用车的到手价：开票价 + 购置税 - 全国置换更新补贴。单位万元。

    税率、减免和补贴都来自查到的政策事实，这里只有公式。"""

    POLICY = ("vat_rate", "tax_rate", "tax_relief", "relief_cap", "subsidy_rate", "subsidy_cap")
    needs = (*POLICY, "offer_price")

    @classmethod
    def _policy(cls, view: View) -> dict[str, tuple[int, float]] | None:
        out = {}
        for m in cls.POLICY:
            got = view.single(view.pick(None, m), view.brief.metric(m).label)
            if got is None:
                return None
            out[m] = (got[0], got[2])
        return out

    @classmethod
    def facts(cls, view: View) -> list[Fact]:
        """每个有限时价的版本、每个车型最便宜的版本、领航辅助起配版本，各算一个。

        政策参数缺一项或有冲突就全部不算。"""
        pol = cls._policy(view)
        if pol is None:
            return []
        p = {k: v for k, (_, v) in pol.items()}
        refs = "".join(f"[F{i}]" for i in sorted({i for i, _ in pol.values()}))
        starts = [m.name for m in view.brief.metrics if m.display == "cheapest_version"]
        out: list[Fact] = []
        for ent in view.brief.entities:
            marked = {version_key(f.attribute) for m in starts for _, f in view.pick(ent, m)}
            for pos, (i, f, listed) in enumerate(view.lineup(ent)):
                offer = view.version_value(ent, "offer_price", f.attribute)
                if offer is None and view.for_version(ent, "offer_price", f.attribute):
                    continue  # 限时价冲突，不算
                if not offer and pos and version_key(f.attribute) not in marked:
                    continue
                for trade_in in (False, True):
                    use = offer if offer and (trade_in or not offer[1].needs_trade_in) else (i, f, listed)
                    price = use[2]
                    tax = purchase_tax(price, p["vat_rate"] / 100, p["tax_rate"] / 100, p["tax_relief"] / 100, p["relief_cap"])
                    sub = subsidy(price, p["subsidy_rate"] / 100, p["subsidy_cap"]) if trade_in else 0.0
                    basis = "offer price" if use is offer else "list price"
                    out.append(Fact(
                        entity=ent, kind="computed", source_type="other", source_url="", label_en=label(f),
                        attribute=f"到手价（{'置换旧车' if trade_in else '不置换'}）：{f.attribute}", value=f"{price + tax - sub:.2f}万元",
                        quote=f"{basis} {price:.2f} [F{use[0]}] + purchase tax {tax:.2f} - national trade-in subsidy {sub:.2f} {refs}"))
        return out

    @staticmethod
    def table(view: View) -> str:
        paid: dict[tuple[str, str], dict[bool, str]] = {}
        for i, f in enumerate(view.facts, 1):
            if f.kind == "computed":
                paid.setdefault((f.entity, label(f)), {})["置换旧车" in f.attribute] = f"{f.value.removesuffix('万元')} [F{i}]"
        if not paid:
            return ""
        return ("**Estimated price paid** (RMB 10k, calculated by code: price plus purchase tax, minus the national trade-in subsidy. "
                "Excludes insurance, registration and local subsidies. Assumes offers and the subsidy can be combined.)\n\n"
                + md_table([["Version", "No trade-in", "With trade-in"],
                            *[[full_name(view.name(e), v), c.get(False, NOT_VERIFIED), c.get(True, NOT_VERIFIED)] for (e, v), c in paid.items()]]))


CALCULATORS = {"cn_nev_price_paid": CnNevPricePaid}
