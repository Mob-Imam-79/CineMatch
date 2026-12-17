/**
 * CineMatch Frontend Interactivity
 * - Autocomplete search via /api/search
 * - Authenticated SQLite Favorites toggle via /api/favorites/toggle (with CSRF)
 * - Redirects unauthenticated favourite clicks to /login?next=...
 * - Responsive mobile drawer & sticky header
 */

(function () {
  "use strict";

  function getFallbackPoster() {
    return (
      (document.body && document.body.dataset.fallbackPoster) ||
      "/static/images/fallback-poster.png"
    );
  }

  function isAuthenticated() {
    return Boolean(document.body && document.body.dataset.authenticated === "true");
  }

  function getLoginRedirectUrl() {
    const baseLogin = (document.body && document.body.dataset.loginUrl) || "/login";
    const nextPath = window.location.pathname + window.location.search;
    return `${baseLogin}?next=${encodeURIComponent(nextPath)}`;
  }

  function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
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
     Server-Backed Favorites (Authenticated)
     ------------------------------------------------------------------------ */
  function updateMovieFavoriteButtons(movieId, isFav, totalCount) {
    const navBadge = document.getElementById("nav-fav-count");
    if (navBadge && typeof totalCount === "number") {
      navBadge.textContent = String(totalCount);
    }

    const mobileBadge = document.getElementById("drawer-fav-count");
    if (mobileBadge && typeof totalCount === "number") {
      mobileBadge.textContent = String(totalCount);
    }

    document.querySelectorAll(".js-fav-btn").forEach((btn) => {
      let id = Number(btn.dataset.movieId || 0);
      if (!id) {
        try {
          id = Number((JSON.parse(btn.dataset.movie || "{}")).movie_id || 0);
        } catch (_err) {
          id = 0;
        }
      }
      if (id !== Number(movieId)) return;

      btn.classList.toggle("is-favorite", isFav);
      btn.setAttribute("aria-pressed", isFav ? "true" : "false");

      const labelSpan = btn.querySelector(".js-fav-label");
      if (labelSpan) {
        labelSpan.textContent = isFav ? "Saved in Favorites" : "Add to Favorites";
      }
    });
  }

  async function toggleServerFavorite(movieId) {
    if (!isAuthenticated()) {
      window.location.href = getLoginRedirectUrl();
      return;
    }

    try {
      const resp = await window.fetch("/api/favorites/toggle", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": getCsrfToken(),
          "X-Requested-With": "XMLHttpRequest",
        },
        body: JSON.stringify({ movie_id: Number(movieId) }),
      });

      if (resp.status === 401) {
        const errData = await resp.json().catch(() => ({}));
        window.location.href = errData.login_url || getLoginRedirectUrl();
        return;
      }

      if (!resp.ok) {
        showToast("Could not update favourites. Please try again.");
        return;
      }

      const data = await resp.json();
      updateMovieFavoriteButtons(
        data.movie_id,
        Boolean(data.is_favorite),
        data.favorite_count
      );
      if (data.message) {
        showToast(data.message);
      }
    } catch (_err) {
      showToast("Network error while updating favourites.");
    }
  }

  function bindFavoriteButtons() {
    document.addEventListener("click", (event) => {
      const btn = event.target.closest(".js-fav-btn");
      if (!btn) return;
      event.preventDefault();

      let movieId = Number(btn.dataset.movieId || 0);
      if (!movieId) {
        try {
          const movieData = JSON.parse(btn.dataset.movie || "{}");
          movieId = Number(movieData.movie_id || 0);
        } catch (_err) {
          movieId = 0;
        }
      }

      if (movieId > 0) {
        toggleServerFavorite(movieId);
      }
    });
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
        window.location.href = `/recommend?movie=${encodeURIComponent(movie.title)}`;
      }

      function appendHighlightedTitle(container, titleText, rawQuery) {
        const tokens = rawQuery
          .trim()
          .toLowerCase()
          .split(/[^a-z0-9]+/)
          .filter((t) => t.length >= 2);
        if (!tokens.length) {
          container.textContent = titleText;
          return;
        }
        const escaped = tokens.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
        const regex = new RegExp(`(${escaped.join("|")})`, "gi");
        let lastIndex = 0;
        let match;
        while ((match = regex.exec(titleText)) !== null) {
          if (match.index > lastIndex) {
            container.appendChild(
              document.createTextNode(titleText.slice(lastIndex, match.index))
            );
          }
          const mark = document.createElement("mark");
          mark.className = "search-highlight";
          mark.textContent = match[0];
          container.appendChild(mark);
          lastIndex = regex.lastIndex;
        }
        if (lastIndex < titleText.length) {
          container.appendChild(
            document.createTextNode(titleText.slice(lastIndex))
          );
        }
      }

      function showLoading() {
        dropdown.innerHTML = "";
        const loader = document.createElement("div");
        loader.className = "autocomplete-loading";
        const spinner = document.createElement("span");
        spinner.className = "autocomplete-spinner";
        spinner.setAttribute("aria-hidden", "true");
        const label = document.createElement("span");
        label.textContent = "Searching CineMatch...";
        loader.appendChild(spinner);
        loader.appendChild(label);
        dropdown.appendChild(loader);
        dropdown.classList.add("open");
      }

      function renderResults(results, rawQuery) {
        dropdown.innerHTML = "";
        activeIndex = -1;
        currentResults = results;

        if (!results.length) {
          const empty = document.createElement("div");
          empty.className = "autocomplete-empty";
          empty.textContent =
            "We couldn't find a matching movie. Try another movie title.";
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
          appendHighlightedTitle(title, movie.title, rawQuery);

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
          if (abortController) abortController.abort();
          closeDropdown();
          return;
        }

        debounceTimer = window.setTimeout(async () => {
          if (abortController) abortController.abort();
          abortController = new AbortController();
          showLoading();

          try {
            const resp = await window.fetch(
              `/api/search?q=${encodeURIComponent(query)}&limit=7`,
              { signal: abortController.signal }
            );
            if (!resp.ok) {
              closeDropdown();
              return;
            }
            const data = await resp.json();
            renderResults(
              Array.isArray(data.results) ? data.results : [],
              query
            );
          } catch (err) {
            if (err && err.name !== "AbortError") {
              closeDropdown();
            }
          }
        }, 230);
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
     Navbar Scroll, Slide-Out Left Drawer & Mobile Search Toggle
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

    const drawerToggle = document.getElementById("drawer-toggle");
    const drawer = document.getElementById("nav-drawer");
    const drawerBackdrop = document.getElementById("nav-drawer-backdrop");
    const drawerClose = document.getElementById("drawer-close");

    function setDrawerOpen(open) {
      if (!drawer || !drawerBackdrop || !drawerToggle) return;
      drawer.classList.toggle("open", open);
      drawerBackdrop.classList.toggle("open", open);
      drawer.setAttribute("aria-hidden", open ? "false" : "true");
      drawerBackdrop.setAttribute("aria-hidden", open ? "false" : "true");
      drawerToggle.setAttribute("aria-expanded", open ? "true" : "false");
      document.body.style.overflow = open ? "hidden" : "";
    }

    if (drawerToggle && drawer && drawerBackdrop) {
      drawerToggle.addEventListener("click", () => {
        const isOpen = drawer.classList.contains("open");
        setDrawerOpen(!isOpen);
      });

      if (drawerClose) {
        drawerClose.addEventListener("click", () => setDrawerOpen(false));
      }

      drawerBackdrop.addEventListener("click", () => setDrawerOpen(false));

      drawer.querySelectorAll(".drawer-link").forEach((link) => {
        link.addEventListener("click", () => setDrawerOpen(false));
      });

      document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && drawer.classList.contains("open")) {
          setDrawerOpen(false);
        }
      });
    }

    const mobileSearchToggle = document.getElementById("mobile-search-toggle");
    const mobileSearchPanel = document.getElementById("mobile-search-panel");
    const mobileSearchInput = document.getElementById("mobile-search-input");

    if (mobileSearchToggle && mobileSearchPanel) {
      mobileSearchToggle.addEventListener("click", () => {
        const willShow = mobileSearchPanel.hidden;
        mobileSearchPanel.hidden = !willShow;
        mobileSearchToggle.setAttribute("aria-expanded", willShow ? "true" : "false");
        if (willShow && mobileSearchInput) {
          window.setTimeout(() => mobileSearchInput.focus(), 40);
        }
      });
    }

    const scopeSelect = document.getElementById("header-search-scope");
    if (scopeSelect) {
      scopeSelect.addEventListener("change", () => {
        if (scopeSelect.value === "discover") {
          window.location.href = "/discover";
        }
      });
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    initNavigation();
    bindFavoriteButtons();
    initAutocomplete();
  });
})();
