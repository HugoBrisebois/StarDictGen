from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

API_URL = "https://en.wikipedia.org/w/api.php"
HEADERS = {
    "User-Agent": "DictionaryGenerator/0.2 (https://github.com/HugoBrisebois; local-kobo-dict)"
}
SKIP_SECTIONS = {
    "plot",
    "synopsis",
    "reception",
    "adaptations",
    "references",
    "external links",
    "see also",
}
LORE_KEYWORDS = (
    "character",
    "house",
    "faction",
    "clan",
    "order",
    "place",
    "location",
    "world",
    "glossary",
    "terminology",
    "magic",
    "artifact",
    "religion",
    "culture",
    "history",
)


def normalize_api_url(api_url: str) -> str:
    api_url = api_url.strip()
    if not api_url:
        raise ValueError("MediaWiki API URL cannot be empty.")
    if not api_url.startswith(("http://", "https://")):
        api_url = f"https://{api_url}"
    api_url = api_url.split("?", 1)[0].rstrip("/")
    if not api_url.endswith("api.php"):
        api_url = f"{api_url}/api.php"
    return api_url


def html_to_text(value: str) -> str:
    value = re.sub(r"<script\b[^>]*>.*?</script>", "", value, flags=re.I | re.S)
    value = re.sub(r"<style\b[^>]*>.*?</style>", "", value, flags=re.I | re.S)
    value = re.sub(r"<(br|p|div|h[1-6]|li|tr)\b[^>]*>", "\n", value, flags=re.I)
    value = re.sub(r"<[^>]+>", " ", value)
    value = html.unescape(value)
    return "\n".join(
        line.strip()
        for line in re.sub(r"[ \t]+", " ", value).splitlines()
        if line.strip()
    )


def mediawiki_get(api_url: str, params: dict) -> dict:
    api_url = normalize_api_url(api_url)
    query_params = dict(params)
    query_params["format"] = "json"
    url = f"{api_url}?{urllib.parse.urlencode(query_params)}"
    req = urllib.request.Request(url, headers=HEADERS)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 403:
                raise RuntimeError(
                    "The MediaWiki server returned HTTP 403 Forbidden. Verify that "
                    "--wiki-url is the wiki root or api.php URL and that the site "
                    "allows automated API access."
                ) from exc
            if exc.code == 404:
                raise RuntimeError(
                    "The MediaWiki API URL was not found (HTTP 404). "
                    "Pass the wiki root or an api.php URL."
                ) from exc
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 3:
                raise
            time.sleep(2**attempt)
        except urllib.error.URLError:
            if attempt == 3:
                raise
            time.sleep(2**attempt)


def _score_section(title: str) -> int:
    lower = title.strip().lower()
    return sum(1 for kw in LORE_KEYWORDS if kw in lower)


def get_lore_sections(
    book_title: str,
    api_url: str = API_URL,
    max_pages: int = 8,
    max_chars_per_page: int = 18000,
) -> list[dict]:
    queries = (
        f"{book_title} characters glossary terminology",
        f"{book_title} houses factions organizations",
        f"{book_title} places planets locations artifacts",
        book_title,
    )
    hits_by_id: dict[int, dict] = {}
    for query in queries:
        search = mediawiki_get(
            api_url,
            {
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": 6,
            },
        )
        for hit in search.get("query", {}).get("search", []):
            pid = int(hit["pageid"])
            if pid not in hits_by_id:
                hits_by_id[pid] = hit
            if len(hits_by_id) >= max_pages:
                break
        if len(hits_by_id) >= max_pages:
            break

    collected: list[dict] = []
    for page_id, hit in hits_by_id.items():
        sec_data = mediawiki_get(
            api_url, {"action": "parse", "pageid": page_id, "prop": "sections"}
        )
        sections = sec_data.get("parse", {}).get("sections", [])

        candidates = [
            s
            for s in sections
            if s.get("line", "").strip().lower() not in SKIP_SECTIONS
            and int(s.get("level", "1")) <= 3
        ]
        candidates.sort(key=lambda s: _score_section(s.get("line", "")), reverse=True)
        wanted_sections = candidates[:8]
        wanted_names = [s["line"] for s in wanted_sections]

        ext_data = mediawiki_get(
            api_url,
            {
                "action": "query",
                "prop": "extracts",
                "explaintext": 1,
                "exchars": max_chars_per_page,
                "pageids": page_id,
            },
        )
        page = ext_data.get("query", {}).get("pages", {}).get(str(page_id), {})
        text = (page.get("extract") or "").strip()

        if len(text) < 400 and wanted_sections:
            chunks: list[str] = []
            for sec in wanted_sections[:5]:
                parsed_sec = mediawiki_get(
                    api_url,
                    {
                        "action": "parse",
                        "pageid": page_id,
                        "section": sec["index"],
                        "prop": "text",
                    },
                )
                sec_html = parsed_sec.get("parse", {}).get("text", {}).get("*", "")
                sec_text = html_to_text(sec_html)
                if sec_text:
                    chunks.append(f"## {sec['line']}\n{sec_text}")
            if chunks:
                text = "\n\n".join(chunks)[:max_chars_per_page]

        if text:
            collected.append(
                {
                    "page_title": page.get("title") or hit.get("title", str(page_id)),
                    "sections_found": wanted_names,
                    "text": text,
                }
            )
    return collected
