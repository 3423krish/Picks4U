import os
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from dotenv import load_dotenv
from scipy import sparse
from supabase import create_client

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from backend.recommender import MovieRecommender, parse_bool, prepare_catalogue

load_dotenv(PROJECT_ROOT / ".env", override=True)

DB_PATH = PROJECT_ROOT / "movie_project" / "data" / "final" / "picks4u.db"
ARTIFACTS = PROJECT_ROOT / "movie_project" / "data" / "final" / "artifacts"
SUPABASE_URL = os.environ["CATALOG_SUPABASE_URL"]
SUPABASE_KEY = os.environ["CATALOG_SUPABASE_SERVICE_KEY"]

TOP_K = 20
UPLOAD_BATCH = 1000
FEATURE_BLOCKS = ("genres", "keywords", "text", "cast", "director", "title")

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)


def load_recommender():
    with sqlite3.connect(DB_PATH) as connection:
        catalog = pd.read_sql_query(
            """
            SELECT * FROM movies
            WHERE is_permanent = 1 OR is_permanent IS NULL
            ORDER BY uid ASC
            """,
            connection,
        )

    if catalog.empty:
        raise ValueError(f"No permanent movies found in {DB_PATH}.")
    required_columns = {"query_ok", "eligible", "quality", "directors", "cast_top10"}
    missing_columns = required_columns.difference(catalog.columns)
    if missing_columns:
        raise ValueError(
            f"SQLite movie table is missing recommender columns: {sorted(missing_columns)}"
        )

    catalog["directors_recommender"] = catalog["directors"]
    catalog["cast_recommender"] = catalog["cast_top10"]
    catalog["recsys_query_ok"] = catalog["query_ok"].apply(parse_bool)
    catalog["recsys_candidate_default"] = catalog["eligible"].apply(parse_bool)
    movies = prepare_catalogue(catalog)
    movies["quality"] = (
        pd.to_numeric(catalog["quality"], errors="coerce")
        .fillna(0.0)
        .to_numpy()
    )

    matrices = {}
    for block in FEATURE_BLOCKS:
        matrix_path = ARTIFACTS / f"X_{block}.npz"
        if not matrix_path.is_file():
            raise FileNotFoundError(f"Required recommender matrix not found: {matrix_path}")
        matrix = sparse.load_npz(matrix_path).tocsr().astype(np.float32)
        if matrix.shape[0] != len(movies):
            if len(movies) > matrix.shape[0] and not matrices:
                print(
                    f"Skipping {len(movies) - matrix.shape[0]} unindexed tail rows "
                    f"({matrix_path.name} has {matrix.shape[0]}, catalog has {len(movies)})."
                )
                movies = movies.iloc[: matrix.shape[0]].reset_index(drop=True)
            else:
                raise ValueError(
                    f"{matrix_path.name} has {matrix.shape[0]} rows; "
                    f"the permanent catalog has {len(movies)}."
                )
        matrices[block] = matrix

    return MovieRecommender(movies, matrices, {})


def upload_rows(rows):
    if rows:
        supabase.table("movie_recommendations").upsert(
            rows,
            on_conflict="movie_id,recommended_movie_id",
        ).execute()


def replace_seed_batch(movie_ids, rows):
    if movie_ids:
        supabase.table("movie_recommendations").delete().in_(
            "movie_id", movie_ids
        ).execute()
    upload_rows(rows)


def main():
    recommender = load_recommender()
    movie_ids = recommender.m["movie_id"].astype(str).tolist()
    print(f"\nPrecomputing top {TOP_K} recommendations for {len(movie_ids)} movies...")

    buffer = []
    seed_batch = []
    seed_batch_size = max(1, UPLOAD_BATCH // TOP_K)
    for index, movie_id in enumerate(movie_ids, start=1):
        recommendations = recommender.recommend_by_movie_id(
            movie_id,
            n=TOP_K,
            verbose=False,
        )
        seed_batch.append(movie_id)
        for rank_order, (_, recommendation) in enumerate(
            recommendations.iterrows(),
            start=1,
        ):
            buffer.append({
                "movie_id": movie_id,
                "recommended_movie_id": str(recommendation["Movie_ID"]),
                "score": float(recommendation["Score"]),
                "rank_order": rank_order,
            })

        if len(seed_batch) >= seed_batch_size:
            replace_seed_batch(seed_batch, buffer)
            seed_batch = []
            buffer = []

        if index % 2500 == 0 or index == len(movie_ids):
            print(f"  -> Processed {index}/{len(movie_ids)} movies")

    replace_seed_batch(seed_batch, buffer)
    print("\nDone! All recommendations uploaded to Supabase.")


if __name__ == "__main__":
    main()