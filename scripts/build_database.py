import os
import pickle
import sqlite3
import tempfile
import numpy as np
import pandas as pd
from scipy import sparse
from backend.model_loader import KEEP_COLUMNS, _normalise_tmdb_id
from backend.recommender import prepare_catalogue, build_feature_matrices

ENRICHED_PATH = "movie_project/data/final/movies_enriched_2026.csv.gz"
ADDED_PATH = "movie_project/data/user_added/movies_added.csv"
TV_SERIES_PATH = "movie_project/data/raw/tv_series_1995_2026.csv"
DB_PATH = "movie_project/data/final/picks4u.db"
ARTIFACTS_DIR = "movie_project/data/final/artifacts"

TMDB_LANGUAGE_NAMES = {
    "ar": "Arabic", "bn": "Bengali", "cn": "Chinese", "cs": "Czech",
    "da": "Danish", "de": "German", "el": "Greek", "en": "English",
    "es": "Spanish", "fa": "Persian", "fi": "Finnish", "fr": "French",
    "he": "Hebrew", "hi": "Hindi", "hr": "Croatian", "hu": "Hungarian",
    "id": "Indonesian", "it": "Italian", "ja": "Japanese", "kn": "Kannada",
    "ko": "Korean", "ml": "Malayalam", "mr": "Marathi", "ms": "Malay",
    "nl": "Dutch", "no": "Norwegian", "pa": "Punjabi", "pl": "Polish",
    "pt": "Portuguese", "ro": "Romanian", "ru": "Russian", "sr": "Serbian",
    "sv": "Swedish", "ta": "Tamil", "te": "Telugu", "th": "Thai",
    "tr": "Turkish", "uk": "Ukrainian", "ur": "Urdu", "vi": "Vietnamese",
}


def load_merged_dataframe() -> pd.DataFrame:
    base_df = pd.read_csv(ENRICHED_PATH, usecols=lambda c: c in KEEP_COLUMNS, low_memory=False)
    for col in KEEP_COLUMNS:
        if col not in base_df.columns:
            base_df[col] = ""

    if os.path.exists(ADDED_PATH):
        added_df = pd.read_csv(ADDED_PATH, usecols=lambda c: c in KEEP_COLUMNS, low_memory=False)
        for col in KEEP_COLUMNS:
            if col not in added_df.columns:
                added_df[col] = ""

        seen_movie_ids = set(base_df["movie_id"].dropna().astype(str).str.strip())
        seen_tmdb_ids = set(base_df["tmdb_id"].apply(_normalise_tmdb_id).dropna())
        seen_imdb_ids = set(base_df["imdb_id"].dropna().astype(str).str.strip()) - {"", "nan", "None"}

        keep_rows = []
        for _, row in added_df.iterrows():
            mid = str(row.get("movie_id", "")).strip()
            tid = _normalise_tmdb_id(row.get("tmdb_id"))
            iid = str(row.get("imdb_id", "")).strip()
            if not mid or mid in seen_movie_ids:
                continue
            if tid and tid in seen_tmdb_ids:
                continue
            if iid and iid not in {"nan", "None"} and iid in seen_imdb_ids:
                continue
            seen_movie_ids.add(mid)
            if tid:
                seen_tmdb_ids.add(tid)
            if iid:
                seen_imdb_ids.add(iid)
            keep_rows.append(row)

        if keep_rows:
            base_df = pd.concat([base_df, pd.DataFrame(keep_rows)], ignore_index=True)
            print(f"Merged {len(keep_rows)} new movies from movies_added.csv (Total: {len(base_df)})")

    if os.path.exists(TV_SERIES_PATH):
        tv_df = pd.read_csv(TV_SERIES_PATH, low_memory=False, dtype={"tmdb_id": str})
        tv_df = tv_df.loc[tv_df["media_type"].fillna("").str.casefold().eq("tv")].copy()
        tv_df["tmdb_id"] = tv_df["tmdb_id"].map(_normalise_tmdb_id)
        tv_df = tv_df.dropna(subset=["tmdb_id"])
        tv_df["movie_id"] = "tv:" + tv_df["tmdb_id"]
        tv_df["media_type"] = "tv"
        tv_df["source_primary"] = "tmdb_tv"
        tv_df["imdb_id"] = ""
        tv_df["release_date"] = tv_df["first_air_date"]
        tv_df["runtime"] = np.nan
        tv_df["genres"] = tv_df["genres"].fillna("").map(
            lambda value: "|".join(part.strip() for part in str(value).split(",") if part.strip())
        )
        tv_df["genres_recommender"] = tv_df["genres"]
        tv_df["keywords"] = tv_df["keywords"].fillna("").map(
            lambda value: "|".join(part.strip() for part in str(value).split(",") if part.strip())
        )
        tv_df["directors"] = tv_df["director"].fillna("")
        tv_df["directors_recommender"] = tv_df["directors"]
        tv_df["cast_top10"] = tv_df["cast"].fillna("").map(
            lambda value: "|".join(
                part.strip()
                for part in str(value).split(",")[:10]
                if part.strip()
            )
        )
        tv_df["cast_recommender"] = tv_df["cast_top10"]
        tv_df["original_language"] = tv_df["original_language"].fillna("").str.casefold()
        tv_df["primary_language"] = tv_df["original_language"].map(
            lambda code: TMDB_LANGUAGE_NAMES.get(code, code.upper() if code else "")
        )
        tv_df["languages_available"] = tv_df["primary_language"]
        tv_df["rating"] = pd.to_numeric(tv_df["vote_average"], errors="coerce")
        tv_df["votes"] = pd.to_numeric(tv_df["vote_count"], errors="coerce").fillna(0)
        tv_df["year"] = pd.to_numeric(tv_df["year"], errors="coerce")
        tv_df["number_of_seasons"] = pd.to_numeric(
            tv_df["number_of_seasons"], errors="coerce"
        )
        tv_df["number_of_episodes"] = pd.to_numeric(
            tv_df["number_of_episodes"], errors="coerce"
        )
        tv_df["tagline"] = ""
        tv_df["recsys_query_ok"] = True
        tv_df["recsys_candidate_default"] = True

        seen_ids = set(base_df["movie_id"].dropna().astype(str).str.strip())
        tv_df = tv_df.loc[~tv_df["movie_id"].isin(seen_ids)]
        if not tv_df.empty:
            base_df = pd.concat([base_df, tv_df], ignore_index=True, sort=False)
            print(f"Merged {len(tv_df)} web series (Total: {len(base_df)})")

    return base_df


def build_sqlite(df: pd.DataFrame):
    preserved_rows = {}
    if os.path.exists(DB_PATH):
        existing = sqlite3.connect(DB_PATH)
        try:
            existing_tables = {
                row[0] for row in existing.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if "movie_soundtracks" in existing_tables:
                preserved_rows["movie_soundtracks"] = existing.execute(
                    "SELECT movie_id, payload_json, fetched_at FROM movie_soundtracks"
                ).fetchall()
            if "suggestions" in existing_tables:
                preserved_rows["suggestions"] = existing.execute(
                    "SELECT id, created_at, title, year, tmdb_id, payload_json FROM suggestions"
                ).fetchall()
        finally:
            existing.close()

    descriptor, temporary_path = tempfile.mkstemp(
        prefix="picks4u-", suffix=".db", dir=os.path.dirname(DB_PATH)
    )
    os.close(descriptor)
    conn = sqlite3.connect(temporary_path)
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode = DELETE;")
    cur.execute("PRAGMA synchronous = NORMAL;")

    cur.execute("""
    CREATE TABLE movies (
        uid INTEGER PRIMARY KEY,
        movie_id TEXT UNIQUE NOT NULL,
        source_primary TEXT,
        tmdb_id TEXT,
        imdb_id TEXT,
        title TEXT NOT NULL,
        original_title TEXT,
        media_type TEXT NOT NULL DEFAULT 'movie',
        year INTEGER,
        release_date TEXT,
        runtime REAL,
        genres TEXT,
        genres_recommender TEXT,
        keywords TEXT,
        overview TEXT,
        tagline TEXT,
        director TEXT,
        directors TEXT,
        cast_top10 TEXT,
        languages_available TEXT,
        primary_language TEXT,
        rating REAL,
        votes REAL,
        poster_path TEXT,
        backdrop_path TEXT,
        query_ok INTEGER,
        eligible INTEGER,
        is_permanent INTEGER NOT NULL DEFAULT 1,
        expires_at TEXT,
        last_updated TEXT,
        quality REAL,
        number_of_seasons INTEGER,
        number_of_episodes INTEGER
    );
    """)

    cur.execute("""
    CREATE VIRTUAL TABLE movies_fts USING fts5(
        title,
        original_title,
        director,
        cast_top10,
        content='movies',
        content_rowid='uid'
    );
    """)

    cur.execute("""
    CREATE TABLE suggestions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        title TEXT NOT NULL,
        year INTEGER,
        tmdb_id TEXT,
        payload_json TEXT NOT NULL
    );
    """)

    def clean_str(val):
        if isinstance(val, (list, tuple)):
            return "|".join(str(x).strip() for x in val if str(x).strip())
        if val is None or (isinstance(val, float) and np.isnan(val)):
            return ""
        s = str(val).strip()
        return "" if s.lower() == "nan" else s

    def nullable_int(value):
        return int(value) if pd.notna(value) else None

    rows_to_insert = []
    for _, r in df.iterrows():
        tid = _normalise_tmdb_id(r.get("tmdb_id")) or ""
        rows_to_insert.append((
            int(r["uid"]),
            clean_str(r["movie_id"]),
            clean_str(r["source_primary"]),
            tid,
            clean_str(r["imdb_id"]),
            clean_str(r["title"]),
            clean_str(r["original_title"]),
            clean_str(r.get("media_type")) or "movie",
            nullable_int(r["year"]),
            clean_str(r["release_date"]),
            float(r["runtime"]) if pd.notna(r["runtime"]) else None,
            clean_str(r["genres"]),
            clean_str(r["genres_recommender"]),
            clean_str(r["keywords"]),
            clean_str(r["overview"]),
            clean_str(r["tagline"]),
            clean_str(r["director"]),
            clean_str(r["directors"]),
            clean_str(r["cast_top10"]),
            clean_str(r["languages_available"]),
            clean_str(r["primary_language"]),
            float(r["rating"]) if pd.notna(r["rating"]) else None,
            float(r["votes"]) if pd.notna(r["votes"]) else 0.0,
            clean_str(r["poster_path"]),
            1 if r["query_ok"] else 0,
            1 if r["eligible"] else 0,
            float(r["quality"]),
            nullable_int(r.get("number_of_seasons")),
            nullable_int(r.get("number_of_episodes")),
        ))

    cur.executemany("""
    INSERT INTO movies (
        uid, movie_id, source_primary, tmdb_id, imdb_id, title, original_title,
        media_type, year, release_date, runtime, genres, genres_recommender,
        keywords, overview, tagline, director, directors, cast_top10,
        languages_available, primary_language, rating, votes, poster_path,
        query_ok, eligible, quality, number_of_seasons, number_of_episodes
    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?);
    """, rows_to_insert)

    cur.execute("INSERT INTO movies_fts(movies_fts) VALUES ('rebuild');")
    cur.execute("CREATE INDEX idx_movies_movie_id ON movies(movie_id);")
    cur.execute("CREATE INDEX idx_movies_eligible ON movies(eligible);")
    cur.execute("CREATE INDEX idx_movies_lang ON movies(primary_language);")
    cur.execute("CREATE INDEX idx_movies_votes ON movies(votes DESC);")
    cur.execute("CREATE INDEX idx_movies_media_type ON movies(media_type);")

    cur.execute("""
        CREATE TABLE movie_soundtracks (
            movie_id TEXT PRIMARY KEY,
            payload_json TEXT NOT NULL,
            fetched_at TEXT NOT NULL
        )
    """)
    if preserved_rows.get("movie_soundtracks"):
        cur.executemany(
            "INSERT INTO movie_soundtracks VALUES (?,?,?)",
            preserved_rows["movie_soundtracks"],
        )
    if preserved_rows.get("suggestions"):
        cur.executemany(
            "INSERT INTO suggestions (id, created_at, title, year, tmdb_id, payload_json) "
            "VALUES (?,?,?,?,?,?)",
            preserved_rows["suggestions"],
        )

    conn.commit()
    conn.close()
    os.replace(temporary_path, DB_PATH)
    size_mb = os.path.getsize(DB_PATH) / (1024 * 1024)
    print(f"Built SQLite database at {DB_PATH} ({size_mb:.2f} MB)")


def save_artifacts(df: pd.DataFrame, matrices: dict, vectorizers: dict):
    os.makedirs(ARTIFACTS_DIR, exist_ok=True)
    for block_name, mat in matrices.items():
        sparse.save_npz(os.path.join(ARTIFACTS_DIR, f"X_{block_name}.npz"), mat)

    vectorizer_path = os.path.join(ARTIFACTS_DIR, "feature_vectorizers.pkl")
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=".feature-vectorizers-", suffix=".tmp", dir=ARTIFACTS_DIR
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            pickle.dump(vectorizers, handle, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(temporary_path, vectorizer_path)
    finally:
        if os.path.exists(temporary_path):
            os.unlink(temporary_path)

    np.savez_compressed(
        os.path.join(ARTIFACTS_DIR, "ranking_arrays.npz"),
        keys=df["movie_id"].astype(str).to_numpy(),
        year=df["year"].fillna(np.nan).to_numpy(dtype=np.float32),
        quality=df["quality"].to_numpy(dtype=np.float32),
        eligible=df["eligible"].to_numpy(dtype=bool),
        query_ok=df["query_ok"].to_numpy(dtype=bool),
        media_type=df["media_type"].astype(str).to_numpy(),
        number_of_seasons=pd.to_numeric(
            df["number_of_seasons"], errors="coerce"
        ).to_numpy(dtype=np.float32),
    )
    print(f"Saved precomputed sparse matrices and arrays to {ARTIFACTS_DIR}")


def main():
    raw_df = load_merged_dataframe()
    prepared_df = prepare_catalogue(raw_df)
    vectorizers, matrices = build_feature_matrices(prepared_df)
    build_sqlite(prepared_df)
    save_artifacts(prepared_df, matrices, vectorizers)


if __name__ == "__main__":
    main()
