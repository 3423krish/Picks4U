import os
import sqlite3
from pathlib import Path

import numpy as np
from dotenv import load_dotenv
from scipy import sparse
from supabase import create_client

load_dotenv(override=True)

DB_PATH = Path("movie_project/data/final/picks4u.db")
ARTIFACTS = Path("movie_project/data/final/artifacts")
SUPABASE_URL = os.environ["CATALOG_SUPABASE_URL"]
SUPABASE_KEY = os.environ["CATALOG_SUPABASE_SERVICE_KEY"]

TOP_K = 20
ROW_BATCH = 250       # Movies computed per sparse matrix multiply (keeps RAM low)
UPLOAD_BATCH = 1000   # Rows sent per Supabase upsert

# Adjust these weights if your recommender.py uses different values
WEIGHTS = {
    "X_genres.npz": 0.25,
    "X_keywords.npz": 0.20,
    "X_cast.npz": 0.20,
    "X_director.npz": 0.15,
    "X_text.npz": 0.15,
    "X_title.npz": 0.05,
}

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)


def load_movie_ids():
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT uid, movie_id FROM movies ORDER BY uid"
        ).fetchall()
    return [r[1] for r in rows]


def build_combined_matrix():
    """Combines all weighted L2-normalized sparse matrices into one CSR matrix."""
    parts = []
    for fname, weight in WEIGHTS.items():
        path = ARTIFACTS / fname
        if not path.exists():
            print(f"Skipping missing {fname}")
            continue
        mat = sparse.load_npz(path).astype(np.float32)
        parts.append(mat * np.sqrt(weight, dtype=np.float32))
        print(f"Loaded {fname}: shape={mat.shape}")

    combined = sparse.hstack(parts, format="csr").astype(np.float32)
    # L2-normalize rows so dot product == exact cosine similarity
    norms = np.sqrt(combined.multiply(combined).sum(axis=1)).A1
    norms[norms == 0] = 1.0
    combined = sparse.diags(1.0 / norms) @ combined
    return combined.tocsr()


def main():
    movie_ids = load_movie_ids()
    X = build_combined_matrix()
    n_movies = min(len(movie_ids), X.shape[0])
    X = X[:n_movies]
    X_T = X.T.tocsr()

    print(f"\nPrecomputing top {TOP_K} recommendations for {n_movies} movies...")
    buffer = []

    for start in range(0, n_movies, ROW_BATCH):
        end = min(start + ROW_BATCH, n_movies)
        scores = (X[start:end] @ X_T).toarray()

        for offset in range(end - start):
            row_idx = start + offset
            row_scores = scores[offset]
            row_scores[row_idx] = -1.0  # Never recommend the movie itself

            # Fast partial top-K selection
            top_indices = np.argpartition(row_scores, -TOP_K)[-TOP_K:]
            top_indices = top_indices[np.argsort(row_scores[top_indices])[::-1]]

            src_id = movie_ids[row_idx]
            for rank, rec_idx in enumerate(top_indices, start=1):
                score = float(row_scores[rec_idx])
                if score <= 0:
                    continue
                buffer.append(
                    {
                        "movie_id": src_id,
                        "recommended_movie_id": movie_ids[rec_idx],
                        "score": round(score, 4),
                        "rank_order": rank,
                    }
                )

        # Upload in chunks to keep memory flat
        while len(buffer) >= UPLOAD_BATCH:
            batch = buffer[:UPLOAD_BATCH]
            buffer = buffer[UPLOAD_BATCH:]
            supabase.table("movie_recommendations").upsert(
                batch, on_conflict="movie_id,recommended_movie_id"
            ).execute()

        if end % 2500 == 0 or end == n_movies:
            print(f"  -> Processed {end}/{n_movies} movies")

    if buffer:
        supabase.table("movie_recommendations").upsert(
            buffer, on_conflict="movie_id,recommended_movie_id"
        ).execute()

    print("\nDone! All recommendations uploaded to Supabase.")


if __name__ == "__main__":
    main()