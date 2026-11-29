import os
import time
import requests
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("TMDB_READ_ACCESS_TOKEN", "").strip()
if not TOKEN:
    raise RuntimeError("TMDB_READ_ACCESS_TOKEN is missing in .env")

HEADERS = {
    "Authorization": f"Bearer {TOKEN}",
    "accept": "application/json",
}
DISCOVER_URL = "https://api.themoviedb.org/3/discover/movie"

# Split 2025-2026 into date windows so no query hits TMDB's 500-page cap
DATE_RANGES = [
    ("2025-01-01", "2025-06-30"),
    ("2025-07-01", "2025-12-31"),
    ("2026-01-01", "2026-06-30"),
    ("2026-07-01", "2026-11-29"),
]


def discover_ids(start_date: str, end_date: str, origin_country: str | None = None, min_votes: int = 25, max_pages: int = 25) -> set[int]:
    collected = set()
    for page in range(1, max_pages + 1):
        params = {
            "include_adult": "false",
            "include_video": "false",
            "sort_by": "vote_count.desc",
            "primary_release_date.gte": start_date,
            "primary_release_date.lte": end_date,
            "vote_count.gte": min_votes,
            "page": page,
        }
        if origin_country:
            params["with_origin_country"] = origin_country

        resp = requests.get(DISCOVER_URL, headers=HEADERS, params=params, timeout=10)
        if resp.status_code == 429:
            time.sleep(2)
            continue
        resp.raise_for_status()
        data = resp.json()

        results = data.get("results", [])
        if not results:
            break

        for item in results:
            if item.get("id"):
                collected.add(int(item["id"]))

        if page >= data.get("total_pages", 1):
            break
        time.sleep(0.05)  # stay well under TMDB's 50 req/sec limit

    return collected


def main():
    all_tmdb_ids = set()

    for start, end in DATE_RANGES:
        # 1. Global popular/voted releases (min 30 votes)
        global_ids = discover_ids(start, end, origin_country=None, min_votes=30, max_pages=30)
        print(f"Global {start}..{end}: {len(global_ids)} movies")
        all_tmdb_ids.update(global_ids)

        # 2. Indian releases (lower vote threshold so regional films are included)
        indian_ids = discover_ids(start, end, origin_country="IN", min_votes=5, max_pages=30)
        print(f"India  {start}..{end}: {len(indian_ids)} movies")
        all_tmdb_ids.update(indian_ids)

    sorted_ids = sorted(all_tmdb_ids)
    out_file = "tmdb_2025_2026_ids.txt"
    with open(out_file, "w", encoding="utf-8") as f:
        for mid in sorted_ids:
            f.write(f"{mid}\n")

    print(f"\nSaved {len(sorted_ids)} unique TMDB IDs to {out_file}")


if __name__ == "__main__":
    main()