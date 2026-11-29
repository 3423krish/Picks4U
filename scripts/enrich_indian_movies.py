import os
import time
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("TMDB_READ_ACCESS_TOKEN", "").strip()
if not TOKEN:
    raise RuntimeError("TMDB_READ_ACCESS_TOKEN is missing in .env")

HEADERS = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/json"}
BASE_URL = "https://api.themoviedb.org/3"

session = requests.Session()
retries = Retry(total=3, backoff_factor=0.5, status_forcelist=[429, 500, 502, 503, 504])
adapter = HTTPAdapter(max_retries=retries, pool_connections=20, pool_maxsize=20)
session.mount("https://", adapter)

INPUT_PATH = "movie_project/data/final/movies_model_ready.csv.gz"
OUTPUT_PATH = "movie_project/data/final/movies_enriched_2026.csv.gz"


def safe_get(url: str, params: dict) -> requests.Response | None:
    for attempt in range(4):
        try:
            return session.get(url, headers=HEADERS, params=params, timeout=10)
        except requests.exceptions.RequestException:
            if attempt == 3:
                raise
            time.sleep(3 + attempt * 2)  # wait for WARP/network socket recovery
    return None


def fetch_by_imdb(imdb_id: str) -> dict | None:
    resp = safe_get(f"{BASE_URL}/find/{imdb_id}", {"external_source": "imdb_id"})
    if resp is None or resp.status_code != 200:
        return None
    results = resp.json().get("movie_results", [])
    if not results:
        return None

    tmdb_id = results[0]["id"]
    det_resp = safe_get(f"{BASE_URL}/movie/{tmdb_id}", {"append_to_response": "keywords"})
    if det_resp is None or det_resp.status_code != 200:
        return None
    data = det_resp.json()

    kw_list = [k["name"] for k in data.get("keywords", {}).get("keywords", []) if k.get("name")]
    return {
        "tmdb_id": str(tmdb_id),
        "overview": (data.get("overview") or "").strip(),
        "tagline": (data.get("tagline") or "").strip(),
        "keywords": "|".join(kw_list),
        "poster_path": (data.get("poster_path") or "").strip(),
    }


def main(max_to_enrich: int = 5000):
    df = pd.read_csv(OUTPUT_PATH if os.path.exists(OUTPUT_PATH) else INPUT_PATH, low_memory=False)

    for col in ["overview", "tagline", "keywords", "poster_path", "tmdb_id"]:
        if col in df.columns:
            df[col] = df[col].astype("object")

    mask = (
        (df["source_primary"] == "imdb_indian_csv")
        & (df["overview"].isna() | (df["overview"].astype(str).str.strip() == ""))
        & (df["imdb_id"].astype(str).str.startswith("tt"))
    )
    candidates = df[mask].sort_values(by="votes", ascending=False).head(max_to_enrich)
    print(f"Found {mask.sum()} Indian movies missing plots. Enriching top {len(candidates)} by votes...")

    updated = 0
    for count, (idx, row) in enumerate(candidates.iterrows(), start=1):
        imdb_id = str(row["imdb_id"]).strip()
        try:
            info = fetch_by_imdb(imdb_id)
            if info:
                if info["overview"]:
                    df.at[idx, "overview"] = info["overview"]
                if info["tagline"]:
                    df.at[idx, "tagline"] = info["tagline"]
                if info["keywords"]:
                    df.at[idx, "keywords"] = info["keywords"]
                if info["poster_path"] and pd.isna(df.at[idx, "poster_path"]):
                    df.at[idx, "poster_path"] = info["poster_path"]
                if pd.isna(df.at[idx, "tmdb_id"]):
                    df.at[idx, "tmdb_id"] = info["tmdb_id"]
                updated += 1
        except Exception as e:
            print(f"Skipping {imdb_id}: {e.__class__.__name__}")

        if count % 200 == 0:
            print(f"Processed {count}/{len(candidates)} | Enriched {updated} movies | Saving checkpoint...")
            df.to_csv(OUTPUT_PATH, index=False, compression="gzip")

        time.sleep(0.06)

    df.to_csv(OUTPUT_PATH, index=False, compression="gzip")
    print(f"\nDone! Enriched {updated} Indian movies and saved to {OUTPUT_PATH}")


if __name__ == "__main__":
    main(max_to_enrich=5000)
