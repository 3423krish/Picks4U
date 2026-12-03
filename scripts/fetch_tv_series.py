import csv
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import requests
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("TMDB_API_KEY")
if not API_KEY:
    raise RuntimeError("Missing TMDB_API_KEY in .env")

BASE_URL = "https://api.themoviedb.org/3"
OUT_DIR = Path("movie_project/data/raw")
OUT_DIR.mkdir(parents=True, exist_ok=True)
JSONL_PATH = OUT_DIR / "tv_series_1995_2026.jsonl"
CSV_PATH = OUT_DIR / "tv_series_1995_2026.csv"

SESSION = requests.Session()
SESSION.params = {"api_key": API_KEY}


def fetch_json(endpoint: str, params: dict | None = None, retries: int = 3) -> dict:
    for attempt in range(retries):
        resp = SESSION.get(f"{BASE_URL}{endpoint}", params=params or {}, timeout=15)
        if resp.status_code == 429:
            retry_after = int(resp.headers.get("Retry-After", 2))
            time.sleep(retry_after)
            continue
        if resp.ok:
            return resp.json()
        time.sleep(0.5 * (attempt + 1))
    return {}


def discover_series_ids(start_year: int = 1995, end_year: int = 2026, pages_per_year: int = 6) -> list[int]:
    """Collect unique TMDB TV IDs across 1995–2026 (global + Hindi web series)."""
    seen_ids: set[int] = set()
    ordered_ids: list[int] = []

    for year in range(start_year, end_year + 1):
        # 1. Top global series for that year (minimum 15 votes to filter out empty stubs)
        for page in range(1, pages_per_year + 1):
            data = fetch_json(
                "/discover/tv",
                {
                    "first_air_date.gte": f"{year}-01-01",
                    "first_air_date.lte": f"{year}-12-31",
                    "sort_by": "popularity.desc",
                    "vote_count.gte": 15,
                    "include_adult": "false",
                    "page": page,
                },
            )
            results = data.get("results", [])
            if not results:
                break
            for item in results:
                tv_id = item.get("id")
                if tv_id and tv_id not in seen_ids:
                    seen_ids.add(tv_id)
                    ordered_ids.append(tv_id)

        # 2. Extra pass for Hindi / Indian web series (especially strong from 2015–2026)
        if year >= 2012:
            for page in range(1, 3):
                data = fetch_json(
                    "/discover/tv",
                    {
                        "first_air_date.gte": f"{year}-01-01",
                        "first_air_date.lte": f"{year}-12-31",
                        "with_original_language": "hi",
                        "sort_by": "popularity.desc",
                        "include_adult": "false",
                        "page": page,
                    },
                )
                results = data.get("results", [])
                if not results:
                    break
                for item in results:
                    tv_id = item.get("id")
                    if tv_id and tv_id not in seen_ids:
                        seen_ids.add(tv_id)
                        ordered_ids.append(tv_id)

        print(f"Year {year}: collected {len(ordered_ids)} unique TV series IDs so far")

    return ordered_ids


def fetch_series_details(tv_id: int) -> dict | None:
    """Fetch full TV details, cast, creators, and keywords in one API call."""
    data = fetch_json(
        f"/tv/{tv_id}",
        {"append_to_response": "credits,keywords", "language": "en-US"},
    )
    if not data or not data.get("name"):
        return None

    creators = [c["name"] for c in data.get("created_by", []) if c.get("name")]
    cast_list = [
        c["name"]
        for c in data.get("credits", {}).get("cast", [])[:12]
        if c.get("name")
    ]
    genres = [g["name"] for g in data.get("genres", []) if g.get("name")]
    keywords = [
        k["name"]
        for k in data.get("keywords", {}).get("results", [])
        if k.get("name")
    ]
    first_air = data.get("first_air_date") or ""
    year = int(first_air[:4]) if len(first_air) >= 4 and first_air[:4].isdigit() else None

    return {
        "tmdb_id": tv_id,
        "media_type": "tv",
        "title": data.get("name", "").strip(),
        "original_title": (data.get("original_name") or data.get("name") or "").strip(),
        "year": year,
        "first_air_date": first_air,
        "number_of_seasons": data.get("number_of_seasons"),
        "number_of_episodes": data.get("number_of_episodes"),
        "status": data.get("status", ""),
        "original_language": data.get("original_language", ""),
        "genres": ", ".join(genres),
        "keywords": ", ".join(keywords),
        "director": ", ".join(creators),  # Showrunners/creators map to director column
        "cast": ", ".join(cast_list),
        "overview": (data.get("overview") or "").strip(),
        "popularity": data.get("popularity", 0.0),
        "vote_average": data.get("vote_average", 0.0),
        "vote_count": data.get("vote_count", 0),
        "poster_path": data.get("poster_path") or "",
    }


def main():
    # Load already-fetched IDs so you can safely stop and resume anytime
    completed_ids: set[int] = set()
    records: list[dict] = []
    if JSONL_PATH.exists():
        with JSONL_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                completed_ids.add(row["tmdb_id"])
                records.append(row)
        print(f"Resuming: loaded {len(records)} existing series from {JSONL_PATH}")

    all_ids = discover_series_ids(1995, 2026, pages_per_year=6)
    remaining_ids = [tid for tid in all_ids if tid not in completed_ids]
    print(f"Fetching details for {len(remaining_ids)} new series...")

    with JSONL_PATH.open("a", encoding="utf-8") as out_f:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {pool.submit(fetch_series_details, tid): tid for tid in remaining_ids}
            for idx, future in enumerate(as_completed(futures), start=1):
                item = future.result()
                if item:
                    records.append(item)
                    out_f.write(json.dumps(item, ensure_ascii=False) + "\n")
                if idx % 250 == 0:
                    out_f.flush()
                    print(f"Fetched {idx}/{len(remaining_ids)} details...")

    if records:
        with CSV_PATH.open("w", newline="", encoding="utf-8") as csv_f:
            writer = csv.DictWriter(csv_f, fieldnames=list(records[0].keys()))
            writer.writeheader()
            writer.writerows(records)
        print(f"Done! Saved {len(records)} web series to {CSV_PATH}")


if __name__ == "__main__":
    main()