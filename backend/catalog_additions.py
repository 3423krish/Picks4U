import os

from .catalog_db import get_movie_by_tmdb, supabase
from .movie_catalog import row_from_tmdb


def auto_catalog_add_enabled():
    return os.getenv("ENABLE_AUTO_CATALOG_ADD", "").strip().casefold() == "true"

def _next_uid():
    res = (
        supabase.table("movies")
        .select("uid")
        .order("uid", desc=True)
        .limit(1)
        .execute()
    )
    return int(res.data[0]["uid"]) + 1 if res.data else 1


def add_movie_to_catalogue(tmdb_movie):
    tmdb_id = str(tmdb_movie["tmdb_id"])
    media_type = tmdb_movie.get("media_type", "movie")
    existing = get_movie_by_tmdb(tmdb_id, media_type)
    if existing:
        return "exists", str(existing["movie_id"])

    record = dict(row_from_tmdb(tmdb_movie))
    record.pop("fts", None)

    for key, value in list(record.items()):
        if isinstance(value, bool):
            record[key] = 1 if value else 0
        elif isinstance(value, str) and value.strip().lower() in ("true", "false"):
            record[key] = 1 if value.strip().lower() == "true" else 0

    for flag in ("query_ok", "eligible", "is_permanent"):
        if flag in record and record[flag] is not None:
            record[flag] = int(record[flag])

    if record.get("uid") is None:
        record["uid"] = _next_uid()

    response = supabase.table("movies").insert(record).execute()
    saved = response.data[0] if response.data else record
    return "added", str(saved["movie_id"])