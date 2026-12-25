"""Zero-cost, zero-CAPTCHA public API web search helper for Pip's search-and-learn fallback."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import html
import re
from typing import Any

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

_USER_AGENT = "OpenSkydivePip/1.0 (https://github.com/shahriyarmostafa/pip)"
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_TECH_HOWTO_RE = re.compile(
    r"\b(?:windows|win11|win10|shortcut|hotkey|settings|dark\s+mode|bluetooth|wifi|"
    r"taskbar|explorer|edge|chrome|spotify|discord|vscode|python|git|how\s+to|how\s+do\s+i|"
    r"enable|disable|turn\s+on|turn\s+off|fix|install|keyboard|sound|audio|display|screen)\b",
    re.IGNORECASE,
)
_CODE_RE = re.compile(
    r"\b(?:python|javascript|typescript|react|rust|tauri|html|css|sql|git|regex|api|json|error|exception)\b",
    re.IGNORECASE,
)


_STOPWORDS = frozenset(
    {
        "how", "to", "do", "i", "turn", "on", "off", "the", "a", "an", "in", "is", "are",
        "what", "where", "when", "who", "why", "can", "my", "for", "of", "and", "or",
        "windows", "11", "10", "pc", "please", "with", "use", "get", "make", "me",
    }
)


def _relevance_score(query: str, item: dict[str, str]) -> int:
    q_words = [w for w in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(w) >= 2 and w not in _STOPWORDS]
    if not q_words:
        return 1
    hay = f"{item.get('title', '')} {item.get('snippet', '')}".lower()
    return sum(1 for w in set(q_words) if w in hay)


def _clean_text(raw: str, max_len: int = 240) -> str:
    txt = html.unescape(_TAG_RE.sub(" ", raw or ""))
    txt = _WS_RE.sub(" ", txt).strip()
    if len(txt) > max_len:
        txt = txt[: max_len - 1].rstrip() + "…"
    return txt


def _fetch_ddg_instant(query: str, timeout: float) -> list[dict[str, str]]:
    if httpx is None:
        return []
    try:
        resp = httpx.get(
            "https://api.duckduckgo.com/",
            params={"q": query, "format": "json", "no_html": "1", "skip_disambig": "1"},
            headers={"User-Agent": _USER_AGENT},
            timeout=timeout,
            follow_redirects=True,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
    except Exception:
        return []
    out: list[dict[str, str]] = []
    abstract = _clean_text(str(data.get("AbstractText") or ""), 280)
    if abstract:
        out.append(
            {
                "title": _clean_text(str(data.get("Heading") or query), 80),
                "snippet": abstract,
                "url": str(data.get("AbstractURL") or ""),
                "source": str(data.get("AbstractSource") or "DuckDuckGo"),
            }
        )
    for item in data.get("RelatedTopics") or []:
        if not isinstance(item, dict) or not item.get("Text"):
            continue
        out.append(
            {
                "title": _clean_text(str(item.get("Text") or ""), 70),
                "snippet": _clean_text(str(item.get("Text") or ""), 220),
                "url": str(item.get("FirstURL") or ""),
                "source": "DuckDuckGo",
            }
        )
        if len(out) >= 2:
            break
    return out


def _fetch_wikipedia(query: str, timeout: float) -> list[dict[str, str]]:
    if httpx is None:
        return []
    try:
        resp = httpx.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "format": "json",
                "srlimit": "2",
            },
            headers={"User-Agent": _USER_AGENT},
            timeout=timeout,
            follow_redirects=True,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
    except Exception:
        return []
    out: list[dict[str, str]] = []
    for item in (data.get("query") or {}).get("search") or []:
        if not isinstance(item, dict):
            continue
        title = _clean_text(str(item.get("title") or ""), 90)
        snippet = _clean_text(str(item.get("snippet") or ""), 240)
        if not title or not snippet:
            continue
        url = f"https://en.wikipedia.org/wiki/{title.replace(' ', '_')}"
        out.append({"title": title, "snippet": snippet, "url": url, "source": "Wikipedia"})
    return out


def _fetch_stackexchange(query: str, site: str, timeout: float) -> list[dict[str, str]]:
    if httpx is None:
        return []
    try:
        resp = httpx.get(
            "https://api.stackexchange.com/2.3/search/excerpts",
            params={
                "order": "desc",
                "sort": "relevance",
                "q": query,
                "site": site,
                "pagesize": "2",
            },
            headers={"User-Agent": _USER_AGENT},
            timeout=timeout,
            follow_redirects=True,
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
    except Exception:
        return []
    out: list[dict[str, str]] = []
    label = "SuperUser" if site == "superuser" else "StackOverflow"
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        title = _clean_text(str(item.get("title") or ""), 100)
        excerpt = _clean_text(str(item.get("excerpt") or item.get("body") or ""), 240)
        qid = item.get("question_id")
        if not title or not excerpt:
            continue
        url = f"https://{site}.com/q/{qid}" if qid else ""
        out.append({"title": title, "snippet": excerpt, "url": url, "source": label})
    return out


def parse_ddg_instant_json(data: dict[str, Any], query: str = "") -> list[dict[str, str]]:
    """Pure parser helper kept unit-testable without network access."""
    out: list[dict[str, str]] = []
    abstract = _clean_text(str(data.get("AbstractText") or ""), 280)
    if abstract:
        out.append(
            {
                "title": _clean_text(str(data.get("Heading") or query), 80),
                "snippet": abstract,
                "url": str(data.get("AbstractURL") or ""),
                "source": str(data.get("AbstractSource") or "DuckDuckGo"),
            }
        )
    return out


def search_web_snippets(
    query: str,
    max_results: int = 4,
    timeout: float = 3.2,
    shield: Any = None,
) -> list[dict[str, str]]:
    """Query zero-key public knowledge APIs in parallel with secret redaction."""
    raw = (query or "").strip()
    if shield is not None:
        try:
            raw = str(shield.redact_text(raw) or "").strip()
        except Exception:
            return []
    if not raw or max_results <= 0 or httpx is None:
        return []

    tasks = [
        ("ddg", lambda: _fetch_ddg_instant(raw, timeout)),
        ("wiki", lambda: _fetch_wikipedia(raw, timeout)),
    ]
    if _CODE_RE.search(raw):
        tasks.append(("so", lambda: _fetch_stackexchange(raw, "stackoverflow", timeout)))
    elif _TECH_HOWTO_RE.search(raw):
        tasks.append(("su", lambda: _fetch_stackexchange(raw, "superuser", timeout)))

    buckets: dict[str, list[dict[str, str]]] = {}
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futs = {pool.submit(fn): name for name, fn in tasks}
        try:
            for fut in as_completed(futs, timeout=timeout + 1.0):
                name = futs[fut]
                try:
                    buckets[name] = fut.result()
                except Exception:
                    buckets[name] = []
        except TimeoutError:
            pass

    order = (["su", "so", "ddg", "wiki"] if _TECH_HOWTO_RE.search(raw) or _CODE_RE.search(raw) else ["ddg", "wiki", "su", "so"])
    candidates: list[tuple[int, int, dict[str, str]]] = []
    seen: set[str] = set()
    for rank, name in enumerate(order):
        for item in buckets.get(name) or []:
            key = (item.get("title", "") + "|" + item.get("source", "")).lower()
            if key in seen:
                continue
            seen.add(key)
            rel = _relevance_score(raw, item)
            if rel <= 0:
                continue
            candidates.append((rel, -rank, item))
    candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [item for _rel, _rank, item in candidates[:max_results]]


def format_snippets_for_prompt(snippets: list[dict[str, str]], max_chars: int = 850) -> str:
    """Render concise web snippets suitable for local 1.5B prompt injection."""
    if not snippets:
        return ""
    lines: list[str] = []
    used = 0
    for item in snippets:
        src = item.get("source") or "Web"
        title = item.get("title") or ""
        snip = item.get("snippet") or ""
        line = f"- [{src}] {title}: {snip}" if title else f"- [{src}] {snip}"
        if used + len(line) > max_chars and lines:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)
