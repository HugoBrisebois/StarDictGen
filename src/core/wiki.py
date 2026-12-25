"""
this file is supposed to be a class that will allow for the program to scrape any
wiki page that be wikipedia or a fandom.wiki page and any other source that is based
on the mediawiki api/backend
"""

import json
import urllib.parse
import urllib.request

API_URL = "https://en.wikipedia.org/w/api.php"
HEADERS = {"User=Agent": "DictionaryGenerator/0.1 "}
SKIP_SECTIONS = {
    "plot",
    "synopsis",
    "reception",
    "adaptations",
    "refernces",
    " external links",
    "see also",
}


class WikiScraper:
    def mediawiki_get(self, params: dict) -> dict:
        params["format"] = "json"
        url = f"{API_URL}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))

    def get_lore_sections(self, book_title: str) -> list[dict]:
        # find candidate pages
        search = self.mediawiki_get(
            {
                "action": "query",
                "list": "search",
                "srsearch": f"{book_title} character PR glossary OR terminology",
                "srlimit": 4,
            }
        )
        hits = search.get("query", {}).get("search", [])
        collected = []

        for hit in hits:
            page_id = hit["pageid"]
            # checl section headers before pulling heavy text
            sec_data = self.mediawiki_get(
                {"action": "parse", "pageid": page_id, "prop": "sections"}
            )
            sections = sec_data.get("parse", {}).get("sections", [])

            # always grad section 0 (the lead summary) + non plot lore sections
            wanted_indices = ["0"] + [
                s["index"]
                for s in sections
                if s["line"].strip().lower() not in SKIP_SECTIONS
                and int(s["level"]) <= 3
            ]

            # pull the page's plain-text extract (capped to staywithin free-teir token badgets)
            ext_data = self.mediawiki_get(
                {
                    "action": "query",
                    "prop": "extracts",
                    "explaintext": 1,
                    "exchars": 12000,
                    "pageids": page_id,
                }
            )
            page = ext_data.get("query", {}).get("pages", {}).get(str(page_id), {})
            if page.get("extract"):
                collected.append(
                    {
                        "page_title": page["title"],
                        "sections_found": [
                            s["line"] for s in sections if s["index"] in wanted_indices
                        ],
                        "text": page["extract"],
                    }
                )
        return collected
