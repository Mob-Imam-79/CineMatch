"""CineMatch Flask web application."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from flask import Flask, Response, jsonify, render_template, request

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
    if (not merged.get("overview") or merged["overview"] == "No overview available in dataset.") and details.get("overview"):
        merged["overview"] = details["overview"]
    if not merged.get("tagline") and details.get("tagline"):
        merged["tagline"] = details["tagline"]
    if merged.get("year") == "N/A" and details.get("year"):
        merged["year"] = details["year"]
    if merged.get("release_date") == "Release date unavailable" and details.get("release_date"):
        merged["release_date"] = details["release_date"]
    if merged.get("rating") is None and details.get("vote_average") is not None:
        merged["rating"] = details["vote_average"]
        merged["rating_display"] = f"{details['vote_average']:.1f}"
    return merged


def create_app(
    recommender: MovieRecommender | None = None,
    tmdb: TMDBService | None = None,
) -> Flask:
    """Application factory for CineMatch."""
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False
    app.secret_key = os.getenv("FLASK_SECRET_KEY", "cinematch-dev-secret-key")

    rec_engine = recommender or MovieRecommender()
    tmdb_client = tmdb or tmdb_service

    app.extensions["recommender"] = rec_engine
    app.extensions["tmdb"] = tmdb_client

    @app.context_processor
    def inject_globals() -> dict[str, Any]:
        return {
            "brand_name": "CineMatch",
            "brand_tagline": "Discover Movies You'll Love.",
            "fallback_poster": FALLBACK_POSTER_URL,
            "movie_count": rec_engine.bundle.validation.movie_count,
        }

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
            suggestions = rec_engine.suggest_close_movies(movie_query, limit=6)
            if not suggestions:
                suggestions = rec_engine.get_catalog_movies(per_page=6)["movies"]
            tmdb_client.enrich_movies_with_posters(suggestions)
            return (
                render_template(
                    "recommendations.html",
                    query=movie_query,
                    selected_movie=None,
                    recommendations=[],
                    suggestions=suggestions,
                    error=f'We could not find "{movie_query}" in our dataset. Try one of the matching titles below.',
                ),
                404,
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

    @app.route("/favorites", methods=["GET"])
    def favorites() -> str:
        return render_template("favorites.html")

    @app.route("/api/search", methods=["GET"])
    def api_search() -> Response:
        query = (request.args.get("q") or "").strip()
        try:
            limit = min(max(int(request.args.get("limit", "8")), 1), 20)
        except ValueError:
            limit = 8

        if not query:
            return jsonify({"query": "", "results": []})

        results = rec_engine.search_movies(query, limit=limit)
        # Fetch/cache posters for top results for rich autocomplete cards.
        tmdb_client.enrich_movies_with_posters(results[:6])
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
                "cache": tmdb_client.cache_stats(),
            }
        )

    @app.errorhandler(404)
    def page_not_found(error: Any) -> tuple[str, int]:
        return (
            render_template(
                "404.html",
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
