"""Intelligent multi-tier movie search engine powered by RapidFuzz."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from rapidfuzz import fuzz, process

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_LEADING_ARTICLE_RE = re.compile(r"^(?:the|a|an)\s+")


def normalize_text(text: str) -> str:
    """Normalize a movie title or query for resilient matching."""
    if not text:
        return ""
    ascii_text = (
        unicodedata.normalize("NFKD", text)
        .encode("ascii", "ignore")
        .decode("ascii")
        .lower()
    )
    cleaned = _NON_ALNUM_RE.sub(" ", ascii_text)
    return _MULTI_SPACE_RE.sub(" ", cleaned).strip()


def strip_leading_article(normalized: str) -> str:
    """Strip leading articles ('the ', 'a ', 'an ') when helpful for ranking."""
    stripped = _LEADING_ARTICLE_RE.sub("", normalized).strip()
    return stripped or normalized


@dataclass(frozen=True)
class _IndexedMovie:
    record: dict[str, Any]
    title_lower: str
    normalized: str
    no_article: str
    compact: str
    compact_no_article: str
    tokens: tuple[str, ...]
    popularity: float
    vote_count: int


class MovieSearchEngine:
    """Pre-indexed, zero-reload movie search supporting exact, partial, and fuzzy matching."""

    def __init__(self, catalog_records: list[dict[str, Any]]) -> None:
        self._entries: list[_IndexedMovie] = []
        self._no_art_choices: list[str] = []
        self._compact_no_art_choices: list[str] = []

        for rec in catalog_records:
            title = str(rec.get("title") or "").strip()
            norm = normalize_text(title)
            no_art = strip_leading_article(norm)
            compact = norm.replace(" ", "")
            compact_no_art = no_art.replace(" ", "")
            entry = _IndexedMovie(
                record=rec,
                title_lower=title.lower(),
                normalized=norm,
                no_article=no_art,
                compact=compact,
                compact_no_article=compact_no_art,
                tokens=tuple(norm.split()),
                popularity=float(rec.get("popularity") or 0.0),
                vote_count=int(rec.get("vote_count") or 0),
            )
            self._entries.append(entry)
            self._no_art_choices.append(no_art)
            self._compact_no_art_choices.append(compact_no_art)

    @staticmethod
    def _format_result(
        entry: _IndexedMovie, score: float, match_type: str
    ) -> dict[str, Any]:
        item = dict(entry.record)
        item["match_score"] = round(float(score), 1)
        item["match_type"] = match_type
        return item

    def search(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Run prioritized movie search: exact -> normalized -> partial -> RapidFuzz."""
        raw_query = (query or "").strip()
        if not raw_query:
            return []

        lowered_query = raw_query.lower()
        norm_query = normalize_text(raw_query)
        if not norm_query:
            return []

        q_no_art = strip_leading_article(norm_query)
        compact_query = norm_query.replace(" ", "")
        q_compact_no_art = q_no_art.replace(" ", "")
        query_tokens = tuple(norm_query.split())
        q_tokens_no_art = tuple(q_no_art.split())

        results: list[tuple[int, float, float, int, _IndexedMovie, str]] = []
        seen_ids: set[int] = set()

        def add_candidate(
            tier_rank: int,
            score: float,
            entry: _IndexedMovie,
            match_type: str,
        ) -> None:
            mid = int(entry.record["movie_id"])
            if mid in seen_ids:
                return
            seen_ids.add(mid)
            results.append(
                (
                    tier_rank,
                    float(score),
                    entry.popularity,
                    entry.vote_count,
                    entry,
                    match_type,
                )
            )

        # Priorities 1, 2, 3: Exact, Normalized, and Partial matches
        for entry in self._entries:
            # Priority 1: Exact case-insensitive match
            if entry.title_lower == lowered_query:
                add_candidate(5, 100.0, entry, "exact")
                continue

            # Priority 2: Normalized match (whitespace, punctuation, hyphens, articles)
            if (
                entry.normalized == norm_query
                or entry.compact == compact_query
                or (len(q_tokens_no_art) >= 1 and entry.no_article == q_no_art and len(q_no_art) >= 4)
                or (
                    len(q_compact_no_art) >= 5
                    and entry.compact_no_article == q_compact_no_art
                )
            ):
                add_candidate(4, 98.0, entry, "normalized")
                continue

            # Priority 3: Partial / Word / Compact-substring match
            is_prefix = (
                entry.normalized.startswith(norm_query)
                or entry.no_article.startswith(q_no_art)
                or (len(compact_query) >= 4 and entry.compact.startswith(compact_query))
                or (
                    len(q_compact_no_art) >= 4
                    and entry.compact_no_article.startswith(q_compact_no_art)
                )
            )
            is_substring = (
                len(q_no_art) >= 3 and q_no_art in entry.no_article
            ) or (len(q_compact_no_art) >= 4 and q_compact_no_art in entry.compact_no_article)
            all_tokens_present = len(query_tokens) >= 2 and all(
                any(qt in tok for tok in entry.tokens) for qt in query_tokens
            )

            if is_prefix or is_substring or all_tokens_present:
                base_sim = fuzz.ratio(q_no_art, entry.no_article)
                pop_boost = min(entry.popularity, 150.0) / 15.0  # up to +10
                if is_prefix:
                    tier = 3
                    score = min(96.0, 82.0 + base_sim * 0.1 + pop_boost * 0.4)
                else:
                    tier = 2
                    score = min(92.0, 72.0 + base_sim * 0.12 + pop_boost * 0.4)
                add_candidate(tier, score, entry, "partial")

        if len(results) >= limit:
            results.sort(key=lambda x: (x[0], x[1], x[2], x[3]), reverse=True)
            return [
                self._format_result(item[4], item[1], item[5])
                for item in results[:limit]
            ]

        # Priority 4: RapidFuzz fuzzy matching (only for >= 3 chars, guarded against
        # tiny unrelated titles like "O" or "Pi" matching long queries)
        if len(q_compact_no_art) >= 3:
            fuzzy_pool: dict[int, float] = {}

            # Pass A: full string similarity on article-stripped normalized titles
            for _choice, score, idx in process.extract(
                q_no_art,
                self._no_art_choices,
                scorer=fuzz.ratio,
                limit=30,
                score_cutoff=62.0,
            ):
                fuzzy_pool[idx] = max(fuzzy_pool.get(idx, 0.0), float(score))

            # Pass B: compact similarity (handles missing/extra spaces & letter typos)
            for _choice, score, idx in process.extract(
                q_compact_no_art,
                self._compact_no_art_choices,
                scorer=fuzz.ratio,
                limit=30,
                score_cutoff=65.0,
            ):
                fuzzy_pool[idx] = max(fuzzy_pool.get(idx, 0.0), float(score))

            # Pass C: token-sort & guarded partial matching for multi-word / franchise sequels
            for _choice, score, idx in process.extract(
                q_no_art,
                self._no_art_choices,
                scorer=fuzz.token_sort_ratio,
                limit=25,
                score_cutoff=65.0,
            ):
                fuzzy_pool[idx] = max(fuzzy_pool.get(idx, 0.0), float(score))

            if len(q_compact_no_art) >= 5:
                for _choice, score, idx in process.extract(
                    q_no_art,
                    self._no_art_choices,
                    scorer=fuzz.partial_ratio,
                    limit=30,
                    score_cutoff=76.0,
                ):
                    entry = self._entries[idx]
                    # Only allow partial_ratio when the candidate title is at least
                    # 70% as long as the query (prevents "Pi"/"O"/"Ransom" false positives).
                    if len(entry.compact_no_article) >= len(q_compact_no_art) * 0.7:
                        fuzzy_pool[idx] = max(
                            fuzzy_pool.get(idx, 0.0), float(score) * 0.94
                        )

            # Higher confidence cutoff when exact/partial matches already exist
            min_threshold = 76.0 if results else (74.0 if len(q_compact_no_art) <= 4 else 68.0)

            for idx, base_score in fuzzy_pool.items():
                entry = self._entries[idx]
                if len(entry.compact_no_article) < max(2, len(q_compact_no_art) * 0.45):
                    continue
                if base_score < min_threshold:
                    continue
                pop_boost = min(entry.popularity, 120.0) / 30.0  # up to +4
                add_candidate(1, min(93.0, base_score + pop_boost), entry, "fuzzy")

        # Priority 5: Return sorted matches (or [] if none met threshold)
        results.sort(key=lambda x: (x[0], x[1], x[2], x[3]), reverse=True)
        return [
            self._format_result(item[4], item[1], item[5])
            for item in results[:limit]
        ]
