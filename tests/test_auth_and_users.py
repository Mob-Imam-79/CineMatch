"""Authentication, Google OAuth, CSRF, and per-user data isolation tests."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from app import create_app  # noqa: E402
from auth import oauth  # noqa: E402
from data_loader import load_movie_dataset  # noqa: E402
from database import db  # noqa: E402
from models import User, UserFavorite, UserPreference, UserSearchHistory  # noqa: E402
from recommender import MovieRecommender  # noqa: E402
from tmdb_service import TMDBService  # noqa: E402


@pytest.fixture(scope="module")
def shared_recommender() -> MovieRecommender:
    return MovieRecommender(load_movie_dataset())


@pytest.fixture()
def auth_app(shared_recommender: MovieRecommender, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-google-client-id-12345")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-google-client-secret-67890")
    monkeypatch.setenv("SECRET_KEY", "test-flask-secret-key-abcdef")

    db_file = tmp_path / "login_detail.db"
    offline_tmdb = TMDBService(api_key="your_new_tmdb_api_key")
    app = create_app(
        recommender=shared_recommender,
        tmdb=offline_tmdb,
        database_uri=f"sqlite:///{db_file}",
    )
    app.config["TESTING"] = True
    return app, db_file


def _extract_csrf(html: str) -> str:
    match = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
    assert match, "CSRF meta token not found in HTML"
    return match.group(1)


def _oauth_login(client, monkeypatch: pytest.MonkeyPatch, userinfo: dict):
    fake_google = MagicMock()
    fake_google.authorize_access_token.return_value = {"userinfo": userinfo}
    monkeypatch.setattr(oauth, "create_client", lambda name: fake_google if name == "google" else None)
    return client.get("/auth/google/callback", follow_redirects=False)


def test_protected_routes_require_authentication(auth_app) -> None:
    app, _ = auth_app
    client = app.test_client()

    for path in ("/dashboard", "/favorites", "/history", "/profile"):
        resp = client.get(path, follow_redirects=False)
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]

    api_resp = client.post(
        "/api/favorites/toggle",
        json={"movie_id": 272},
        headers={"X-CSRFToken": _extract_csrf(client.get("/login").get_data(as_text=True))},
    )
    assert api_resp.status_code == 401
    assert api_resp.get_json()["error"] == "Authentication required."


def test_google_login_start_and_oauth_callback_lifecycle(
    auth_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = auth_app
    client = app.test_client()

    # 1. Login page renders Google CTA
    login_page = client.get("/login")
    assert login_page.status_code == 200
    assert "Your Movie Journey Starts Here." in login_page.get_data(as_text=True)
    assert "Continue with Google" in login_page.get_data(as_text=True)

    # 2. /auth/google initiates OAuth redirect
    fake_google = MagicMock()
    fake_google.authorize_redirect.side_effect = lambda uri: app.response_class(
        status=302,
        headers={"Location": f"https://accounts.google.com/o/oauth2/v2/auth?redirect_uri={uri}&scope=openid+email+profile"},
    )
    monkeypatch.setattr(oauth, "create_client", lambda name: fake_google if name == "google" else None)
    start_resp = client.get("/auth/google?next=/discover", follow_redirects=False)
    assert start_resp.status_code == 302
    assert "accounts.google.com" in start_resp.headers["Location"]
    assert "/auth/google/callback" in start_resp.headers["Location"]

    # 3. Callback creates new user
    cb_resp = _oauth_login(
        client,
        monkeypatch,
        {
            "sub": "google-sub-alice-001",
            "name": "Alice Cinema",
            "email": "alice@example.com",
            "picture": "https://example.com/alice.jpg",
        },
    )
    assert cb_resp.status_code == 302
    assert cb_resp.headers["Location"].endswith("/discover")

    with app.app_context():
        alice = User.query.filter_by(google_id="google-sub-alice-001").first()
        assert alice is not None
        assert alice.name == "Alice Cinema"
        assert alice.email == "alice@example.com"
        assert alice.profile_picture == "https://example.com/alice.jpg"
        assert alice.created_at is not None
        assert alice.last_login is not None
        first_id = alice.id

    # 4. Dashboard displays welcome and user profile
    dash = client.get("/dashboard")
    assert dash.status_code == 200
    dash_html = dash.get_data(as_text=True)
    assert "Welcome back, Alice Cinema!" in dash_html
    assert "alice@example.com" in dash_html

    # 5. Logout clears session and blocks protected routes
    csrf = _extract_csrf(dash_html)
    logout_resp = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
    assert logout_resp.status_code == 302
    assert client.get("/dashboard", follow_redirects=False).status_code == 302

    # 6. Existing user logs in again -> updates existing row without duplicating
    _oauth_login(
        client,
        monkeypatch,
        {
            "sub": "google-sub-alice-001",
            "name": "Alice Updated",
            "email": "alice@example.com",
            "picture": "https://example.com/alice-v2.jpg",
        },
    )
    with app.app_context():
        users = User.query.filter_by(google_id="google-sub-alice-001").all()
        assert len(users) == 1
        assert users[0].id == first_id
        assert users[0].name == "Alice Updated"


def test_per_user_favorites_and_history_isolation(
    auth_app, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _ = auth_app
    client_a = app.test_client()
    client_b = app.test_client()

    # Log in User A and User B in separate clients
    _oauth_login(
        client_a,
        monkeypatch,
        {"sub": "sub-user-a", "name": "User A", "email": "usera@example.com"},
    )
    _oauth_login(
        client_b,
        monkeypatch,
        {"sub": "sub-user-b", "name": "User B", "email": "userb@example.com"},
    )

    csrf_a = _extract_csrf(client_a.get("/dashboard").get_data(as_text=True))
    csrf_b = _extract_csrf(client_b.get("/dashboard").get_data(as_text=True))

    # User A saves Batman Begins (272) and tests duplicate prevention
    r1 = client_a.post(
        "/api/favorites/toggle",
        json={"movie_id": 272},
        headers={"X-CSRFToken": csrf_a},
    )
    assert r1.status_code == 200
    assert r1.get_json()["is_favorite"] is True

    # Form POST duplicate add should not create a second DB row
    client_a.post(
        "/favorites/add",
        data={"movie_id": "272", "csrf_token": csrf_a},
        follow_redirects=False,
    )

    # User B saves Inception (27205)
    r2 = client_b.post(
        "/api/favorites/toggle",
        json={"movie_id": 27205},
        headers={"X-CSRFToken": csrf_b},
    )
    assert r2.status_code == 200
    assert r2.get_json()["is_favorite"] is True

    # Verify strict isolation on /favorites (inspect <main> body so footer links don't interfere)
    favs_a_main = client_a.get("/favorites").get_data(as_text=True).split("<main>")[1].split("</main>")[0]
    favs_b_main = client_b.get("/favorites").get_data(as_text=True).split("<main>")[1].split("</main>")[0]
    assert "Batman Begins" in favs_a_main
    assert "Inception" not in favs_a_main
    assert "Inception" in favs_b_main
    assert "Batman Begins" not in favs_b_main

    # User A attempts to delete User B's favorite record -> 404 and record stays intact
    with app.app_context():
        user_a = User.query.filter_by(google_id="sub-user-a").first()
        user_b = User.query.filter_by(google_id="sub-user-b").first()
        assert UserFavorite.query.filter_by(user_id=user_a.id).count() == 1
        fav_b = UserFavorite.query.filter_by(user_id=user_b.id).first()
        fav_b_id = fav_b.id

    attack_resp = client_a.post(
        f"/favorites/remove/{fav_b_id}",
        data={"csrf_token": csrf_a},
        follow_redirects=False,
    )
    assert attack_resp.status_code == 404

    with app.app_context():
        assert db.session.get(UserFavorite, fav_b_id) is not None

    # Search history separation
    client_a.get("/recommend?movie=Batman+Begins")
    client_b.get("/recommend?movie=Avatar")

    hist_a_main = client_a.get("/history").get_data(as_text=True).split("<main>")[1].split("</main>")[0]
    hist_b_main = client_b.get("/history").get_data(as_text=True).split("<main>")[1].split("</main>")[0]
    assert "Batman Begins" in hist_a_main
    assert "Avatar" not in hist_a_main
    assert "Avatar" in hist_b_main
    assert "Batman Begins" not in hist_b_main

    # User A cannot delete User B's history item, and clearing A keeps B's history
    with app.app_context():
        hist_b_row = UserSearchHistory.query.filter_by(user_id=user_b.id).first()
        hist_b_id = hist_b_row.id

    assert (
        client_a.post(
            f"/history/delete/{hist_b_id}", data={"csrf_token": csrf_a}
        ).status_code
        == 404
    )
    client_a.post("/history/clear", data={"csrf_token": csrf_a})

    with app.app_context():
        assert UserSearchHistory.query.filter_by(user_id=user_a.id).count() == 0
        assert UserSearchHistory.query.filter_by(user_id=user_b.id).count() == 1

    # Preferences update isolated per user
    client_a.post(
        "/profile",
        data={"csrf_token": csrf_a, "genres": ["Action", "Crime"]},
    )
    with app.app_context():
        pref_a = UserPreference.query.filter_by(user_id=user_a.id).first()
        pref_b = UserPreference.query.filter_by(user_id=user_b.id).first()
        assert pref_a.genres_list == ["Action", "Crime"]
        assert pref_b.genres_list == []

    # CSRF check blocks missing token
    assert (
        client_a.post("/api/favorites/toggle", json={"movie_id": 155}).status_code == 403
    )


def test_database_persists_across_app_restart(
    shared_recommender: MovieRecommender, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "login_detail.db"
    db_uri = f"sqlite:///{db_file}"

    monkeypatch.setenv("GOOGLE_CLIENT_ID", "persist-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "persist-client-secret")
    monkeypatch.setenv("SECRET_KEY", "persist-secret-key")

    app1 = create_app(
        recommender=shared_recommender,
        tmdb=TMDBService(api_key="your_new_tmdb_api_key"),
        database_uri=db_uri,
    )
    c1 = app1.test_client()
    _oauth_login(
        c1,
        monkeypatch,
        {"sub": "sub-persist", "name": "Persist User", "email": "persist@example.com"},
    )
    csrf1 = _extract_csrf(c1.get("/dashboard").get_data(as_text=True))
    c1.post("/api/favorites/toggle", json={"movie_id": 155}, headers={"X-CSRFToken": csrf1})
    c1.get("/recommend?movie=Inception")

    # Simulate application restart with a fresh Flask app instance pointing to same DB file
    app2 = create_app(
        recommender=shared_recommender,
        tmdb=TMDBService(api_key="your_new_tmdb_api_key"),
        database_uri=db_uri,
    )
    with app2.app_context():
        user = User.query.filter_by(google_id="sub-persist").first()
        assert user is not None
        assert user.favorites.count() == 1
        assert user.favorites.first().movie_id == 155
        assert user.search_history.count() == 1
        assert user.search_history.first().searched_movie_title == "Inception"


def test_database_and_secrets_excluded_from_git() -> None:
    ignored = subprocess.run(
        ["git", "check-ignore", "data/login_detail.db", ".env", "login_detail.db"],
        cwd=APP_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ignored.returncode == 0
    assert "data/login_detail.db" in ignored.stdout
    assert ".env" in ignored.stdout

    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=APP_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert ".env" not in tracked
    assert not any(f.endswith((".db", ".sqlite", ".sqlite3")) for f in tracked)
