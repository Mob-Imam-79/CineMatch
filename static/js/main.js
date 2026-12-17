/**
 * CineMatch Frontend Interactivity
 * - Autocomplete search via /api/search
 * - LocalStorage Favorites management (cinematch_favorites_v1)
 * - Responsive mobile drawer & sticky header
 */

(function () {
  "use strict";

  const FAVORITES_KEY = "cinematch_favorites_v1";

  function getFallbackPoster() {
    return (
      (document.body && document.body.dataset.fallbackPoster) ||
      "/static/images/fallback-poster.png"
    );
  }

  /* ------------------------------------------------------------------------
     Toast Notifications
     ------------------------------------------------------------------------ */
  function showToast(message) {
    const container = document.getElementById("toast-container");
    if (!container) return;

    const toast = document.createElement("div");
    toast.className = "toast";
    toast.textContent = message;
    container.appendChild(toast);

    window.setTimeout(() => {
      toast.remove();
    }, 2600);
  }

  /* ------------------------------------------------------------------------
     Favorites (localStorage)
     ------------------------------------------------------------------------ */
  function loadFavorites() {
    try {
      const raw = window.localStorage.getItem(FAVORITES_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed : [];
    } catch (_err) {
      return [];
    }
  }

  function saveFavorites(list) {
    try {
      window.localStorage.setItem(FAVORITES_KEY, JSON.stringify(list));
    } catch (_err) {
      // Ignore quota errors gracefully.
    }
  }

  function isFavorite(movieId) {
    const id = Number(movieId);
    return loadFavorites().some((item) => Number(item.movie_id) === id);
  }

  function toggleFavorite(movieData) {
    const favorites = loadFavorites();
    const id = Number(movieData.movie_id);
    const existingIdx = favorites.findIndex(
      (item) => Number(item.movie_id) === id
    );

    let added = false;
    if (existingIdx >= 0) {
      favorites.splice(existingIdx, 1);
      showToast(`Removed "${movieData.title}" from Favorites`);
    } else {
      favorites.unshift({
        movie_id: id,
        title: movieData.title,
        year: movieData.year || "N/A",
        rating_display: movieData.rating_display || "N/A",
        genres_str: movieData.genres_str || "Feature Film",
        poster_url: movieData.poster_url || getFallbackPoster(),
        short_overview: movieData.short_overview || "",
      });
      added = true;
      showToast(`Added "${movieData.title}" to Favorites`);
    }

    saveFavorites(favorites);
    syncFavoriteUI();
    return added;
  }

  function syncFavoriteUI() {
    const favorites = loadFavorites();
    const count = favorites.length;

    const navBadge = document.getElementById("nav-fav-count");
    if (navBadge) navBadge.textContent = String(count);

    const mobileBadge = document.getElementById("mobile-fav-count");
    if (mobileBadge) mobileBadge.textContent = String(count);

    document.querySelectorAll(".js-fav-btn").forEach((btn) => {
      try {
        const movieData = JSON.parse(btn.dataset.movie || "{}");
        const active = isFavorite(movieData.movie_id);
        btn.classList.toggle("is-favorite", active);
        btn.setAttribute("aria-pressed", active ? "true" : "false");

        const labelSpan = btn.querySelector(".js-fav-label");
        if (labelSpan) {
          labelSpan.textContent = active ? "Saved in Favorites" : "Add to Favorites";
        }
      } catch (_err) {
        // Skip malformed button payload.
      }
    });

    renderFavoritesPage(favorites);
  }

  function createFavoriteCard(movie) {
    const fallback = getFallbackPoster();
    const article = document.createElement("article");
    article.className = "movie-card";
    article.dataset.movieId = String(movie.movie_id);

    const posterWrap = document.createElement("div");
    posterWrap.className = "movie-poster-wrap";

    const posterLink = document.createElement("a");
    posterLink.href = `/movie/${movie.movie_id}`;
    posterLink.className = "movie-poster-link";
    posterLink.setAttribute("aria-label", `View details for ${movie.title}`);

    const img = document.createElement("img");
    img.src = movie.poster_url || fallback;
    img.alt = `${movie.title} poster`;
    img.className = "movie-poster";
    img.loading = "lazy";
    img.addEventListener("error", () => {
      img.src = fallback;
    });

    const overlay = document.createElement("div");
    overlay.className = "movie-poster-overlay";

    posterLink.appendChild(img);
    posterLink.appendChild(overlay);
    posterWrap.appendChild(posterLink);

    if (movie.rating_display && movie.rating_display !== "N/A") {
      const ratingBadge = document.createElement("span");
      ratingBadge.className = "badge-rating";
      ratingBadge.textContent = `★ ${movie.rating_display}`;
      posterWrap.appendChild(ratingBadge);
    }

    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "fav-toggle-btn is-favorite";
    removeBtn.title = "Remove from Favorites";
    removeBtn.setAttribute("aria-label", `Remove ${movie.title} from favorites`);
    removeBtn.innerHTML =
      '<svg viewBox="0 0 24 24" width="17" height="17" fill="currentColor" stroke="currentColor" stroke-width="2"><path d="M20.84 4.61a5.5 5.5 0 0 0-7.78 0L12 5.67l-1.06-1.06a5.5 5.5 0 0 0-7.78 7.78l1.06 1.06L12 21.23l7.78-7.78 1.06-1.06a5.5 5.5 0 0 0 0-7.78z"/></svg>';
    removeBtn.addEventListener("click", () => toggleFavorite(movie));
    posterWrap.appendChild(removeBtn);

    const hoverActions = document.createElement("div");
    hoverActions.className = "movie-hover-actions";

    const recLink = document.createElement("a");
    recLink.href = `/recommend?movie_id=${movie.movie_id}`;
    recLink.className = "btn btn-primary btn-xs";
    recLink.textContent = "Similar";

    const detailsLink = document.createElement("a");
    detailsLink.href = `/movie/${movie.movie_id}`;
    detailsLink.className = "btn btn-glass btn-xs";
    detailsLink.textContent = "Details";

    hoverActions.appendChild(recLink);
    hoverActions.appendChild(detailsLink);
    posterWrap.appendChild(hoverActions);

    const body = document.createElement("div");
    body.className = "movie-card-body";

    const titleEl = document.createElement("h3");
    titleEl.className = "movie-card-title";
    const titleLink = document.createElement("a");
    titleLink.href = `/movie/${movie.movie_id}`;
    titleLink.textContent = movie.title;
    titleEl.appendChild(titleLink);

    const meta = document.createElement("div");
    meta.className = "movie-card-meta";
    const yearSpan = document.createElement("span");
    yearSpan.textContent = movie.year || "N/A";
    const dot = document.createElement("span");
    dot.className = "meta-dot";
    dot.textContent = "•";
    const genresSpan = document.createElement("span");
    genresSpan.className = "movie-card-genres";
    genresSpan.textContent = movie.genres_str || "Feature Film";
    meta.appendChild(yearSpan);
    meta.appendChild(dot);
    meta.appendChild(genresSpan);

    body.appendChild(titleEl);
    body.appendChild(meta);

    article.appendChild(posterWrap);
    article.appendChild(body);
    return article;
  }

  function renderFavoritesPage(favorites) {
    const grid = document.getElementById("favorites-grid");
    const emptyState = document.getElementById("favorites-empty");
    const clearBtn = document.getElementById("clear-favorites-btn");
    if (!grid || !emptyState) return;

    grid.innerHTML = "";
    if (!favorites.length) {
      emptyState.hidden = false;
      if (clearBtn) clearBtn.hidden = true;
      return;
    }

    emptyState.hidden = true;
    if (clearBtn) clearBtn.hidden = false;

    favorites.forEach((movie) => {
      grid.appendChild(createFavoriteCard(movie));
    });
  }

  function bindFavoriteButtons() {
    document.addEventListener("click", (event) => {
      const btn = event.target.closest(".js-fav-btn");
      if (!btn) return;
      event.preventDefault();
      try {
        const movieData = JSON.parse(btn.dataset.movie || "{}");
        if (movieData && movieData.movie_id) {
          toggleFavorite(movieData);
        }
      } catch (_err) {
        // Ignore invalid JSON.
      }
    });

    const clearBtn = document.getElementById("clear-favorites-btn");
    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        saveFavorites([]);
        syncFavoriteUI();
        showToast("Cleared all favorites");
      });
    }
  }

  /* ------------------------------------------------------------------------
     Autocomplete Search
     ------------------------------------------------------------------------ */
  function initAutocomplete() {
    const inputs = document.querySelectorAll(".js-movie-search");
    const fallback = getFallbackPoster();

    inputs.forEach((input) => {
      const wrapper = input.closest(".autocomplete-wrapper");
      if (!wrapper) return;
      const dropdown = wrapper.querySelector(".autocomplete-dropdown");
      const form = input.closest("form");
      if (!dropdown) return;

      let debounceTimer = null;
      let activeIndex = -1;
      let currentResults = [];
      let abortController = null;

      function closeDropdown() {
        dropdown.classList.remove("open");
        dropdown.innerHTML = "";
        activeIndex = -1;
        currentResults = [];
      }

      function selectItem(movie) {
        input.value = movie.title;
        closeDropdown();
        window.location.href = `/recommend?movie_id=${encodeURIComponent(movie.movie_id)}`;
      }

      function renderResults(results) {
        dropdown.innerHTML = "";
        activeIndex = -1;
        currentResults = results;

        if (!results.length) {
          const empty = document.createElement("div");
          empty.className = "autocomplete-empty";
          empty.textContent = "No matching movie titles found.";
          dropdown.appendChild(empty);
          dropdown.classList.add("open");
          return;
        }

        results.forEach((movie, idx) => {
          const item = document.createElement("div");
          item.className = "autocomplete-item";
          item.setAttribute("role", "option");
          item.dataset.index = String(idx);

          const img = document.createElement("img");
          img.src = movie.poster_url || fallback;
          img.alt = "";
          img.className = "autocomplete-thumb";
          img.addEventListener("error", () => {
            img.src = fallback;
          });

          const info = document.createElement("div");
          info.className = "autocomplete-info";

          const title = document.createElement("div");
          title.className = "autocomplete-title";
          title.textContent = movie.title;

          const meta = document.createElement("div");
          meta.className = "autocomplete-meta";
          const ratingTxt =
            movie.rating_display && movie.rating_display !== "N/A"
              ? ` • ★ ${movie.rating_display}`
              : "";
          meta.textContent = `${movie.year || "N/A"} • ${movie.genres_str || "Feature Film"}${ratingTxt}`;

          info.appendChild(title);
          info.appendChild(meta);
          item.appendChild(img);
          item.appendChild(info);

          item.addEventListener("mousedown", (e) => {
            e.preventDefault();
            selectItem(movie);
          });

          dropdown.appendChild(item);
        });

        dropdown.classList.add("open");
      }

      function updateActiveOption() {
        const items = dropdown.querySelectorAll(".autocomplete-item");
        items.forEach((el, idx) => {
          el.classList.toggle("is-active", idx === activeIndex);
        });
        if (activeIndex >= 0 && items[activeIndex]) {
          items[activeIndex].scrollIntoView({ block: "nearest" });
        }
      }

      input.addEventListener("input", () => {
        const query = input.value.trim();
        window.clearTimeout(debounceTimer);

        if (query.length < 2) {
          closeDropdown();
          return;
        }

        debounceTimer = window.setTimeout(async () => {
          if (abortController) abortController.abort();
          abortController = new AbortController();

          try {
            const resp = await window.fetch(
              `/api/search?q=${encodeURIComponent(query)}&limit=7`,
              { signal: abortController.signal }
            );
            if (!resp.ok) return;
            const data = await resp.json();
            renderResults(Array.isArray(data.results) ? data.results : []);
          } catch (err) {
            if (err && err.name !== "AbortError") {
              closeDropdown();
            }
          }
        }, 180);
      });

      input.addEventListener("keydown", (event) => {
        if (!dropdown.classList.contains("open") || !currentResults.length) {
          return;
        }

        if (event.key === "ArrowDown") {
          event.preventDefault();
          activeIndex = (activeIndex + 1) % currentResults.length;
          updateActiveOption();
        } else if (event.key === "ArrowUp") {
          event.preventDefault();
          activeIndex =
            (activeIndex - 1 + currentResults.length) % currentResults.length;
          updateActiveOption();
        } else if (event.key === "Enter" && activeIndex >= 0) {
          event.preventDefault();
          selectItem(currentResults[activeIndex]);
        } else if (event.key === "Escape") {
          closeDropdown();
        }
      });

      if (form) {
        form.addEventListener("submit", () => {
          closeDropdown();
        });
      }

      document.addEventListener("click", (event) => {
        if (!wrapper.contains(event.target)) {
          closeDropdown();
        }
      });
    });
  }

  /* ------------------------------------------------------------------------
     Navbar Scroll & Mobile Drawer
     ------------------------------------------------------------------------ */
  function initNavigation() {
    const navbar = document.getElementById("navbar");
    if (navbar) {
      window.addEventListener(
        "scroll",
        () => {
          navbar.classList.toggle("scrolled", window.scrollY > 18);
        },
        { passive: true }
      );
    }

    const menuToggle = document.getElementById("mobile-menu-toggle");
    const drawer = document.getElementById("mobile-drawer");
    if (menuToggle && drawer) {
      menuToggle.addEventListener("click", () => {
        const isHidden = drawer.hidden;
        drawer.hidden = !isHidden;
        menuToggle.setAttribute("aria-expanded", isHidden ? "true" : "false");
      });

      drawer.querySelectorAll("a").forEach((link) => {
        link.addEventListener("click", () => {
          drawer.hidden = true;
          menuToggle.setAttribute("aria-expanded", "false");
        });
      });
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    initNavigation();
    bindFavoriteButtons();
    syncFavoriteUI();
    initAutocomplete();
  });
})();
