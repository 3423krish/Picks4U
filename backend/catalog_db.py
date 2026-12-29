import os
from pathlib import Path

from dotenv import load_dotenv
from supabase import create_client

PROJECT_ROOT = Path(__file__).resolve().parents[1]

if not os.getenv("RENDER"):
    load_dotenv(PROJECT_ROOT / ".env", override=True)

CATALOG_SUPABASE_URL = os.getenv("CATALOG_SUPABASE_URL", "").strip()
CATALOG_SUPABASE_SERVICE_KEY = os.getenv("CATALOG_SUPABASE_SERVICE_KEY", "").strip()

if not CATALOG_SUPABASE_URL or not CATALOG_SUPABASE_SERVICE_KEY:
    raise RuntimeError(
        "CATALOG_SUPABASE_URL and CATALOG_SUPABASE_SERVICE_KEY must be configured."
    )

supabase = create_client(CATALOG_SUPABASE_URL, CATALOG_SUPABASE_SERVICE_KEY)


def get_movie(movie_id):
    response = (
        supabase.table("movies")
        .select("*")
        .eq("movie_id", str(movie_id))
        .limit(1)
        .execute()
    )
    return response.data[0] if response.data else None


def get_movie_by_tmdb(tmdb_id, media_type=None):
    query = (
        supabase.table("movies")
        .select("*")
        .eq("tmdb_id", str(tmdb_id))
        .limit(1)
    )
    if media_type in {"movie", "tv"}:
        query = query.eq("media_type", media_type)
    response = query.execute()
    return response.data[0] if response.data else None
