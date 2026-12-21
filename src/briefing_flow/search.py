"""搜索服务。用环境变量 SEARCH_PROVIDER 选，不写就是 serper。每个人在自己的 .env 里配自己的 key。

市场和语言来自 brief 的 market，经 BRIEFING_COUNTRY、BRIEFING_LANGUAGE 传进来。
它们只让当地结果排得更靠前，不会把其他国家的结果全去掉。
Tavily 可以再打开 only_language，只留这种语言的网页。2026-12-21 试搜泰语，泰语结果从8条里3条变成8条全是。
"""

from __future__ import annotations

import os
import time

import httpx

QUOTA = "search_quota_exhausted"  # 出现在审计日志和报错里，flow 靠它判断要不要立即停
WAITS = (2, 5, None)  # 几个分支同时搜会碰到限流，等一下再试

# Tavily 的 country 要写英文国名。没列的国家可以按官方文档补：
# https://docs.tavily.com/documentation/api-reference/endpoint/search
TAVILY_COUNTRY = {
    "cn": "china", "th": "thailand", "gb": "united kingdom", "de": "germany", "us": "united states", "fr": "france",
    "it": "italy", "es": "spain", "nl": "netherlands", "jp": "japan", "kr": "south korea", "sg": "singapore",
    "my": "malaysia", "id": "indonesia", "vn": "vietnam", "au": "australia", "br": "brazil", "in": "india",
}


class SearchError(RuntimeError):
    pass


def market() -> tuple[str, str]:
    return os.getenv("BRIEFING_COUNTRY", "cn").lower(), os.getenv("BRIEFING_LANGUAGE", "zh-cn").lower()


def _serper(query: str, site: str, num: int) -> httpx.Response:
    country, lang = market()
    q = f"{query} site:{site}" if site and "site:" not in query else query
    return httpx.post("https://google.serper.dev/search", timeout=20,
                      headers={"X-API-KEY": os.environ["SERPER_API_KEY"], "Content-Type": "application/json"},
                      json={"q": q, "num": num, "gl": country, "hl": lang})


def _tavily(query: str, site: str, num: int) -> httpx.Response:
    country, lang = market()
    if country not in TAVILY_COUNTRY:
        raise SearchError(f"search.py 的 TAVILY_COUNTRY 里没有 {country}，请补上英文国名")
    words = query.split()
    sites = [site] if site else [w[5:] for w in words if w.startswith("site:")]
    body = {"query": " ".join(w for w in words if not w.startswith("site:")), "max_results": num, "search_depth": "basic",
            "country": TAVILY_COUNTRY[country], "language": lang}
    if os.getenv("BRIEFING_ONLY_LANGUAGE") == "1":
        body["filter_by_language"] = True
    if sites:
        body["include_domains"] = sites
    return httpx.post("https://api.tavily.com/search", timeout=30, json=body,
                      headers={"Authorization": f"Bearer {os.environ['TAVILY_API_KEY']}"})


# 名字: (key 的环境变量, 请求函数, 结果列表字段, 网址字段)
PROVIDERS = {"serper": ("SERPER_API_KEY", _serper, "organic", "link"), "tavily": ("TAVILY_API_KEY", _tavily, "results", "url")}


def provider() -> str:
    return (os.getenv("SEARCH_PROVIDER") or "serper").strip().lower()


def check_config() -> str:
    """跑之前先确认选的服务认识、key 填了，免得模型的钱花了才发现搜不了。返回服务名。"""
    name = provider()
    if name not in PROVIDERS:
        raise SearchError(f"SEARCH_PROVIDER={name} 不认识，可以填 {'、'.join(PROVIDERS)}")
    if not os.getenv(PROVIDERS[name][0]):
        raise SearchError(f"{PROVIDERS[name][0]} 未设置")
    if name == "tavily" and market()[0] not in TAVILY_COUNTRY:
        raise SearchError(f"search.py 的 TAVILY_COUNTRY 里没有 {market()[0]}，请补上英文国名")
    return name


def out_of_quota(resp: httpx.Response) -> bool:
    return resp.status_code in (432, 433) or (resp.status_code == 400 and "not enough credits" in resp.text.lower())


def search(query: str, site: str = "", num: int = 10) -> list[dict]:
    """返回 [{title, link}]。失败抛 SearchError，信息里不含 key。"""
    name = check_config()
    _, call, items_key, url_key = PROVIDERS[name]
    for wait in WAITS:
        try:
            resp = call(query, site, max(1, min(num, 10)))
            if resp.status_code == 429 and wait is not None:
                time.sleep(wait)
                continue
            if resp.status_code >= 400:
                raise SearchError(f"{QUOTA}: {name} 额度用完了" if out_of_quota(resp) else f"{name} HTTP {resp.status_code}")
            return [{"title": it.get("title", ""), "link": it.get(url_key, "")} for it in resp.json().get(items_key, [])]
        except (httpx.HTTPError, ValueError) as exc:
            raise SearchError(f"{name} {type(exc).__name__}") from exc
    raise SearchError(f"{name} 一直限流")
