import gc
import math
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
from flask import Flask, current_app, jsonify, request
from werkzeug.exceptions import HTTPException

from .catalog_additions import (
    add_movie_to_catalogue,
    auto_catalog_add_enabled,
    recommendations_for_new_movie,
)
from .model_loader import DEFAULT_ADDED_PATH, load_recommender, resolve_db_path
from .recommender import LANGUAGE_MODES, PRESETS, print_rss
from .suggestions import (
    RateLimiter,
    ValidationError,
    save_suggestion,
    send_email,
    validate_suggestion,
)
from .tmdb_service import (
    TMDBService,
    TMDBServiceError,
    load_live_discover_from_db,
    ensure_movie_cache_schema,
    normalize_tmdb_id,
    save_live_discover_to_db,
    save_movie_images,
    tmdb_image_url,
)
from .soundtrack_service import SoundtrackService, SoundtrackServiceError
from .admin_link import (
    PasswordRateLimiter,
    validate_admin_link_url,
    verify_admin_password,
)

LOGGER = logging.getLogger(__name__)


def _set_catalogue_job(app, job_id, **updates):
    with app.config["CATALOGUE_JOBS_LOCK"]:
        job = app.config["CATALOGUE_JOBS"].get(job_id)
        if job is not None:
            job.update(updates)
            job["updated_at"] = time.time()
        return dict(job) if job is not None else None


def _process_catalogue_addition(app, job_id, tmdb_id, media_type, record):
    try:
        movie = app.config["TMDB_SERVICE"].get_movie_for_suggestion(
            tmdb_id,
            media_type,
        )
        if not movie or movie.get("adult") is True:
            raise ValueError("TMDB did not provide an eligible title.")
        if (
            normalize_tmdb_id(movie.get("tmdb_id")) != str(tmdb_id)
            or movie.get("media_type") != media_type
            or not isinstance(movie.get("title"), str)
            or not movie["title"].strip()
            or not isinstance(movie.get("year"), int)
            or not any((movie.get("genres"), movie.get("overview"), movie.get("keywords")))
        ):
            raise ValueError("TMDB metadata is incomplete or inconsistent.")

        record.update({
            "title": movie["title"].strip(),
            "year": movie["year"],
            "tmdb_id": int(tmdb_id),
            "media_type": media_type,
            "languages": movie.get("languages") or [],
            "genres": movie.get("genres") or [],
            "director": ", ".join(movie.get("directors") or []),
            "cast": movie.get("cast") or [],
            "overview": movie.get("overview") or "",
            "autofilled": True,
        })
        with app.config["CATALOGUE_UPDATE_LOCK"]:
            previous_engine = app.config["MOVIE_RECOMMENDER"]
            updated_engine, status, movie_id = add_movie_to_catalogue(
                previous_engine,
                movie,
                app.config["MOVIE_DB_PATH"],
                app.config["MOVIE_ADDED_PATH"],
            )
            if status == "added":
                app.config["MOVIE_RECOMMENDER"] = updated_engine
            del previous_engine
            gc.collect()
        recommendations = recommendations_for_new_movie(updated_engine, movie_id)
        _set_catalogue_job(
            app,
            job_id,
            status="completed",
            movie_id=movie_id,
            title=movie["title"],
            media_type=media_type,
            recommendations=recommendations,
            message=f"Added {movie['title']} — thanks for your input!",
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


def _rate_limit_from_env(name, default):
    try:
        value = int(os.getenv(name, "").strip())
    except ValueError:
        return default
    return value if value > 0 else default


def _json_value(value):
    if value is None:
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if pd.isna(value):
        return None
    return value


def _movie_details(movie, artwork=None):
    artwork = artwork or {}
    tmdb_id = normalize_tmdb_id(_json_value(movie.get("tmdb_id")))
    media_type = _json_value(movie.get("media_type")) or "movie"
    stored_poster_path = _json_value(movie.get("poster_path"))
    stored_poster_url = tmdb_image_url(stored_poster_path, "w500")
    prefer_stored_tv_poster = media_type == "tv" and stored_poster_url is not None
    poster_path = (
        stored_poster_path
        if prefer_stored_tv_poster
        else artwork.get("poster_path") or stored_poster_path
    )
    backdrop_path = artwork.get("backdrop_path") or _json_value(movie.get("backdrop_path"))
    csv_poster_url = _json_value(movie.get("poster_url"))
    return {
        "movie_id": _json_value(movie.get("movie_id")),
        "tmdb_id": tmdb_id,
        "imdb_id": _json_value(movie.get("imdb_id")),
        "title": _json_value(movie.get("title")),
        "original_title": _json_value(movie.get("original_title")),
        "media_type": media_type,
        "year": _json_value(movie.get("year")),
        "release_date": _json_value(movie.get("release_date")),
        "runtime": _json_value(movie.get("runtime")),
        "number_of_seasons": _json_value(movie.get("number_of_seasons")),
        "number_of_episodes": _json_value(movie.get("number_of_episodes")),
        "genres": list(movie.get("genres", [])),
        "languages": list(movie.get("languages", [])),
        "primary_language": _json_value(movie.get("primary_language")),
        "overview": _json_value(movie.get("overview")),
        "tagline": _json_value(movie.get("tagline")),
        "rating": _json_value(movie.get("rating")),
        "votes": _json_value(movie.get("votes")),
        "director": _json_value(movie.get("director")),
        "directors": list(movie.get("directors_list", [])),
        "cast": list(movie.get("cast_display", [])),
        "poster_path": poster_path,
        "backdrop_path": backdrop_path,
        "poster_url": (
            stored_poster_url
            if prefer_stored_tv_poster
            else artwork.get("poster_url") or csv_poster_url or tmdb_image_url(poster_path, "w500")
        ),
        "backdrop_url": artwork.get("backdrop_url") or tmdb_image_url(backdrop_path, "w1280"),
        "source": _json_value(movie.get("source")),
    }


def _resolve_artworks_fast(movie_rows, tmdb_service):
    """Use stored poster_path immediately; only query TMDB API for rows missing a poster."""
    artworks = [{} for _ in movie_rows]
    missing_indices = []
    missing_queries = []

    for idx, movie in enumerate(movie_rows):
        if movie is None:
            continue
        stored_poster = _json_value(movie.get("poster_path"))
        if stored_poster and tmdb_image_url(stored_poster, "w500"):
            artworks[idx] = {
                "poster_path": stored_poster,
                "poster_url": tmdb_image_url(stored_poster, "w500"),
            }
        else:
            missing_indices.append(idx)
            missing_query = {
                "tmdb_id": normalize_tmdb_id(_json_value(movie.get("tmdb_id"))),
                "imdb_id": movie.get("imdb_id"),
                "media_type": _json_value(movie.get("media_type")) or "movie",
            }
            if missing_query["media_type"] == "tv":
                missing_query.update({
                    "title": _json_value(movie.get("title")),
                    "original_title": _json_value(movie.get("original_title")),
                    "year": _json_value(movie.get("year")),
                })
            missing_queries.append(missing_query)

    if missing_queries and tmdb_service is not None:
        fetched = tmdb_service.get_movie_artworks(missing_queries)
        for idx, art in zip(missing_indices, fetched):
            artworks[idx] = art or {}

    return artworks


def _fts5_search_uids(db_path, query, limit, offset=0, field="all", media_type="all"):
    """Query SQLite FTS5 with scoped, paginated results in stable order."""
    tokens = [tok for tok in re.findall(r"\w+", query) if tok]
    if not tokens:
        return None
    fts_expr = " ".join(f'"{tok}"*' for tok in tokens)
    if field == "title":
        fts_expr = f"(title : ({fts_expr}) OR original_title : ({fts_expr}))"
    elif field == "cast":
        fts_expr = f"cast_top10 : ({fts_expr})"
    elif field == "director":
        fts_expr = f"director : ({fts_expr})"
    media_filter = "" if media_type == "all" else "AND m.media_type = ?"
    parameters = [fts_expr]
    if media_type != "all":
        parameters.append(media_type)
    parameters.extend([query, limit, offset])
    sql = f"""
        SELECT m.uid
        FROM movies_fts f
        JOIN movies m ON m.uid = f.rowid
        WHERE movies_fts MATCH ? {media_filter}
        ORDER BY (LOWER(m.title) = LOWER(?)) DESC, m.votes DESC, m.movie_id ASC
        LIMIT ? OFFSET ?
    """
    try:
        with sqlite3.connect(str(db_path)) as conn:
            rows = conn.execute(sql, parameters).fetchall()
        return [int(r[0]) for r in rows]
    except sqlite3.Error:
        return None


def _movie_search_mask(catalogue, query, field):
    query_folded = query.casefold()

    def contains_text(column):
        if column not in catalogue.columns:
            return pd.Series(False, index=catalogue.index)
        return catalogue[column].fillna("").astype(str).str.contains(
            query,
            case=False,
            regex=False,
        )

    def contains_person(column):
        if column not in catalogue.columns:
            return pd.Series(False, index=catalogue.index)

        def matches(value):
            names = value if isinstance(value, (list, tuple, set)) else [value]
            return any(query_folded in str(name).casefold() for name in names if name)

        return catalogue[column].map(matches)

    selected_masks = []
    if field in {"all", "title"}:
        selected_masks.extend([
            contains_text("title"),
            contains_text("original_title"),
        ])
    if field in {"all", "cast"}:
        selected_masks.extend([
            contains_person("cast_display"),
            contains_text("cast_recommender"),
            contains_text("cast_top10"),
        ])
    if field in {"all", "director"}:
        selected_masks.extend([
            contains_person("directors_list"),
            contains_text("directors_recommender"),
            contains_text("director"),
            contains_text("directors"),
        ])
    matches = pd.Series(False, index=catalogue.index)
    for mask in selected_masks:
        matches |= mask
    return matches


def _error(message, status):
    return jsonify({"error": message}), status


def _live_movie_identity(movie_id, media_type=None):
    match = re.fullmatch(r"tmdb:(?:(movie|tv):)?(\d+)", movie_id)
    if not match:
        return None
    resolved_media_type = match.group(1) or media_type or "movie"
    if resolved_media_type not in {"movie", "tv"}:
        return None
    tmdb_id = normalize_tmdb_id(match.group(2))
    return (tmdb_id, resolved_media_type) if tmdb_id else None


def _normalized_title_year(title, year):
    normalized_title = re.sub(r"[^a-z0-9]", "", str(title or "").casefold())
    try:
        normalized_year = str(int(float(year))) if year is not None and not pd.isna(year) else ""
    except (TypeError, ValueError, OverflowError):
        normalized_year = ""
    return normalized_title, normalized_year


def create_app(recommender=None, tmdb_service=None, suggestions_log=None, soundtrack_service=None):
    """Create the API and initialize the engine once for this app instance."""
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    db_path = resolve_db_path() if recommender is None else None
    if db_path is not None:
        ensure_movie_cache_schema(db_path)
    app.config["MOVIE_RECOMMENDER"] = (
        recommender if recommender is not None else load_recommender()
    )
    print_rss("startup")
    app.config["TMDB_SERVICE"] = tmdb_service if tmdb_service is not None else TMDBService()
    app.config["SUGGESTIONS_LOG"] = suggestions_log
    app.config["MOVIE_DB_PATH"] = db_path
    app.config["MOVIE_ADDED_PATH"] = (
        os.getenv("MOVIE_ADDED_PATH", "").strip() or str(DEFAULT_ADDED_PATH)
    )
    app.config["SOUNDTRACK_SERVICE"] = (
        soundtrack_service
        if soundtrack_service is not None
        else SoundtrackService(resolve_db_path())
    )
    app.config["CATALOGUE_EXECUTOR"] = ThreadPoolExecutor(
        max_workers=1,
        thread_name_prefix="catalogue-addition",
    )
    app.config["CATALOGUE_JOBS"] = {}
    app.config["CATALOGUE_JOB_KEYS"] = {}
    app.config["CATALOGUE_JOBS_LOCK"] = threading.Lock()
    app.config["CATALOGUE_UPDATE_LOCK"] = threading.Lock()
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
        engine = current_app.config["MOVIE_RECOMMENDER"]
        return jsonify({
            "status": "ok",
            "catalogue_count": engine.N,
            "language_count": len(engine.languages()),
        })

    @app.route("/api/live-discover", methods=["GET"])
    def live_discover():
        if not lookup_limiter.allow(request.remote_addr or "unknown"):
            return _error("Too many TMDB lookups. Please try again later.", 429)
        service = current_app.config["TMDB_SERVICE"]
        db_path = current_app.config.get("MOVIE_DB_PATH")
        region = request.args.get("region", "IN").strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", region):
            return _error("region must be a two-letter country code.", 400)

        # 1. Serve directly from SQLite (0 TMDB API calls for 24 hours)
        cached = load_live_discover_from_db(db_path, region=region)
        if cached is not None:
            return jsonify({"available": True, "cached": True, **cached})

        # 2. Only hit TMDB when expired or missing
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

        # 3. Save fresh shelves into picks4u.db for the next 24 hours
        save_live_discover_to_db(db_path, results, region=region, ttl_hours=24)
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
        engine = current_app.config["MOVIE_RECOMMENDER"]
        counts = np.asarray(engine.L.sum(axis=0)).ravel()
        eligible_counts = np.asarray(engine.L[engine.eligible].sum(axis=0)).ravel()
        results = [
            {
                "id": name,
                "name": name,
                "movies": int(counts[index]),
                "recommendable": int(eligible_counts[index]),
            }
            for name, index in engine.lang_idx.items()
            if int(eligible_counts[index]) > 0
        ]
        results.sort(key=lambda item: (-item["movies"], item["name"].casefold()))
        return jsonify({"count": len(results), "languages": results})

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
        except ValueError:
            return _error("Query parameter 'limit' must be an integer.", 400)
        if not 1 <= limit <= 50:
            return _error("Query parameter 'limit' must be between 1 and 50.", 400)

        try:
            offset = int(request.args.get("offset", "0"))
        except ValueError:
            return _error("Query parameter 'offset' must be a non-negative integer.", 400)
        if offset < 0:
            return _error("Query parameter 'offset' must be a non-negative integer.", 400)

        catalogue = current_app.config["MOVIE_RECOMMENDER"].m
        db_path = current_app.config.get("MOVIE_DB_PATH")
        movie_rows = None

        if db_path is not None and db_path.is_file():
            uids = _fts5_search_uids(
                db_path, query, limit + 1, offset, field, media_type
            )
            if uids:
                valid_uids = [u for u in uids if 0 <= u < len(catalogue)]
                movie_rows = [catalogue.iloc[u] for u in valid_uids]
            elif uids == [] and offset > 0:
                first_page_uids = _fts5_search_uids(
                    db_path, query, 1, 0, field, media_type
                )
                if first_page_uids:
                    movie_rows = []

        if movie_rows is None:
            catalogue_media_types = catalogue.get(
                "media_type", pd.Series("movie", index=catalogue.index)
            ).fillna("movie").astype(str).str.casefold()
            media_mask = (
                catalogue_media_types.eq(media_type)
                if media_type != "all"
                else pd.Series(True, index=catalogue.index)
            )
            matching = catalogue.loc[
                media_mask & _movie_search_mask(catalogue, query, field)
            ].copy()
            matching["_exact_title"] = (
                matching["title"].fillna("").str.casefold() == query.casefold()
            )
            matching = matching.sort_values(
                ["_exact_title", "votes", "movie_id"],
                ascending=[False, False, True],
                na_position="last",
            )
            matching = matching.iloc[offset:offset + limit + 1]
            movie_rows = [movie for _, movie in matching.iterrows()]

        has_more = len(movie_rows) > limit
        movie_rows = movie_rows[:limit]

        artworks = _resolve_artworks_fast(movie_rows, current_app.config["TMDB_SERVICE"])
        results = []
        for movie, movie_artwork in zip(movie_rows, artworks):
            details = _movie_details(movie, movie_artwork)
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
    def get_movie(movie_id):
        engine = current_app.config["MOVIE_RECOMMENDER"]
        index = engine.id_to_index.get(movie_id)
        if index is None:
            live_identity = _live_movie_identity(
                movie_id,
                request.args.get("media_type"),
            )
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

            if auto_catalog_add_enabled() and details.get("adult") is not True:
                tmdb_id_str, media_type = live_identity
                already_in_catalog = (
                    (engine.m["tmdb_id"].map(normalize_tmdb_id) == tmdb_id_str)
                    & (engine.m["media_type"] == media_type)
                ).any()
                if not already_in_catalog:
                    try:
                        _queue_catalogue_addition(
                            current_app._get_current_object(),
                            {
                                "title": details.get("title") or "Untitled",
                                "tmdb_id": int(tmdb_id_str),
                                "media_type": media_type,
                            },
                        )
                    except RuntimeError:
                        LOGGER.warning(
                            "Could not queue background catalog addition for %s:%s",
                            media_type,
                            tmdb_id_str,
                        )

            return jsonify(details)
        movie = engine.m.iloc[index]
        tmdb_service = current_app.config["TMDB_SERVICE"]
        artwork = tmdb_service.get_movie_artwork(
            normalize_tmdb_id(_json_value(movie.get("tmdb_id"))),
            movie.get("imdb_id"),
            title=movie.get("title"),
            year=_json_value(movie.get("year")),
            media_type=_json_value(movie.get("media_type")) or "movie",
            original_title=movie.get("original_title"),
        )
        db_path = current_app.config.get("MOVIE_DB_PATH")
        tmdb_id = normalize_tmdb_id(_json_value(movie.get("tmdb_id")))
        if db_path and tmdb_id and artwork and (
            not _json_value(movie.get("poster_path"))
            or not _json_value(movie.get("backdrop_path"))
        ):
            save_movie_images(
                tmdb_id,
                poster_path=artwork.get("poster_path"),
                backdrop_path=artwork.get("backdrop_path"),
                db_path=db_path,
            )
            if artwork.get("poster_path") and not _json_value(movie.get("poster_path")):
                if "poster_path" in engine.m.columns:
                    engine.m.iat[index, engine.m.columns.get_loc("poster_path")] = artwork["poster_path"]
            if artwork.get("backdrop_path") and not _json_value(movie.get("backdrop_path")):
                if "backdrop_path" in engine.m.columns:
                    engine.m.iat[index, engine.m.columns.get_loc("backdrop_path")] = artwork["backdrop_path"]
        return jsonify(_movie_details(movie, artwork))

    @app.route("/api/movie/<movie_id>/songs", methods=["GET"])
    def get_movie_songs(movie_id):
        engine = current_app.config["MOVIE_RECOMMENDER"]
        index = engine.id_to_index.get(movie_id)
        if index is None:
            live_identity = _live_movie_identity(
                movie_id,
                request.args.get("media_type"),
            )
            if live_identity is None:
                return _error(f"Movie '{movie_id}' was not found.", 404)
            tmdb_service = current_app.config["TMDB_SERVICE"]
            if not getattr(tmdb_service, "configured", False):
                return _error("TMDB lookup is not configured.", 503)
            try:
                movie = tmdb_service.get_tmdb_full_metadata(*live_identity)
            except TMDBServiceError as error:
                return _error(str(error), error.status_code)
            if movie is None:
                return _error("TMDB title details were not found.", 404)
        else:
            movie = engine.m.iloc[index]
        try:
            songs = current_app.config["SOUNDTRACK_SERVICE"].get_movie_songs(
                movie_id,
                _json_value(movie.get("title")),
                _json_value(movie.get("year")),
                media_type=_json_value(movie.get("media_type")) or "movie",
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
        if request.method == "GET":
            payload = request.args.to_dict()
            payload["movie_id"] = movie_id
            if "languages" in request.args:
                payload["languages"] = request.args.getlist("languages")
            for key in ("n",):
                if key in payload:
                    try:
                        payload[key] = int(payload[key])
                    except ValueError:
                        pass
            if "quality_weight" in payload:
                try:
                    payload["quality_weight"] = float(payload["quality_weight"])
                except ValueError:
                    pass
            for key in ("diversify", "language_balance"):
                if key in payload:
                    value = payload[key].strip().casefold()
                    if value in {"true", "1"}:
                        payload[key] = True
                    elif value in {"false", "0"}:
                        payload[key] = False
        else:
            payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return _error("Request body must be a JSON object.", 400)

        movie_id = payload.get("movie_id")
        if not isinstance(movie_id, str) or not movie_id.strip():
            return _error("A non-empty 'movie_id' is required.", 400)
        movie_id = movie_id.strip()

        engine = current_app.config["MOVIE_RECOMMENDER"]
        live_metadata = None
        if movie_id not in engine.id_to_index:
            live_identity = _live_movie_identity(
                movie_id,
                payload.get("seed_media_type"),
            )
            if live_identity is None:
                return _error(f"Movie '{movie_id}' was not found.", 404)
            service = current_app.config["TMDB_SERVICE"]
            if not getattr(service, "configured", False):
                return _error("TMDB lookup is not configured.", 503)
            try:
                live_metadata = service.get_tmdb_full_metadata(*live_identity)
            except ValueError as error:
                return _error(str(error), 400)
            except TMDBServiceError as error:
                return _error(str(error), error.status_code)
            if live_metadata is None:
                return _error("TMDB title details were not found.", 404)

        media_type = payload.get("media_type", "same")
        if not isinstance(media_type, str):
            return _error("'media_type' must be one of: same, movie, tv, all.", 400)
        media_type = media_type.strip().casefold()
        if media_type not in {"same", "movie", "tv", "all"}:
            return _error("'media_type' must be one of: same, movie, tv, all.", 400)

        n = payload.get("n", 10)
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 50:
            return _error("'n' must be an integer between 1 and 50.", 400)

        language_mode = payload.get("language_mode", "balanced")
        if not isinstance(language_mode, str) or language_mode not in LANGUAGE_MODES:
            return _error(
                f"'language_mode' must be one of: {', '.join(LANGUAGE_MODES)}.",
                400,
            )

        language = payload.get("language")
        if language is not None and not isinstance(language, str):
            return _error("'language' must be a string.", 400)
        language = language.strip() if language else None
        language_lookup = {name.casefold(): name for name in engine.lang_idx}
        if language:
            language = language_lookup.get(language.casefold())
            if language is None:
                return _error(f"Unknown language '{payload.get('language')}'.", 400)

        languages = payload.get("languages")
        if languages is not None:
            if (
                not isinstance(languages, list)
                or len(languages) > 5
                or not all(isinstance(item, str) and item.strip() for item in languages)
            ):
                return _error("'languages' must be a list of at most 5 non-empty language names.", 400)
            canonical_languages = []
            for item in languages:
                canonical = language_lookup.get(item.strip().casefold())
                if canonical is None:
                    return _error(f"Unknown language '{item.strip()}'.", 400)
                if canonical not in canonical_languages:
                    canonical_languages.append(canonical)
            languages = canonical_languages

        language_balance = payload.get("language_balance", False)
        if not isinstance(language_balance, bool):
            return _error("'language_balance' must be a boolean.", 400)
        if language_balance and (languages is None or len(languages) < 2):
            return _error("'language_balance' requires at least two selected languages.", 400)

        diversify = payload.get("diversify", False)
        if not isinstance(diversify, bool):
            return _error("'diversify' must be a boolean.", 400)

        quality_weight = payload.get("quality_weight", 0.1)
        if (
            isinstance(quality_weight, bool)
            or not isinstance(quality_weight, (int, float))
            or not math.isfinite(quality_weight)
            or not 0 <= quality_weight <= 1
        ):
            return _error("'quality_weight' must be a number between 0 and 1.", 400)

        preset = payload.get("preset")
        if preset is not None and (
            not isinstance(preset, str) or preset not in PRESETS
        ):
            return _error(
                f"'preset' must be one of: {', '.join(PRESETS)}.",
                400,
            )

        if media_type == "same" and live_metadata is not None:
            media_type = live_metadata["media_type"]
        try:
            if live_metadata is not None:
                print_rss(f"before tmdb recommend {movie_id}")
                recommendations = engine.recommend_by_metadata(
                    live_metadata,
                    n=n,
                    language=language,
                    language_mode=language_mode,
                    quality_weight=quality_weight,
                    diversify=diversify,
                    weights=PRESETS[preset] if preset else None,
                    languages=languages or None,
                    lang_balance=language_balance,
                    media_type=media_type,
                )
            else:
                recommendations = engine.recommend_by_movie_id(
                    movie_id,
                    n=n,
                    language=language,
                    language_mode=language_mode,
                    quality_weight=quality_weight,
                    diversify=diversify,
                    weights=PRESETS[preset] if preset else None,
                    verbose=False,
                    languages=languages or None,
                    lang_balance=language_balance,
                    media_type=media_type,
                )
        except (KeyError, ValueError) as error:
            return _error(str(error.args[0]), 400)
        finally:
            if live_metadata is not None:
                print_rss(f"after tmdb recommend {movie_id}")

        results = [
            {key: _json_value(value) for key, value in row.items()}
            for row in recommendations.to_dict(orient="records")
        ]
        movie_rows = []
        for result in results:
            index = engine.id_to_index.get(result.get("Movie_ID"))
            movie_rows.append(engine.m.iloc[index] if index is not None else None)
        artwork = _resolve_artworks_fast(movie_rows, current_app.config["TMDB_SERVICE"])
        for result, movie, movie_artwork in zip(results, movie_rows, artwork):
            existing_path = _json_value(movie.get("poster_path")) if movie is not None else None
            result["media_type"] = (
                _json_value(movie.get("media_type")) or "movie"
                if movie is not None
                else "movie"
            )
            result["number_of_seasons"] = (
                _json_value(movie.get("number_of_seasons"))
                if movie is not None
                else None
            )
            result["poster_url"] = (
                movie_artwork.get("poster_url")
                or tmdb_image_url(existing_path, "w500")
            )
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
        engine = current_app.config["MOVIE_RECOMMENDER"]
        matching = pd.Series(False, index=engine.m.index)
        if normalized_id is not None:
            id_matches = engine.m["tmdb_id"].map(normalize_tmdb_id) == normalized_id
            if media_type is not None:
                id_matches &= engine.m["media_type"] == media_type
            matching |= id_matches
        if title:
            title_key = _normalized_title_year(title, None)[0]
            matching |= engine.m["title"].map(
                lambda value: _normalized_title_year(value, None)[0] == title_key
            )
        if matching.any():
            movie = engine.m.loc[matching].iloc[0]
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

        engine = current_app.config["MOVIE_RECOMMENDER"]
        known = engine.m
        matching = pd.Series(False, index=known.index)
        if record["tmdb_id"] is not None:
            matching |= (
                (known["tmdb_id"].map(normalize_tmdb_id) == str(record["tmdb_id"]))
                & (known["media_type"] == record["media_type"])
            )
        title_key = _normalized_title_year(record["title"], None)[0]
        if title_key:
            matching |= known["title"].map(
                lambda value: _normalized_title_year(value, None)[0] == title_key
            )
        if matching.any():
            movie = known.loc[matching].iloc[0]
            return jsonify({
                "status": "exists",
                "movie_id": str(movie["movie_id"]),
                "title": str(movie["title"]),
            })

        if record["tmdb_id"] is not None:
            service = current_app.config["TMDB_SERVICE"]
            if not getattr(service, "configured", False):
                return _error("TMDB lookup is not configured.", 503)
            try:
                save_suggestion(record, current_app.config["SUGGESTIONS_LOG"])
            except (OSError, ValueError, TypeError):
                LOGGER.exception("Could not queue a TMDB movie suggestion.")
                return _error(
                    "We couldn't save your suggestion right now. Please try again later.",
                    500,
                )
            try:
                job = _queue_catalogue_addition(
                    current_app._get_current_object(),
                    record,
                )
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
            saved = save_suggestion(record, current_app.config["SUGGESTIONS_LOG"])
        except (OSError, ValueError, TypeError):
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
