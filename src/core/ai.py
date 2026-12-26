from __future__ import annotations

import os
import time
from dataclasses import dataclass

from google import genai
from google.genai import types
from google.genai.errors import APIError
from pydantic import BaseModel, Field


class LoreEntry(BaseModel):
    term: str
    aliases: list[str] = Field(default_factory=list)
    category: str = Field(description="character, faction, place, concept, or artifact")
    role_or_sigil: str = Field(default="", description="Title, sigil, motto ot 3-6 word tag")
    affiliation: str = Field(default="", description="House, order, planet or faction")
    key_ties: str list[str] = Field(default_factory=list, description="1-2 key relationships or traits")
    short_def: str = Field(
        description="Spoiler-safe Kobo popup definition, under 40 words"
    )
    pronunciation: str = Field(default="", description="optional phonetic guide")
    spoiler_safe: bool = True


class LoreBatch(BaseModel):
    entries: list[LoreEntry]


@dataclass
class LoreClient:
    api_key: str | None = None
    research_model: str = "gemini-3.5-flash-lite"
    compile_model: str = "gemini-3.5-flash-lite"
    max_retries: int = 4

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
                is_quota = getattr(exc, "code", None) == 429 or "429" in str(exc)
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
            f"Summarize major characters, houses/factions, locations, and invented terms "
            f"for '{title}' by {author}. {cutoff_rule}"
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
    ) -> list[LoreEntry]:
        focus = (
            f"Focus on these terms if present: {', '.join(terms)}."
            if terms
            else "Extract the most important names, factions, places, and terms."
        )
        cutoff = spoiler_cutoff or "none specified"
        prompt = (
            f"Book: {title} by {author}\n"
            f"Spoiler cutoff: {cutoff}\n"
            f"{focus}\n\n"
            f"Source notes:\n{source_context[:14000]}"
        )
        config = types.GenerateContentConfig(
            system_instruction=(
                "You build concise Kobo e-reader dictionary entries. "
                "Never include spoilers past the cutoff. Keep aliases to common names/titles."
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
