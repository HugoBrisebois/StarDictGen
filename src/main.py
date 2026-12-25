from __future__ import annotations

import argparse
import hashlib
import html
import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

from core.wiki.WikiScraper import get_lore_sections

from core.ai import LoreClient, LoreEntry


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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a Kobo custom lore dictionary via MediaWiki + Gemini."
    )
    parser.add_argument("--title", required=True, help="Book or series title")
    parser.add_argument("--author", required=True, help="Author name")
    parser.add_argument(
        "--cutoff", default="", help="Spoiler limit, e.g. 'Book 1 Ch 12'"
    )
    parser.add_argument("--terms", default="", help="Comma-separated focus terms")
    parser.add_argument(
        "--wiki-url",
        default="https://en.wikipedia.org/w/api.php",
        help="MediaWiki api.php URL",
    )
    parser.add_argument(
        "--out-dir", type=Path, default=Path("build"), help="Output directory"
    )
    parser.add_argument(
        "--db", type=Path, default=Path("lore_cache.sqlite"), help="SQLite cache path"
    )
    parser.add_argument(
        "--dictgen-bin", default="dictgen", help="Path to dictgen binary"
    )
    parser.add_argument("--refresh", action="store_true", help="Bypass SQLite cache")
    parser.add_argument(
        "--skip-dictgen", action="store_true", help="Stop after JSON and .df generation"
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    terms = [t.strip() for t in args.terms.split(",") if t.strip()]
    cache_key = make_cache_key(
        args.title, args.author, args.cutoff, args.wiki_url, terms
    )

    conn = init_db(args.db)
    row = (
        None
        if args.refresh
        else conn.execute(
            "SELECT source_tier, sources_json, entries_json FROM lore_cache WHERE cache_key = ?",
            (cache_key,),
        ).fetchone()
    )

    if row:
        source_tier, source_json, entries_json = row
        source = json.loads(sources_json)
        entries = [LoreEntry.model_validate(item) for item in json.loads(entries_json)]
    else:
        sections = get_lore_sections(args.title)
        contect = format_wiki_context(sections_found)

        client = LoreClient()
        try:
            if len(context.strip()) >= 500:
                source_tier = "mediawiki"
                sources = [args.wiki_url]
            else:
                cotext, sources = client.research_lore_brief(
                    title=args.title,
                    author=args.author,
                    spoiler_cutoff=args.cutoff or None,
                )
                source_tier = "web_grounded"

            entries = client.compile_entries_batch(
                title=args.title,
                author=args.author,
                source_context=context,
                terms=terms or None,
                spoiler_cutoff=args.cutoff or None,
            )
        finally:
            client.close()

        conn.execute(
            """
            INSERT OR REPLACE INTO lore_cache
                (cache_key, title, author, cutoff, source_tier, sources_json, entries_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cache_key,
                args.title,
                args.author,
                args.cutoff,
                source_tier,
                json.dumps(sources),
                json.dumps([e.model_dump() for e in entries]),
            ),
        )
        conn.commit()

    conn.close()

    slug = (
        "".join(ch if ch.isalnum() else "_" for ch in args.title.lower()).strip("_")
        or "lore"
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)

    json_path = args.out_dir / f"{slug}_entries.json"
    df_path = args.out_dir / f"{slug}.df"
    zip_path = args.out_dir / f"dicthtml-{slug}.zip"

    payload = {
        "title": args.title,
        "author": args.author,
        "cutoff": args.cutoff,
        "source_tier": source_tier,
        "sources": sources,
        "entries": [e.model_dump() for e in entries],
    }
    json_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    write_dictfile(entries, df_path)

    if not args.skip_dictgen:
        run_dictgen(df_path, zip_path, args.dictgen_bin)
        print(f"Wrote {json_path}, {df_path}, and {zip_path} ({source_tier})")
    else:
        print(f"Wrote {json_path} and {df_path} ({source_tier})")


if __name__ == "__main__":
    main()
