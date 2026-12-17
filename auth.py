"""Google OpenID Connect authentication, Flask-Login, and CSRF protection."""

from __future__ import annotations

import hmac
import logging
import os
import secrets
from typing import Any
from urllib.parse import urljoin, urlparse

from authlib.integrations.flask_client import OAuth
from flask import (
    Blueprint,
    Flask,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import LoginManager, current_user, login_user, logout_user

from database import db
from models import User, UserPreference, utcnow

logger = logging.getLogger(__name__)

GOOGLE_DISCOVERY_URL = "https://accounts.google.com/.well-known/openid-configuration"

_PLACEHOLDER_OAUTH_VALUES = {
    "",
    "your_google_client_id",
    "your_google_client_secret",
    "replace_with_your_google_client_id",
    "replace_with_your_google_client_secret",
}

oauth = OAuth()
login_manager = LoginManager()
auth_bp = Blueprint("auth", __name__)


def is_google_oauth_configured(app: Flask | None = None) -> bool:
    """Return True if non-placeholder Google OAuth client credentials exist."""
    target_app = app or current_app
    client_id = str(target_app.config.get("GOOGLE_CLIENT_ID") or "").strip()
    client_secret = str(target_app.config.get("GOOGLE_CLIENT_SECRET") or "").strip()
    return (
        bool(client_id)
        and bool(client_secret)
        and client_id.lower() not in _PLACEHOLDER_OAUTH_VALUES
        and client_secret.lower() not in _PLACEHOLDER_OAUTH_VALUES
    )


def is_safe_redirect_url(target: str | None) -> bool:
    """Ensure redirect targets stay within the same origin (prevent open redirects)."""
    if not target:
        return False
    ref_url = urlparse(request.host_url)
    test_url = urlparse(urljoin(request.host_url, target))
    return (
        test_url.scheme in ("http", "https")
        and ref_url.netloc == test_url.netloc
        and not target.startswith("//")
    )


def get_csrf_token() -> str:
    """Retrieve or generate a per-session CSRF token."""
    token = session.get("_csrf_token")
    if not isinstance(token, str) or len(token) < 16:
        token = secrets.token_urlsafe(32)
        session["_csrf_token"] = token
    return token


def _validate_csrf_request() -> None:
    """Enforce CSRF token checks on state-changing requests."""
    if request.method in ("GET", "HEAD", "OPTIONS", "TRACE"):
        return
    if current_app.config.get("WTF_CSRF_ENABLED") is False:
        return

    expected = session.get("_csrf_token")
    supplied = request.headers.get("X-CSRFToken") or request.form.get("csrf_token")
    if (
        not isinstance(expected, str)
        or not isinstance(supplied, str)
        or not hmac.compare_digest(expected, supplied)
    ):
        logger.warning("CSRF validation failed for path=%s", request.path)
        if request.path.startswith("/api/") or request.is_json:
            abort(403, description="Invalid or missing CSRF token.")
        abort(403, description="Security validation failed. Please refresh and try again.")


@login_manager.user_loader
def load_user(user_id: str) -> User | None:
    """Load the authenticated user from SQLite by primary key."""
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    return db.session.get(User, uid)


@login_manager.unauthorized_handler
def handle_unauthorized():
    """Return 401 JSON for API requests or redirect browsers to /login."""
    if (
        request.path.startswith("/api/")
        or request.is_json
        or request.headers.get("X-Requested-With") == "XMLHttpRequest"
    ):
        return (
            jsonify(
                {
                    "error": "Authentication required.",
                    "login_url": url_for("auth.login", next=request.full_path.rstrip("?")),
                }
            ),
            401,
        )
    flash("Please sign in with Google to access that feature.", "info")
    return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))


def upsert_google_user(userinfo: dict[str, Any]) -> User:
    """Create or update a CineMatch user from verified Google OpenID Connect claims."""
    google_id = str(userinfo.get("sub") or "").strip()
    email = str(userinfo.get("email") or "").strip().lower()
    name = str(userinfo.get("name") or email.split("@")[0] or "CineMatch User").strip()
    picture = str(userinfo.get("picture") or "").strip() or None

    if not google_id or not email:
        raise ValueError("Google user profile is missing required 'sub' or 'email' claim.")

    user = User.query.filter_by(google_id=google_id).first()
    now = utcnow()

    if user is None:
        user = User(
            google_id=google_id,
            name=name[:160],
            email=email[:255],
            profile_picture=picture[:512] if picture else None,
            created_at=now,
            last_login=now,
        )
        db.session.add(user)
        db.session.flush()
        db.session.add(UserPreference(user_id=user.id, preferred_genres="[]"))
    else:
        user.name = name[:160]
        user.email = email[:255]
        if picture:
            user.profile_picture = picture[:512]
        user.last_login = now

    db.session.commit()
    return user


def _complete_user_login(user: User, next_url: str | None) -> str:
    """Safely replace the Flask session on authentication and return redirect URL."""
    target = next_url if is_safe_redirect_url(next_url) else url_for("dashboard")
    session.clear()
    session.permanent = True
    session["_csrf_token"] = secrets.token_urlsafe(32)
    login_user(user, remember=True)
    return target


def init_auth(app: Flask) -> None:
    """Configure Authlib Google OIDC, Flask-Login, session cookies, and CSRF."""
    app.config["GOOGLE_CLIENT_ID"] = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    app.config["GOOGLE_CLIENT_SECRET"] = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()

    is_prod = (
        os.getenv("FLASK_ENV", "").lower() == "production"
        or os.getenv("RENDER", "").lower() == "true"
        or os.getenv("SESSION_COOKIE_SECURE", "").lower() == "true"
    )
    app.config.setdefault("SESSION_COOKIE_HTTPONLY", True)
    app.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")
    app.config.setdefault("SESSION_COOKIE_SECURE", is_prod)
    app.config.setdefault("REMEMBER_COOKIE_HTTPONLY", True)
    app.config.setdefault("REMEMBER_COOKIE_SAMESITE", "Lax")
    app.config.setdefault("REMEMBER_COOKIE_SECURE", is_prod)

    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.session_protection = "strong"

    oauth.init_app(app)
    oauth.register(
        name="google",
        client_id=app.config["GOOGLE_CLIENT_ID"],
        client_secret=app.config["GOOGLE_CLIENT_SECRET"],
        server_metadata_url=GOOGLE_DISCOVERY_URL,
        client_kwargs={"scope": "openid email profile"},
    )

    app.jinja_env.globals["csrf_token"] = get_csrf_token
    app.before_request(_validate_csrf_request)
    app.register_blueprint(auth_bp)


@auth_bp.route("/login", methods=["GET"])
def login():
    """Render the CineMatch Google login page."""
    next_url = request.args.get("next", "").strip()
    if current_user.is_authenticated:
        if is_safe_redirect_url(next_url):
            return redirect(next_url)
        return redirect(url_for("dashboard"))

    # Surface curated real dataset posters for the cinematic backdrop collage.
    rec_engine = current_app.extensions["recommender"]
    tmdb_client = current_app.extensions["tmdb"]
    collage = rec_engine.get_catalog_movies(sort_by="popularity", per_page=8)["movies"]
    tmdb_client.enrich_movies_with_posters(collage)

    return render_template(
        "login.html",
        next_url=next_url if is_safe_redirect_url(next_url) else "",
        oauth_configured=is_google_oauth_configured(),
        collage_posters=[m["poster_url"] for m in collage],
    )


@auth_bp.route("/auth/google", methods=["GET"])
def google_login():
    """Initiate the Google OpenID Connect authorization redirect."""
    next_url = request.args.get("next", "").strip()
    if is_safe_redirect_url(next_url):
        session["post_login_next"] = next_url

    if not is_google_oauth_configured():
        flash(
            "Google OAuth credentials are not configured yet. Add GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET to .env.",
            "error",
        )
        return redirect(url_for("auth.login"))

    google_client = oauth.create_client("google")
    if google_client is None:
        flash("Google OAuth client is unavailable.", "error")
        return redirect(url_for("auth.login"))

    redirect_uri = os.getenv("GOOGLE_REDIRECT_URI", "").strip() or url_for(
        "auth.google_callback", _external=True
    )
    return google_client.authorize_redirect(redirect_uri)


@auth_bp.route("/auth/google/callback", methods=["GET"])
def google_callback():
    """Handle Google OAuth callback, verify identity, and establish user session."""
    if not is_google_oauth_configured():
        flash("Google OAuth credentials are not configured.", "error")
        return redirect(url_for("auth.login"))

    if request.args.get("error"):
        flash("Google sign-in was cancelled or denied.", "error")
        return redirect(url_for("auth.login"))

    google_client = oauth.create_client("google")
    if google_client is None:
        flash("Google OAuth client is unavailable.", "error")
        return redirect(url_for("auth.login"))

    try:
        token = google_client.authorize_access_token()
    except Exception as exc:
        logger.warning("Google OAuth token exchange failed (%s)", type(exc).__name__)
        flash("Could not verify Google authentication. Please try again.", "error")
        return redirect(url_for("auth.login"))

    userinfo: dict[str, Any] | None = None
    if isinstance(token, dict) and isinstance(token.get("userinfo"), dict):
        userinfo = token["userinfo"]
    else:
        try:
            resp = google_client.get("https://openidconnect.googleapis.com/v1/userinfo", token=token)
            if resp.ok:
                data = resp.json()
                if isinstance(data, dict):
                    userinfo = data
        except Exception as exc:
            logger.warning("Google userinfo lookup failed (%s)", type(exc).__name__)

    if not userinfo:
        flash("Unable to retrieve Google account details.", "error")
        return redirect(url_for("auth.login"))

    try:
        user = upsert_google_user(userinfo)
    except ValueError as exc:
        logger.warning("Google profile rejected: %s", exc)
        flash("Your Google account did not provide required email/ID permissions.", "error")
        return redirect(url_for("auth.login"))

    next_url = session.get("post_login_next")
    target = _complete_user_login(user, next_url)
    flash(f"Welcome back, {user.name}!", "success")
    return redirect(target)


@auth_bp.route("/logout", methods=["POST"])
def logout():
    """Log out the current user and clear session state securely."""
    logout_user()
    session.clear()
    session["_csrf_token"] = secrets.token_urlsafe(32)
    flash("You have been signed out securely.", "info")
    return redirect(url_for("home"))
