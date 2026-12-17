"""Dataset loading, validation, and metadata enrichment for CineMatch."""

from __future__ import annotations

import ast
import json
import logging
import os
import pickle
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_MOVIES_PATH = BASE_DIR / "movies.pkl"
DEFAULT_SIMILARITY_PATH = BASE_DIR / "similarity.pkl"
DEFAULT_METADATA_JSON_PATH = BASE_DIR / "static" / "data" / "movies_metadata.json"


class DatasetValidationError(RuntimeError):
    """Raised when the movie dataset or similarity matrix fails validation."""


@dataclass(frozen=True)
class ValidationReport:
    """Summary of dataset and similarity matrix integrity checks."""

    movie_count: int
    similarity_shape: tuple[int, int]
    unique_movie_ids: int
    unique_titles: int
    metadata_coverage: int
    is_valid: bool


@dataclass
class MovieDatasetBundle:
    """Validated container holding the DataFrame, similarity matrix, and metadata."""

    movies_df: pd.DataFrame
    similarity_matrix: np.ndarray
    metadata_by_id: dict[int, dict[str, Any]]
    validation: ValidationReport


def _load_pickle(path: Path) -> Any:
    if not path.exists():
        raise FileNotFoundError(f"Required data file not found: {path}")
    with path.open("rb") as handle:
        return pickle.load(handle)


def _normalize_movies_dataframe(raw_movies: Any) -> pd.DataFrame:
    if isinstance(raw_movies, pd.DataFrame):
        df = raw_movies.copy()
    elif isinstance(raw_movies, dict):
        df = pd.DataFrame(raw_movies)
    else:
        raise DatasetValidationError(
            f"Unsupported movies.pkl type: {type(raw_movies).__name__}"
        )

    required_cols = {"movie_id", "title"}
    missing_cols = required_cols - set(df.columns)
    if missing_cols:
        raise DatasetValidationError(
            f"movies.pkl missing required columns: {sorted(missing_cols)}"
        )

    # Reset index so positional indices (0..N-1) match similarity matrix rows 1-to-1.
    df = df.reset_index(drop=True)
    if df.empty:
        raise DatasetValidationError("movies.pkl contains zero rows.")

    if df["movie_id"].isnull().any() or df["title"].isnull().any():
        raise DatasetValidationError("movies.pkl contains null movie_id or title values.")

    df = df.assign(
        movie_id=df["movie_id"].astype(int),
        title=df["title"].astype(str).str.strip(),
    )
    return df


def _validate_similarity_matrix(
    similarity: Any, expected_rows: int
) -> np.ndarray:
    if not isinstance(similarity, np.ndarray):
        similarity = np.asarray(similarity)

    if similarity.ndim != 2:
        raise DatasetValidationError(
            f"similarity.pkl must be 2D, got {similarity.ndim}D."
        )

    rows, cols = similarity.shape
    if rows != cols:
        raise DatasetValidationError(
            f"similarity.pkl must be square, got shape {(rows, cols)}."
        )

    if rows != expected_rows:
        raise DatasetValidationError(
            f"Mismatch between movies ({expected_rows}) and similarity matrix ({rows}x{cols})."
        )

    return similarity


def _safe_int(value: Any) -> int | None:
    if value is None or pd.isna(value):
        return None
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


def _safe_float(value: Any) -> float | None:
    if value is None or pd.isna(value):
        return None
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


def _load_metadata_from_csv(csv_path: Path) -> dict[int, dict[str, Any]]:
    df = pd.read_csv(csv_path)
    metadata: dict[int, dict[str, Any]] = {}
    for _, row in df.iterrows():
        movie_id = _safe_int(row.get("id"))
        if movie_id is None:
            continue
        genres_raw = row.get("genres", "[]")
        try:
            genres = [
                g["name"]
                for g in ast.literal_eval(str(genres_raw))
                if isinstance(g, dict) and g.get("name")
            ]
        except (ValueError, SyntaxError):
            genres = []

        rd_raw = row.get("release_date")
        release_date = "" if rd_raw is None or pd.isna(rd_raw) else str(rd_raw)
        ov_raw = row.get("overview")
        overview = "" if ov_raw is None or pd.isna(ov_raw) else str(ov_raw)
        tg_raw = row.get("tagline")
        tagline = "" if tg_raw is None or pd.isna(tg_raw) else str(tg_raw)

        runtime = _safe_int(row.get("runtime"))
        vote_avg_raw = _safe_float(row.get("vote_average"))
        vote_avg = round(vote_avg_raw, 1) if vote_avg_raw is not None else None
        vote_count = _safe_int(row.get("vote_count")) or 0
        pop_raw = _safe_float(row.get("popularity"))
        popularity = round(pop_raw, 2) if pop_raw is not None else 0.0

        metadata[movie_id] = {
            "genres": genres,
            "release_date": release_date,
            "year": release_date[:4] if len(release_date) >= 4 else "",
            "vote_average": vote_avg,
            "vote_count": vote_count,
            "popularity": popularity,
            "runtime": runtime,
            "overview": overview,
            "tagline": tagline,
        }
    return metadata


def load_metadata_map(
    metadata_json_path: Path = DEFAULT_METADATA_JSON_PATH,
) -> dict[int, dict[str, Any]]:
    """Load real movie metadata from pre-extracted JSON or fallback CSV."""
    if metadata_json_path.exists():
        try:
            with metadata_json_path.open("r", encoding="utf-8") as handle:
                raw = json.load(handle)
            return {int(k): v for k, v in raw.items()}
        except (OSError, ValueError) as exc:
            logger.warning("Failed to read %s: %s", metadata_json_path, exc)

    for candidate in (
        BASE_DIR / "tmdb_5000_movies.csv",
        BASE_DIR / "other" / "datasets" / "tmdb_5000_movies.csv",
        BASE_DIR / "other" / "tmdb_5000_movies.csv",
        BASE_DIR.parent / "tmdb_5000_movies.csv",
    ):
        if candidate.exists():
            try:
                return _load_metadata_from_csv(candidate)
            except Exception as exc:  # pragma: no cover - defensive fallback
                logger.warning("Failed to read CSV %s: %s", candidate, exc)

    return {}


def format_runtime(minutes: int | None) -> str:
    """Format runtime minutes into a readable string like '2h 20m'."""
    if not minutes or minutes <= 0:
        return "N/A"
    hours, mins = divmod(int(minutes), 60)
    if hours and mins:
        return f"{hours}h {mins}m"
    if hours:
        return f"{hours}h"
    return f"{mins}m"


def truncate_text(text: str, max_length: int = 145) -> str:
    """Truncate text cleanly on a word boundary."""
    cleaned = (text or "").strip()
    if not cleaned:
        return "No overview available in dataset."
    if len(cleaned) <= max_length:
        return cleaned
    clipped = cleaned[: max_length - 1].rsplit(" ", 1)[0].rstrip(".,;:")
    return f"{clipped}..."


def build_movie_record(
    movie_id: int,
    title: str,
    metadata_by_id: dict[int, dict[str, Any]],
    similarity_score: float | None = None,
) -> dict[str, Any]:
    """Assemble a standardized movie dictionary from dataset records."""
    meta = metadata_by_id.get(int(movie_id), {})
    genres = meta.get("genres") or []
    release_date = (meta.get("release_date") or "").strip()
    year = (meta.get("year") or "").strip() or (
        release_date[:4] if len(release_date) >= 4 else "N/A"
    )
    rating = meta.get("vote_average")
    rating_display = f"{float(rating):.1f}" if rating is not None else "N/A"
    runtime = meta.get("runtime")
    overview = (meta.get("overview") or "").strip() or "No overview available in dataset."
    tagline = (meta.get("tagline") or "").strip()

    record: dict[str, Any] = {
        "movie_id": int(movie_id),
        "title": title,
        "year": year if year else "N/A",
        "release_date": release_date if release_date else "Release date unavailable",
        "genres": genres if genres else ["Feature Film"],
        "genres_str": " • ".join(genres[:3]) if genres else "Feature Film",
        "rating": float(rating) if rating is not None else None,
        "rating_display": rating_display,
        "vote_count": int(meta.get("vote_count") or 0),
        "popularity": float(meta.get("popularity") or 0.0),
        "runtime": runtime,
        "runtime_display": format_runtime(runtime),
        "overview": overview,
        "short_overview": truncate_text(overview, 145),
        "tagline": tagline,
        "poster_url": "/static/images/fallback-poster.png",
    }
    if similarity_score is not None:
        record["match_score"] = round(float(similarity_score) * 100, 1)
    return record


def load_movie_dataset(
    movies_path: str | Path | None = None,
    similarity_path: str | Path | None = None,
    metadata_json_path: str | Path | None = None,
) -> MovieDatasetBundle:
    """Load, normalize, and validate movies.pkl, similarity.pkl, and metadata."""
    m_path = Path(movies_path) if movies_path else Path(
        os.getenv("MOVIES_PKL_PATH", str(DEFAULT_MOVIES_PATH))
    )
    s_path = Path(similarity_path) if similarity_path else Path(
        os.getenv("SIMILARITY_PKL_PATH", str(DEFAULT_SIMILARITY_PATH))
    )
    meta_path = (
        Path(metadata_json_path)
        if metadata_json_path
        else DEFAULT_METADATA_JSON_PATH
    )

    raw_movies = _load_pickle(m_path)
    movies_df = _normalize_movies_dataframe(raw_movies)

    raw_similarity = _load_pickle(s_path)
    similarity_matrix = _validate_similarity_matrix(raw_similarity, len(movies_df))

    metadata_by_id = load_metadata_map(meta_path)
    coverage = int(movies_df["movie_id"].isin(set(metadata_by_id)).sum())

    report = ValidationReport(
        movie_count=len(movies_df),
        similarity_shape=(int(similarity_matrix.shape[0]), int(similarity_matrix.shape[1])),
        unique_movie_ids=int(movies_df["movie_id"].nunique()),
        unique_titles=int(movies_df["title"].nunique()),
        metadata_coverage=coverage,
        is_valid=True,
    )
    logger.info(
        "Loaded dataset: %d movies, similarity %s, metadata coverage %d/%d",
        report.movie_count,
        report.similarity_shape,
        report.metadata_coverage,
        report.movie_count,
    )

    return MovieDatasetBundle(
        movies_df=movies_df,
        similarity_matrix=similarity_matrix,
        metadata_by_id=metadata_by_id,
        validation=report,
    )
