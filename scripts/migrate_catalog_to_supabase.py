import json
import os
import sqlite3
from pathlib import Path
from dotenv import load_dotenv
from supabase import create_client

load_dotenv(override=True)

DB_PATH = Path("movie_project/data/final/picks4u.db")
SUPABASE_URL = os.environ["CATALOG_SUPABASE_URL"]
SUPABASE_KEY = os.environ["CATALOG_SUPABASE_SERVICE_KEY"]
BATCH_SIZE = 500

supabase = create_client(SUPABASE_URL, SUPABASE_KEY)


def chunked(rows, size):
    for i in range(0, len(rows), size):
        yield rows[i : i + size]


def migrate_table(conn, table_name, conflict_col, json_cols=()):
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    rows = [dict(r) for r in cur.execute(f"SELECT * FROM {table_name}").fetchall()]
    total = len(rows)
    print(f"\n[{table_name}] Found {total} rows to migrate...")

    for idx, batch in enumerate(chunked(rows, BATCH_SIZE), start=1):
        cleaned = []
        for row in batch:
            for col in json_cols:
                if col in row and isinstance(row[col], str):
                    try:
                        row[col] = json.loads(row[col])
                    except json.JSONDecodeError:
                        row[col] = {}
            cleaned.append(row)

        supabase.table(table_name).upsert(cleaned, on_conflict=conflict_col).execute()
        done = min(idx * BATCH_SIZE, total)
        print(f"  -> Uploaded {done}/{total}")

    print(f"[{table_name}] Done!")


if __name__ == "__main__":
    if not DB_PATH.exists():
        raise FileNotFoundError(f"Database not found at {DB_PATH}")

    with sqlite3.connect(DB_PATH) as conn:
        migrate_table(conn, "movies", conflict_col="uid")
        migrate_table(conn, "suggestions", conflict_col="id", json_cols=("payload_json",))
        migrate_table(conn, "movie_soundtracks", conflict_col="movie_id", json_cols=("payload_json",))

    print("\nAll catalog tables migrated successfully!")