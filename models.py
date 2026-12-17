"""SQLAlchemy ORM models for user accounts and personal CineMatch data."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from flask_login import UserMixin
from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DynamicMapped, Mapped, mapped_column

from database import db


def utcnow() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class User(db.Model, UserMixin):
    """Authenticated CineMatch user backed by Google OpenID Connect."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    google_id: Mapped[str] = mapped_column(
        String(128), unique=True, nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    email: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False, index=True
    )
    profile_picture: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_login: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    favorites: DynamicMapped["UserFavorite"] = db.relationship(
        "UserFavorite",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="dynamic",
    )
    search_history: DynamicMapped["UserSearchHistory"] = db.relationship(
        "UserSearchHistory",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="dynamic",
    )
    preferences: Mapped["UserPreference | None"] = db.relationship(
        "UserPreference",
        back_populates="user",
        uselist=False,
        cascade="all, delete-orphan",
    )

    def __init__(
        self,
        *,
        google_id: str,
        name: str,
        email: str,
        profile_picture: str | None = None,
        created_at: datetime | None = None,
        last_login: datetime | None = None,
    ) -> None:
        super().__init__()
        now = utcnow()
        self.google_id = google_id
        self.name = name
        self.email = email
        self.profile_picture = profile_picture
        self.created_at = created_at or now
        self.last_login = last_login or now

    def __repr__(self) -> str:
        return f"<User id={self.id}>"


class UserFavorite(db.Model):
    """Per-user saved favorite movies."""

    __tablename__ = "user_favorites"
    __table_args__ = (
        UniqueConstraint("user_id", "movie_id", name="uq_user_favorite_movie"),
        Index("ix_user_favorites_user_added", "user_id", "added_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    movie_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    movie_title: Mapped[str] = mapped_column(String(255), nullable=False)
    poster_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    user: Mapped["User"] = db.relationship("User", back_populates="favorites")

    def __init__(
        self,
        *,
        user_id: int,
        movie_id: int,
        movie_title: str,
        poster_url: str | None = None,
        added_at: datetime | None = None,
    ) -> None:
        super().__init__()
        self.user_id = user_id
        self.movie_id = movie_id
        self.movie_title = movie_title
        self.poster_url = poster_url
        self.added_at = added_at or utcnow()


class UserSearchHistory(db.Model):
    """Per-user movie search and recommendation history."""

    __tablename__ = "user_search_history"
    __table_args__ = (
        Index("ix_user_search_user_time", "user_id", "searched_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    searched_movie_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True
    )
    searched_movie_title: Mapped[str] = mapped_column(String(255), nullable=False)
    searched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, index=True
    )

    user: Mapped["User"] = db.relationship("User", back_populates="search_history")

    def __init__(
        self,
        *,
        user_id: int,
        searched_movie_title: str,
        searched_movie_id: int | None = None,
        searched_at: datetime | None = None,
    ) -> None:
        super().__init__()
        self.user_id = user_id
        self.searched_movie_id = searched_movie_id
        self.searched_movie_title = searched_movie_title
        self.searched_at = searched_at or utcnow()


class UserPreference(db.Model):
    """Per-user genre preferences."""

    __tablename__ = "user_preferences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    preferred_genres: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    user: Mapped["User"] = db.relationship("User", back_populates="preferences")

    def __init__(
        self,
        *,
        user_id: int,
        preferred_genres: str = "[]",
        updated_at: datetime | None = None,
    ) -> None:
        super().__init__()
        self.user_id = user_id
        self.preferred_genres = preferred_genres
        self.updated_at = updated_at or utcnow()

    @property
    def genres_list(self) -> list[str]:
        """Return preferred genres as a clean list of strings."""
        raw = (self.preferred_genres or "").strip()
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(g).strip() for g in parsed if str(g).strip()]
        except ValueError:
            pass
        return [g.strip() for g in raw.split(",") if g.strip()]

    @genres_list.setter
    def genres_list(self, genres: list[str]) -> None:
        cleaned = []
        seen: set[str] = set()
        for g in genres:
            name = str(g).strip()
            if name and name not in seen:
                seen.add(name)
                cleaned.append(name)
        self.preferred_genres = json.dumps(cleaned)
