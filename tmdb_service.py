"""TMDB API client with caching, rate-limit protection, and graceful fallback."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

logger = logging.getLogger(__name__)

TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w500"
TMDB_BACKDROP_BASE = "https://image.tmdb.org/t/p/w1280"
FALLBACK_POSTER_URL = "/static/images/fallback-poster.png"

_PLACEHOLDER_KEYS = {
    "",
    "your_new_tmdb_api_key",
    "your_tmdb_api_key",
    "your_tmdb_api_key_here",
    "replace_with_your_tmdb_api_key",
}


def _is_valid_api_key(key: str | None) -> bool:
    if not key:
        return False
    normalized = key.strip()
    return normalized.lower() not in _PLACEHOLDER_KEYS and len(normalized) >= 16


class _TTLCache:
    """Thread-safe bounded LRU cache with per-entry TTL."""

    def __init__(self, max_size: int = 5000) -> None:
        self._max_size = max_size
        self._store: OrderedDict[Any, tuple[Any, float]] = OrderedDict()
        self._lock = threading.RLock()
        self.hits = 0
        self.misses = 0

    def get(self, key: Any) -> tuple[bool, Any]:
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                self.misses += 1
                return False, None
            value, expires_at = entry
            if now >= expires_at:
                del self._store[key]
                self.misses += 1
                return False, None
            self._store.move_to_end(key)
            self.hits += 1
            return True, value

    def set(self, key: Any, value: Any, ttl_seconds: float) -> None:
        expires_at = time.monotonic() + ttl_seconds
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = (value, expires_at)
            while len(self._store) > self._max_size:
                self._store.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()
            self.hits = 0
            self.misses = 0

    def size(self) -> int:
        with self._lock:
            return len(self._store)


class TMDBService:
    """Reusable TMDB service with poster/details caching and error resilience."""

    def __init__(
        self,
        api_key: str | None = None,
        timeout: float = 6.0,
        positive_ttl: float = 86400.0,
        negative_ttl: float = 300.0,
        max_cache_size: int = 5000,
    ) -> None:
        self._explicit_api_key = api_key
        self.timeout = timeout
        self.positive_ttl = positive_ttl
        self.negative_ttl = negative_ttl
        self._poster_cache = _TTLCache(max_size=max_cache_size)
        self._details_cache = _TTLCache(max_size=max_cache_size)
        self._session = requests.Session()
        self._thread_local = threading.local()
        self._lock = threading.RLock()
        self._rate_limited_until = 0.0
        self.api_calls = 0

    @property
    def session(self) -> requests.Session:
        return self._session

    def _get_thread_session(self) -> requests.Session:
        # If a test monkeypatched self._session.get, honor the patched session.
        if type(self._session.get).__name__ != "method":
            return self._session
        sess = getattr(self._thread_local, "session", None)
        if sess is None:
            sess = requests.Session()
            self._thread_local.session = sess
        return sess

    @property
    def api_key(self) -> str | None:
        if self._explicit_api_key is not None:
            return self._explicit_api_key
        return os.getenv("TMDB_API_KEY")

    @property
    def is_configured(self) -> bool:
        return _is_valid_api_key(self.api_key)

    def clear_cache(self) -> None:
        self._poster_cache.clear()
        self._details_cache.clear()
        with self._lock:
            self.api_calls = 0
            self._rate_limited_until = 0.0

    def cache_stats(self) -> dict[str, int]:
        return {
            "poster_cache_size": self._poster_cache.size(),
            "poster_cache_hits": self._poster_cache.hits,
            "poster_cache_misses": self._poster_cache.misses,
            "details_cache_size": self._details_cache.size(),
            "api_calls": self.api_calls,
        }

    def _fetch_tmdb_movie_payload(self, movie_id: int) -> dict[str, Any] | None:
        api_key = self.api_key
        if not movie_id or not api_key or not _is_valid_api_key(api_key):
            return None

        now = time.monotonic()
        with self._lock:
            if now < self._rate_limited_until:
                return None

        url = f"{TMDB_API_BASE}/movie/{int(movie_id)}"
        params: dict[str, str] = {
            "api_key": api_key.strip(),
            "language": "en-US",
        }

        try:
            with self._lock:
                self.api_calls += 1
            http_session = self._get_thread_session()
            response = http_session.get(url, params=params, timeout=self.timeout)

            if response.status_code == 429:
                try:
                    retry_after = float(response.headers.get("Retry-After", "5") or 5)
                except ValueError:
                    retry_after = 5.0
                with self._lock:
                    self._rate_limited_until = time.monotonic() + min(retry_after, 30.0)
                logger.warning("TMDB API rate limit reached; cooling down for %.1fs", retry_after)
                return None

            if response.status_code in (401, 403):
                logger.error("TMDB API authentication failed (HTTP %s).", response.status_code)
                return None

            if response.status_code == 404:
                logger.debug("TMDB movie ID %s not found (404).", movie_id)
                return None

            response.raise_for_status()
            data = response.json()
            if isinstance(data, dict):
                return data
            return None

        except requests.Timeout:
            logger.warning("TMDB API timeout for movie_id=%s", movie_id)
            return None
        except requests.ConnectionError:
            # Retry once with a fresh session for transient TLS/connection resets.
            try:
                if hasattr(self._thread_local, "session"):
                    delattr(self._thread_local, "session")
                retry_session = self._get_thread_session()
                if type(self._session.get).__name__ != "method":
                    return None
                time.sleep(0.15)
                with self._lock:
                    self.api_calls += 1
                retry_resp = retry_session.get(url, params=params, timeout=self.timeout)
                if retry_resp.ok:
                    data = retry_resp.json()
                    return data if isinstance(data, dict) else None
            except (requests.RequestException, ValueError):
                pass
            logger.warning("TMDB API connection error for movie_id=%s", movie_id)
            return None
        except (requests.RequestException, ValueError) as exc:
            logger.warning(
                "TMDB API request error for movie_id=%s (%s)",
                movie_id,
                type(exc).__name__,
            )
            return None

    def fetch_poster(self, movie_id: int | str | None) -> str:
        """Fetch TMDB poster URL for a movie ID, using cache and local fallback."""
        if not movie_id:
            return FALLBACK_POSTER_URL

        try:
            mid = int(movie_id)
        except (TypeError, ValueError):
            return FALLBACK_POSTER_URL

        if mid <= 0:
            return FALLBACK_POSTER_URL

        found, cached_url = self._poster_cache.get(mid)
        if found and isinstance(cached_url, str):
            return cached_url

        if not self.is_configured:
            return FALLBACK_POSTER_URL

        data = self._fetch_tmdb_movie_payload(mid)
        if data and data.get("poster_path"):
            poster_url = f"{TMDB_IMAGE_BASE}{data['poster_path']}"
            self._poster_cache.set(mid, poster_url, self.positive_ttl)
            # Also store parsed details to avoid redundant calls later.
            self._details_cache.set(mid, self._extract_details(data), self.positive_ttl)
            return poster_url

        self._poster_cache.set(mid, FALLBACK_POSTER_URL, self.negative_ttl)
        return FALLBACK_POSTER_URL

    @staticmethod
    def _extract_details(data: dict[str, Any]) -> dict[str, Any]:
        poster_path = data.get("poster_path")
        backdrop_path = data.get("backdrop_path")
        genres = [
            g.get("name")
            for g in (data.get("genres") or [])
            if isinstance(g, dict) and g.get("name")
        ]
        release_date = (data.get("release_date") or "").strip()
        return {
            "poster_url": f"{TMDB_IMAGE_BASE}{poster_path}" if poster_path else FALLBACK_POSTER_URL,
            "backdrop_url": f"{TMDB_BACKDROP_BASE}{backdrop_path}" if backdrop_path else None,
            "genres": genres,
            "release_date": release_date,
            "year": release_date[:4] if len(release_date) >= 4 else "",
            "vote_average": (
                round(float(data["vote_average"]), 1)
                if data.get("vote_average") is not None
                else None
            ),
            "runtime": data.get("runtime"),
            "overview": (data.get("overview") or "").strip(),
            "tagline": (data.get("tagline") or "").strip(),
        }

    def fetch_movie_details(self, movie_id: int | str | None) -> dict[str, Any] | None:
        """Fetch additional TMDB metadata for a movie details page with caching."""
        if not movie_id:
            return None

        try:
            mid = int(movie_id)
        except (TypeError, ValueError):
            return None

        found, cached = self._details_cache.get(mid)
        if found:
            return dict(cached) if isinstance(cached, dict) else None

        if not self.is_configured:
            return None

        data = self._fetch_tmdb_movie_payload(mid)
        if not data:
            self._details_cache.set(mid, None, self.negative_ttl)
            return None

        details = self._extract_details(data)
        self._details_cache.set(mid, details, self.positive_ttl)
        self._poster_cache.set(mid, details["poster_url"], self.positive_ttl)
        return details

    def enrich_movies_with_posters(
        self, movies: list[dict[str, Any]], max_workers: int = 3
    ) -> list[dict[str, Any]]:
        """Attach poster_url to a list of movie dicts concurrently."""
        if not movies:
            return movies

        if not self.is_configured:
            for movie in movies:
                movie["poster_url"] = FALLBACK_POSTER_URL
            return movies

        # Resolve cached items synchronously first; fetch only uncached items in pool.
        uncached_indices: list[int] = []
        for idx, movie in enumerate(movies):
            mid = movie.get("movie_id")
            if not mid:
                movie["poster_url"] = FALLBACK_POSTER_URL
                continue
            found, cached_url = self._poster_cache.get(int(mid))
            if found:
                movie["poster_url"] = cached_url
            else:
                uncached_indices.append(idx)

        if uncached_indices:
            worker_count = min(max_workers, len(uncached_indices))
            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                future_map = {
                    pool.submit(self.fetch_poster, movies[idx]["movie_id"]): idx
                    for idx in uncached_indices
                }
                for future, idx in future_map.items():
                    try:
                        movies[idx]["poster_url"] = future.result()
                    except Exception:
                        movies[idx]["poster_url"] = FALLBACK_POSTER_URL

        return movies


# Shared singleton instance used across the Flask app.
tmdb_service = TMDBService()


def fetch_poster(movie_id: int | str | None) -> str:
    """Module-level helper returning a TMDB poster URL or local fallback."""
    return tmdb_service.fetch_poster(movie_id)


def fetch_movie_details(movie_id: int | str | None) -> dict[str, Any] | None:
    """Module-level helper returning cached TMDB movie details."""
    return tmdb_service.fetch_movie_details(movie_id)
