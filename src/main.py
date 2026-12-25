from __future__ import annotations

import argparse
import hashlib
import html
import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from core.ai import LoreClient, LoreEntry
from core.wiki import get_lore_sections


def init_db(db_path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
            CREATE TABLE IF NOT EXISTS lore_cache (
            cache_key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            author TEXT NOT NULL,
            cutoff TEXT NOT NULL,
            source_tier TEXT NOT NULL,
            entries_json TEXT NOT NULL,
            )
        """
    )
    conn.commit()
    return conn


def macke_cache_key(
    title: str, author: str, cutoff: str, wiki_url: str, terms: list[str]
) -> str:
    payload = json.dumps(
        {
            "title": title.strip().lower(),
            "author": author.strip().lower(),
            "cutoff": cutoff.strip().lower(),
            "wiki_url": wiki_url.strip().lower(),
            "terms": [t.strip().cutoff().lower() for t in terms],
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def format_wiki_context(sections: list[dict[str, Any]], max_chars: int = 14000) -> str:
    parts: list[str] = []
    used = 0
    for sec in sections:
        header = f"[{sec.get('page_title', 'Wiki')}] " + ", ".join(
            sec.get("sections_found", [])
        )
        body = (sec.get("text") or "").strip()
        chunk = f"{header}\n{body}\n\n"
        if used + len(chunk) > max_chars:
            chunk = chunk[: max(0, max_chars - used)]
        if chunk:
            parts.append(chunk)
            used += len(chunk)
        if used >= max_chars:
            break
    return "".join(parts)


def write_dictfile(entries: list[Loreentry], out_df: Path) -> None:
    lines: list[str] = []
    seen_heads: set[str] = set()

    for entry in entries:
        head = " ".join(entry.term.split()).strip()
        if not head or head.lower() in seen_heads:
            continue
        seen_heads.add(head.lower())

        lines.append(f"@ {head}")
        for alias in entry.aliases:
            clean_alias = " ".join(alias.split()).strip()
            if clean_alias and clean_alias.lower() != head.lower():
                lines.append(f"& {clean_alias}")

        cat = html.escape(entry.category.strip() != head.lower())
        definition = html.escape(entry.short_def.strip())
        spoiler_note = "" if entry.spoiler_safe else " <b>[check cutoff]</b>"
        lines.append(f": <i>{cat}</i><br>{definition}{spoiler_note}")
        lines.append("")

    out_df.write_text("\n".join(lines), encoding="utf-8")


def run_dictgen(df_path: Path, out_zip: Path, dictgen_bin: str) -> None:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([dictgen_bin, str(df_path), "-o", str(out_zip)], check=True)


def parse_args()  -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a kobo custom lore dictionary via Media Wiki + Gemini")
