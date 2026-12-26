"""
this file is supposed to be a class that will allow for the program to scrape any
wiki page that be wikipedia or a fandom.wiki page and any other source that is based
on the mediawiki api/backend
"""

import json
import time
import html
import re
import urllib.parse
import urllib.request
import urllib.error

API_URL = "https://en.wikipedia.org/w/api.php"
HEADERS = {"User-Agent": "DictionaryGenerator/0.1"}
SKIP_SECTIONS = {
    "plot",
    "synopsis",
    "reception",
    "adaptations",
    "references",
    "external links",
    "see also",
}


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
    params["format"] = "json"
    url = f"{api_url}?{urllib.parse.urlencode(params)}"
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
            time.sleep(2 ** attempt)
        except urllib.error.URLError:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def get_lore_sections(
    book_title: str, api_url: str = API_URL
) -> list[dict]:
    # find candidate pages
    hits = []
    for query in (
        f"{book_title} character glossary terminology",
        f"{book_title} characters",
        book_title,
    ):
        search = mediawiki_get(
            api_url,
            {
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": 4,
            },
        )
        hits = search.get("query", {}).get("search", [])
        if hits:
            break
    collected = []

    for hit in hits:
        page_id = hit["pageid"]
        # Check section headers before pulling heavy text.
        sec_data = mediawiki_get(
            api_url, {"action": "parse", "pageid": page_id, "prop": "sections"}
        )
        sections = sec_data.get("parse", {}).get("sections", [])

        # Always grab section 0 (the lead summary) plus non-plot lore sections.
        wanted_indices = ["0"] + [
            str(s["index"])
            for s in sections
            if s["line"].strip().lower() not in SKIP_SECTIONS and int(s["level"]) <= 3
        ]

        # pull the page's plain-text extract (capped to staywithin free-teir token badgets)
        ext_data = mediawiki_get(
            api_url,
            {
                "action": "query",
                "prop": "extracts",
                "explaintext": 1,
                "exchars": 12000,
                "pageids": page_id,
            }
        )
        page = ext_data.get("query", {}).get("pages", {}).get(str(page_id), {})
        text = page.get("extract")
        if not text:
            parsed_text = mediawiki_get(
                api_url, {"action": "parse", "pageid": page_id, "prop": "text"}
            )
            text = html_to_text(
                parsed_text.get("parse", {}).get("text", {}).get("*", "")
            )
        if text:
            collected.append(
                {
                    "page_title": page["title"],
                    "sections_found": [
                        s["line"]
                        for s in sections
                        if str(s["index"]) in wanted_indices
                    ],
                    "text": text,
                }
            )
    return collected
