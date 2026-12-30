import json
import logging
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from flask import Flask, current_app, jsonify, request
from werkzeug.exceptions import HTTPException

from .admin_link import (
    PasswordRateLimiter,
    validate_admin_link_url,
    verify_admin_password,
)
from .catalog_additions import add_movie_to_catalogue, auto_catalog_add_enabled
from .catalog_db import get_movie, get_movie_by_tmdb, supabase
from .suggestions import (
    RateLimiter,
    ValidationError,
    save_suggestion,
    send_email,
    validate_suggestion,
)
from .soundtrack_service import SoundtrackService, SoundtrackServiceError
from .tmdb_service import TMDBService, TMDBServiceError, normalize_tmdb_id, tmdb_image_url

LOGGER = logging.getLogger(__name__)

_LANGUAGES_CACHE = {"payload": None, "expires_at": 0.0}
_LANGUAGES_CACHE_TTL = 6 * 3600  # 6 hours

def _rate_limit_from_env(name, default):
    try:
        value = int(os.getenv(name, "").strip())
    except ValueError:
        return default
    return value if value > 0 else default


def _list_value(value):
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if not isinstance(value, str) or not value.strip():
        return []
    value = value.strip()
    if value.startswith("["):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    return [item.strip() for item in value.split("|") if item.strip()]


def _json_value(value):
    if value is None:
        return None
    if hasattr(value, "item"):
        value = value.item()
    return value


def _movie_details(movie, artwork=None):
    artwork = artwork or {}
    poster_path = movie.get("poster_path") or artwork.get("poster_path")
    backdrop_path = movie.get("backdrop_path") or artwork.get("backdrop_path")
    media_type = movie.get("media_type") or "movie"
    return {
        "movie_id": movie.get("movie_id"),
        "tmdb_id": normalize_tmdb_id(movie.get("tmdb_id")),
        "imdb_id": movie.get("imdb_id"),
        "title": movie.get("title"),
        "original_title": movie.get("original_title"),
        "media_type": media_type,
        "year": _json_value(movie.get("year")),
        "release_date": movie.get("release_date"),
        "runtime": _json_value(movie.get("runtime")),
        "number_of_seasons": _json_value(movie.get("number_of_seasons")),
        "number_of_episodes": _json_value(movie.get("number_of_episodes")),
        "genres": _list_value(movie.get("genres")),
        "languages": _list_value(movie.get("languages_available")),
        "primary_language": movie.get("primary_language"),
        "overview": movie.get("overview"),
        "tagline": movie.get("tagline"),
        "rating": _json_value(movie.get("rating")),
        "votes": _json_value(movie.get("votes")),
        "director": movie.get("director"),
        "directors": _list_value(movie.get("directors")),
        "cast": _list_value(movie.get("cast_top10")),
        "poster_path": poster_path,
        "backdrop_path": backdrop_path,
        "poster_url": artwork.get("poster_url") or tmdb_image_url(poster_path, "w500"),
        "backdrop_url": artwork.get("backdrop_url") or tmdb_image_url(backdrop_path, "w1280"),
        "source": movie.get("source_primary"),
    }


def _resolve_artworks_fast(movie_rows, tmdb_service):
    queries = []
    indices = []
    artworks = [{} for _ in movie_rows]
    for index, movie in enumerate(movie_rows):
        poster_path = movie.get("poster_path")
        if poster_path:
            artworks[index] = {
                "poster_path": poster_path,
                "poster_url": tmdb_image_url(poster_path, "w500"),
            }
        else:
            queries.append({
                "tmdb_id": normalize_tmdb_id(movie.get("tmdb_id")),
                "imdb_id": movie.get("imdb_id"),
                "media_type": movie.get("media_type") or "movie",
                "title": movie.get("title"),
                "original_title": movie.get("original_title"),
                "year": movie.get("year"),
            })
            indices.append(index)
    if queries and tmdb_service is not None:
        for index, artwork in zip(indices, tmdb_service.get_movie_artworks(queries)):
            artworks[index] = artwork or {}
    return artworks


def _error(message, status):
    return jsonify({"error": message}), status


def _live_movie_identity(movie_id, media_type=None):
    match = re.fullmatch(r"tmdb:(?:(movie|tv):)?(\d+)", movie_id)
    if not match:
        return None
    resolved_media_type = match.group(1) or media_type or "movie"
    tmdb_id = normalize_tmdb_id(match.group(2))
    if resolved_media_type not in {"movie", "tv"} or not tmdb_id:
        return None
    return tmdb_id, resolved_media_type


def _recommendation_result(movie, score=None, why=""):
    return {
        "Movie_ID": movie.get("movie_id"),
        "Title": movie.get("title"),
        "Year": _json_value(movie.get("year")),
        "Language": ", ".join(_list_value(movie.get("languages_available"))),
        "Genres": ", ".join(_list_value(movie.get("genres"))),
        "Director": ", ".join(_list_value(movie.get("directors"))),
        "Rating": _json_value(movie.get("rating")),
        "Votes": _json_value(movie.get("votes")),
        "Score": round(float(score or 0), 3),
        "Why": why,
        "media_type": movie.get("media_type") or "movie",
        "number_of_seasons": _json_value(movie.get("number_of_seasons")),
        "poster_url": tmdb_image_url(movie.get("poster_path"), "w500"),
    }


def _tmdb_recommendations(service, tmdb_id, media_type, limit):
    if not getattr(service, "configured", False):
        raise TMDBServiceError("TMDB lookup is not configured.", 503)
    return service.get_recommendations(tmdb_id, media_type, limit=limit)


def _set_catalogue_job(app, job_id, **updates):
    with app.config["CATALOGUE_JOBS_LOCK"]:
        job = app.config["CATALOGUE_JOBS"].get(job_id)
        if job is not None:
            job.update(updates)
            job["updated_at"] = time.time()
        return dict(job) if job is not None else None


def _process_catalogue_addition(app, job_id, tmdb_id, media_type, record):
    try:
        service = app.config["TMDB_SERVICE"]
        movie = service.get_movie_for_suggestion(tmdb_id, media_type)
        if not movie or movie.get("adult") is True:
            raise ValueError("TMDB did not provide an eligible title.")
        if (
            normalize_tmdb_id(movie.get("tmdb_id")) != str(tmdb_id)
            or movie.get("media_type") != media_type
            or not isinstance(movie.get("title"), str)
            or not movie["title"].strip()
        ):
            raise ValueError("TMDB metadata is incomplete or inconsistent.")

        record.update({
            "title": movie["title"].strip(),
            "year": movie.get("year"),
            "tmdb_id": int(tmdb_id),
            "media_type": media_type,
            "languages": movie.get("languages") or [],
            "genres": movie.get("genres") or [],
            "director": ", ".join(movie.get("directors") or []),
            "cast": movie.get("cast") or [],
            "overview": movie.get("overview") or "",
            "autofilled": True,
        })
        status, movie_id = add_movie_to_catalogue(movie)
        recommendations = _tmdb_recommendations(
            service, tmdb_id, media_type, limit=5
        )
        _set_catalogue_job(
            app,
            job_id,
            status="completed",
            movie_id=movie_id,
            title=movie["title"],
            media_type=media_type,
            recommendations=[
                _recommendation_result(item, item.get("rating"), "TMDB recommendation")
                for item in recommendations
            ],
            message=(
                f"Added {movie['title']} — thanks for your input!"
                if status == "added"
                else f"{movie['title']} is already in the catalogue."
            ),
        )
    except Exception:
        LOGGER.exception("Could not process TMDB suggestion job %s.", job_id)
        try:
            send_email(record)
        except Exception:
            LOGGER.exception("Could not send follow-up email for suggestion job %s.", job_id)
        _set_catalogue_job(
            app,
            job_id,
            status="failed",
            message="We couldn't add that title right now. Please try again.",
        )


def _log_catalogue_addition_failure(future):
    if future.cancelled():
        return
    error = future.exception()
    if error is not None:
        LOGGER.error(
            "Unexpected error while processing a movie suggestion.",
            exc_info=(type(error), error, error.__traceback__),
        )


def _queue_catalogue_addition(app, record):
    key = f"{record['media_type']}:{record['tmdb_id']}"
    now = time.time()
    with app.config["CATALOGUE_JOBS_LOCK"]:
        jobs = app.config["CATALOGUE_JOBS"]
        expired = [
            job_id for job_id, job in jobs.items()
            if job["status"] != "processing" and now - job["updated_at"] > 86400
        ]
        for job_id in expired:
            jobs.pop(job_id, None)
            for identity, known_job_id in list(app.config["CATALOGUE_JOB_KEYS"].items()):
                if known_job_id == job_id:
                    app.config["CATALOGUE_JOB_KEYS"].pop(identity, None)
        if len(jobs) > 500:
            for job_id, job in list(jobs.items()):
                if job["status"] != "processing":
                    jobs.pop(job_id, None)
                    if len(jobs) <= 400:
                        break
        if sum(job["status"] == "processing" for job in jobs.values()) >= 500:
            raise RuntimeError("The suggestion queue is full.")

        existing_job_id = app.config["CATALOGUE_JOB_KEYS"].get(key)
        existing_job = jobs.get(existing_job_id)
        if existing_job and existing_job["status"] == "processing":
            return dict(existing_job)

        job_id = uuid.uuid4().hex
        job = {
            "job_id": job_id,
            "status": "processing",
            "title": record["title"],
            "tmdb_id": record["tmdb_id"],
            "media_type": record["media_type"],
            "created_at": now,
            "updated_at": now,
        }
        jobs[job_id] = job
        app.config["CATALOGUE_JOB_KEYS"][key] = job_id
        try:
            future = app.config["CATALOGUE_EXECUTOR"].submit(
                _process_catalogue_addition,
                app,
                job_id,
                record["tmdb_id"],
                record["media_type"],
                dict(record),
            )
        except RuntimeError:
            jobs.pop(job_id, None)
            app.config["CATALOGUE_JOB_KEYS"].pop(key, None)
            raise
        future.add_done_callback(_log_catalogue_addition_failure)
        return dict(job)


def create_app(recommender=None, tmdb_service=None, suggestions_log=None, soundtrack_service=None):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    app.config["TMDB_SERVICE"] = tmdb_service or TMDBService()
    app.config["SOUNDTRACK_SERVICE"] = soundtrack_service or SoundtrackService()
    app.config["CATALOGUE_EXECUTOR"] = ThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix="catalogue-addition",
    )
    app.config["CATALOGUE_JOBS"] = {}
    app.config["CATALOGUE_JOB_KEYS"] = {}
    app.config["CATALOGUE_JOBS_LOCK"] = threading.Lock()
    suggestion_limiter = RateLimiter(
        limit=_rate_limit_from_env("RATE_LIMIT_SUGGESTIONS_PER_HOUR", 5),
        window=3600,
    )
    suggestion_status_limiter = RateLimiter(limit=120, window=60)
    recommend_limiter = RateLimiter(
        limit=_rate_limit_from_env("RATE_LIMIT_RECOMMEND_PER_HOUR", 600),
        window=3600,
    )
    lookup_limiter = RateLimiter(
        limit=_rate_limit_from_env("RATE_LIMIT_TMDB_PER_HOUR", 600),
        window=3600,
    )
    password_limiter = PasswordRateLimiter(limit=5, window=900)

    @app.errorhandler(413)
    def request_too_large(_exception):
        return _error("Request body must be no larger than 64 KB.", 413)

    @app.errorhandler(Exception)
    def handle_unexpected_error(exception):
        if isinstance(exception, HTTPException):
            return _error(exception.description, exception.code or 500)
        LOGGER.exception("Unhandled backend request error.")
        return _error("An unexpected error occurred.", 500)

    @app.route("/api/health", methods=["GET"])
    def health():
        result = supabase.table("movies").select("uid", count="estimated").limit(1).execute()
        return jsonify({
            "status": "ok",
            "catalogue_count": result.count or 0,
            "language_count": 0,
        })

    @app.route("/api/live-discover", methods=["GET"])
    def live_discover():
        if not lookup_limiter.allow(request.remote_addr or "unknown"):
            return _error("Too many TMDB lookups. Please try again later.", 429)
        region = request.args.get("region", "IN").strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", region):
            return _error("region must be a two-letter country code.", 400)
        service = current_app.config["TMDB_SERVICE"]
        if not getattr(service, "configured", False):
            return jsonify({
                "available": False,
                "trending": [],
                "new_movies": [],
                "new_series": [],
            })
        try:
            results = service.get_live_discover(region=region)
        except ValueError as error:
            return _error(str(error), 400)
        except TMDBServiceError as error:
            return _error(str(error), error.status_code)
        return jsonify({"available": True, "cached": False, **results})

    @app.route("/api/admin/link", methods=["GET"])
    def get_admin_link():
        return jsonify({"url": ""})

    @app.route("/api/admin/link", methods=["POST"])
    def update_admin_link():
        client_ip = request.remote_addr or "unknown"
        if not password_limiter.allow(client_ip):
            return _error("Too many password attempts. Please try again later.", 429)
        password_hash = os.getenv("ADMIN_LINK_PASSWORD_HASH", "").strip()
        plain_password = os.getenv("ADMIN_LINK_PASSWORD", "").strip()
        if not password_hash and not plain_password:
            return _error("Admin link password is not configured.", 503)
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _error("Request body must be a JSON object.", 400)
        password = payload.get("password")
        url = payload.get("url")
        if not isinstance(password, str) or not password:
            return _error("Password is required.", 401)
        if not verify_admin_password(password):
            return _error("Invalid password.", 401)
        if not isinstance(url, str):
            return _error("Base URL must be text.", 400)
        try:
            validated_url = validate_admin_link_url(url)
        except ValueError as error:
            return _error(str(error), 400)
        return jsonify({"url": validated_url})

    @app.route("/api/languages", methods=["GET"])
    def languages():
        now = time.time()
        if _LANGUAGES_CACHE["payload"] is not None and now < _LANGUAGES_CACHE["expires_at"]:
            return jsonify(_LANGUAGES_CACHE["payload"])

        counts = {}
        eligible_counts = {}
        offset = 0
        page_size = 1000
        while True:
            response = (
                supabase.table("movies")
                .select("languages_available,primary_language,eligible")
                .range(offset, offset + page_size - 1)
                .execute()
            )
            rows = response.data or []
            for row in rows:
                names = _list_value(
                    row.get("languages_available") or row.get("primary_language")
                )
                for name in set(names):
                    counts[name] = counts.get(name, 0) + 1
                    if row.get("eligible"):
                        eligible_counts[name] = eligible_counts.get(name, 0) + 1
            if len(rows) < page_size:
                break
            offset += page_size
        results = [
            {
                "id": name,
                "name": name,
                "movies": count,
                "recommendable": eligible_counts.get(name, 0),
            }
            for name, count in counts.items()
            if eligible_counts.get(name, 0) > 0
        ]
        results.sort(key=lambda item: (-item["movies"], item["name"].casefold()))
        payload = {"count": len(results), "languages": results}
        _LANGUAGES_CACHE["payload"] = payload
        _LANGUAGES_CACHE["expires_at"] = now + _LANGUAGES_CACHE_TTL
        return jsonify(payload)

    @app.route("/api/movies", methods=["GET"])
    @app.route("/api/movies/search", methods=["GET"])
    def search_movies():
        query = request.args.get("q", "").strip()
        if not query:
            return _error("Query parameter 'q' is required.", 400)
        if len(query) > 100:
            return _error("Search query must be 100 characters or fewer.", 400)
        media_type = request.args.get("media_type", "movie").strip().casefold()
        if media_type not in {"movie", "tv", "all"}:
            return _error("'media_type' must be one of: movie, tv, all.", 400)
        field = request.args.get("field", "all").strip().casefold()
        if field not in {"all", "title", "cast", "director"}:
            return _error("'field' must be one of: all, title, cast, director.", 400)
        try:
            limit = int(request.args.get("limit", "20"))
            offset = int(request.args.get("offset", "0"))
        except ValueError:
            return _error("Query parameters 'limit' and 'offset' must be integers.", 400)
        if not 1 <= limit <= 50:
            return _error("Query parameter 'limit' must be between 1 and 50.", 400)
        if offset < 0:
            return _error("Query parameter 'offset' must be a non-negative integer.", 400)

        query_builder = supabase.table("movies").select("*")
        if media_type != "all":
            query_builder = query_builder.eq("media_type", media_type)
        if field == "cast":
            query_builder = query_builder.ilike("cast_top10", f"%{query}%")
        elif field == "director":
            query_builder = query_builder.ilike("directors", f"%{query}%")
        elif field == "title":
            query_builder = query_builder.ilike("title", f"%{query}%")
        else:
            safe_q = query.replace("%", r"\%").replace("_", r"\_").replace(",", " ")
            query_builder = query_builder.or_(
                f"title.ilike.%{safe_q}%,cast_top10.ilike.%{safe_q}%,directors.ilike.%{safe_q}%"
            )
        response = (
            query_builder.order("votes", desc=True)
            .order("movie_id")
            .range(offset, offset + limit)
            .execute()
        )
        movie_rows = response.data or []
        has_more = len(movie_rows) > limit
        movie_rows = movie_rows[:limit]
        artworks = _resolve_artworks_fast(movie_rows, current_app.config["TMDB_SERVICE"])
        results = []
        for movie, artwork in zip(movie_rows, artworks):
            details = _movie_details(movie, artwork)
            results.append({
                key: details[key]
                for key in [
                    "movie_id", "title", "year", "genres", "languages",
                    "primary_language", "rating", "overview", "poster_path", "tmdb_id",
                    "poster_url", "media_type", "number_of_seasons",
                ]
            })
        return jsonify({
            "count": len(results),
            "results": results,
            "movies": results,
            "has_more": has_more,
            "next_offset": offset + len(results),
        })

    @app.route("/api/movies/<movie_id>", methods=["GET"])
    @app.route("/api/movie/<movie_id>", methods=["GET"])
    def get_movie_route(movie_id):
        movie = get_movie(movie_id)
        if movie is None:
            live_identity = _live_movie_identity(movie_id, request.args.get("media_type"))
            if live_identity is None:
                return _error(f"Movie '{movie_id}' was not found.", 404)
            service = current_app.config["TMDB_SERVICE"]
            if not getattr(service, "configured", False):
                return _error("TMDB lookup is not configured.", 503)
            try:
                details = service.get_tmdb_full_metadata(*live_identity)
            except ValueError as error:
                return _error(str(error), 400)
            except TMDBServiceError as error:
                return _error(str(error), error.status_code)
            if details is None:
                return _error("TMDB title details were not found.", 404)
            return jsonify(details)
        service = current_app.config["TMDB_SERVICE"]
        artwork = service.get_movie_artwork(
            normalize_tmdb_id(movie.get("tmdb_id")),
            movie.get("imdb_id"),
            title=movie.get("title"),
            year=movie.get("year"),
            media_type=movie.get("media_type") or "movie",
            original_title=movie.get("original_title"),
        )
        return jsonify(_movie_details(movie, artwork))

    @app.route("/api/movie/<movie_id>/songs", methods=["GET"])
    def get_movie_songs(movie_id):
        movie = get_movie(movie_id)
        if movie is None:
            live_identity = _live_movie_identity(movie_id, request.args.get("media_type"))
            if live_identity is None:
                return _error(f"Movie '{movie_id}' was not found.", 404)
            service = current_app.config["TMDB_SERVICE"]
            if not getattr(service, "configured", False):
                return _error("TMDB lookup is not configured.", 503)
            try:
                movie = service.get_tmdb_full_metadata(*live_identity)
            except TMDBServiceError as error:
                return _error(str(error), error.status_code)
            if movie is None:
                return _error("TMDB title details were not found.", 404)
        try:
            songs = current_app.config["SOUNDTRACK_SERVICE"].get_movie_songs(
                movie_id,
                movie.get("title"),
                movie.get("year"),
                media_type=movie.get("media_type") or "movie",
            )
        except SoundtrackServiceError as error:
            LOGGER.warning("Could not load soundtrack for movie %s: %s", movie_id, error)
            return _error(str(error), 503)
        except Exception:
            LOGGER.exception("Unexpected soundtrack error for movie %s", movie_id)
            return _error("Could not load soundtrack right now.", 502)
        return jsonify(songs)

    @app.route("/api/recommend", methods=["POST"])
    @app.route("/api/recommend/<movie_id>", methods=["GET"])
    def recommend(movie_id=None):
        if not recommend_limiter.allow(request.remote_addr or "unknown"):
            return _error("Too many recommendations. Please try again later.", 429)
        payload = request.args.to_dict() if request.method == "GET" else request.get_json(silent=True)
        if request.method == "GET":
            payload["movie_id"] = movie_id
            if "languages" in request.args:
                payload["languages"] = request.args.getlist("languages")
            if "n" in payload:
                try:
                    payload["n"] = int(payload["n"])
                except ValueError:
                    pass
        if not isinstance(payload, dict):
            return _error("Request body must be a JSON object.", 400)
        movie_id = payload.get("movie_id")
        if not isinstance(movie_id, str) or not movie_id.strip():
            return _error("A non-empty 'movie_id' is required.", 400)
        movie_id = movie_id.strip()
        media_type = payload.get("media_type", "same")
        if not isinstance(media_type, str) or media_type.strip().casefold() not in {
            "same", "movie", "tv", "all",
        }:
            return _error("'media_type' must be one of: same, movie, tv, all.", 400)
        media_type = media_type.strip().casefold()
        n = payload.get("n", 10)
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 50:
            return _error("'n' must be an integer between 1 and 50.", 400)
        if "languages" in payload and (
            not isinstance(payload["languages"], list)
            or len(payload["languages"]) > 5
            or not all(isinstance(item, str) and item.strip() for item in payload["languages"])
        ):
            return _error("'languages' must be a list of at most 5 non-empty language names.", 400)
        if "language" in payload and payload["language"] is not None and not isinstance(payload["language"], str):
            return _error("'language' must be a string.", 400)
        if "language_mode" in payload and not isinstance(payload["language_mode"], str):
            return _error("'language_mode' must be a string.", 400)
        if "diversify" in payload and not isinstance(payload["diversify"], bool):
            return _error("'diversify' must be a boolean.", 400)
        if "language_balance" in payload and not isinstance(payload["language_balance"], bool):
            return _error("'language_balance' must be a boolean.", 400)

        seed = get_movie(movie_id)
        identity = None
        if seed is None:
            identity = _live_movie_identity(movie_id, payload.get("seed_media_type"))
            if identity is None:
                return _error(f"Movie '{movie_id}' was not found.", 404)
            if auto_catalog_add_enabled():
                service = current_app.config["TMDB_SERVICE"]

                def add_live_movie_to_catalogue():
                    try:
                        tmdb_movie = service.get_movie_for_suggestion(identity[0], identity[1])
                        if tmdb_movie and tmdb_movie.get("adult") is not True:
                            add_movie_to_catalogue(tmdb_movie)
                    except Exception:
                        LOGGER.exception("Could not automatically add live recommendation seed.")

                threading.Thread(target=add_live_movie_to_catalogue, daemon=True).start()
        requested_type = media_type
        if requested_type == "same":
            requested_type = (seed.get("media_type") if seed else identity[1]) or "movie"

        # --- Quality weight & language mode (matching old blueprint) ---
        raw_quality = payload.get("quality_weight", 0.1)
        if isinstance(raw_quality, bool):
            return _error("'quality_weight' must be a number between 0 and 1.", 400)
        try:
            quality_weight = float(raw_quality)
        except (TypeError, ValueError):
            return _error("'quality_weight' must be a number between 0 and 1.", 400)
        if not 0.0 <= quality_weight <= 1.0:
            return _error("'quality_weight' must be a number between 0 and 1.", 400)

        language_mode = str(payload.get("language_mode") or "balanced").strip().casefold()
        if language_mode not in {"ignore", "balanced", "prefer", "strict"}:
            return _error("'language_mode' must be one of: ignore, balanced, prefer, strict.", 400)

        selected_langs = [
            l.strip() for l in (payload.get("languages") or []) if l.strip()
        ]
        if payload.get("language") and payload["language"].strip():
            selected_langs.append(payload["language"].strip())
        # Deduplicate while preserving order
        seen_langs = set()
        selected_langs = [
            l for l in selected_langs
            if not (l.casefold() in seen_langs or seen_langs.add(l.casefold()))
        ]

        diversify = bool(payload.get("diversify", False))
        language_balance = bool(payload.get("language_balance", False))
        seed_genres = set(_list_value(seed.get("genres"))) if seed else set()

        # Fetch a larger pool when re-ranking for diversity / language balance
        fetch_limit = min(max(n * 3, 30), 50) if (diversify or language_balance) else max(n, 20)

        recommendation_rows = (
            supabase.rpc(
                "get_recommendations",
                {
                    "p_movie_id": movie_id,
                    "p_media_type": requested_type,
                    "p_languages": selected_langs or None,
                    "p_limit": fetch_limit,
                    "p_quality_weight": quality_weight,
                    "p_language_mode": language_mode,
                },
            )
            .execute()
            .data
            or []
        ) if seed is not None else []

        # Ensure every selected language has enough candidates when balancing
        # languages (or when the precomputed top-20 pool returned fewer than n).
        if seed is not None and selected_langs:
            existing_ids = {row["movie_id"] for row in recommendation_rows}
            existing_ids.add(movie_id)
            lang_bonus = (
                0.15 if language_mode == "balanced"
                else (0.6 if language_mode == "prefer" else 0.0)
            )

            langs_to_fetch = []
            if language_balance and len(selected_langs) >= 2:
                per_lang_needed = max(1, (n // len(selected_langs)) + 2)
                for lang in selected_langs:
                    have = sum(
                        1 for r in recommendation_rows
                        if lang.casefold() in str(r.get("primary_language") or "").casefold()
                        or lang.casefold() in str(r.get("languages_available") or "").casefold()
                    )
                    if have < per_lang_needed:
                        langs_to_fetch.append((lang, per_lang_needed * 4))
            elif len(recommendation_rows) < n:
                langs_to_fetch = [(lang, 30) for lang in selected_langs]

            for lang, fetch_n in langs_to_fetch:
                fallback_query = (
                    supabase.table("movies")
                    .select(
                        "movie_id,title,year,media_type,genres,languages_available,"
                        "primary_language,directors,cast_top10,overview,keywords,"
                        "rating,votes,number_of_seasons,poster_path,quality"
                    )
                    .neq("movie_id", movie_id)
                    .or_(f"primary_language.ilike.%{lang}%,languages_available.ilike.%{lang}%")
                )
                if requested_type != "all":
                    fallback_query = fallback_query.eq("media_type", requested_type)

                extra_rows = (
                    fallback_query
                    .order("quality", desc=True)
                    .order("votes", desc=True)
                    .limit(fetch_n)
                    .execute()
                    .data
                    or []
                )

                for row in extra_rows:
                    if row["movie_id"] in existing_ids:
                        continue
                    rec_genres = set(_list_value(row.get("genres")))
                    overlap = (
                        len(seed_genres & rec_genres) / max(len(seed_genres | rec_genres), 1)
                        if seed_genres else 0.0
                    )
                    votes = float(row.get("votes") or 0.0)
                    quality = float(row.get("quality") or 0.0)
                    c_flags = sum(
                        1 for col in ("cast_top10", "directors", "overview", "keywords", "poster_path")
                        if str(row.get(col) or "").strip()
                    ) / 5.0
                    k_votes = votes / (votes + 300.0)
                    richness = 0.65 + 0.35 * (c_flags + (1.0 - c_flags) * k_votes)

                    row["base_score"] = overlap
                    row["final_score"] = ((overlap + lang_bonus) + quality_weight * quality) * richness
                    recommendation_rows.append(row)
                    existing_ids.add(row["movie_id"])

            recommendation_rows.sort(
                key=lambda r: float(r.get("final_score") or 0.0),
                reverse=True,
            )

        if recommendation_rows:
            candidates = []
            for row in recommendation_rows:
                rec_genres = set(_list_value(row.get("genres")))
                shared = sorted(seed_genres & rec_genres)
                plang = (row.get("primary_language") or "").strip()
                why_parts = []
                if shared:
                    why_parts.append(f"Shared genres: {', '.join(shared[:2])}")
                if plang:
                    why_parts.append(plang)
                why = " · ".join(why_parts) or "Similar profile"
                candidates.append((
                    float(row.get("final_score") or row.get("base_score") or 0.0),
                    row,
                    why,
                    rec_genres,
                    plang.casefold(),
                ))

            # Round-robin interleaving for Mix languages evenly (2+ languages),
            # or MMR diversity re-ranking when only diversify is enabled.
            if language_balance and len(selected_langs) >= 2:
                k = len(selected_langs)
                quotas = [n // k + (1 if i < n % k else 0) for i in range(k)]
                used_ids = set()
                pools = []
                for lang, quota in zip(selected_langs, quotas):
                    lkey = lang.casefold()
                    pool = [
                        c for c in candidates
                        if c[1]["movie_id"] not in used_ids
                        and (
                            lkey in str(c[1].get("primary_language") or "").casefold()
                            or lkey in str(c[1].get("languages_available") or "").casefold()
                        )
                    ]
                    chosen = pool[:quota]
                    for c in chosen:
                        used_ids.add(c[1]["movie_id"])
                    pools.append(chosen)

                picked = []
                round_idx = 0
                while len(picked) < n:
                    added = False
                    for pool in pools:
                        if round_idx < len(pool) and len(picked) < n:
                            picked.append(pool[round_idx])
                            added = True
                    if not added:
                        break
                    round_idx += 1

                if len(picked) < n:
                    for c in candidates:
                        if c[1]["movie_id"] not in used_ids and len(picked) < n:
                            picked.append(c)
                            used_ids.add(c[1]["movie_id"])
                ordered = [(r, s, w) for s, r, w, _, _ in picked]
            elif diversify:
                picked = []
                remaining = list(candidates)
                while remaining and len(picked) < n:
                    best_idx = 0
                    best_adj = -1.0
                    for idx, (score, row, why, gset, _plang) in enumerate(remaining):
                        penalty = 0.0
                        if picked:
                            max_ov = max(
                                len(gset & p[3]) / max(len(gset | p[3]), 1)
                                for p in picked
                            )
                            penalty += 0.3 * max_ov
                        if 0.7 * score - penalty > best_adj:
                            best_adj = 0.7 * score - penalty
                            best_idx = idx
                    picked.append(remaining.pop(best_idx))
                ordered = [(r, s, w) for s, r, w, _, _ in picked]
            else:
                ordered = [(r, s, w) for s, r, w, _, _ in candidates[:n]]

            result_movies = [row for row, _score, _why in ordered]
            artworks = _resolve_artworks_fast(result_movies, current_app.config["TMDB_SERVICE"])
            results = []
            for (row, score, why), artwork in zip(ordered, artworks):
                recommendation = _recommendation_result(row, score, why)
                recommendation["poster_url"] = (
                    artwork.get("poster_url") or recommendation["poster_url"]
                )
                results.append(recommendation)
        else:
            service = current_app.config["TMDB_SERVICE"]
            if seed is not None:
                identity = (
                    normalize_tmdb_id(seed.get("tmdb_id")),
                    seed.get("media_type") or "movie",
                )
            if not identity or not identity[0]:
                return _error("TMDB recommendations are not available for this title.", 404)
            try:
                tmdb_rows = _tmdb_recommendations(
                    service,
                    identity[0],
                    identity[1],
                    limit=min(n * 3, 50),
                )
            except ValueError as error:
                return _error(str(error), 400)
            except TMDBServiceError as error:
                return _error(str(error), error.status_code)
            
            filtered_rows = [
                item for item in tmdb_rows
                if requested_type == "all" or item.get("media_type") == requested_type
            ]
            lang_code_map = {
                "hi": "hindi", "en": "english", "ta": "tamil", "te": "telugu",
                "ml": "malayalam", "kn": "kannada", "bn": "bengali", "mr": "marathi",
                "pa": "punjabi", "gu": "gujarati", "ur": "urdu", "ko": "korean",
                "ja": "japanese", "fr": "french", "es": "spanish", "de": "german",
            }
            def _norm_lang(val):
                s = str(val or "").strip().casefold()
                return lang_code_map.get(s, s)

            priority_languages = (
                {_norm_lang(language) for language in selected_langs}
                if selected_langs
                else {
                    "hindi",
                    "english",
                    *(
                        _norm_lang(language)
                        for language in _list_value(
                            (seed.get("languages_available") or seed.get("primary_language"))
                            if seed else []
                        )
                    ),
                }
            )
            matching_rows = [
                item for item in filtered_rows
                if priority_languages.intersection(
                    _norm_lang(language)
                    for language in _list_value(
                        item.get("languages_available")
                        or item.get("primary_language")
                        or item.get("original_language")
                    )
                )
            ]
            if selected_langs:
                filtered_rows = matching_rows
            else:
                matching_ids = {id(item) for item in matching_rows}
                filtered_rows = matching_rows + [
                    item for item in filtered_rows if id(item) not in matching_ids
                ]

            if selected_langs and len(filtered_rows) < n:
                existing_ids = {str(item.get("movie_id")) for item in filtered_rows}
                for lang in selected_langs:
                    fq = (
                        supabase.table("movies")
                        .select(
                            "movie_id,title,year,media_type,genres,languages_available,"
                            "primary_language,directors,rating,votes,number_of_seasons,poster_path,quality"
                        )
                        .or_(f"primary_language.ilike.%{lang}%,languages_available.ilike.%{lang}%")
                    )
                    if requested_type != "all":
                        fq = fq.eq("media_type", requested_type)
                    extra = (
                        fq.order("quality", desc=True)
                        .order("votes", desc=True)
                        .limit(n)
                        .execute()
                        .data
                        or []
                    )
                    for row in extra:
                        if str(row["movie_id"]) not in existing_ids:
                            filtered_rows.append(row)
                            existing_ids.add(str(row["movie_id"]))

            results = [
                _recommendation_result(item, item.get("rating"), "TMDB recommendation")
                for item in filtered_rows[:n]
            ]
            return jsonify({
                "count": len(results),
                "source": "tmdb_preview",
                "recommendations": results,
            })
        return jsonify({"count": len(results), "recommendations": results})

    @app.route("/api/tmdb/search", methods=["GET"])
    def tmdb_search():
        if not lookup_limiter.allow(request.remote_addr or "unknown"):
            return _error("Too many TMDB lookups. Please try again later.", 429)
        query = request.args.get("q", "").strip()
        if not query:
            return _error("Query parameter 'q' is required.", 400)
        if len(query) > 100:
            return _error("Search query must be 100 characters or fewer.", 400)
        service = current_app.config["TMDB_SERVICE"]
        if not service.configured:
            return jsonify({"available": False, "results": []})
        try:
            results = service.search_tmdb_live(query)
        except ValueError as error:
            return _error(str(error), 400)
        except TMDBServiceError as error:
            return _error(str(error), error.status_code)
        return jsonify({"available": True, "results": results})

    @app.route("/api/catalogue/check", methods=["GET"])
    def check_catalogue_movie():
        tmdb_id = request.args.get("tmdb_id")
        title = request.args.get("title", "").strip()
        if tmdb_id is not None and not re.fullmatch(r"\d{1,20}", tmdb_id):
            return _error("'tmdb_id' must be a positive integer.", 400)
        if len(title) > 200:
            return _error("Title must be 200 characters or fewer.", 400)
        media_type = request.args.get("media_type")
        if media_type is not None and media_type not in {"movie", "tv"}:
            return _error("'media_type' must be 'movie' or 'tv'.", 400)
        normalized_id = normalize_tmdb_id(tmdb_id)
        if normalized_id is None and not title:
            return _error("Enter a movie title or TMDB ID.", 400)
        movie = None
        if normalized_id:
            movie = get_movie_by_tmdb(normalized_id, media_type)
        if movie is None and title:
            title_pattern = title.replace("%", r"\%").replace("_", r"\_")
            response = (
                supabase.table("movies")
                .select("movie_id,title")
                .ilike("title", title_pattern)
                .limit(1)
                .execute()
            )
            movie = response.data[0] if response.data else None
        if movie:
            return jsonify({
                "exists": True,
                "movie_id": str(movie["movie_id"]),
                "title": str(movie["title"]),
            })
        return jsonify({"exists": False})

    @app.route("/api/tmdb/movie/<int:tmdb_id>", methods=["GET"])
    def tmdb_movie(tmdb_id):
        if not lookup_limiter.allow(request.remote_addr or "unknown"):
            return _error("Too many TMDB lookups. Please try again later.", 429)
        if not 0 < tmdb_id < 10**20:
            return _error("TMDB ID must be a positive integer.", 400)
        media_type = request.args.get("media_type", "movie")
        if media_type not in {"movie", "tv"}:
            return _error("'media_type' must be 'movie' or 'tv'.", 400)
        service = current_app.config["TMDB_SERVICE"]
        if not service.configured:
            return _error("TMDB lookup is not configured.", 503)
        try:
            details = service.get_movie_for_suggestion(tmdb_id, media_type)
        except ValueError as error:
            return _error(str(error), 400)
        except TMDBServiceError as error:
            return _error(str(error), error.status_code)
        if details is None:
            return _error("Title details were not found on TMDB.", 404)
        if details.get("adult") is True:
            return _error("Adult titles cannot be added to Picks4U.", 422)
        return jsonify(details)

    @app.route("/api/suggestions", methods=["POST"])
    def suggest_movie():
        if not suggestion_limiter.allow(request.remote_addr or "unknown"):
            return _error("You have sent several requests recently. Please try again later.", 429)
        try:
            record = validate_suggestion(request.get_json(silent=True))
        except ValidationError as error:
            return _error(str(error), 400)
        existing = None
        if record["tmdb_id"] is not None:
            existing = get_movie_by_tmdb(record["tmdb_id"], record["media_type"])
        if existing is None:
            title_pattern = record["title"].replace("%", r"\%").replace("_", r"\_")
            response = (
                supabase.table("movies")
                .select("movie_id,title")
                .ilike("title", title_pattern)
                .limit(1)
                .execute()
            )
            existing = response.data[0] if response.data else None
        if existing:
            return jsonify({
                "status": "exists",
                "movie_id": str(existing["movie_id"]),
                "title": str(existing["title"]),
            })

        if record["tmdb_id"] is not None:
            service = current_app.config["TMDB_SERVICE"]
            if not getattr(service, "configured", False):
                return _error("TMDB lookup is not configured.", 503)
            try:
                save_suggestion(record)
            except Exception:
                LOGGER.exception("Could not queue a TMDB movie suggestion.")
                return _error(
                    "We couldn't save your suggestion right now. Please try again later.",
                    500,
                )
            try:
                job = _queue_catalogue_addition(current_app._get_current_object(), record)
            except RuntimeError:
                LOGGER.exception("Could not start background catalog processing.")
                return _error(
                    "The title was saved for review, but background processing could not start.",
                    503,
                )
            return jsonify({
                "status": "processing",
                "job_id": job["job_id"],
                "title": record["title"],
                "tmdb_id": record["tmdb_id"],
                "media_type": record["media_type"],
                "message": f"Adding {record['title']} in the background. You can keep browsing.",
            }), 202
        try:
            saved = save_suggestion(record)
        except Exception:
            LOGGER.exception("Could not save a movie suggestion.")
            return _error("The suggestion could not be saved. Please try again later.", 500)
        if saved is False:
            return jsonify({
                "status": "duplicate",
                "message": "A similar suggestion was already received.",
            })
        try:
            future = current_app.config["CATALOGUE_EXECUTOR"].submit(send_email, record)
            future.add_done_callback(_log_catalogue_addition_failure)
        except RuntimeError:
            LOGGER.warning("Could not start asynchronous suggestion notification.")
        return jsonify({
            "status": "received",
            "saved": True,
            "message": "Thanks for your Suggestion! We'll add this after confirming it.",
        }), 201

    @app.route("/api/suggestions/jobs/<job_id>", methods=["GET"])
    def suggestion_job_status(job_id):
        if not suggestion_status_limiter.allow(request.remote_addr or "unknown"):
            return _error("Too many status checks. Please try again shortly.", 429)
        if not re.fullmatch(r"[a-f0-9]{32}", job_id):
            return _error("Suggestion job was not found.", 404)
        with current_app.config["CATALOGUE_JOBS_LOCK"]:
            job = current_app.config["CATALOGUE_JOBS"].get(job_id)
            if job is None:
                return _error("Suggestion job was not found or has expired.", 404)
            return jsonify(dict(job))

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000, debug=False)
