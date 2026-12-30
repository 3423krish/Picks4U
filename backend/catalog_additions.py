import os

from .catalog_db import get_movie_by_tmdb, supabase
from .movie_catalog import row_from_tmdb


def auto_catalog_add_enabled():
    return os.getenv("ENABLE_AUTO_CATALOG_ADD", "").strip().casefold() == "true"


def add_movie_to_catalogue(tmdb_movie):
    tmdb_id = str(tmdb_movie["tmdb_id"])
    media_type = tmdb_movie.get("media_type", "movie")
    existing = get_movie_by_tmdb(tmdb_id, media_type)
    if existing:
        return "exists", str(existing["movie_id"])

    record = row_from_tmdb(tmdb_movie)
    for flag in ("query_ok", "eligible"):
        if flag in record and isinstance(record[flag], bool):
            record[flag] = 1 if record[flag] else 0

    response = supabase.table("movies").insert(record).execute()
    saved = response.data[0] if response.data else record
    return "added", str(saved["movie_id"])