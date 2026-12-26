from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Iterable

from google import genai
from google.genai import types
from google.genai.errors import APIError
from pydantic import BaseModel, Field


class LoreEntry(BaseModel):
    term: str
    aliases: list[str] = Field(default_factory=list)
    category: str = Field(description="character, faction, place, concept, or artifact")
    role_or_sigil: str = Field(
        default="", description="Title, sigil, motto, or 3-6 word tag"
    )
    affiliation: str = Field(default="", description="House, order, planet, or faction")
    key_ties: list[str] = Field(
        default_factory=list, description="1-2 key relationships or traits"
    )
    short_def: str = Field(
        description="Spoiler-safe Kobo popup definition, under 45 words"
    )
    pronunciation: str = Field(default="", description="Optional phonetic guide")
    spoiler_safe: bool = True


class LoreBatch(BaseModel):
    entries: list[LoreEntry]


def chunk_text(text: str, chunk_size: int = 10000, overlap: int = 400) -> list[str]:
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned) <= chunk_size:
        return [cleaned]
    chunks: list[str] = []
    start = 0
    step = max(1, chunk_size - overlap)
    while start < len(cleaned):
        piece = cleaned[start : start + chunk_size].strip()
        if piece:
            chunks.append(piece)
        start += step
    return chunks


def merge_entries(batches: Iterable[Iterable[LoreEntry]]) -> list[LoreEntry]:
    merged: dict[str, LoreEntry] = {}
    order: list[str] = []

    for batch in batches:
        for entry in batch:
            key = " ".join(entry.term.split()).strip().lower()
            if not key:
                continue
            if key not in merged:
                order.append(key)
                merged[key] = LoreEntry(
                    term=" ".join(entry.term.split()).strip(),
                    aliases=list(entry.aliases),
                    category=entry.category.strip() or "lore",
                    role_or_sigil=entry.role_or_sigil.strip(),
                    affiliation=entry.affiliation.strip(),
                    key_ties=list(entry.key_ties),
                    short_def=entry.short_def.strip(),
                    pronunciation=entry.pronunciation.strip(),
                    spoiler_safe=entry.spoiler_safe,
                )
                continue

            existing = merged[key]
            existing_aliases = {a.strip().lower() for a in existing.aliases}
            for alias in entry.aliases:
                clean = " ".join(alias.split()).strip()
                if (
                    clean
                    and clean.lower() != key
                    and clean.lower() not in existing_aliases
                ):
                    existing.aliases.append(clean)
                    existing_aliases.add(clean.lower())

            existing_ties = {t.strip().lower() for t in existing.key_ties}
            for tie in entry.key_ties:
                clean = " ".join(tie.split()).strip()
                if clean and clean.lower() not in existing_ties:
                    existing.key_ties.append(clean)
                    existing_ties.add(clean.lower())

            if len(entry.role_or_sigil.strip()) > len(existing.role_or_sigil.strip()):
                existing.role_or_sigil = entry.role_or_sigil.strip()
            if len(entry.affiliation.strip()) > len(existing.affiliation.strip()):
                existing.affiliation = entry.affiliation.strip()
            if len(entry.short_def.strip()) > len(existing.short_def.strip()):
                existing.short_def = entry.short_def.strip()
            if not existing.pronunciation and entry.pronunciation.strip():
                existing.pronunciation = entry.pronunciation.strip()
            existing.spoiler_safe = existing.spoiler_safe and entry.spoiler_safe

    return [merged[k] for k in order]


@dataclass
class LoreClient:
    api_key: str | None = None
    research_model: str = "gemini-3.5-flash-lite"
    compile_model: str = "gemini-3.5-flash-lite"
    max_retries: int = 4
    batch_delay_sec: float = 2.0

    def __post_init__(self) -> None:
        key = (self.api_key or os.environ.get("GEMINI_API_KEY") or "").strip()
        self.research_model = (
            os.environ.get("GEMINI_RESEARCH_MODEL") or self.research_model
        ).strip()
        self.compile_model = (
            os.environ.get("GEMINI_COMPILE_MODEL") or self.compile_model
        ).strip()
        if not key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Set it in the same terminal before "
                "running DictionaryGenerator."
            )
        self._client = genai.Client(api_key=key)

    def close(self) -> None:
        self._client.close()

    def _call_with_backoff(self, fn):
        delay = 2.0
        for attempt in range(self.max_retries + 1):
            try:
                return fn()
            except APIError as exc:
                message = str(exc)
                if (
                    getattr(exc, "code", None) == 400
                    or "API_KEY_INVALID" in message
                    or "API key not valid" in message
                ):
                    raise RuntimeError(
                        "Google rejected the Gemini API key. Set GEMINI_API_KEY "
                        "to a valid key in the same terminal, then rerun the command."
                    ) from exc
                is_quota = getattr(exc, "code", None) == 429 or "429" in message
                if not is_quota or attempt == self.max_retries:
                    raise
                time.sleep(delay)
                delay *= 2.0

    def research_lore_brief(
        self,
        title: str,
        author: str,
        spoiler_cutoff: str | None = None,
    ) -> tuple[str, list[str]]:
        cutoff_rule = (
            f"Exclude all plot events, deaths, or reveals after: {spoiler_cutoff}."
            if spoiler_cutoff
            else "Keep descriptions spoiler-light where possible."
        )
        prompt = (
            f"Summarize major characters, houses/factions, locations, artifacts, "
            f"and invented terms for '{title}' by {author}. {cutoff_rule}"
        )
        resp = self._call_with_backoff(
            lambda: self._client.models.generate_content(
                model=self.research_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    tools=[{"google_search": {}}],
                    temperature=0.2,
                ),
            )
        )
        urls: list[str] = []
        candidates = resp.candidates or []
        if candidates and candidates[0].grounding_metadata:
            chunks = candidates[0].grounding_metadata.grounding_chunks or []
            for ch in chunks:
                uri = ch.web.uri if ch.web else None
                if uri and uri not in urls:
                    urls.append(uri)
        return (resp.text or "").strip(), urls

    def compile_entries_batch(
        self,
        title: str,
        author: str,
        source_context: str,
        terms: list[str] | None = None,
        spoiler_cutoff: str | None = None,
        focus_category: str | None = None,
    ) -> list[LoreEntry]:
        focus_terms = (
            f"Prioritize these terms if present: {', '.join(terms)}."
            if terms
            else "Extract as many distinct names, factions, places, artifacts, and terms as supported."
        )
        category_hint = (
            f"Focus especially on category '{focus_category}', while still keeping accurate entries."
            if focus_category
            else ""
        )
        cutoff = spoiler_cutoff or "none specified"
        prompt = (
            f"Book: {title} by {author}\n"
            f"Spoiler cutoff: {cutoff}\n"
            f"{focus_terms}\n{category_hint}\n\n"
            f"Source notes:\n{source_context[:14000]}"
        )
        config = types.GenerateContentConfig(
            system_instruction=(
                "You build dense, scannable Kobo e-reader dictionary entries. "
                "Never include spoilers past the cutoff. Populate role_or_sigil, "
                "affiliation, key_ties, pronunciation, and common aliases/nicknames."
            ),
            response_mime_type="application/json",
            response_schema=LoreBatch,
            temperature=0.2,
        )
        resp = self._call_with_backoff(
            lambda: self._client.models.generate_content(
                model=self.compile_model,
                contents=prompt,
                config=config,
            )
        )
        parsed: LoreBatch | None = resp.parsed
        if parsed is None:
            parsed = LoreBatch.model_validate_json(resp.text or '{"entries":[]}')
        return parsed.entries

    def compile_entries_chunked(
        self,
        title: str,
        author: str,
        source_context: str,
        terms: list[str] | None = None,
        spoiler_cutoff: str | None = None,
        max_chunks: int = 4,
    ) -> list[LoreEntry]:
        chunks = chunk_text(source_context, chunk_size=10000, overlap=400)[:max_chunks]
        if not chunks:
            return []

        categories = ("character", "faction", "place", "concept")
        batches: list[list[LoreEntry]] = []
        for idx, piece in enumerate(chunks):
            if idx > 0 and self.batch_delay_sec > 0:
                time.sleep(self.batch_delay_sec)
            batch = self.compile_entries_batch(
                title=title,
                author=author,
                source_context=piece,
                terms=terms,
                spoiler_cutoff=spoiler_cutoff,
                focus_category=categories[idx % len(categories)],
            )
            batches.append(batch)
        return merge_entries(batches)
