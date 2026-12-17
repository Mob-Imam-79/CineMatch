"""Tests for intelligent fuzzy movie search and recommendation integration."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from app import create_app  # noqa: E402
from data_loader import load_movie_dataset  # noqa: E402
from recommender import MovieRecommender  # noqa: E402
from tmdb_service import TMDBService  # noqa: E402


@pytest.fixture(scope="module")
def search_recommender() -> MovieRecommender:
    return MovieRecommender(load_movie_dataset())


@pytest.fixture()
def search_client(search_recommender: MovieRecommender, tmp_path: Path):
    app = create_app(
        recommender=search_recommender,
        tmdb=TMDBService(api_key="your_new_tmdb_api_key"),
        database_uri=f"sqlite:///{tmp_path / 'search_test.db'}",
    )
    app.config["TESTING"] = True
    return app.test_client()


@pytest.mark.parametrize(
    ("query", "expected_title"),
    [
        ("avenger", "The Avengers"),
        ("bat man", "Batman"),
        ("spidrman", "Spider-Man"),
        ("ironman", "Iron Man"),
        ("dark night", "The Dark Knight"),
        ("interstelar", "Interstellar"),
        ("The Avengers", "The Avengers"),
        ("Batman Begins", "Batman Begins"),
    ],
)
def test_fuzzy_and_exact_queries_find_expected_movie(
    search_recommender: MovieRecommender, query: str, expected_title: str
) -> None:
    results = search_recommender.search_movies(query, limit=7)
    assert len(results) > 0
    titles = [m["title"] for m in results]
    assert expected_title in titles
    if query in ("The Avengers", "Batman Begins"):
        assert results[0]["title"] == expected_title
        assert results[0]["match_type"] == "exact"


def test_harry_potter_returns_dataset_entries(
    search_recommender: MovieRecommender,
) -> None:
    results = search_recommender.search_movies("harry potter", limit=7)
    assert len(results) >= 5
    assert all("harry potter" in m["title"].lower() for m in results)


def test_unrelated_query_returns_no_results(
    search_recommender: MovieRecommender,
) -> None:
    assert search_recommender.search_movies("xyzrandommovie123", limit=7) == []
    assert search_recommender.search_movies("", limit=7) == []


def test_api_search_and_recommendation_workflow(search_client) -> None:
    # 1. Search API returns structured results for partial/misspelled input
    resp = search_client.get("/api/search?q=avenger")
    assert resp.status_code == 200
    payload = resp.get_json()
    assert payload["query"] == "avenger"
    titles = [item["title"] for item in payload["results"]]
    assert "The Avengers" in titles
    for item in payload["results"]:
        assert "movie_id" in item
        assert "title" in item
        assert "poster_url" in item
        assert "year" in item
        assert "match_score" in item

    # 2. Submitting partial/misspelled query renders friendly "Did you mean" suggestions
    partial_page = search_client.get("/recommend?movie=avenger")
    assert partial_page.status_code == 200
    partial_html = partial_page.get_data(as_text=True)
    assert "No exact match found" in partial_html
    assert "Did You Mean One of These?" in partial_html
    assert "The Avengers" in partial_html

    # 3. Selecting "The Avengers" invokes the original ML model and returns 5 movies
    exact_page = search_client.get("/recommend?movie=The+Avengers")
    assert exact_page.status_code == 200
    exact_html = exact_page.get_data(as_text=True)
    assert "Because You Watched" in exact_html
    assert "Avengers: Age of Ultron" in exact_html

    api_rec = search_client.get("/api/recommend?movie=The+Avengers")
    assert api_rec.status_code == 200
    assert len(api_rec.get_json()["recommendations"]) == 5

    # 4. Completely unrelated query shows friendly empty message without random movies
    no_match = search_client.get("/recommend?movie=xyzrandommovie123")
    assert no_match.status_code == 404
    no_match_html = no_match.get_data(as_text=True)
    assert "We couldn&#39;t find a matching movie. Try another movie title." in no_match_html or (
        "We couldn't find a matching movie. Try another movie title." in no_match_html
    )
