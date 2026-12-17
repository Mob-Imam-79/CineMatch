"""SQLite database configuration and initialization for CineMatch."""

from __future__ import annotations

import os
from pathlib import Path

from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event
from sqlalchemy.engine import Engine

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DEFAULT_DB_PATH = DATA_DIR / "login_detail.db"

db = SQLAlchemy()


@event.listens_for(Engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    """Enforce SQLite foreign key constraints on every database connection."""
    module_name = type(dbapi_connection).__module__
    if "sqlite3" in module_name:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def get_database_uri(explicit_uri: str | None = None) -> str:
    """Resolve the SQLAlchemy database URI, defaulting to data/login_detail.db."""
    if explicit_uri:
        return explicit_uri
    env_uri = os.getenv("DATABASE_URL", "").strip()
    if env_uri:
        return env_uri
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{DEFAULT_DB_PATH}"


def init_db(app: Flask, database_uri: str | None = None) -> None:
    """Bind SQLAlchemy to the Flask app and create tables if they do not exist."""
    uri = get_database_uri(database_uri)
    if uri.startswith("sqlite:///") and uri != "sqlite:///:memory:":
        db_file = Path(uri.replace("sqlite:///", "", 1))
        db_file.parent.mkdir(parents=True, exist_ok=True)

    app.config["SQLALCHEMY_DATABASE_URI"] = uri
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    db.init_app(app)

    # Import models so SQLAlchemy registers all tables before create_all().
    import models  # noqa: F401

    with app.app_context():
        db.create_all()
