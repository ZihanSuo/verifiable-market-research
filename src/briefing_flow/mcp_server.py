"""研究工具的 MCP server（stdio）。

工具放在 MCP server 里有两个好处：
1. 换框架不用重写工具。CrewAI、Claude Code 或别的 agent harness 都能直接接这个 server。
2. 审计记录在 server 这一侧写。模型说自己“打开过某个页面”不算数，
   server 的日志里有成功抓取的记录才算数。

每次调用都会往 BRIEFING_AUDIT_LOG 追加一行 JSON；抓到的页面全文存进 BRIEFING_PAGE_CACHE，
质检时用来核对摘录是否真的出现在页面里。

单独运行：python -m src.briefing_flow.mcp_server
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
MAX_RETURN_CHARS = 8000
SERPER_URL = "https://google.serper.dev/search"


# ---------------------------------------------------------------- 路径与日志


def audit_log_path() -> Path:
    return Path(os.getenv("BRIEFING_AUDIT_LOG", "outputs_v2/_scratch/audit.jsonl"))


def page_cache_dir() -> Path:
    return Path(os.getenv("BRIEFING_PAGE_CACHE", "outputs_v2/_scratch/pages"))


def current_branch() -> str:
    return os.getenv("BRIEFING_BRANCH", "")


def normalize_url(url: str) -> str:
    """去掉片段、末尾斜杠，host 小写。质检和审计都用它比对 URL。"""
    url = (url or "").strip()
    parts = urlsplit(url)
    path = parts.path.rstrip("/") or ""
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, parts.query, ""))


def cache_key(url: str) -> str:
    return hashlib.sha1(normalize_url(url).encode("utf-8")).hexdigest()


def write_audit(record: dict) -> None:
    path = audit_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"ts": time.time(), "branch": current_branch(), **record}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------- HTML 转文本


class _TextExtractor(HTMLParser):
    _SKIP = {"script", "style", "noscript", "svg", "head"}
    _BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "td"}

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip_depth = 0
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag in self._SKIP:
            self._skip_depth += 1
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self._SKIP and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if not self._skip_depth:
            self.parts.append(data)


def html_to_text(html: str) -> tuple[str, str]:
    parser = _TextExtractor()
    parser.feed(html)
    text = "".join(parser.parts)
    text = re.sub(r"[ \t\u3000\xa0]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n", text)
    return parser.title.strip(), text.strip()


# ---------------------------------------------------------------- 工具实现


def web_search(query: str, site: str = "", num: int = 8) -> str:
    """用 Serper 搜索。site 可选，例如 dongchedi.com、gov.cn。返回标题、链接和摘要。

    注意：搜索摘要不能当证据。要引用某个页面，必须先用 fetch_page 打开它。
    """
    q = f"{query} site:{site}" if site else query
    key = os.getenv("SERPER_API_KEY", "")
    if not key:
        write_audit({"tool": "web_search", "query": q, "ok": False, "error": "no SERPER_API_KEY"})
        return "ERROR: SERPER_API_KEY 未设置"
    try:
        resp = httpx.post(
            SERPER_URL,
            headers={"X-API-KEY": key, "Content-Type": "application/json"},
            json={"q": q, "num": max(1, min(num, 10)), "gl": "cn", "hl": "zh-cn"},
            timeout=20,
        )
        resp.raise_for_status()
        items = resp.json().get("organic", [])
    except Exception as exc:  # noqa: BLE001
        write_audit({"tool": "web_search", "query": q, "ok": False, "error": str(exc)[:200]})
        return f"ERROR: 搜索失败 {exc}"
    lines = [f"[{i + 1}] {it.get('title', '')}\n{it.get('link', '')}\n{it.get('snippet', '')}" for i, it in enumerate(items)]
    write_audit({"tool": "web_search", "query": q, "ok": True, "n_results": len(items)})
    return "\n\n".join(lines) if lines else "（无结果）"


def fetch_page(url: str, max_chars: int = MAX_RETURN_CHARS) -> str:
    """打开一个网页并返回正文文本。只有用这个工具成功打开过的页面，才能在事实表里引用。"""
    norm = normalize_url(url)
    try:
        resp = httpx.get(url, headers={"User-Agent": USER_AGENT}, timeout=25, follow_redirects=True)
        status = resp.status_code
        if status >= 400:
            write_audit({"tool": "fetch_page", "url": norm, "ok": False, "status": status})
            return f"ERROR: HTTP {status}，这个页面不能引用"
        title, text = html_to_text(resp.text)
    except Exception as exc:  # noqa: BLE001
        write_audit({"tool": "fetch_page", "url": norm, "ok": False, "error": str(exc)[:200]})
        return f"ERROR: 打开失败 {exc}，这个页面不能引用"

    if len(text) < 200:
        # 反爬页、跳转页、纯 JS 页面通常只剩很少文字
        write_audit({"tool": "fetch_page", "url": norm, "ok": False, "status": status, "chars": len(text), "error": "too little text"})
        return f"ERROR: 页面几乎没有正文（{len(text)}字），可能被反爬或需要 JS，换一个来源"

    cache = page_cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    (cache / f"{cache_key(url)}.txt").write_text(f"{norm}\n{title}\n\n{text}", encoding="utf-8")
    write_audit({"tool": "fetch_page", "url": norm, "ok": True, "status": status, "chars": len(text)})
    body = text[:max_chars]
    more = f"\n\n……（正文共{len(text)}字，已截断；要找具体内容请用 find_in_page）" if len(text) > max_chars else ""
    return f"URL: {norm}\n标题: {title}\n\n{body}{more}"


def find_in_page(url: str, keyword: str, window: int = 150) -> str:
    """在已经用 fetch_page 打开过的页面里查找关键词，返回上下文原文，方便逐字摘录。"""
    path = page_cache_dir() / f"{cache_key(url)}.txt"
    if not path.exists():
        write_audit({"tool": "find_in_page", "url": normalize_url(url), "keyword": keyword, "ok": False, "error": "not fetched"})
        return "ERROR: 这个页面还没有用 fetch_page 成功打开过"
    text = path.read_text(encoding="utf-8")
    hits = [m.start() for m in re.finditer(re.escape(keyword), text)][:5]
    write_audit({"tool": "find_in_page", "url": normalize_url(url), "keyword": keyword, "ok": True, "hits": len(hits)})
    if not hits:
        return f"页面里没有找到“{keyword}”"
    return "\n---\n".join(text[max(0, h - window): h + len(keyword) + window] for h in hits)


# ---------------------------------------------------------------- MCP 注册


def build_server():
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("briefing-research")
    server.tool()(web_search)
    server.tool()(fetch_page)
    server.tool()(find_in_page)
    return server


if __name__ == "__main__":
    build_server().run()
