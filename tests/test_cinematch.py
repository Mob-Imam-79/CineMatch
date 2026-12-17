"""Automated test suite for CineMatch Flask backend and ML recommender."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from app import create_app  # noqa: E402
from data_loader import load_movie_dataset  # noqa: E402
from recommender import MovieNotFoundError, MovieRecommender  # noqa: E402
from tmdb_service import FALLBACK_POSTER_URL, TMDBService  # noqa: E402


@pytest.fixture(scope="module")
def recommender() -> MovieRecommender:
    bundle = load_movie_dataset()
    return MovieRecommender(bundle)


@pytest.fixture()
def mock_tmdb() -> TMDBService:
    return TMDBService(api_key="test_valid_tmdb_api_key_123456")


@pytest.fixture()
def client(recommender: MovieRecommender, tmp_path: Path):
    offline_tmdb = TMDBService(api_key="your_new_tmdb_api_key")
    db_path = tmp_path / "test_public_login_detail.db"
    app = create_app(
        recommender=recommender,
        tmdb=offline_tmdb,
        database_uri=f"sqlite:///{db_path}",
    )
    app.config["TESTING"] = True
    return app.test_client()


def test_dataset_and_similarity_dimensions(recommender: MovieRecommender) -> None:
    validation = recommender.bundle.validation
    assert validation.is_valid is True
    assert validation.movie_count == 4806
    assert validation.similarity_shape == (4806, 4806)
    assert len(recommender.movies_df) == recommender.similarity.shape[0]
    assert validation.metadata_coverage == 4806


def test_batman_begins_recommendations_match_original_model(
    recommender: MovieRecommender,
) -> None:
    result = recommender.recommend("Batman Begins")
    assert result.selected_movie["title"] == "Batman Begins"
    titles = [m["title"] for m in result.recommendations]
    assert len(titles) == 5
    assert titles == [
        "The Dark Knight",
        "Batman",
        "Batman",
        "10th & Wolf",
        "The Dark Knight Rises",
    ]
    ids = [m["movie_id"] for m in result.recommendations]
    assert 2661 in ids and 268 in ids


@pytest.mark.parametrize(
    "title",
    ["Avatar", "Inception", "El Mariachi", "My Date with Drew", "batman begins"],
)
def test_other_and_tail_movies_return_five_recommendations(
    recommender: MovieRecommender, title: str
) -> None:
    result = recommender.recommend(title)
    assert len(result.recommendations) == 5
    for rec in result.recommendations:
        assert rec["movie_id"] > 0
        assert rec["title"]


def test_invalid_and_empty_movie_titles(recommender: MovieRecommender) -> None:
    with pytest.raises(MovieNotFoundError):
        recommender.recommend("This Movie Definitely Does Not Exist 99999")
    with pytest.raises(MovieNotFoundError):
        recommender.recommend("   ")


def test_search_movies_partial_and_empty(recommender: MovieRecommender) -> None:
    assert recommender.search_movies("") == []
    results = recommender.search_movies("Batm", limit=5)
    assert len(results) > 0
    assert any("Batman Begins" == r["title"] for r in results)


def test_tmdb_fetch_poster_success_and_caching(
    mock_tmdb: TMDBService, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "poster_path": "/abc123.jpg",
        "backdrop_path": "/bg456.jpg",
        "genres": [{"name": "Action"}],
        "release_date": "2005-06-15",
        "vote_average": 7.7,
        "runtime": 140,
        "overview": "Origin story.",
        "tagline": "Evil fears the knight.",
    }
    monkeypatch.setattr(mock_tmdb.session, "get", MagicMock(return_value=fake_resp))

    url1 = mock_tmdb.fetch_poster(272)
    url2 = mock_tmdb.fetch_poster(272)

    assert url1 == "https://image.tmdb.org/t/p/w500/abc123.jpg"
    assert url2 == url1
    stats = mock_tmdb.cache_stats()
    assert stats["api_calls"] == 1
    assert stats["poster_cache_hits"] >= 1


def test_tmdb_missing_poster_and_api_errors_use_fallback(
    mock_tmdb: TMDBService, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_poster_resp = MagicMock()
    no_poster_resp.status_code = 200
    no_poster_resp.json.return_value = {"poster_path": None}
    monkeypatch.setattr(mock_tmdb.session, "get", MagicMock(return_value=no_poster_resp))
    assert mock_tmdb.fetch_poster(101) == FALLBACK_POSTER_URL

    mock_tmdb.clear_cache()
    monkeypatch.setattr(
        mock_tmdb.session, "get", MagicMock(side_effect=requests.Timeout("timed out"))
    )
    assert mock_tmdb.fetch_poster(102) == FALLBACK_POSTER_URL

    mock_tmdb.clear_cache()
    rate_resp = MagicMock()
    rate_resp.status_code = 429
    rate_resp.headers = {"Retry-After": "1"}
    monkeypatch.setattr(mock_tmdb.session, "get", MagicMock(return_value=rate_resp))
    assert mock_tmdb.fetch_poster(103) == FALLBACK_POSTER_URL


def test_flask_routes_render_and_api_endpoints(client) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    health_data = health.get_json()
    assert health_data["status"] == "ok"
    assert health_data["movies_count"] == 4806

    home_resp = client.get("/")
    assert home_resp.status_code == 200
    home_html = home_resp.get_data(as_text=True)
    assert "Find Your Next Favourite Movie." in home_html
    assert (
        "This product uses the TMDB API but is not endorsed or certified by TMDB."
        in home_html
    )

    discover_resp = client.get("/discover?genre=Action&sort=rating")
    assert discover_resp.status_code == 200

    rec_resp = client.get("/recommend?movie=Batman+Begins")
    assert rec_resp.status_code == 200
    rec_html = rec_resp.get_data(as_text=True)
    assert "The Dark Knight" in rec_html
    assert "10th &amp; Wolf" in rec_html

    invalid_rec = client.get("/recommend?movie=NonExistentMovieXYZ")
    assert invalid_rec.status_code == 404

    empty_rec = client.get("/recommend?movie=")
    assert empty_rec.status_code == 200

    details_resp = client.get("/movie/272")
    assert details_resp.status_code == 200
    assert "Batman Begins" in details_resp.get_data(as_text=True)

    missing_details = client.get("/movie/999999999")
    assert missing_details.status_code == 404

    fav_resp = client.get("/favorites")
    assert fav_resp.status_code == 302
    assert "/login" in fav_resp.headers["Location"]

    api_search = client.get("/api/search?q=Incep")
    assert api_search.status_code == 200
    assert any(m["title"] == "Inception" for m in api_search.get_json()["results"])

    api_rec = client.get("/api/recommend?movie=Batman+Begins")
    assert api_rec.status_code == 200
    assert len(api_rec.get_json()["recommendations"]) == 5


def test_no_api_key_exposed_in_frontend(
    recommender: MovieRecommender, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret = "super_secret_tmdb_token_987654321"
    secret_tmdb = TMDBService(api_key=secret)
    monkeypatch.setattr(
        secret_tmdb.session, "get", MagicMock(side_effect=requests.Timeout("offline"))
    )
    db_path = tmp_path / "test_secret_check.db"
    app = create_app(
        recommender=recommender,
        tmdb=secret_tmdb,
        database_uri=f"sqlite:///{db_path}",
    )
    c = app.test_client()

    for path in (
        "/",
        "/recommend?movie=Batman+Begins",
        "/movie/272",
        "/discover",
        "/favorites",
        "/health",
    ):
        body = c.get(path).get_data(as_text=True)
        assert secret not in body
        assert "TMDB_API_KEY" not in body

    js_text = APP_ROOT.joinpath("static/js/main.js").read_text(encoding="utf-8")
    assert "api_key" not in js_text.lower()
    assert "TMDB_API_KEY" not in js_text
