"""CineMatch Flask web application with Google OAuth and per-user persistence."""

from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required

from auth import init_auth, is_google_oauth_configured, is_safe_redirect_url
from database import db, init_db
from models import UserFavorite, UserPreference, UserSearchHistory, utcnow
from recommender import MovieNotFoundError, MovieRecommender
from tmdb_service import FALLBACK_POSTER_URL, TMDBService, tmdb_service

load_dotenv(Path(__file__).resolve().parent / ".env")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def _merge_tmdb_details(
    movie: dict[str, Any], details: dict[str, Any] | None
) -> dict[str, Any]:
    """Merge optional TMDB details onto a dataset movie record safely."""
    merged = dict(movie)
    if not details:
        merged.setdefault("backdrop_url", None)
        return merged

    if details.get("poster_url"):
        merged["poster_url"] = details["poster_url"]
    if details.get("backdrop_url"):
        merged["backdrop_url"] = details["backdrop_url"]
    if (
        not merged.get("overview")
        or merged["overview"] == "No overview available in dataset."
    ) and details.get("overview"):
        merged["overview"] = details["overview"]
    if not merged.get("tagline") and details.get("tagline"):
        merged["tagline"] = details["tagline"]
    if merged.get("year") == "N/A" and details.get("year"):
        merged["year"] = details["year"]
    if (
        merged.get("release_date") == "Release date unavailable"
        and details.get("release_date")
    ):
        merged["release_date"] = details["release_date"]
    if merged.get("rating") is None and details.get("vote_average") is not None:
        merged["rating"] = details["vote_average"]
        merged["rating_display"] = f"{details['vote_average']:.1f}"
    return merged


def _get_current_user_favorite_ids() -> set[int]:
    """Return movie IDs favorited by the currently authenticated user."""
    if not current_user.is_authenticated:
        return set()
    rows = (
        db.session.query(UserFavorite.movie_id)
        .filter_by(user_id=current_user.id)
        .all()
    )
    return {int(row[0]) for row in rows}


def _record_user_search(movie_id: int | None, movie_title: str) -> None:
    """Persist a search entry strictly scoped to the authenticated user."""
    if not current_user.is_authenticated:
        return
    cleaned_title = (movie_title or "").strip()
    if not cleaned_title:
        return
    entry = UserSearchHistory(
        user_id=current_user.id,
        searched_movie_id=int(movie_id) if movie_id is not None else None,
        searched_movie_title=cleaned_title[:255],
        searched_at=utcnow(),
    )
    db.session.add(entry)
    db.session.commit()


def create_app(
    recommender: MovieRecommender | None = None,
    tmdb: TMDBService | None = None,
    database_uri: str | None = None,
) -> Flask:
    """Application factory for CineMatch."""
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False
    secret = (
        os.getenv("SECRET_KEY")
        or os.getenv("FLASK_SECRET_KEY")
        or secrets.token_hex(32)
    )
    app.secret_key = secret

    rec_engine = recommender or MovieRecommender()
    tmdb_client = tmdb or tmdb_service

    app.extensions["recommender"] = rec_engine
    app.extensions["tmdb"] = tmdb_client

    init_db(app, database_uri=database_uri)
    init_auth(app)

    @app.context_processor
    def inject_globals() -> dict[str, Any]:
        fav_ids = _get_current_user_favorite_ids()
        return {
            "brand_name": "CineMatch",
            "brand_tagline": "Discover Movies You'll Love.",
            "fallback_poster": FALLBACK_POSTER_URL,
            "movie_count": rec_engine.bundle.validation.movie_count,
            "favorite_ids": fav_ids,
            "favorite_count": len(fav_ids),
        }

    # ------------------------------------------------------------------
    # Public Discovery & Recommendation Routes
    # ------------------------------------------------------------------

    @app.route("/", methods=["GET"])
    def home() -> str:
        sections = rec_engine.get_homepage_sections()
        all_movies: list[dict[str, Any]] = [sections["featured"]]
        for key in (
            "trending",
            "popular",
            "recommended_for_you",
            "explore_movies",
            "recently_discovered",
        ):
            all_movies.extend(sections[key])

        tmdb_client.enrich_movies_with_posters(all_movies)
        featured_details = tmdb_client.fetch_movie_details(
            sections["featured"]["movie_id"]
        )
        sections["featured"] = _merge_tmdb_details(
            sections["featured"], featured_details
        )

        return render_template(
            "index.html",
            featured=sections["featured"],
            trending=sections["trending"],
            popular=sections["popular"],
            recommended_for_you=sections["recommended_for_you"],
            explore_movies=sections["explore_movies"],
            recently_discovered=sections["recently_discovered"],
            genres=rec_engine.available_genres,
        )

    @app.route("/discover", methods=["GET"])
    def discover() -> str:
        genre = request.args.get("genre", "").strip()
        sort_by = request.args.get("sort", "popularity").strip() or "popularity"
        try:
            page = int(request.args.get("page", "1"))
        except ValueError:
            page = 1

        catalog = rec_engine.get_catalog_movies(
            genre=genre or None,
            sort_by=sort_by,
            page=page,
            per_page=24,
        )
        tmdb_client.enrich_movies_with_posters(catalog["movies"])

        return render_template(
            "discover.html",
            movies=catalog["movies"],
            total=catalog["total"],
            page=catalog["page"],
            total_pages=catalog["total_pages"],
            selected_genre=genre,
            selected_sort=sort_by,
            genres=rec_engine.available_genres,
        )

    @app.route("/recommend", methods=["GET", "POST"])
    def recommend() -> tuple[str, int] | str:
        if request.method == "POST":
            movie_query = (request.form.get("movie") or "").strip()
            movie_id_raw = (request.form.get("movie_id") or "").strip()
        else:
            movie_query = (request.args.get("movie") or "").strip()
            movie_id_raw = (request.args.get("movie_id") or "").strip()

        if not movie_query and not movie_id_raw:
            quick_picks = rec_engine.get_catalog_movies(per_page=6)["movies"]
            tmdb_client.enrich_movies_with_posters(quick_picks)
            return (
                render_template(
                    "recommendations.html",
                    query="",
                    selected_movie=None,
                    recommendations=[],
                    suggestions=quick_picks,
                    error="Please enter or select a movie title to get recommendations.",
                ),
                200,
            )

        try:
            if movie_id_raw:
                result = rec_engine.recommend_by_id(int(movie_id_raw))
            else:
                result = rec_engine.recommend(movie_query)
        except (MovieNotFoundError, ValueError):
            if movie_query:
                _record_user_search(None, movie_query)
            suggestions = rec_engine.suggest_close_movies(movie_query, limit=8)
            tmdb_client.enrich_movies_with_posters(suggestions)
            status_code = 200 if suggestions else 404
            return (
                render_template(
                    "recommendations.html",
                    query=movie_query,
                    selected_movie=None,
                    recommendations=[],
                    suggestions=suggestions,
                    error=(
                        "No exact match found"
                        if suggestions
                        else "We couldn't find a matching movie. Try another movie title."
                    ),
                ),
                status_code,
            )

        _record_user_search(
            result.selected_movie["movie_id"], result.selected_movie["title"]
        )

        movies_to_enrich = [result.selected_movie] + result.recommendations
        tmdb_client.enrich_movies_with_posters(movies_to_enrich)
        selected_details = tmdb_client.fetch_movie_details(
            result.selected_movie["movie_id"]
        )
        selected_movie = _merge_tmdb_details(result.selected_movie, selected_details)

        return render_template(
            "recommendations.html",
            query=selected_movie["title"],
            selected_movie=selected_movie,
            recommendations=result.recommendations,
            suggestions=[],
            error=None,
        )

    @app.route("/movie/<int:movie_id>", methods=["GET"])
    def movie_details(movie_id: int) -> tuple[str, int] | str:
        try:
            result = rec_engine.recommend_by_id(movie_id)
        except MovieNotFoundError:
            return (
                render_template(
                    "404.html",
                    message=f"Movie ID {movie_id} was not found in our catalog.",
                ),
                404,
            )

        movies_to_enrich = [result.selected_movie] + result.recommendations
        tmdb_client.enrich_movies_with_posters(movies_to_enrich)
        extra_details = tmdb_client.fetch_movie_details(movie_id)
        movie = _merge_tmdb_details(result.selected_movie, extra_details)

        return render_template(
            "movie_details.html",
            movie=movie,
            similar_movies=result.recommendations,
        )

    # ------------------------------------------------------------------
    # Authenticated Personal User Routes (Strictly Per-User Scoped)
    # ------------------------------------------------------------------

    @app.route("/dashboard", methods=["GET"])
    @login_required
    def dashboard() -> str:
        favorites_rows = (
            UserFavorite.query.filter_by(user_id=current_user.id)
            .order_by(UserFavorite.added_at.desc())
            .all()
        )
        history_rows = (
            UserSearchHistory.query.filter_by(user_id=current_user.id)
            .order_by(UserSearchHistory.searched_at.desc())
            .limit(8)
            .all()
        )
        pref = UserPreference.query.filter_by(user_id=current_user.id).first()
        preferred_genres = pref.genres_list if pref else []

        favorite_cards: list[dict[str, Any]] = []
        for fav in favorites_rows:
            try:
                card = rec_engine.get_movie_by_id(fav.movie_id)
            except MovieNotFoundError:
                card = {
                    "movie_id": fav.movie_id,
                    "title": fav.movie_title,
                    "year": "N/A",
                    "rating_display": "N/A",
                    "genres_str": "Feature Film",
                    "short_overview": "",
                    "poster_url": fav.poster_url or FALLBACK_POSTER_URL,
                }
            if fav.poster_url and fav.poster_url != FALLBACK_POSTER_URL:
                card["poster_url"] = fav.poster_url
            card["favorite_db_id"] = fav.id
            favorite_cards.append(card)

        tmdb_client.enrich_movies_with_posters(
            [c for c in favorite_cards if c["poster_url"] == FALLBACK_POSTER_URL]
        )

        # Personalized ML recommendations from user's latest favorite, search, or genres.
        personal_recs: list[dict[str, Any]] = []
        rec_reason = "Top Rated Picks For You"
        seed_movie_id: int | None = None
        if favorites_rows:
            seed_movie_id = favorites_rows[0].movie_id
            rec_reason = f"Because You Saved {favorites_rows[0].movie_title}"
        else:
            for item in history_rows:
                if item.searched_movie_id:
                    seed_movie_id = item.searched_movie_id
                    rec_reason = f"Based On Your Search: {item.searched_movie_title}"
                    break

        if seed_movie_id is not None:
            try:
                personal_recs = rec_engine.recommend_by_id(seed_movie_id).recommendations
            except MovieNotFoundError:
                personal_recs = []

        if not personal_recs and preferred_genres:
            rec_reason = f"Matched To Your Genres: {', '.join(preferred_genres[:2])}"
            personal_recs = rec_engine.get_catalog_movies(
                genre=preferred_genres[0], sort_by="rating", per_page=5
            )["movies"]

        if not personal_recs:
            personal_recs = rec_engine.get_catalog_movies(
                sort_by="rating", per_page=5
            )["movies"]

        tmdb_client.enrich_movies_with_posters(personal_recs)

        return render_template(
            "dashboard.html",
            favorites=favorite_cards[:6],
            total_favorites=len(favorite_cards),
            history=history_rows,
            total_searches=UserSearchHistory.query.filter_by(
                user_id=current_user.id
            ).count(),
            preferred_genres=preferred_genres,
            recommendations=personal_recs,
            rec_reason=rec_reason,
        )

    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        pref = UserPreference.query.filter_by(user_id=current_user.id).first()
        if pref is None:
            pref = UserPreference(user_id=current_user.id, preferred_genres="[]")
            db.session.add(pref)
            db.session.commit()

        if request.method == "POST":
            allowed_genres = set(rec_engine.available_genres)
            selected = [
                g for g in request.form.getlist("genres") if g in allowed_genres
            ]
            pref.genres_list = selected
            pref.updated_at = utcnow()
            db.session.commit()
            flash("Your genre preferences have been saved.", "success")
            return redirect(url_for("profile"))

        return render_template(
            "profile.html",
            preferred_genres=pref.genres_list,
            available_genres=rec_engine.available_genres,
            favorites_count=UserFavorite.query.filter_by(user_id=current_user.id).count(),
            history_count=UserSearchHistory.query.filter_by(user_id=current_user.id).count(),
        )

    @app.route("/favorites", methods=["GET"])
    @login_required
    def favorites() -> str:
        rows = (
            UserFavorite.query.filter_by(user_id=current_user.id)
            .order_by(UserFavorite.added_at.desc())
            .all()
        )
        movies: list[dict[str, Any]] = []
        for fav in rows:
            try:
                card = rec_engine.get_movie_by_id(fav.movie_id)
            except MovieNotFoundError:
                card = {
                    "movie_id": fav.movie_id,
                    "title": fav.movie_title,
                    "year": "N/A",
                    "rating_display": "N/A",
                    "genres_str": "Feature Film",
                    "short_overview": "",
                    "poster_url": fav.poster_url or FALLBACK_POSTER_URL,
                }
            if fav.poster_url and fav.poster_url != FALLBACK_POSTER_URL:
                card["poster_url"] = fav.poster_url
            card["favorite_db_id"] = fav.id
            card["added_at"] = fav.added_at
            movies.append(card)

        tmdb_client.enrich_movies_with_posters(
            [m for m in movies if m["poster_url"] == FALLBACK_POSTER_URL]
        )

        return render_template("favorites.html", favorites=movies)

    @app.route("/favorites/add", methods=["POST"])
    @login_required
    def add_favorite():
        movie_id_raw = (request.form.get("movie_id") or "").strip()
        next_url = (request.form.get("next") or "").strip()

        try:
            movie_id = int(movie_id_raw)
            movie = rec_engine.get_movie_by_id(movie_id)
        except (ValueError, MovieNotFoundError):
            flash("Invalid movie selected.", "error")
            return redirect(url_for("favorites"))

        existing = UserFavorite.query.filter_by(
            user_id=current_user.id, movie_id=movie_id
        ).first()
        if existing is None:
            poster_url = tmdb_client.fetch_poster(movie_id)
            fav = UserFavorite(
                user_id=current_user.id,
                movie_id=movie_id,
                movie_title=movie["title"],
                poster_url=poster_url,
            )
            db.session.add(fav)
            db.session.commit()
            flash(f'Added "{movie["title"]}" to your favourites.', "success")
        else:
            flash(f'"{movie["title"]}" is already in your favourites.', "info")

        if is_safe_redirect_url(next_url):
            return redirect(next_url)
        return redirect(url_for("favorites"))

    @app.route("/favorites/remove/<int:favorite_id>", methods=["POST"])
    @login_required
    def remove_favorite(favorite_id: int):
        fav = UserFavorite.query.filter_by(
            id=favorite_id, user_id=current_user.id
        ).first()
        if fav is None:
            abort(404)

        title = fav.movie_title
        db.session.delete(fav)
        db.session.commit()
        flash(f'Removed "{title}" from your favourites.', "info")
        return redirect(url_for("favorites"))

    @app.route("/api/favorites/toggle", methods=["POST"])
    @login_required
    def api_toggle_favorite() -> Response | tuple[Response, int]:
        payload = request.get_json(silent=True) or {}
        try:
            movie_id = int(payload.get("movie_id", 0))
        except (TypeError, ValueError):
            return jsonify({"error": "Valid movie_id is required."}), 400

        try:
            movie = rec_engine.get_movie_by_id(movie_id)
        except MovieNotFoundError:
            return jsonify({"error": "Movie not found."}), 404

        existing = UserFavorite.query.filter_by(
            user_id=current_user.id, movie_id=movie_id
        ).first()

        if existing is not None:
            db.session.delete(existing)
            db.session.commit()
            is_fav = False
            action = "removed"
            msg = f'Removed "{movie["title"]}" from Favorites'
        else:
            poster_url = tmdb_client.fetch_poster(movie_id)
            fav = UserFavorite(
                user_id=current_user.id,
                movie_id=movie_id,
                movie_title=movie["title"],
                poster_url=poster_url,
            )
            db.session.add(fav)
            db.session.commit()
            is_fav = True
            action = "added"
            msg = f'Added "{movie["title"]}" to Favorites'

        total = UserFavorite.query.filter_by(user_id=current_user.id).count()
        return jsonify(
            {
                "movie_id": movie_id,
                "action": action,
                "is_favorite": is_fav,
                "favorite_count": total,
                "message": msg,
            }
        )

    @app.route("/history", methods=["GET"])
    @login_required
    def history() -> str:
        entries = (
            UserSearchHistory.query.filter_by(user_id=current_user.id)
            .order_by(UserSearchHistory.searched_at.desc())
            .all()
        )
        return render_template("history.html", history=entries)

    @app.route("/history/delete/<int:history_id>", methods=["POST"])
    @login_required
    def delete_history_entry(history_id: int):
        entry = UserSearchHistory.query.filter_by(
            id=history_id, user_id=current_user.id
        ).first()
        if entry is None:
            abort(404)

        db.session.delete(entry)
        db.session.commit()
        flash("Search history entry removed.", "info")
        return redirect(url_for("history"))

    @app.route("/history/clear", methods=["POST"])
    @login_required
    def clear_history():
        UserSearchHistory.query.filter_by(user_id=current_user.id).delete()
        db.session.commit()
        flash("Your search history has been cleared.", "info")
        return redirect(url_for("history"))

    # ------------------------------------------------------------------
    # Public JSON Endpoints (No Private User Data Exposed)
    # ------------------------------------------------------------------

    @app.route("/api/search", methods=["GET"])
    def api_search() -> Response:
        query = (request.args.get("q") or "").strip()
        try:
            limit = min(max(int(request.args.get("limit", "7")), 1), 15)
        except ValueError:
            limit = 7

        if not query:
            return jsonify({"query": "", "results": []})

        results = rec_engine.search_movies(query, limit=limit)
        tmdb_client.enrich_movies_with_posters(results[:limit])
        return jsonify({"query": query, "results": results})

    @app.route("/api/recommend", methods=["GET"])
    def api_recommend() -> Response | tuple[Response, int]:
        movie_query = (request.args.get("movie") or "").strip()
        movie_id_raw = (request.args.get("movie_id") or "").strip()

        if not movie_query and not movie_id_raw:
            return (
                jsonify(
                    {
                        "error": "Please provide a movie title or movie_id.",
                        "recommendations": [],
                    }
                ),
                400,
            )

        try:
            if movie_id_raw:
                result = rec_engine.recommend_by_id(int(movie_id_raw))
            else:
                result = rec_engine.recommend(movie_query)
        except (MovieNotFoundError, ValueError):
            suggestions = rec_engine.suggest_close_movies(movie_query, limit=5)
            tmdb_client.enrich_movies_with_posters(suggestions)
            return (
                jsonify(
                    {
                        "error": f"Movie '{movie_query}' not found.",
                        "suggestions": suggestions,
                        "recommendations": [],
                    }
                ),
                404,
            )

        _record_user_search(
            result.selected_movie["movie_id"], result.selected_movie["title"]
        )
        tmdb_client.enrich_movies_with_posters(
            [result.selected_movie] + result.recommendations
        )
        return jsonify(
            {
                "selected_movie": result.selected_movie,
                "recommendations": result.recommendations,
            }
        )

    @app.route("/api/poster/<int:movie_id>", methods=["GET"])
    def api_poster(movie_id: int) -> Response:
        poster_url = tmdb_client.fetch_poster(movie_id)
        return jsonify({"movie_id": movie_id, "poster_url": poster_url})

    @app.route("/health", methods=["GET"])
    def health() -> Response:
        validation = rec_engine.bundle.validation
        return jsonify(
            {
                "status": "ok",
                "movies_count": validation.movie_count,
                "similarity_shape": list(validation.similarity_shape),
                "tmdb_configured": tmdb_client.is_configured,
                "oauth_configured": is_google_oauth_configured(app),
                "cache": tmdb_client.cache_stats(),
            }
        )

    @app.errorhandler(403)
    def forbidden_error(error: Any) -> tuple[str, int]:
        return (
            render_template(
                "404.html",
                error_code="403",
                error_title="Access Denied",
                message=getattr(error, "description", None)
                or "You do not have permission to perform this action.",
            ),
            403,
        )

    @app.errorhandler(404)
    def page_not_found(error: Any) -> tuple[str, int]:
        return (
            render_template(
                "404.html",
                error_code="404",
                error_title="Scene Missing",
                message="The page or movie you are looking for does not exist.",
            ),
            404,
        )

    @app.errorhandler(500)
    def internal_error(error: Any) -> tuple[str, int]:
        logger.exception("Unhandled server error: %s", error)
        return (
            render_template(
                "404.html",
                error_code="500",
                error_title="Unexpected Error",
                message="An unexpected error occurred while processing your request.",
            ),
            500,
        )

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    debug_mode = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    app.run(host="0.0.0.0", port=port, debug=debug_mode)
