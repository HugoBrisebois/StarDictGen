from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import sqlite3
import subprocess
import zipfile
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from core.ai import LoreClient, LoreEntry
from core.wiki import get_lore_sections


def validate_entry(item: dict[str, Any]) -> LoreEntry:
    if hasattr(LoreEntry, "model_validate"):
        return LoreEntry.model_validate(item)
    return LoreEntry.parse_obj(item)  # type: ignore[attr-defined]


def dump_entry(entry: LoreEntry) -> dict[str, Any]:
    if hasattr(entry, "model_dump"):
        return entry.model_dump()
    return entry.dict()  # type: ignore[attr-defined]


def init_db(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lore_cache (
            cache_key TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            author TEXT NOT NULL,
            cutoff TEXT NOT NULL,
            source_tier TEXT NOT NULL,
            sources_json TEXT NOT NULL,
            entries_json TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def make_cache_key(
    title: str, author: str, cutoff: str, wiki_url: str, terms: list[str]
) -> str:
    payload = json.dumps(
        {
            "title": title.strip().lower(),
            "author": author.strip().lower(),
            "cutoff": cutoff.strip().lower(),
            "wiki_url": wiki_url.strip().lower(),
            "terms": [t.strip().lower() for t in terms],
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


def write_dictfile(entries: list[LoreEntry], out_df: Path) -> None:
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

        cat = html.escape(entry.category.strip() or "lore")
        definition = html.escape(entry.short_def.strip())
        spoiler_note = "" if entry.spoiler_safe else " <b>[check cutoff]</b>"
        lines.append(f": <i>{cat}</i><br>{definition}{spoiler_note}")
        lines.append("")

    out_df.write_text("\n".join(lines), encoding="utf-8")


def run_dictgen(df_path: Path, out_zip: Path, dictgen_bin: str) -> None:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    if out_zip.exists():
        out_zip.unlink()
    subprocess.run(
        [dictgen_bin, "-I", "remove", "-o", str(out_zip), str(df_path)],
        check=True,
    )
    if not zipfile.is_zipfile(out_zip):
        out_zip.unlink(missing_ok=True)
        raise RuntimeError(
            f"{dictgen_bin} did not create a valid ZIP dictionary. "
            "The installed 'dictgen' is likely the unrelated zxcvbn/zxcvbn-c "
            "utility. Use a Kobo-compatible dictionary generator and pass its "
            "binary with --dictgen-bin."
        )


def default_dictgen_bin() -> str:
    configured = os.environ.get("DICTGEN_BIN")
    if configured:
        return configured
    project_bin = Path(__file__).resolve().parents[1] / ".venv" / "bin" / "dictgen-kobo"
    if project_bin.is_file():
        return str(project_bin)
    return "dictgen"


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
        "--dictgen-bin",
        default=default_dictgen_bin(),
        help="Path to Kobo-compatible dictgen binary",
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
    try:
        row = (
            None
            if args.refresh
            else conn.execute(
                "SELECT source_tier, sources_json, entries_json FROM lore_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
        )

        entries: list[LoreEntry] | None = None
        source_tier = ""
        sources: list[str] = []

        if row:
            source_tier, sources_json, entries_json = row
            try:
                sources = json.loads(sources_json)
                entries = [validate_entry(item) for item in json.loads(entries_json)]
            except (ValidationError, json.JSONDecodeError, TypeError):
                entries = None  # Stale/corrupt cache row; regenerate cleanly

        if entries is None:
            sections = get_lore_sections(args.title, api_url=args.wiki_url)
            context = format_wiki_context(sections)

            client = LoreClient()
            try:
                if len(context.strip()) >= 500:
                    source_tier = "mediawiki"
                    sources = [args.wiki_url]
                else:
                    context, sources = client.research_lore_brief(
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
                    json.dumps([dump_entry(e) for e in entries]),
                ),
            )
            conn.commit()
    finally:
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
        "entries": [dump_entry(e) for e in entries],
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
