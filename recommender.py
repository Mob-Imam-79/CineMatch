"""Core machine learning movie recommendation engine for CineMatch.

Preserves the precomputed cosine-similarity model from movies.pkl and
similarity.pkl without retraining or altering the ranking logic.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass
from typing import Any

from data_loader import (
    MovieDatasetBundle,
    build_movie_record,
    load_movie_dataset,
)


class MovieNotFoundError(LookupError):
    """Raised when a requested movie title or ID does not exist in the dataset."""


@dataclass
class RecommendationResult:
    """Structured recommendation response for a selected movie."""

    selected_movie: dict[str, Any]
    recommendations: list[dict[str, Any]]


class MovieRecommender:
    """Wraps the precomputed similarity matrix and movie dataset."""

    def __init__(self, bundle: MovieDatasetBundle | None = None) -> None:
        self.bundle = bundle or load_movie_dataset()
        self.movies_df = self.bundle.movies_df
        self.similarity = self.bundle.similarity_matrix
        self.metadata_by_id = self.bundle.metadata_by_id

        # Precompute fast lookup tables preserving first occurrence for exact title
        # (matching movies[movies['title'] == movie].index[0]).
        self._exact_title_to_index: dict[str, int] = {}
        self._lower_title_to_index: dict[str, int] = {}
        self._id_to_index: dict[int, int] = {}
        self._all_titles: list[str] = []
        self._all_genres: set[str] = set()
        self._catalog_records: list[dict[str, Any]] = []

        seen_ids: set[int] = set()
        movie_ids = self.movies_df["movie_id"].tolist()
        titles = self.movies_df["title"].tolist()
        for pos, (raw_id, raw_title) in enumerate(zip(movie_ids, titles)):
            title = str(raw_title)
            movie_id = int(raw_id)
            if title not in self._exact_title_to_index:
                self._exact_title_to_index[title] = pos
                self._all_titles.append(title)
            lowered = title.lower()
            if lowered not in self._lower_title_to_index:
                self._lower_title_to_index[lowered] = pos
            if movie_id not in self._id_to_index:
                self._id_to_index[movie_id] = pos

            if movie_id not in seen_ids:
                seen_ids.add(movie_id)
                record = build_movie_record(movie_id, title, self.metadata_by_id)
                self._catalog_records.append(record)
                for g in record["genres"]:
                    if g != "Feature Film":
                        self._all_genres.add(g)

        self.available_genres = sorted(self._all_genres)

    def _resolve_index_by_title(self, movie_title: str) -> int:
        cleaned = (movie_title or "").strip()
        if not cleaned:
            raise MovieNotFoundError("Please enter a movie title.")

        if cleaned in self._exact_title_to_index:
            return self._exact_title_to_index[cleaned]

        lowered = cleaned.lower()
        if lowered in self._lower_title_to_index:
            return self._lower_title_to_index[lowered]

        raise MovieNotFoundError(f"Movie '{cleaned}' was not found in the dataset.")

    def _resolve_index_by_id(self, movie_id: int) -> int:
        mid = int(movie_id)
        if mid in self._id_to_index:
            return self._id_to_index[mid]
        raise MovieNotFoundError(f"Movie ID {mid} was not found in the dataset.")

    def _recommend_from_index(self, index: int) -> RecommendationResult:
        """Execute the original cosine-similarity top-5 recommendation algorithm."""
        selected_row = self.movies_df.iloc[index]
        selected_movie = build_movie_record(
            movie_id=int(selected_row["movie_id"]),
            title=str(selected_row["title"]),
            metadata_by_id=self.metadata_by_id,
        )

        distances = sorted(
            list(enumerate(self.similarity[index])),
            reverse=True,
            key=lambda x: x[1],
        )

        recommendations: list[dict[str, Any]] = []
        for idx, score in distances[1:6]:
            rec_row = self.movies_df.iloc[idx]
            recommendations.append(
                build_movie_record(
                    movie_id=int(rec_row["movie_id"]),
                    title=str(rec_row["title"]),
                    metadata_by_id=self.metadata_by_id,
                    similarity_score=float(score),
                )
            )

        return RecommendationResult(
            selected_movie=selected_movie,
            recommendations=recommendations,
        )

    def recommend(self, movie_title: str) -> RecommendationResult:
        """Return the selected movie and 5 similar movies by title."""
        index = self._resolve_index_by_title(movie_title)
        return self._recommend_from_index(index)

    def recommend_by_id(self, movie_id: int) -> RecommendationResult:
        """Return the selected movie and 5 similar movies by TMDB movie ID."""
        index = self._resolve_index_by_id(movie_id)
        return self._recommend_from_index(index)

    def get_movie_by_id(self, movie_id: int) -> dict[str, Any]:
        """Return a single movie record by movie_id."""
        index = self._resolve_index_by_id(movie_id)
        row = self.movies_df.iloc[index]
        return build_movie_record(
            movie_id=int(row["movie_id"]),
            title=str(row["title"]),
            metadata_by_id=self.metadata_by_id,
        )

    def search_movies(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Search movies by partial title, prioritizing exact and prefix matches."""
        cleaned = (query or "").strip().lower()
        if not cleaned:
            return []

        exact: list[dict[str, Any]] = []
        prefix: list[dict[str, Any]] = []
        substring: list[dict[str, Any]] = []

        for record in self._catalog_records:
            lowered = record["title"].lower()
            if lowered == cleaned:
                exact.append(record)
            elif lowered.startswith(cleaned):
                prefix.append(record)
            elif cleaned in lowered:
                substring.append(record)

        prefix.sort(key=lambda r: (r["popularity"], r["vote_count"]), reverse=True)
        substring.sort(key=lambda r: (r["popularity"], r["vote_count"]), reverse=True)

        combined = exact + prefix + substring
        return [dict(item) for item in combined[:limit]]

    def suggest_close_movies(self, query: str, limit: int = 6) -> list[dict[str, Any]]:
        """Suggest close dataset titles when an exact search fails."""
        cleaned = (query or "").strip()
        if not cleaned:
            return []

        partial = self.search_movies(cleaned, limit=limit)
        seen_ids = {m["movie_id"] for m in partial}
        if len(partial) >= limit:
            return partial

        lower_to_title = {t.lower(): t for t in self._all_titles}
        close_lowers = difflib.get_close_matches(
            cleaned.lower(),
            list(lower_to_title.keys()),
            n=limit,
            cutoff=0.45,
        )
        for low in close_lowers:
            title = lower_to_title[low]
            idx = self._exact_title_to_index[title]
            row = self.movies_df.iloc[idx]
            mid = int(row["movie_id"])
            if mid not in seen_ids:
                seen_ids.add(mid)
                partial.append(
                    build_movie_record(mid, str(row["title"]), self.metadata_by_id)
                )
            if len(partial) >= limit:
                break
        return partial

    def get_homepage_sections(self) -> dict[str, Any]:
        """Build real dataset-backed sections for the CineMatch homepage."""
        records = self._catalog_records

        # Featured hero movie: select a high-profile real movie from the dataset.
        featured = None
        for candidate_title in ("The Dark Knight", "Inception", "Interstellar", "Avatar"):
            if candidate_title in self._exact_title_to_index:
                idx = self._exact_title_to_index[candidate_title]
                row = self.movies_df.iloc[idx]
                featured = build_movie_record(
                    int(row["movie_id"]), str(row["title"]), self.metadata_by_id
                )
                break
        if featured is None:
            featured = dict(records[0])

        used_ids: set[int] = set()

        def pick_unique(
            sorted_list: list[dict[str, Any]], count: int, allow_reuse: bool = False
        ) -> list[dict[str, Any]]:
            picked: list[dict[str, Any]] = []
            for item in sorted_list:
                mid = item["movie_id"]
                if not allow_reuse and mid in used_ids:
                    continue
                used_ids.add(mid)
                picked.append(dict(item))
                if len(picked) >= count:
                    break
            return picked

        trending = pick_unique(
            sorted(
                records,
                key=lambda r: (r["popularity"], r["vote_count"]),
                reverse=True,
            ),
            6,
        )

        popular = pick_unique(
            sorted(
                records,
                key=lambda r: (r["vote_count"], r["popularity"]),
                reverse=True,
            ),
            6,
        )

        # Model-driven "Recommended For You" seeded from the featured movie!
        featured_recs = self.recommend_by_id(featured["movie_id"]).recommendations
        recommended_for_you: list[dict[str, Any]] = []
        for rec in featured_recs:
            used_ids.add(rec["movie_id"])
            recommended_for_you.append(dict(rec))
        # Top up to 6 with top-rated acclaimed film if needed
        top_rated = sorted(
            [r for r in records if r["vote_count"] >= 1500 and r["rating"] is not None],
            key=lambda r: (r["rating"] or 0.0, r["vote_count"]),
            reverse=True,
        )
        recommended_for_you.extend(pick_unique(top_rated, 6 - len(recommended_for_you)))

        recently_discovered = pick_unique(
            sorted(
                [r for r in records if r["year"] != "N/A" and r["vote_count"] >= 500],
                key=lambda r: (r["year"], r["rating"] or 0.0, r["popularity"]),
                reverse=True,
            ),
            6,
        )

        explore_movies = pick_unique(
            sorted(
                [r for r in records if r["rating"] is not None and r["vote_count"] >= 800],
                key=lambda r: ((r["rating"] or 0.0) * 10 + min(r["popularity"], 100) / 20),
                reverse=True,
            ),
            6,
        )

        return {
            "featured": featured,
            "trending": trending,
            "popular": popular,
            "recommended_for_you": recommended_for_you,
            "explore_movies": explore_movies,
            "recently_discovered": recently_discovered,
        }

    def get_catalog_movies(
        self,
        genre: str | None = None,
        sort_by: str = "popularity",
        page: int = 1,
        per_page: int = 24,
    ) -> dict[str, Any]:
        """Return paginated real dataset movies for the Discover page."""
        items = self._catalog_records
        if genre and genre.strip():
            target = genre.strip().lower()
            items = [
                r for r in items if any(g.lower() == target for g in r["genres"])
            ]

        if sort_by == "rating":
            items = sorted(
                [r for r in items if r["vote_count"] >= 100],
                key=lambda r: (r["rating"] or 0.0, r["vote_count"]),
                reverse=True,
            )
        elif sort_by == "recent":
            items = sorted(
                items,
                key=lambda r: (r["year"] if r["year"] != "N/A" else "0000", r["popularity"]),
                reverse=True,
            )
        elif sort_by == "title":
            items = sorted(items, key=lambda r: r["title"].lower())
        else:
            items = sorted(
                items,
                key=lambda r: (r["popularity"], r["vote_count"]),
                reverse=True,
            )

        total = len(items)
        total_pages = max(1, (total + per_page - 1) // per_page)
        current_page = max(1, min(page, total_pages))
        start = (current_page - 1) * per_page
        end = start + per_page

        return {
            "movies": [dict(m) for m in items[start:end]],
            "total": total,
            "page": current_page,
            "per_page": per_page,
            "total_pages": total_pages,
        }


def get_recommender() -> MovieRecommender:
    """Factory returning a validated MovieRecommender instance."""
    return MovieRecommender()
