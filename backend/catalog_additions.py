import gc
import json
import logging
import os
import pickle
import re
import sqlite3
import tempfile
import threading
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import sparse

from . import model_loader
from .movie_catalog import row_from_tmdb
from .recommender import MovieRecommender, build_feature_matrices, prepare_catalogue

LOGGER = logging.getLogger(__name__)
FEATURE_BLOCKS = ["genres", "keywords", "text", "cast", "director", "title"]
_CATALOGUE_LOCK = threading.RLock()


def auto_catalog_add_enabled():
    return os.getenv("ENABLE_AUTO_CATALOG_ADD", "").strip().casefold() == "true"


class FeatureMatrixMismatchError(ValueError):
    """Raised when persisted feature rows were built for different matrices."""


def _normalized_title(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def _atomic_pickle(value, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            pickle.dump(value, handle, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _movie_vectorizers(engine):
    vectorizer_path = model_loader.DEFAULT_ARTIFACTS_DIR / "feature_vectorizers.pkl"
    vectorizers = engine.vecs
    if vectorizer_path.is_file():
        try:
            with vectorizer_path.open("rb") as handle:
                saved_vectorizers = pickle.load(handle)
        except (OSError, EOFError, pickle.UnpicklingError) as error:
            raise ValueError("Saved feature vectorizers could not be loaded.") from error

        if isinstance(saved_vectorizers, dict):
            vectorizers = saved_vectorizers

    def compatible(candidate, matrices=None):
        matrices = matrices or engine.X
        return isinstance(candidate, dict) and all(
            block in candidate
            and len(getattr(candidate[block], "vocabulary_", {}))
            == matrices[block].shape[1]
            for block in FEATURE_BLOCKS
        )

    if not compatible(vectorizers):
        vectorizers, matrices = build_feature_matrices(engine.m)
        if not compatible(vectorizers, matrices) or any(
            matrices[block].shape[0] != engine.X[block].shape[0]
            for block in FEATURE_BLOCKS
        ):
            raise ValueError("The catalogue feature model could not be rebuilt consistently.")
        engine = MovieRecommender(
            engine.m,
            matrices,
            vectorizers,
            weights=engine.weights,
            year_scale=engine.tau,
            missing_penalty=engine.missing_penalty,
        )
        _atomic_pickle(vectorizers, vectorizer_path)

    return engine, vectorizers


def _feature_inputs(movie):
    return {
        "genres": movie["genres"].tolist(),
        "keywords": movie["keyword_text"].tolist(),
        "text": movie["text"].tolist(),
        "cast": movie["cast_tok"].tolist(),
        "director": movie["director_tok"].tolist(),
        "title": movie["title_tok"].tolist(),
    }


def _addition_quality(engine, movie):
    source = movie["source"]
    existing = engine.m.loc[engine.m["source"].eq(source), ["rating", "votes"]]
    ratings = pd.to_numeric(existing["rating"], errors="coerce").to_numpy(dtype=np.float64)
    votes = pd.to_numeric(existing["votes"], errors="coerce").to_numpy(dtype=np.float64)
    rating = float(movie["rating"]) if pd.notna(movie["rating"]) else np.nan
    vote_count = float(movie["votes"]) if pd.notna(movie["votes"]) else 0.0
    ratings = np.append(ratings, rating)
    votes = np.append(votes, vote_count)

    valid_votes = votes[np.isfinite(votes) & (votes > 0)]
    prior_weight = max(float(np.quantile(valid_votes, 0.60)), 300.0) if len(valid_votes) else 300.0
    mean_rating = float(np.nanmean(ratings)) if np.isfinite(ratings).any() else 0.0
    ratings = np.where(np.isfinite(ratings), ratings, mean_rating)
    votes = np.clip(np.nan_to_num(votes, nan=0.0), 0.0, None)
    denominator = votes + prior_weight
    weighted_rating = (
        (votes / denominator) * ratings
        + (prior_weight / denominator) * mean_rating
    )
    rating_percentile = pd.Series(weighted_rating).rank(pct=True).iloc[-1]
    vote_confidence = votes[-1] / denominator[-1]
    return 0.9 * rating_percentile + 0.1 * vote_confidence


def _serialize_feature_rows(feature_rows):
    return json.dumps({
        block: {
            "width": row.shape[1],
            "indices": row.indices.tolist(),
            "data": row.data.astype(np.float32).tolist(),
        }
        for block, row in feature_rows.items()
    }, separators=(",", ":"))


def _feature_row_from_json(payload, block, width):
    values = payload.get(block)
    if not isinstance(values, dict):
        raise ValueError(f"Persisted movie is missing its {block} feature row.")
    persisted_width = values.get("width")
    if persisted_width is not None and persisted_width != width:
        raise FeatureMatrixMismatchError(
            f"Persisted {block} feature rows do not match the catalog model."
        )
    indices = np.asarray(values.get("indices", []), dtype=np.int32)
    data = np.asarray(values.get("data", []), dtype=np.float32)
    if len(indices) != len(data) or np.any(indices < 0) or np.any(indices >= width):
        raise FeatureMatrixMismatchError(
            f"Persisted {block} feature rows do not match the catalog model."
        )
    return sparse.csr_matrix(
        (data, indices, np.asarray([0, len(indices)], dtype=np.int32)),
        shape=(1, width),
    )


def append_persisted_feature_rows(movies, matrices, db_path):
    """Reattach sparse rows stored transactionally with live catalog additions."""
    base_count = matrices["genres"].shape[0]
    if len(movies) < base_count:
        raise ValueError("The catalogue database has fewer rows than its feature artifacts.")
    if len(movies) == base_count:
        return matrices

    with sqlite3.connect(str(db_path)) as connection:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "movie_feature_rows" not in tables:
            raise ValueError("Catalog additions are missing their persisted feature rows.")
        stored_rows = connection.execute(
            "SELECT uid, vectors_json FROM movie_feature_rows ORDER BY uid"
        ).fetchall()

    expected_uids = list(range(base_count, len(movies)))
    if [row[0] for row in stored_rows] != expected_uids:
        raise ValueError("Persisted movie feature rows do not match the catalog database.")

    additions = {block: [] for block in matrices}
    for _, serialized in stored_rows:
        payload = json.loads(serialized)
        for block, matrix in matrices.items():
            additions[block].append(
                _feature_row_from_json(payload, block, matrix.shape[1])
            )
    return {
        block: sparse.vstack(
            [matrix, *additions[block]],
            format="csr",
            dtype=np.float32,
        )
        for block, matrix in matrices.items()
    }


def _prepare_addition(engine, tmdb_movie):
    row = row_from_tmdb(tmdb_movie)
    prepared = prepare_catalogue(
        pd.DataFrame([row], columns=model_loader.KEEP_COLUMNS)
    )
    prepared["uid"] = engine.N
    prepared["quality"] = _addition_quality(engine, prepared.iloc[0])
    new_movie = prepared
    addition = new_movie.reindex(columns=engine.m.columns)
    frames = [
        frame.dropna(axis=0, how="all").dropna(axis=1, how="all")
        for frame in (engine.m, addition)
        if not frame.empty
    ]
    expanded_movies = pd.concat(frames, ignore_index=True).reindex(
        columns=engine.m.columns
    )
    inputs = _feature_inputs(new_movie)
    engine, vectorizers = _movie_vectorizers(engine)
    feature_rows = {}
    for block in FEATURE_BLOCKS:
        vectorizer = vectorizers[block]
        if hasattr(vectorizer, "transform_for_media"):
            transformed = vectorizer.transform_for_media(
                inputs[block],
                new_movie.iloc[0]["media_type"],
            )
        else:
            transformed = vectorizer.transform(inputs[block])
        transformed = transformed.tocsr().astype(np.float32)
        if transformed.shape != (1, engine.X[block].shape[1]):
            raise ValueError(f"Saved {block} vectorizer does not match the catalog model.")
        feature_rows[block] = transformed

    expanded_matrices = {
        block: sparse.vstack(
            [matrix, feature_rows[block]],
            format="csr",
            dtype=np.float32,
        )
        for block, matrix in engine.X.items()
    }
    expanded_engine = MovieRecommender(
        expanded_movies,
        expanded_matrices,
        vectorizers,
        weights=engine.weights,
        year_scale=engine.tau,
        missing_penalty=engine.missing_penalty,
    )
    return engine, row, prepared.iloc[0], feature_rows, expanded_engine


def _movie_database_values(row, uid, prepared_movie):
    def clean(value):
        if value is None or pd.isna(value):
            return ""
        return str(value).strip()

    def nullable_int(value):
        return int(value) if value is not None and not pd.isna(value) else None

    return (
        uid,
        clean(row["movie_id"]),
        clean(row["source_primary"]),
        clean(row["tmdb_id"]),
        clean(row["imdb_id"]),
        clean(row["title"]),
        clean(row["original_title"]),
        clean(row.get("media_type")) or "movie",
        nullable_int(row["year"]),
        clean(row["release_date"]),
        float(row["runtime"]) if row["runtime"] is not None and not pd.isna(row["runtime"]) else None,
        clean(row["genres"]),
        clean(row["genres_recommender"]),
        clean(row["keywords"]),
        clean(row["overview"]),
        clean(row["tagline"]),
        clean(row["director"]),
        clean(row["directors"]),
        clean(row["cast_top10"]),
        clean(row["languages_available"]),
        clean(row["primary_language"]),
        float(row["rating"]) if row["rating"] is not None and not pd.isna(row["rating"]) else None,
        float(row["votes"]) if row["votes"] is not None and not pd.isna(row["votes"]) else 0.0,
        clean(row.get("poster_path")),
        1,
        1,
        float(prepared_movie["quality"]),
        nullable_int(row.get("number_of_seasons")),
        nullable_int(row.get("number_of_episodes")),
    )


def _atomic_write_added_csv(row, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        existing = pd.read_csv(
            path,
            low_memory=False,
            usecols=lambda column: column in model_loader.KEEP_COLUMNS,
        )
        existing = existing.reindex(columns=model_loader.KEEP_COLUMNS)
    else:
        existing = pd.DataFrame(columns=model_loader.KEEP_COLUMNS)
    addition = pd.DataFrame([row], columns=model_loader.KEEP_COLUMNS)
    frames = [
        frame.dropna(axis=0, how="all").dropna(axis=1, how="all")
        for frame in (existing, addition)
        if not frame.empty
    ]
    updated = pd.concat(frames, ignore_index=True).reindex(
        columns=model_loader.KEEP_COLUMNS
    )
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            updated.to_csv(handle, index=False)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()


def _existing_movie(engine, tmdb_id, title, media_type, year=None):
    tmdb_matches = (
        (engine.m["tmdb_id"].map(model_loader._normalise_tmdb_id) == str(tmdb_id))
        & (engine.m["media_type"] == media_type)
    )
    if year is not None and not pd.isna(year):
        title_key = _normalized_title(title)
        title_year_matches = (
            (engine.m["title"].map(_normalized_title) == title_key)
            & (pd.to_numeric(engine.m["year"], errors="coerce") == int(year))
            & (engine.m["media_type"] == media_type)
        )
        matches = engine.m.loc[tmdb_matches | title_year_matches]
    else:
        matches = engine.m.loc[tmdb_matches]
    if matches.empty:
        return None
    return str(matches.iloc[0]["movie_id"])


def add_movie_to_catalogue(engine, tmdb_movie, db_path, added_path=None):
    with _CATALOGUE_LOCK:
        return _add_movie_to_catalogue_locked(
            engine,
            tmdb_movie,
            db_path,
            added_path,
        )


def _add_movie_to_catalogue_locked(engine, tmdb_movie, db_path, added_path):
    """Persist one TMDB movie and its transformed feature rows, then update the engine."""
    tmdb_id = str(tmdb_movie["tmdb_id"])
    media_type = tmdb_movie.get("media_type", "movie")
    year = tmdb_movie.get("year")
    existing_id = _existing_movie(engine, tmdb_id, tmdb_movie["title"], media_type, year=year)
    if existing_id:
        return engine, "exists", existing_id
    if db_path is None:
        raise OSError("The local movie database is not configured for catalog updates.")

    engine, row, prepared_movie, feature_rows, expanded_engine = _prepare_addition(
        engine,
        tmdb_movie,
    )
    db_path = Path(db_path)
    added_path = Path(added_path or model_loader.DEFAULT_ADDED_PATH)
    csv_original = added_path.read_bytes() if added_path.is_file() else None
    connection = sqlite3.connect(str(db_path), timeout=10)
    try:
        connection.execute("BEGIN IMMEDIATE")
        duplicate = connection.execute(
            """
            SELECT movie_id FROM movies
            WHERE (is_permanent = 1 OR is_permanent IS NULL)
              AND tmdb_id = ? AND media_type = ?
            LIMIT 1
            """,
            (tmdb_id, media_type),
        ).fetchone()
        if duplicate is None and year is not None and not pd.isna(year):
            title_key = _normalized_title(tmdb_movie["title"])
            duplicate = next(
                (
                    (movie_id,)
                    for movie_id, existing_title in connection.execute(
                        """
                        SELECT movie_id, title FROM movies
                        WHERE (is_permanent = 1 OR is_permanent IS NULL)
                          AND year = ? AND media_type = ?
                        """,
                        (int(year), media_type),
                    )
                    if _normalized_title(existing_title) == title_key
                ),
                None,
            )
        if duplicate:
            connection.rollback()
            return engine, "exists", str(duplicate[0])

        uid = connection.execute(
            "SELECT COALESCE(MAX(uid), -1) + 1 FROM movies WHERE is_permanent = 1 OR is_permanent IS NULL"
        ).fetchone()[0]
        if uid != engine.N:
            raise ValueError("The database and in-memory catalog are out of sync.")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS movie_feature_rows (
                uid INTEGER PRIMARY KEY,
                vectors_json TEXT NOT NULL
            )
        """)
        values = _movie_database_values(row, uid, prepared_movie)
        # If a temporary discovery row is already using this permanent uid, move it to the end
        occupant = connection.execute(
            "SELECT is_permanent FROM movies WHERE uid = ?",
            (uid,),
        ).fetchone()
        if occupant is not None and occupant[0] == 0:
            next_free_uid = connection.execute(
                "SELECT COALESCE(MAX(uid), -1) + 1 FROM movies"
            ).fetchone()[0]
            connection.execute(
                "UPDATE movies SET uid = ? WHERE uid = ?",
                (next_free_uid, uid),
            )
        connection.execute("""
            INSERT INTO movies (
                uid, movie_id, source_primary, tmdb_id, imdb_id, title, original_title,
                media_type, year, release_date, runtime, genres, genres_recommender,
                keywords, overview, tagline, director, directors, cast_top10,
                languages_available, primary_language, rating, votes, poster_path,
                query_ok, eligible, quality, number_of_seasons, number_of_episodes,
                is_permanent
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)
        """, values)
        connection.execute(
            "INSERT INTO movie_feature_rows (uid, vectors_json) VALUES (?, ?)",
            (uid, _serialize_feature_rows(feature_rows)),
        )
        connection.execute(
            "INSERT INTO movies_fts(rowid, title, original_title, director, cast_top10) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                uid,
                row["title"] or "",
                row["original_title"] or "",
                row["director"] or "",
                row["cast_top10"] or "",
            ),
        )
        _atomic_write_added_csv(row, added_path)
        connection.commit()
    except Exception:
        connection.rollback()
        if csv_original is None:
            if added_path.is_file():
                added_path.unlink()
        else:
            temporary = added_path.with_suffix(added_path.suffix + ".rollback")
            temporary.write_bytes(csv_original)
            os.replace(temporary, added_path)
        raise
    finally:
        connection.close()

    movie_id = str(row["movie_id"])
    del engine, row, prepared_movie, feature_rows
    gc.collect()
    return expanded_engine, "added", movie_id


def recommendations_for_new_movie(engine, movie_id):
    movie_index = engine.id_to_index.get(movie_id)
    if movie_index is None:
        return []
    indices, _ = engine.rank(
        engine.query_sims(movie_index),
        qi=movie_index,
        n=5,
        weights=engine.weights,
        lang_bonus=0,
        quality_weight=0.1,
        diversify=False,
    )
    recommendations = []
    for index in indices:
        movie = engine.m.iloc[index]
        recommendations.append({
            "movie_id": str(movie["movie_id"]),
            "title": str(movie["title"]),
            "year": int(movie["year"]) if pd.notna(movie["year"]) else None,
            "media_type": str(movie["media_type"]),
        })
    return recommendations
