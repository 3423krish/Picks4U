import json
import logging
import os
import re
import sqlite3
import threading
import time
from copy import deepcopy
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import Request, urlopen

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")

# TMDB_API_BASE = "https://api.themoviedb.org/3"
TMDB_API_BASE = "https://api.tmdb.org/3"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p"
IMAGE_SIZES = {"poster": "w500", "backdrop": "w1280"}
IMAGE_PATH_PATTERN = re.compile(r"^/[A-Za-z0-9/_-]+\.(?:jpg|jpeg|png|webp)$", re.IGNORECASE)
IMDB_ID_PATTERN = re.compile(r"^tt\d{7,12}$", re.IGNORECASE)
LOGGER = logging.getLogger(__name__)


class TMDBServiceError(RuntimeError):
    """A failed TMDB lookup with an HTTP status suitable for the local API."""

    def __init__(self, message, status_code):
        super().__init__(message)
        self.status_code = status_code


def normalize_tmdb_id(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        numeric_id = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    if not numeric_id.is_finite() or numeric_id <= 0 or numeric_id != numeric_id.to_integral_value():
        return None
    return str(int(numeric_id))


def tmdb_image_url(path, size):
    if size not in {"w342", "w500", "w780", "w1280", "original"}:
        return None
    if not isinstance(path, str) or not IMAGE_PATH_PATTERN.fullmatch(path):
        return None
    return f"{TMDB_IMAGE_BASE}/{size}{path}"


def _empty_artwork():
    return {
        "poster_path": None,
        "backdrop_path": None,
        "poster_url": None,
        "backdrop_url": None,
    }


def ensure_movie_cache_schema(db_path):
    """Apply additive movie-table migrations required by runtime SQLite queries."""
    if not db_path or not Path(db_path).is_file():
        return

    required_columns = {
        "is_permanent": "INTEGER NOT NULL DEFAULT 1",
        "backdrop_path": "TEXT",
        "expires_at": "TEXT",
        "last_updated": "TEXT",
    }
    with sqlite3.connect(str(db_path), timeout=10) as conn:
        conn.execute("BEGIN IMMEDIATE")
        columns = {
            row[1] for row in conn.execute("PRAGMA table_info(movies)")
        }
        if not columns:
            raise sqlite3.OperationalError(
                "The movie database does not contain a movies table."
            )
        for column, definition in required_columns.items():
            if column not in columns:
                conn.execute(
                    f"ALTER TABLE movies ADD COLUMN {column} {definition}"
                )


def save_movie_images(tmdb_id, poster_path=None, backdrop_path=None, db_path=None):
    """
    Saves missing poster_path and/or backdrop_path back to picks4u.db.
    Only stores valid relative TMDB paths (e.g., '/abc123.jpg').
    """
    normalized_id = normalize_tmdb_id(tmdb_id)
    if not normalized_id or not db_path:
        return

    valid_poster = poster_path if tmdb_image_url(poster_path, "w500") else None
    valid_backdrop = backdrop_path if tmdb_image_url(backdrop_path, "w1280") else None
    if not valid_poster and not valid_backdrop:
        return

    try:
        with sqlite3.connect(str(db_path), timeout=10) as conn:
            conn.execute(
                """
                UPDATE movies
                SET poster_path = COALESCE(NULLIF(poster_path, ''), ?),
                    backdrop_path = COALESCE(NULLIF(backdrop_path, ''), ?),
                    last_updated = CURRENT_TIMESTAMP
                WHERE tmdb_id = ?
                """,
                (valid_poster, valid_backdrop, normalized_id),
            )
            conn.commit()
    except sqlite3.Error as error:
        LOGGER.warning("Could not cache images for tmdb_id %s: %s", normalized_id, error)

def load_live_discover_from_db(db_path, region="IN"):
    """Return cached live discover shelves from SQLite if valid (not expired)."""
    if not db_path:
        return None
    try:
        with sqlite3.connect(str(db_path), timeout=10) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT movie_id, tmdb_id, title, media_type, year, release_date,
                       genres, overview, rating, poster_path, source_primary
                FROM movies
                WHERE is_permanent = 0
                  AND expires_at > CURRENT_TIMESTAMP
                  AND source_primary LIKE ?
                ORDER BY uid ASC
                """,
                (f"tmdb_live:{region}:%",),
            ).fetchall()
    except sqlite3.Error as error:
        LOGGER.warning("Could not read live discover cache from SQLite: %s", error)
        return None

    if not rows:
        return None

    shelves = {"trending": [], "new_movies": [], "new_series": []}
    for row in rows:
        # source_primary format: "tmdb_live:IN:trending"
        parts = (row["source_primary"] or "").split(":")
        shelf = parts[2] if len(parts) == 3 else None
        if shelf not in shelves:
            continue
        poster_path = row["poster_path"]
        tmdb_id = int(row["tmdb_id"]) if str(row["tmdb_id"]).isdigit() else row["tmdb_id"]
        shelves[shelf].append({
            "movie_id": f"tmdb:{tmdb_id}",
            "tmdb_id": int(row["tmdb_id"]) if str(row["tmdb_id"]).isdigit() else row["tmdb_id"],
            "title": row["title"],
            "release_year": row["year"],
            "year": row["year"],
            "release_date": row["release_date"],
            "genres": json.loads(row["genres"]) if row["genres"] else [],
            "overview": row["overview"] or "",
            "vote_average": row["rating"],
            "rating": row["rating"],
            "poster_path": poster_path,
            "poster_url": tmdb_image_url(poster_path, "w500"),
            "media_type": row["media_type"],
            "source": "tmdb_live",
        })

    if not any(shelves.values()):
        return None
    return shelves


def save_live_discover_to_db(db_path, shelves, region="IN", ttl_hours=24):
    """Clear expired temporary rows for this region and store fresh 24-hour discovery rows."""
    if not db_path or not isinstance(shelves, dict):
        return
    try:
        with sqlite3.connect(str(db_path), timeout=10) as conn:
            # 1. Delete expired temporary rows (never touch is_permanent = 1)
            conn.execute(
                """
                DELETE FROM movies
                WHERE is_permanent = 0
                  AND (expires_at <= CURRENT_TIMESTAMP OR source_primary LIKE ?)
                """,
                (f"tmdb_live:{region}:%",),
            )

            # 2. Insert fresh shelf items with a 24-hour expiry
            seen_ids = set()
            for shelf_name in ("trending", "new_movies", "new_series"):
                source_tag = f"tmdb_live:{region}:{shelf_name}"
                for item in shelves.get(shelf_name, []):
                    tmdb_id = normalize_tmdb_id(item.get("tmdb_id"))
                    if not tmdb_id:
                        continue
                    # Unique movie_id per shelf so the same movie can be in trending + new_movies
                    # without colliding with permanent rows in movies table
                    temp_movie_id = f"tmp:{region}:{shelf_name}:{tmdb_id}"
                    if temp_movie_id in seen_ids:
                        continue
                    seen_ids.add(temp_movie_id)

                    conn.execute(
                        """
                        INSERT OR REPLACE INTO movies (
                            movie_id, source_primary, tmdb_id, title, media_type,
                            year, release_date, genres, overview, rating,
                            poster_path, is_permanent, expires_at, last_updated
                        )
                        VALUES (
                            ?, ?, ?, ?, ?,
                            ?, ?, ?, ?, ?,
                            ?, 0, datetime('now', ?), CURRENT_TIMESTAMP
                        )
                        """,
                        (
                            temp_movie_id,
                            source_tag,
                            tmdb_id,
                            item.get("title") or "Untitled",
                            item.get("media_type") or "movie",
                            item.get("year"),
                            item.get("release_date"),
                            json.dumps(item.get("genres") or []),
                            item.get("overview") or "",
                            item.get("rating"),
                            item.get("poster_path"),
                            f"+{int(ttl_hours)} hours",
                        ),
                    )
            conn.commit()
    except sqlite3.Error as error:
        LOGGER.warning("Could not save live discover cache to SQLite: %s", error)

def find_permanent_movie_id(db_path, tmdb_id):
    """Return the permanent movie_id if this TMDB ID is already in the catalog."""
    if not db_path or not tmdb_id:
        return None
    try:
        with sqlite3.connect(str(db_path), timeout=10) as conn:
            row = conn.execute(
                """
                SELECT movie_id FROM movies
                WHERE (is_permanent = 1 OR is_permanent IS NULL)
                  AND tmdb_id = ?
                LIMIT 1
                """,
                (str(tmdb_id),),
            ).fetchone()
        return row[0] if row else None
    except sqlite3.Error as error:
        LOGGER.warning("Could not check permanent catalog for tmdb_id=%s: %s", tmdb_id, error)
        return None

class TMDBService:
    CACHE_TTL_SECONDS = 24 * 60 * 60
    LIVE_CACHE_TTL_SECONDS = 6 * 60 * 60
    FAILURE_CACHE_TTL_SECONDS = 15
    BACKOFF_SECONDS = 10
    AUTH_BACKOFF_SECONDS = 5 * 60
    MAX_CACHE_ITEMS = 4096
    MAX_WORKERS = 8
    MAX_RETRIES = 2
    RETRY_DELAYS_SECONDS = (0.1, 0.3)
    RETRYABLE_HTTP_STATUSES = {408, 425, 500, 502, 503, 504}
    GENRE_NAMES = {
        12: "Adventure", 14: "Fantasy", 16: "Animation", 18: "Drama",
        27: "Horror", 28: "Action", 35: "Comedy", 36: "History",
        37: "Western", 53: "Thriller", 80: "Crime", 99: "Documentary",
        10749: "Romance", 878: "Science Fiction",
        9648: "Mystery", 10402: "Music", 10751: "Family",
        10752: "War", 10759: "Action & Adventure", 10762: "Kids",
        10763: "News", 10764: "Reality", 10765: "Sci-Fi & Fantasy",
        10766: "Soap", 10767: "Talk", 10768: "War & Politics",
        10770: "TV Movie",
    }

    def __init__(self, token=None, timeout=8.0):
        self._api_key_mode = False
        if token is None:
            configured_token = (
                os.getenv("TMDB_ACCESS_TOKEN", "").strip()
                or os.getenv("TMDB_READ_ACCESS_TOKEN", "").strip()
            )
            if not configured_token:
                configured_token = os.getenv("TMDB_API_KEY", "").strip()
                self._api_key_mode = bool(configured_token)
        else:
            configured_token = token
        self._token = configured_token.strip() if isinstance(configured_token, str) else ""
        self._timeout = timeout
        self._cache = {}
        self._inflight = {}
        self._lookup_cache = {}
        self._lookup_inflight = {}
        self._lock = threading.Lock()
        self._backoff_until = 0.0
        self._backoff_status = 503

    @staticmethod
    def _normalize_media_type(media_type):
        if not isinstance(media_type, str):
            raise ValueError("media_type must be 'movie' or 'tv'.")
        media_type = media_type.strip().casefold()
        if media_type not in {"movie", "tv"}:
            raise ValueError("media_type must be 'movie' or 'tv'.")
        return media_type

    @staticmethod
    def _identity(tmdb_id, imdb_id):
        normalized_tmdb_id = normalize_tmdb_id(tmdb_id)
        if normalized_tmdb_id is not None:
            return f"tmdb:{normalized_tmdb_id}", "tmdb", normalized_tmdb_id

        normalized_imdb_id = imdb_id.strip() if isinstance(imdb_id, str) else ""
        if IMDB_ID_PATTERN.fullmatch(normalized_imdb_id):
            normalized_imdb_id = normalized_imdb_id.lower()
            return f"imdb:{normalized_imdb_id}", "imdb", normalized_imdb_id
        return None

    @classmethod
    def _artwork_identity(cls, tmdb_id, imdb_id, title, year, media_type="movie"):
        media_type = cls._normalize_media_type(media_type)
        identity = cls._identity(tmdb_id, imdb_id)
        if identity is not None:
            _, identity_type, identity_value = identity
            return f"{media_type}:{identity_type}:{identity_value}", identity_type, identity_value

        normalized_title = title.strip() if isinstance(title, str) else ""
        if not normalized_title:
            return None
        year_key = cls._normalize_year(year) or ""
        cache_key = f"{media_type}:title:{normalized_title.casefold()}:{year_key}"
        return cache_key, "title", normalized_title

    def get_movie_artwork(
        self,
        tmdb_id=None,
        imdb_id=None,
        title=None,
        year=None,
        media_type="movie",
        original_title=None,
    ):
        media_type = self._normalize_media_type(media_type)
        identity = self._artwork_identity(tmdb_id, imdb_id, title, year, media_type)
        if not self._token or identity is None:
            return _empty_artwork()

        cache_key, identity_type, identity_value = identity
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(cache_key)
            if cached and cached[0] > now:
                return dict(cached[1])
            if cached:
                self._cache.pop(cache_key, None)
            if self._backoff_until > now:
                return _empty_artwork()

            pending = self._inflight.get(cache_key)
            is_owner = pending is None
            if is_owner:
                pending = threading.Event()
                self._inflight[cache_key] = pending

        if not is_owner:
            if pending.wait(self._timeout + 1):
                with self._lock:
                    cached = self._cache.get(cache_key)
                    if cached and cached[0] > time.monotonic():
                        return dict(cached[1])
            return _empty_artwork()

        artwork = _empty_artwork()
        cache_ttl = self.FAILURE_CACHE_TTL_SECONDS
        try:
            artwork, cache_ttl = self._fetch_artwork(
                identity_type,
                identity_value,
                title=title,
                year=year,
                imdb_id=imdb_id,
                media_type=media_type,
                original_title=original_title,
            )
        finally:
            with self._lock:
                self._cache[cache_key] = (time.monotonic() + cache_ttl, artwork)
                self._trim_cache()
                event = self._inflight.pop(cache_key, None)
                if event is not None:
                    event.set()
        return dict(artwork)

    def get_movie_artworks(self, movies):
        records = list(movies)
        identities = []
        requests_by_key = {}
        for movie in records:
            tmdb_id = movie.get("tmdb_id") if isinstance(movie, Mapping) else None
            imdb_id = movie.get("imdb_id") if isinstance(movie, Mapping) else None
            title = movie.get("title") if isinstance(movie, Mapping) else None
            year = movie.get("year") if isinstance(movie, Mapping) else None
            media_type = (
                self._normalize_media_type(movie.get("media_type") or "movie")
                if isinstance(movie, Mapping)
                else "movie"
            )
            original_title = movie.get("original_title") if isinstance(movie, Mapping) else None
            identity = (
                self._artwork_identity(tmdb_id, imdb_id, title, year, media_type)
                if self._token else None
            )
            identities.append(identity)
            if identity is not None:
                requests_by_key.setdefault(
                    identity[0],
                    (tmdb_id, imdb_id, title, year, media_type, original_title),
                )

        if not requests_by_key:
            return [_empty_artwork() for _ in records]

        with ThreadPoolExecutor(max_workers=min(self.MAX_WORKERS, len(requests_by_key))) as executor:
            fetched = executor.map(
                lambda ids: self.get_movie_artwork(*ids),
                requests_by_key.values(),
            )
            artwork_by_key = dict(zip(requests_by_key, fetched))
        return [
            dict(artwork_by_key[identity[0]]) if identity is not None else _empty_artwork()
            for identity in identities
        ]

    def _fetch_artwork(
        self,
        identity_type,
        identity_value,
        title=None,
        year=None,
        imdb_id=None,
        media_type="movie",
        original_title=None,
    ):
        if identity_type == "tmdb":
            payload, cacheable = self._request_json(
                f"{TMDB_API_BASE}/{media_type}/{quote(identity_value, safe='')}"
            )
            artwork = self._artwork_from_payload(payload or {})
            cache_ttl = (
                self.CACHE_TTL_SECONDS
                if payload is not None or cacheable
                else self.FAILURE_CACHE_TTL_SECONDS
            )
            if media_type == "tv":
                if artwork["poster_url"] and artwork["backdrop_url"]:
                    return artwork, self.CACHE_TTL_SECONDS
                fallback, fallback_ttl = self._search_tv_artwork(
                    title, year, original_title
                )
                merged = self._merge_artworks(artwork, fallback)
                if merged["poster_url"] and merged["backdrop_url"]:
                    return merged, fallback_ttl
                return merged, min(cache_ttl, fallback_ttl)
            if artwork["backdrop_url"]:
                return artwork, self.CACHE_TTL_SECONDS

            fallback, fallback_ttl = self._fetch_imdb_artwork(
                imdb_id, title, year, media_type=media_type
            )
            merged = self._merge_artworks(artwork, fallback)
            if merged["backdrop_url"]:
                return merged, fallback_ttl
            return merged, min(cache_ttl, fallback_ttl)

        if identity_type == "imdb":
            if media_type == "tv":
                return self._search_tv_artwork(title, year, original_title)
            return self._fetch_imdb_artwork(
                identity_value, title, year, media_type=media_type,
                original_title=original_title,
            )

        if media_type == "tv":
            return self._search_tv_artwork(title or identity_value, year, original_title)
        return self._search_movie_artwork(identity_value, year)

    def _fetch_imdb_artwork(
        self, imdb_id, title, year, media_type="movie", original_title=None
    ):
        identity = self._identity(None, imdb_id)
        artwork = _empty_artwork()
        cache_ttl = self.CACHE_TTL_SECONDS
        payload = None

        if identity is not None:
            _, _, identity_value = identity
            query = urlencode({"external_source": "imdb_id"})
            url = f"{TMDB_API_BASE}/find/{quote(identity_value, safe='')}?{query}"
            payload, cacheable = self._request_json(url)
            if payload is None:
                cache_ttl = (
                    self.CACHE_TTL_SECONDS if cacheable else self.FAILURE_CACHE_TTL_SECONDS
                )
            else:
                if media_type == "tv":
                    match = self._first_result(payload.get("tv_results"))
                else:
                    movie_results = payload.get("movie_results")
                    match = self._first_result(movie_results)
                    if match is None and not movie_results:
                        match = self._first_result(payload.get("tv_results"))
                        if match is None:
                            match = self._first_result(payload.get("tv_episode_results"))
                artwork = self._artwork_from_payload(match or {})

        if artwork["backdrop_url"]:
            return artwork, cache_ttl

        if isinstance(title, str) and title.strip():
            if media_type == "tv":
                searched, search_ttl = self._search_tv_artwork(
                    title, year, original_title
                )
            else:
                searched, search_ttl = self._search_movie_artwork(title, year)
            return self._merge_artworks(artwork, searched), search_ttl

        if payload is None:
            return artwork, cache_ttl

        results_key = "tv_results" if media_type == "tv" else "movie_results"
        match = self._first_result(payload.get(results_key))
        movie_id = normalize_tmdb_id(match.get("id")) if match else None
        if movie_id is None:
            return artwork, cache_ttl

        details, cacheable = self._request_json(
            f"{TMDB_API_BASE}/{media_type}/{quote(movie_id, safe='')}"
        )
        if details is None:
            cache_ttl = (
                self.CACHE_TTL_SECONDS if cacheable else self.FAILURE_CACHE_TTL_SECONDS
            )
            return artwork, cache_ttl
        return self._merge_artworks(artwork, self._artwork_from_payload(details)), self.CACHE_TTL_SECONDS

    @staticmethod
    def _first_result(results):
        if not isinstance(results, list):
            return None
        return next(
            (
                result for result in results
                if isinstance(result, dict)
                and normalize_tmdb_id(result.get("id")) is not None
            ),
            None,
        )

    def _search_movie_artwork(self, title, year):
        title = title.strip() if isinstance(title, str) else ""
        if not title:
            return _empty_artwork(), self.CACHE_TTL_SECONDS

        params = {
            "query": title,
            "include_adult": "false",
            "page": 1,
        }
        normalized_year = self._normalize_year(year)
        if normalized_year is not None:
            params["year"] = normalized_year

        url = f"{TMDB_API_BASE}/search/movie?" + urlencode(params)
        payload, cacheable = self._request_json(url)
        if payload is None:
            return _empty_artwork(), (
                self.CACHE_TTL_SECONDS if cacheable else self.FAILURE_CACHE_TTL_SECONDS
            )
        match = self._first_result(payload.get("results"))
        return self._artwork_from_payload(match or {}), self.CACHE_TTL_SECONDS

    def _search_tv_artwork(self, title, year, original_title=None):
        titles = []
        for value in (title, original_title):
            if isinstance(value, str) and value.strip() and value.strip() not in titles:
                titles.append(value.strip())
        if not titles:
            return _empty_artwork(), self.CACHE_TTL_SECONDS

        normalized_titles = {
            re.sub(r"[^\w]", "", value.casefold())
            for value in titles
        }
        normalized_year = self._normalize_year(year)
        fallback_artwork = _empty_artwork()
        for search_title in titles:
            params = {
                "query": search_title,
                "include_adult": "false",
                "page": 1,
            }
            if normalized_year is not None:
                params["first_air_date_year"] = normalized_year
            url = f"{TMDB_API_BASE}/search/tv?" + urlencode(params)
            payload, cacheable = self._request_json(url)
            if payload is None:
                return _empty_artwork(), (
                    self.CACHE_TTL_SECONDS
                    if cacheable
                    else self.FAILURE_CACHE_TTL_SECONDS
                )
            results = payload.get("results")
            if not isinstance(results, list):
                continue
            for item in results:
                if not isinstance(item, dict):
                    continue
                names = (
                    item.get("name"),
                    item.get("original_name"),
                )
                if not any(
                    isinstance(name, str)
                    and re.sub(r"[^\w]", "", name.casefold()) in normalized_titles
                    for name in names
                ):
                    continue
                first_air_date = item.get("first_air_date")
                if (
                    normalized_year is not None
                    and isinstance(first_air_date, str)
                    and first_air_date[:4].isdigit()
                    and first_air_date[:4] != normalized_year
                ):
                    continue
                artwork = self._artwork_from_payload(item)
                if artwork["poster_url"]:
                    return artwork, self.CACHE_TTL_SECONDS
                if artwork["backdrop_url"] and not fallback_artwork["backdrop_url"]:
                    fallback_artwork = artwork

        return fallback_artwork, self.CACHE_TTL_SECONDS

    @staticmethod
    def _normalize_year(year):
        try:
            numeric_year = Decimal(str(year).strip())
            if (
                not isinstance(year, bool)
                and numeric_year.is_finite()
                and numeric_year == numeric_year.to_integral_value()
                and 1800 <= numeric_year <= 9999
            ):
                return str(int(numeric_year))
        except (InvalidOperation, ValueError, TypeError):
            pass
        return None

    @classmethod
    def _merge_artworks(cls, primary, fallback):
        return cls._artwork_from_payload({
            "poster_path": primary.get("poster_path") or fallback.get("poster_path"),
            "backdrop_path": primary.get("backdrop_path") or fallback.get("backdrop_path"),
        })

    @staticmethod
    def _artwork_from_payload(payload):
        poster_path = payload.get("poster_path")
        backdrop_path = payload.get("backdrop_path")
        return {
            "poster_path": poster_path if tmdb_image_url(poster_path, "w500") else None,
            "backdrop_path": backdrop_path if tmdb_image_url(backdrop_path, "w1280") else None,
            "poster_url": tmdb_image_url(poster_path, IMAGE_SIZES["poster"]),
            "backdrop_url": tmdb_image_url(backdrop_path, IMAGE_SIZES["backdrop"]),
        }

    def _request_json(self, url, strict=False):
        if self._api_key_mode:
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}{urlencode({'api_key': self._token})}"
        request = Request(
            url,
            headers={
                **(
                    {}
                    if self._api_key_mode
                    else {"Authorization": f"Bearer {self._token}"}
                ),
                "Accept": "application/json",
            },
        )
        request_path = urlsplit(url).path

        def failed(message, status):
            if strict:
                raise TMDBServiceError(message, status)
            return None, False

        def retry(attempt, reason):
            if attempt >= self.MAX_RETRIES:
                return False
            delay = self.RETRY_DELAYS_SECONDS[min(attempt, len(self.RETRY_DELAYS_SECONDS) - 1)]
            LOGGER.warning(
                "Retrying TMDB request to %s after %s (retry %s/%s).",
                request_path,
                reason,
                attempt + 1,
                self.MAX_RETRIES,
            )
            time.sleep(delay)
            return True

        for attempt in range(self.MAX_RETRIES + 1):
            try:
                with self._lock:
                    in_backoff = time.monotonic() < self._backoff_until
                    backoff_status = self._backoff_status
                if in_backoff:
                    return failed(
                        "TMDB is temporarily unavailable. Please try again shortly.",
                        backoff_status,
                    )

                with urlopen(request, timeout=self._timeout) as response:
                    payload = json.loads(response.read())
            except HTTPError as error:
                if error.code == 404:
                    return None, True
                if error.code in {429, 401, 403}:
                    backoff = (
                        self.BACKOFF_SECONDS
                        if error.code == 429
                        else self.AUTH_BACKOFF_SECONDS
                    )
                    status = 429 if error.code == 429 else 503
                    with self._lock:
                        self._backoff_status = status
                        self._backoff_until = max(
                            self._backoff_until,
                            time.monotonic() + backoff,
                        )
                    LOGGER.warning(
                        "TMDB returned HTTP %s for %s; applying service-wide cooldown.",
                        error.code,
                        request_path,
                    )
                    return failed(
                        "TMDB is temporarily unavailable. Please try again shortly.",
                        status,
                    )
                if error.code in self.RETRYABLE_HTTP_STATUSES and retry(
                    attempt,
                    f"HTTP {error.code}",
                ):
                    continue
                LOGGER.warning("TMDB returned HTTP %s for %s.", error.code, request_path)
                return failed(
                    "TMDB is temporarily unavailable. Please try again shortly.",
                    502,
                )
            except TimeoutError:
                if retry(attempt, "request timeout"):
                    continue
                LOGGER.warning(
                    "TMDB request to %s timed out after %s seconds.",
                    request_path,
                    self._timeout,
                )
                return failed(
                    "TMDB is temporarily unavailable. Please try again shortly.",
                    503,
                )
            except URLError as error:
                reason = str(error.reason)
                if self._token:
                    reason = reason.replace(self._token, "[redacted]")
                if retry(attempt, f"URL error ({type(error.reason).__name__})"):
                    continue
                LOGGER.warning(
                    "TMDB request to %s failed with URL error: %s.",
                    request_path,
                    reason,
                )
                return failed(
                    "TMDB is temporarily unavailable. Please try again shortly.",
                    503,
                )
            except OSError as error:
                error_type = type(error).__name__
                if retry(attempt, error_type):
                    continue
                LOGGER.warning(
                    "TMDB request to %s failed with %s.",
                    request_path,
                    error_type,
                )
                return failed(
                    "TMDB is temporarily unavailable. Please try again shortly.",
                    503,
                )
            except (json.JSONDecodeError, UnicodeDecodeError):
                if retry(attempt, "invalid JSON response"):
                    continue
                LOGGER.warning("TMDB returned invalid JSON for %s.", request_path)
                return failed(
                    "TMDB returned an invalid response. Please try again later.",
                    502,
                )

            if isinstance(payload, dict):
                return payload, True
            if retry(attempt, "invalid response format"):
                continue
            LOGGER.warning("TMDB returned an invalid response for %s.", request_path)
            return failed(
                "TMDB returned an invalid response. Please try again later.",
                502,
            )

        return failed(
            "TMDB is temporarily unavailable. Please try again shortly.",
            503,
        )

    @property
    def configured(self):
        return bool(self._token)

    @staticmethod
    def _result_list(payload, endpoint):
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list):
            raise TMDBServiceError(
                f"TMDB returned invalid results for {endpoint}.",
                502,
            )
        return results

    @classmethod
    def _normalize_live_item(cls, item, media_type=None):
        if not isinstance(item, dict):
            return None
        if item.get("adult") is True:
            return None
        kind = media_type or item.get("media_type")
        if kind not in {"movie", "tv"}:
            return None
        tmdb_id = normalize_tmdb_id(item.get("id"))
        title = item.get("title") if kind == "movie" else item.get("name")
        if tmdb_id is None or not isinstance(title, str) or not title.strip():
            return None
        release_date = (
            item.get("release_date") if kind == "movie" else item.get("first_air_date")
        )
        release_date = release_date if isinstance(release_date, str) else ""
        genre_values = item.get("genres")
        if isinstance(genre_values, list):
            genres = [
                genre["name"].strip()
                for genre in genre_values
                if isinstance(genre, dict)
                and isinstance(genre.get("name"), str)
                and genre["name"].strip()
            ]
        else:
            genre_ids = item.get("genre_ids")
            genres = [
                cls.GENRE_NAMES[genre_id]
                for genre_id in genre_ids
                if isinstance(genre_id, int) and genre_id in cls.GENRE_NAMES
            ] if isinstance(genre_ids, list) else []
        poster_path = item.get("poster_path")
        poster_url = tmdb_image_url(poster_path, "w500")
        year = int(release_date[:4]) if release_date[:4].isdigit() else None
        rating = item.get("vote_average")
        return {
            "movie_id": f"tmdb:{tmdb_id}",
            "tmdb_id": int(tmdb_id),
            "title": title.strip(),
            "release_year": year,
            "year": year,
            "release_date": release_date or None,
            "genres": genres,
            "overview": item.get("overview") if isinstance(item.get("overview"), str) else "",
            "vote_average": rating if isinstance(rating, (int, float)) else None,
            "rating": rating if isinstance(rating, (int, float)) else None,
            "poster_path": poster_path if poster_url else None,
            "poster_url": poster_url,
            "media_type": kind,
            "source": "tmdb_live",
        }

    def get_live_discover(self, region="IN"):
        region = region.strip().upper() if isinstance(region, str) else ""
        if not re.fullmatch(r"[A-Z]{2}", region):
            raise ValueError("region must be a two-letter country code.")
        if not self._token:
            return {"trending": [], "new_movies": [], "new_series": []}

        def fetch_collection(path, params=None):
            url = f"{TMDB_API_BASE}{path}"
            if params:
                url += "?" + urlencode(params)
            payload, _cacheable = self._request_json(url, strict=True)
            return self._result_list(payload, path)

        def fetch():
            trending = fetch_collection("/trending/all/week")
            movies = fetch_collection("/movie/now_playing", {"region": region})
            series = fetch_collection("/tv/on_the_air")
            return {
                "trending": [
                    normalized for item in trending
                    if (normalized := self._normalize_live_item(item)) is not None
                ][:20],
                "new_movies": [
                    normalized for item in movies
                    if (normalized := self._normalize_live_item(item, "movie")) is not None
                ][:20],
                "new_series": [
                    normalized for item in series
                    if (normalized := self._normalize_live_item(item, "tv")) is not None
                ][:20],
            }

        return self._cached_lookup(
            f"live-discover:{region}",
            fetch,
            self.LIVE_CACHE_TTL_SECONDS,
        )

    def search_tmdb_live(self, query):
        query = query.strip() if isinstance(query, str) else ""
        if not query:
            raise ValueError("A non-empty TMDB search query is required.")
        if len(query) > 100:
            raise ValueError("TMDB search query must be 100 characters or fewer.")
        if not self._token:
            return []

        def fetch():
            url = f"{TMDB_API_BASE}/search/multi?" + urlencode({
                "query": query,
                "include_adult": "false",
                "page": 1,
            })
            payload, _cacheable = self._request_json(url, strict=True)
            results = self._result_list(payload, "/search/multi")
            return [
                normalized for item in results
                if isinstance(item, dict)
                and item.get("media_type") in {"movie", "tv"}
                and (normalized := self._normalize_live_item(item)) is not None
            ][:20]

        return self._cached_lookup(
            f"live-search:{query.casefold()}",
            fetch,
            self.LIVE_CACHE_TTL_SECONDS,
        )

    def get_tmdb_full_metadata(self, tmdb_id, media_type):
        tmdb_id = normalize_tmdb_id(tmdb_id)
        media_type = self._normalize_media_type(media_type)
        if tmdb_id is None:
            raise ValueError("A valid TMDB ID is required.")
        if not self._token:
            return None

        def names(items, field="name"):
            return [
                item[field].strip()
                for item in items
                if isinstance(item, dict)
                and isinstance(item.get(field), str)
                and item[field].strip()
            ]

        def fetch():
            url = f"{TMDB_API_BASE}/{media_type}/{tmdb_id}?" + urlencode({
                "append_to_response": "credits,keywords",
            })
            data, _cacheable = self._request_json(url, strict=True)
            if data is None:
                return None
            credits = data.get("credits")
            credits = credits if isinstance(credits, dict) else {}
            cast = credits.get("cast")
            crew = credits.get("crew")
            cast = cast if isinstance(cast, list) else []
            crew = crew if isinstance(crew, list) else []
            keyword_data = data.get("keywords")
            keyword_key = "keywords" if media_type == "movie" else "results"
            keywords = keyword_data.get(keyword_key) if isinstance(keyword_data, dict) else []
            keywords = keywords if isinstance(keywords, list) else []
            genres = data.get("genres")
            genres = genres if isinstance(genres, list) else []
            spoken = data.get("spoken_languages")
            spoken = spoken if isinstance(spoken, list) else []
            title_key = "title" if media_type == "movie" else "name"
            original_title_key = "original_title" if media_type == "movie" else "original_name"
            date_key = "release_date" if media_type == "movie" else "first_air_date"
            title = data.get(title_key)
            if not isinstance(title, str) or not title.strip():
                return None
            release_date = data.get(date_key)
            release_date = release_date if isinstance(release_date, str) else ""
            year = int(release_date[:4]) if release_date[:4].isdigit() else None
            genre_names = names(genres)
            keyword_names = names(keywords)
            directors = [
                item["name"].strip()
                for item in crew
                if isinstance(item, dict)
                and item.get("job") in {"Director", "Creator"}
                and isinstance(item.get("name"), str)
                and item["name"].strip()
            ]
            if media_type == "tv":
                creators = data.get("created_by")
                if isinstance(creators, list):
                    for creator in creators:
                        if (
                            isinstance(creator, dict)
                            and isinstance(creator.get("name"), str)
                            and creator["name"].strip()
                            and creator["name"].strip() not in directors
                        ):
                            directors.append(creator["name"].strip())
            cast_names = names(cast[:10])
            overview = data.get("overview") if isinstance(data.get("overview"), str) else ""
            tagline = data.get("tagline") if isinstance(data.get("tagline"), str) else ""
            soup = " ".join(value for value in [overview, tagline] if value).strip()
            poster_path = data.get("poster_path")
            backdrop_path = data.get("backdrop_path")
            rating = data.get("vote_average")
            original_language = data.get("original_language")
            language_names = names(spoken, "english_name")
            primary_language = next(
                (
                    item["english_name"] for item in spoken
                    if isinstance(item, dict)
                    and item.get("iso_639_1") == original_language
                    and isinstance(item.get("english_name"), str)
                    and item["english_name"].strip()
                ),
                language_names[0] if language_names else None,
            )
            return {
                "movie_id": f"tmdb:{tmdb_id}",
                "tmdb_id": int(tmdb_id),
                "title": title.strip(),
                "original_title": data.get(original_title_key),
                "media_type": media_type,
                "release_year": year,
                "year": year,
                "release_date": release_date or None,
                "runtime": data.get("runtime") if isinstance(data.get("runtime"), int) else None,
                "number_of_seasons": data.get("number_of_seasons"),
                "number_of_episodes": data.get("number_of_episodes"),
                "genres": genre_names,
                "keywords": keyword_names,
                "overview": overview,
                "tagline": tagline,
                "director": directors[0] if directors else None,
                "directors": directors,
                "cast": cast_names,
                "languages": language_names,
                "primary_language": primary_language,
                "vote_average": rating if isinstance(rating, (int, float)) else None,
                "rating": rating if isinstance(rating, (int, float)) else None,
                "votes": data.get("vote_count") if isinstance(data.get("vote_count"), int) else None,
                "poster_path": poster_path if tmdb_image_url(poster_path, "w500") else None,
                "backdrop_path": backdrop_path if tmdb_image_url(backdrop_path, "w1280") else None,
                "poster_url": tmdb_image_url(poster_path, "w500"),
                "backdrop_url": tmdb_image_url(backdrop_path, "w1280"),
                "metadata_soup": soup,
                "source": "tmdb_live",
            }

        return self._cached_lookup(
            f"full-metadata:{media_type}:{tmdb_id}",
            fetch,
            self.LIVE_CACHE_TTL_SECONDS,
        )

    def search_movies(self, query, limit=8):
        """Search TMDB by title and cache the small result set."""
        query = query.strip() if isinstance(query, str) else ""
        if not query:
            raise ValueError("A non-empty TMDB search query is required.")
        if len(query) > 100:
            raise ValueError("TMDB search query must be 100 characters or fewer.")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 8:
            raise ValueError("TMDB search limit must be between 1 and 8.")
        if not self._token:
            return []

        def fetch():
            url = f"{TMDB_API_BASE}/search/movie?" + urlencode(
                {"query": query, "include_adult": "false", "page": 1}
            )
            payload, _cacheable = self._request_json(url, strict=True)
            results = payload.get("results") if payload is not None else []
            if not isinstance(results, list):
                raise TMDBServiceError("TMDB returned invalid search results.", 502)
            output = []
            for item in results[:8]:
                if not isinstance(item, dict):
                    continue
                tmdb_id = normalize_tmdb_id(item.get("id"))
                title = item.get("title")
                if tmdb_id is None or not isinstance(title, str) or not title.strip():
                    continue
                release = item.get("release_date")
                release = release if isinstance(release, str) else ""
                output.append({
                    "tmdb_id": int(tmdb_id),
                    "title": title,
                    "year": int(release[:4]) if release[:4].isdigit() else None,
                    "overview": item.get("overview") if isinstance(item.get("overview"), str) else "",
                    "original_language": item.get("original_language"),
                    "poster_url": tmdb_image_url(item.get("poster_path"), "w342"),
                })
            return output

        results = self._cached_lookup(f"search:{query.casefold()}", fetch, 120)
        return results[:limit]

    def get_movie_for_suggestion(self, tmdb_id, media_type="movie"):
        """Fetch validated movie or TV metadata for the suggestion flow."""
        tmdb_id = normalize_tmdb_id(tmdb_id)
        media_type = self._normalize_media_type(media_type)
        if not self._token or tmdb_id is None:
            return None

        def names(items, field="name"):
            return [
                item[field].strip()
                for item in items
                if isinstance(item, dict)
                and isinstance(item.get(field), str)
                and item[field].strip()
            ]

        def fetch():
            url = f"{TMDB_API_BASE}/{media_type}/{tmdb_id}?" + urlencode(
                {"append_to_response": "credits,keywords"}
            )
            data, _cacheable = self._request_json(url, strict=True)
            if data is None:
                return None
            if data.get("adult") is True:
                return {"adult": True}
            credits = data.get("credits")
            credits = credits if isinstance(credits, dict) else {}
            crew = credits.get("crew")
            cast = credits.get("cast")
            spoken = data.get("spoken_languages")
            genres = data.get("genres")
            keyword_data = data.get("keywords")
            keyword_key = "keywords" if media_type == "movie" else "results"
            keywords = keyword_data.get(keyword_key) if isinstance(keyword_data, dict) else []
            crew = crew if isinstance(crew, list) else []
            cast = cast if isinstance(cast, list) else []
            spoken = spoken if isinstance(spoken, list) else []
            genres = genres if isinstance(genres, list) else []
            keywords = keywords if isinstance(keywords, list) else []
            language_rows = [
                item for item in spoken
                if isinstance(item, dict)
                and isinstance(item.get("english_name"), str)
                and item["english_name"].strip()
            ]
            original_code = data.get("original_language")
            primary_language = next(
                (
                    item["english_name"] for item in language_rows
                    if item.get("iso_639_1") == original_code
                ),
                language_rows[0]["english_name"] if language_rows else None,
            )
            title_key = "title" if media_type == "movie" else "name"
            original_title_key = "original_title" if media_type == "movie" else "original_name"
            release_key = "release_date" if media_type == "movie" else "first_air_date"
            release = data.get(release_key)
            release = release if isinstance(release, str) else ""
            title = data.get(title_key)
            return {
                "tmdb_id": int(tmdb_id),
                "media_type": media_type,
                "adult": False,
                "imdb_id": data.get("imdb_id") if isinstance(data.get("imdb_id"), str) else None,
                "primary_language": primary_language,
                "title": title if isinstance(title, str) else None,
                "original_title": (
                    data.get(original_title_key)
                    if isinstance(data.get(original_title_key), str)
                    else None
                ),
                "year": int(release[:4]) if release[:4].isdigit() else None,
                "release_date": release or None,
                "runtime": (
                    data.get("runtime")
                    if isinstance(data.get("runtime"), int)
                    else next(
                        (
                            value for value in (
                                data.get("episode_run_time")
                                if isinstance(data.get("episode_run_time"), list)
                                else []
                            )
                            if isinstance(value, int) and value > 0
                        ),
                        None,
                    )
                ),
                "number_of_seasons": data.get("number_of_seasons"),
                "number_of_episodes": data.get("number_of_episodes"),
                "genres": names(genres),
                "languages": names(language_rows, "english_name"),
                "overview": data.get("overview") if isinstance(data.get("overview"), str) else "",
                "tagline": data.get("tagline") if isinstance(data.get("tagline"), str) else "",
                "keywords": names(keywords),
                "directors": [
                    item["name"].strip() for item in crew
                    if isinstance(item, dict)
                    and item.get("job") in ({"Director"} if media_type == "movie" else {"Creator"})
                    and isinstance(item.get("name"), str)
                    and item["name"].strip()
                ] + names(data.get("created_by", [])),
                "cast": names(cast[:10]),
                "rating": data.get("vote_average") if isinstance(data.get("vote_average"), (int, float)) else None,
                "votes": data.get("vote_count") if isinstance(data.get("vote_count"), int) else None,
                "poster_path": data.get("poster_path") if isinstance(data.get("poster_path"), str) else None,
                "poster_url": tmdb_image_url(data.get("poster_path"), "w342"),
            }

        return self._cached_lookup(
            f"suggestion:{media_type}:{tmdb_id}",
            fetch,
            self.CACHE_TTL_SECONDS,
        )

    def _cached_lookup(self, key, fetch, ttl):
        now = time.monotonic()
        with self._lock:
            cached = self._lookup_cache.get(key)
            if cached and cached[0] > now:
                return deepcopy(cached[1])
            if cached:
                self._lookup_cache.pop(key, None)
            pending = self._lookup_inflight.get(key)
            owner = pending is None
            if owner:
                pending = threading.Event()
                self._lookup_inflight[key] = pending

        if not owner:
            if pending.wait(self._timeout + 1):
                with self._lock:
                    cached = self._lookup_cache.get(key)
                    if cached and cached[0] > time.monotonic():
                        return deepcopy(cached[1])
            raise TMDBServiceError("TMDB lookup did not complete. Please try again.", 503)

        try:
            value = fetch()
        except Exception:
            with self._lock:
                event = self._lookup_inflight.pop(key, None)
                if event is not None:
                    event.set()
            raise
        with self._lock:
            self._lookup_cache[key] = (time.monotonic() + ttl, value)
            event = self._lookup_inflight.pop(key, None)
            if event is not None:
                event.set()
            now = time.monotonic()
            for cached_key in [
                cached_key for cached_key, entry in self._lookup_cache.items()
                if entry[0] <= now
            ]:
                self._lookup_cache.pop(cached_key, None)
            while len(self._lookup_cache) > 512:
                self._lookup_cache.pop(next(iter(self._lookup_cache)))
        return deepcopy(value)

    def _trim_cache(self):
        now = time.monotonic()
        for key in [key for key, entry in self._cache.items() if entry[0] <= now]:
            self._cache.pop(key, None)
        while len(self._cache) > self.MAX_CACHE_ITEMS:
            self._cache.pop(next(iter(self._cache)))
