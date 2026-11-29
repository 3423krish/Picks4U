import os
import time
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dotenv import load_dotenv
from backend.model_loader import _normalise_tmdb_id

load_dotenv()

TOKEN = os.getenv("TMDB_READ_ACCESS_TOKEN", "").strip()
if not TOKEN:
    raise RuntimeError("TMDB_READ_ACCESS_TOKEN is missing in .env")

HEADERS = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/json"}
DISCOVER_URL = "https://api.themoviedb.org/3/discover/movie"

session = requests.Session()
retries = Retry(total=4, backoff_factor=0.5, status_forcelist=[429, 500, 502, 503, 504])
adapter = HTTPAdapter(max_retries=retries, pool_connections=20, pool_maxsize=20)
session.mount("https://", adapter)


def load_existing_tmdb_ids() -> set[int]:
    existing = set()
    for path in [
        "movie_project/data/final/movies_enriched_2026.csv.gz",
        "movie_project/data/user_added/movies_added.csv",
    ]:
        if os.path.exists(path):
            df = pd.read_csv(path, usecols=["tmdb_id"], low_memory=False)
            for val in df["tmdb_id"].dropna():
                norm = _normalise_tmdb_id(val)
                if norm and norm.isdigit():
                    existing.add(int(norm))
    return existing


def discover_year(year: int, origin_country: str | None, min_votes: int, max_pages: int) -> set[int]:
    collected = set()
    for page in range(1, max_pages + 1):
        params = {
            "include_adult": "false",
            "include_video": "false",
            "sort_by": "vote_count.desc",
            "primary_release_year": year,
            "vote_count.gte": min_votes,
            "page": page,
        }
        if origin_country:
            params["with_origin_country"] = origin_country

        for attempt in range(4):
            try:
                resp = session.get(DISCOVER_URL, headers=HEADERS, params=params, timeout=12)
                resp.raise_for_status()
                data = resp.json()
                break
            except requests.exceptions.RequestException:
                if attempt == 3:
                    raise
                time.sleep(2 + attempt * 2)

        results = data.get("results", [])
        if not results:
            break

        for item in results:
            if item.get("id"):
                collected.add(int(item["id"]))

        if page >= data.get("total_pages", 1):
            break
        time.sleep(0.08)

    return collected


def main():
    existing_ids = load_existing_tmdb_ids()
    print(f"Loaded {len(existing_ids)} existing TMDB IDs to skip.")

    new_ids = set()
    for year in range(1990, 2025):
        # Top 200 global movies per year (min 200 votes -> high quality, well-known films)
        g_ids = discover_year(year, origin_country=None, min_votes=200, max_pages=10)
        # Top 100 Indian movies per year (min 15 votes)
        in_ids = discover_year(year, origin_country="IN", min_votes=15, max_pages=5)

        year_missing = (g_ids | in_ids) - existing_ids
        new_ids.update(year_missing)
        print(f"Year {year}: found {len(g_ids | in_ids)} | new missing: {len(year_missing)} (total new: {len(new_ids)})")

    sorted_ids = sorted(new_ids)
    out_file = "tmdb_1990_2024_missing_ids.txt"
    with open(out_file, "w", encoding="utf-8") as f:
        for mid in sorted_ids:
            f.write(f"{mid}\n")

    print(f"\nSaved {len(sorted_ids)} missing 1990-2024 TMDB IDs to {out_file}")


if __name__ == "__main__":
    main()
