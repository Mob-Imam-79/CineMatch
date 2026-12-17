# CineMatch — ML Movie Recommendation System

**Tagline:** *"Discover Movies You'll Love."*  
**Live Deployment:** [https://cinematch-d3ny.onrender.com](https://cinematch-d3ny.onrender.com)

CineMatch is a full-stack Flask movie recommendation web application powered by a precomputed scikit-learn cosine-similarity model (`movies.pkl` + `similarity.pkl` trained on 4,806 films from the TMDB 5000 dataset) and integrated with the TMDB API for live poster and backdrop retrieval.

---

## Features

- **Preserved ML Recommendation Engine (`recommender.py`)**: Uses your exact cosine-similarity matrix (`4806 x 4806`) and dataset index mapping to recommend the top 5 most similar movies.
- **TMDB API Service with Caching (`tmdb_service.py`)**: Fetches and caches `w500` movie posters and `w1280` backdrops in a thread-safe TTL/LRU cache, with graceful handling for timeouts, HTTP 429 rate limits, invalid IDs, and missing API keys using a local fallback poster (`static/images/fallback-poster.png`).
- **Dataset Validation & Metadata (`data_loader.py`)**: Normalizes DataFrame positional indices (`0..4805`) to match `similarity.pkl` 1-to-1 and enriches every movie with real release dates, genres, ratings, runtimes, and overviews.
- **Intelligent Fuzzy Search & Autocomplete (`movie_search.py`)**: Multi-tier RapidFuzz search supporting exact, normalized, partial, and typo-tolerant matching with highlighted dropdown suggestions and poster previews.
- **Google OAuth & Per-User Accounts (`auth.py`, `models.py`)**: Secure Google OpenID Connect login storing individual user profiles, favourites (`/favorites`), search history (`/history`), and genre preferences (`/profile`) in SQLite (`data/login_detail.db`).
- **Movie Details & Discover Catalog**: Dedicated movie detail pages (`/movie/<id>`) and filterable/sortable catalog (`/discover`).

---

## Project Structure

```text
CineMatch/
├── app.py                  # Flask application & routes
├── recommender.py          # Core ML cosine-similarity recommendation logic
├── data_loader.py          # Pickle validation & metadata enrichment
├── tmdb_service.py         # TMDB API client, caching & fallback handling
├── movies.pkl              # Active movie DataFrame (4,806 movies)
├── similarity.pkl          # Active similarity matrix (4806 x 4806)
├── requirements.txt        # Python dependencies (Flask, Gunicorn, Pandas, etc.)
├── Procfile                # Production Gunicorn start command
├── .env                    # Private API configuration (ignored by Git)
├── .env.example            # Environment variable template
├── .gitignore              # Excludes .env, .venv, other/, caches
├── README.md               # Project & deployment documentation
├── templates/              # Jinja2 HTML templates
├── static/                 # CSS, JS, fallback poster, dataset metadata JSON
├── tests/                  # Automated pytest suite
│   └── test_cinematch.py
├── other/                  # Archived notebook, CSVs, duplicate pickles & IDE files
│   ├── movie-recommender-system.ipynb
│   ├── movies_dict.pkl
│   ├── tmdb_5000_credits.csv
│   ├── tmdb_5000_movies.csv
│   ├── duplicate_movies.pkl
│   ├── duplicate_similarity.pkl
│   └── development_files/
└── .venv/                  # Local Python virtual environment
```

---

## Local Setup

1. **Activate the virtual environment** inside `CineMatch/`:
   ```bash
   cd CineMatch
   source .venv/bin/activate
   ```
   *(If setting up on a fresh machine, create `.venv` and install packages with `python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`.)*

2. **Configure your TMDB API key**:
   Copy `.env.example` to `.env` (already created locally, ignored by Git) and add your key:
   ```env
   TMDB_API_KEY=your_new_tmdb_api_key
   FLASK_SECRET_KEY=replace-with-a-random-secret-string
   ```

3. **Run the Flask development server**:
   ```bash
   python app.py
   ```
   Open `http://127.0.0.1:5000` in your browser.

4. **Run the automated test suite**:
   ```bash
   pytest -v -o cache_dir=other/development_files/.pytest_cache
   ```

---

## Free Deployment Guide (GitHub + Render)

### Important Note on `similarity.pkl` Size & Git LFS

`similarity.pkl` is ~184 MB, which exceeds GitHub's standard 100 MB per-file push limit. Before pushing to GitHub, enable **Git LFS** in `CineMatch/`:

```bash
git lfs install
git lfs track "*.pkl"
git add .gitattributes
```

### Step 1: Upload the Project to GitHub

1. Initialize Git inside `CineMatch/` (or your repository root):
   ```bash
   git init
   git add .
   git status   # Confirm .env is NOT listed (it is in .gitignore)
   git commit -m "Initial CineMatch Flask movie recommendation app"
   ```
2. Create a new repository on GitHub and push:
   ```bash
   git branch -M main
   git remote add origin https://github.com/<your-username>/<your-repo>.git
   git push -u origin main
   ```

> **Security Check:** Never commit `.env` or hardcode `TMDB_API_KEY` in any file pushed to GitHub.

### Step 2: Connect GitHub to Render (Free Tier)

1. Sign in to [Render](https://render.com) and click **New +** -> **Web Service**.
2. Connect your GitHub account and select your CineMatch repository.
3. Choose the **Free** instance type.
4. Set **Root Directory** to `CineMatch` (if you pushed the parent folder) or leave blank if `CineMatch` is your repository root.

### Step 3: Build & Start Commands

- **Build Command:**
  ```bash
  pip install -r requirements.txt
  ```
- **Start Command:**
  ```bash
  gunicorn app:app --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 120
  ```
  *(Using `--workers 1 --threads 4` keeps the 184 MB similarity matrix loaded once in shared memory rather than duplicating it across multiple worker processes, which helps stay within Render's 512 MB free-tier RAM limit.)*

### Step 4: Configure Environment Variables in Render

In your Render Web Service dashboard, go to **Environment** -> **Add Environment Variable**:

- `TMDB_API_KEY` = `<your real TMDB v3 API key>`
- `FLASK_SECRET_KEY` = `<a secure random string>`

### Step 5: Deploy

Click **Create Web Service**. Render will install dependencies, pull Git LFS files, start Gunicorn, and expose your live HTTPS URL at [https://cinematch-d3ny.onrender.com](https://cinematch-d3ny.onrender.com) (health check: `https://cinematch-d3ny.onrender.com/health`).

### Free-Tier Limitations to Keep in Mind

- **Cold Starts:** Render's free web services spin down after 15 minutes of inactivity. The first request after sleep can take 30–60 seconds while the container boots and loads `similarity.pkl`.
- **Memory Budget (512 MB RAM):** Keep Gunicorn at `--workers 1` with threads so the similarity matrix is loaded only once.
- **Ephemeral Filesystem:** Render free-tier containers reset their local disk on restart/redeploy. CineMatch's poster cache lives in memory and user Favorites live in browser `localStorage`, so nothing depends on persistent server disk storage.

---

## Credits & Attribution

This product uses the TMDB API but is not endorsed or certified by TMDB.


---

## Google OAuth & Per-User Accounts (`login_detail.db`)

CineMatch supports **Google OpenID Connect** login via `Authlib` and `Flask-Login`, storing per-user profiles, favourites, search history, and genre preferences in SQLite (`CineMatch/data/login_detail.db`).

### 1. Configure Google Cloud Console OAuth Credentials

1. Go to the [Google Cloud Console](https://console.cloud.google.com/) and select or create a project.
2. Navigate to **APIs & Services -> OAuth consent screen**:
   - Choose **External** (for public/testing) and fill in the app name (`CineMatch`) and support email.
   - Add the minimum required scopes: `openid`, `email`, and `profile`.
3. Navigate to **APIs & Services -> Credentials -> Create Credentials -> OAuth client ID**:
   - Application type: **Web application**.
   - Under **Authorized redirect URIs**, add:
     - Local development: `http://127.0.0.1:5000/auth/google/callback` (and if running on another port such as `5050`, also add `http://127.0.0.1:5050/auth/google/callback` or set `GOOGLE_REDIRECT_URI`).
     - Production (Render): `https://cinematch-d3ny.onrender.com/auth/google/callback`
4. Copy the generated **Client ID** and **Client Secret** into `CineMatch/.env`:
   ```env
   GOOGLE_CLIENT_ID=your_google_client_id
   GOOGLE_CLIENT_SECRET=your_google_client_secret
   SECRET_KEY=replace-with-a-long-random-secret
   ```

### 2. Render Deployment & Database Persistence Warning

Add these environment variables in **Render Dashboard -> Environment**:
- `TMDB_API_KEY`
- `GOOGLE_CLIENT_ID`
- `GOOGLE_CLIENT_SECRET`
- `SECRET_KEY`

> **Important Ephemeral Storage Warning:** Render's free web services use an **ephemeral filesystem**. Local SQLite (`data/login_detail.db`) works for local development, **but on Render free tier it will be wiped on every redeploy or container restart**. For persistent production user accounts, attach a paid persistent disk or set `DATABASE_URL` to a managed PostgreSQL instance (e.g., Render Postgres / Neon / Supabase). **Never** commit `login_detail.db` to GitHub as a persistence workaround.

### 3. Removing `login_detail.db` from Git Safely (If Ever Tracked)

`*.db` and `data/` are excluded by `.gitignore`. If `login_detail.db` was ever accidentally staged or committed, untrack it **without deleting your local file**:

```bash
git rm --cached data/login_detail.db
git commit -m "Stop tracking local SQLite database"
```
