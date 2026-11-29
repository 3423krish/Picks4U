import os
import sqlite3
import numpy as np
import pandas as pd
from scipy import sparse
from backend.model_loader import KEEP_COLUMNS, _normalise_tmdb_id
from backend.recommender import prepare_catalogue, build_feature_matrices

ENRICHED_PATH = "movie_project/data/final/movies_enriched_2026.csv.gz"
ADDED_PATH = "movie_project/data/user_added/movies_added.csv"
DB_PATH = "movie_project/data/final/picks4u.db"
ARTIFACTS_DIR = "movie_project/data/final/artifacts"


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
            merged = pd.concat([base_df, pd.DataFrame(keep_rows)], ignore_index=True)
            print(f"Merged {len(keep_rows)} new movies from movies_added.csv (Total: {len(merged)})")
            return merged

    return base_df


def build_sqlite(df: pd.DataFrame):
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute("PRAGMA journal_mode = WAL;")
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
        query_ok INTEGER,
        eligible INTEGER,
        quality REAL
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

    rows_to_insert = []
    for _, r in df.iterrows():
        tid = _normalise_tmdb_id(r.get("tmdb_id")) or ""
        year_val = int(r["year"]) if pd.notna(r["year"]) else None
        runtime_val = float(r["runtime"]) if pd.notna(r["runtime"]) else None
        rating_val = float(r["rating"]) if pd.notna(r["rating"]) else None
        votes_val = float(r["votes"]) if pd.notna(r["votes"]) else 0.0

        rows_to_insert.append((
            int(r["uid"]),
            clean_str(r["movie_id"]),
            clean_str(r["source_primary"]),
            tid,
            clean_str(r["imdb_id"]),
            clean_str(r["title"]),
            clean_str(r["original_title"]),
            year_val,
            clean_str(r["release_date"]),
            runtime_val,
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
            rating_val,
            votes_val,
            clean_str(r["poster_path"]),
            1 if r["query_ok"] else 0,
            1 if r["eligible"] else 0,
            float(r["quality"]),
        ))

    cur.executemany("""
    INSERT INTO movies VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?);
    """, rows_to_insert)

    cur.execute("""
    INSERT INTO movies_fts(rowid, title, original_title, director, cast_top10)
    SELECT uid, title, original_title, director, cast_top10 FROM movies;
    """)

    cur.execute("CREATE INDEX idx_movies_movie_id ON movies(movie_id);")
    cur.execute("CREATE INDEX idx_movies_eligible ON movies(eligible);")
    cur.execute("CREATE INDEX idx_movies_lang ON movies(primary_language);")
    cur.execute("CREATE INDEX idx_movies_votes ON movies(votes DESC);")

    conn.commit()
    conn.close()
    size_mb = os.path.getsize(DB_PATH) / (1024 * 1024)
    print(f"Built SQLite database at {DB_PATH} ({size_mb:.2f} MB)")


def save_artifacts(df: pd.DataFrame, matrices: dict):
    os.makedirs(ARTIFACTS_DIR, exist_ok=True)
    for block_name, mat in matrices.items():
        sparse.save_npz(os.path.join(ARTIFACTS_DIR, f"X_{block_name}.npz"), mat)

    np.savez_compressed(
        os.path.join(ARTIFACTS_DIR, "ranking_arrays.npz"),
        keys=df["movie_id"].astype(str).to_numpy(),
        year=df["year"].fillna(np.nan).to_numpy(dtype=np.float32),
        quality=df["quality"].to_numpy(dtype=np.float32),
        eligible=df["eligible"].to_numpy(dtype=bool),
        query_ok=df["query_ok"].to_numpy(dtype=bool),
    )
    print(f"Saved precomputed sparse matrices and arrays to {ARTIFACTS_DIR}")


def main():
    raw_df = load_merged_dataframe()
    prepared_df = prepare_catalogue(raw_df)
    _, matrices = build_feature_matrices(prepared_df)
    build_sqlite(prepared_df)
    save_artifacts(prepared_df, matrices)


if __name__ == "__main__":
    main()
