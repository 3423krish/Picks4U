import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
ITUNES_LOOKUP_URL = "https://itunes.apple.com/lookup"
REQUEST_TIMEOUT = 10
USER_AGENT = "Pick4U-MovieRecommender/1.0 (+https://github.com)"


class SoundtrackServiceError(Exception):
    """Raised when the iTunes Search API cannot provide a soundtrack response."""


def _normalized_title(value):
    title = str(value or "").casefold()
    title = re.sub(
        r"\b(original\s+)?(motion\s+picture\s+)?soundtrack\b",
        " ",
        title,
    )
    title = re.sub(r"\b(original\s+)?sound\s*track\b|\bost\b", " ", title)
    title = re.sub(
        r"\b(saregama|remaster(ed)?|deluxe|edition|album|ep|single)\b",
        " ",
        title,
    )
    return re.findall(r"[a-z0-9]+", title)


def _title_similarity(movie_title, album_title):
    movie_tokens = _normalized_title(movie_title)
    album_tokens = _normalized_title(album_title)
    if not movie_tokens or not album_tokens:
        return 0.0
    matched = sum(1 for token in movie_tokens if token in album_tokens)
    if matched == 0:
        return 0.0
    movie_coverage = matched / len(movie_tokens)
    album_coverage = matched / len(album_tokens)
    return (2 * movie_coverage * album_coverage) / (movie_coverage + album_coverage)


def _year_value(year):
    if year is None:
        return None
    match = re.search(r"\b(18|19|20)\d{2}\b", str(year))
    return match.group(0) if match else None


class SoundtrackService:
    def __init__(self, db_path):
        self.db_path = str(db_path)
        self._lock = threading.RLock()

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS movie_soundtracks (
                movie_id TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            )
            """
        )
        return conn

    def _cached(self, movie_id):
        try:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT payload_json FROM movie_soundtracks WHERE movie_id = ?",
                    (str(movie_id),),
                ).fetchone()
            finally:
                conn.close()
            return json.loads(row[0]) if row else None
        except (sqlite3.Error, ValueError):
            return None

    @staticmethod
    def _request_json(url, params):
        request_url = "{}?{}".format(url, urlencode(params))
        req = Request(
            request_url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
            },
        )
        try:
            with urlopen(req, timeout=REQUEST_TIMEOUT) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError) as error:
            raise SoundtrackServiceError("The soundtrack service is temporarily unavailable.") from error
        if not isinstance(payload, dict):
            raise SoundtrackServiceError("The soundtrack service returned an invalid response.")
        return payload

    def _search(self, term, country, entity, limit):
        payload = self._request_json(
            ITUNES_SEARCH_URL,
            {
                "term": term,
                "country": country,
                "media": "music",
                "entity": entity,
                "limit": limit,
            },
        )
        results = payload.get("results", [])
        return results if isinstance(results, list) else []

    def _album_score(self, item, title, year):
        name = item.get("collectionName") or ""
        sim = _title_similarity(title, name)
        if sim < 0.6:
            return -1.0
        score = sim * 10.0
        lower_name = name.casefold()
        if "soundtrack" in lower_name or "ost" in lower_name:
            score += 2.0
        if "from \"" in lower_name or "from '" in lower_name:
            score -= 2.5
        track_count = item.get("trackCount") or 0
        if track_count > 1:
            score += 1.5
        rel_year = _year_value(item.get("releaseDate"))
        if year and rel_year and abs(int(year) - int(rel_year)) <= 1:
            score += 2.0
        return score

    def _matching_album(self, title, year):
        search_terms = [f"{title} Original Motion Picture Soundtrack"]
        if year:
            search_terms.append(f"{title} {year}")

        best_item = None
        best_score = -1.0
        for country in ("IN", "US"):
            for term in search_terms:
                try:
                    candidates = self._search(term, country, "album", 8)
                except SoundtrackServiceError:
                    continue
                for item in candidates:
                    if not isinstance(item, dict) or item.get("collectionId") is None:
                        continue
                    score = self._album_score(item, title, year)
                    if score > best_score:
                        best_score = score
                        best_item = item
            if best_item and best_score >= 11.5:
                break
        return best_item

    @staticmethod
    def _track(item, fallback_number=None):
        return {
            "track_number": item.get("trackNumber", fallback_number),
            "title": item.get("trackName") or item.get("collectionName") or "",
            "artist": item.get("artistName") or "",
            "duration_ms": item.get("trackTimeMillis"),
            "preview_url": item.get("previewUrl"),
            "store_url": item.get("trackViewUrl"),
            "artwork_url": item.get("artworkUrl100"),
        }

    def _fetch_soundtrack(self, title, year):
        album_result = self._matching_album(title, year)
        if album_result:
            lookup = self._request_json(
                ITUNES_LOOKUP_URL,
                {
                    "id": album_result["collectionId"],
                    "entity": "song",
                },
            )
            lookup_results = lookup.get("results", [])
            tracks = [
                self._track(item)
                for item in lookup_results
                if isinstance(item, dict) and item.get("wrapperType") == "track"
            ]
            return {
                "album": {
                    "title": album_result.get("collectionName") or title,
                    "artist": album_result.get("artistName") or "",
                    "artwork_url": album_result.get("artworkUrl100"),
                    "store_url": album_result.get("collectionViewUrl"),
                },
                "tracks": tracks,
            }

        search_terms = [title]
        if year:
            search_terms.append(f"{title} {year}")
        for country in ("IN", "US"):
            for term in search_terms:
                try:
                    results = self._search(term, country, "song", 10)
                except SoundtrackServiceError:
                    continue
                matching = [
                    item
                    for item in results
                    if isinstance(item, dict)
                    and _title_similarity(title, item.get("collectionName") or item.get("trackName")) >= 0.6
                ]
                if matching:
                    return {
                        "album": None,
                        "tracks": [
                            self._track(item, index)
                            for index, item in enumerate(matching, start=1)
                        ],
                    }
        return {"album": None, "tracks": []}

    def get_movie_songs(self, movie_id, title, year=None):
        with self._lock:
            cached = self._cached(movie_id)
            if cached is not None:
                return cached
            try:
                payload = self._fetch_soundtrack(title, _year_value(year))
            except SoundtrackServiceError:
                return {"movie_id": str(movie_id), "album": None, "tracks": []}
            result = {"movie_id": str(movie_id), **payload}
            try:
                conn = self._connect()
                try:
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO movie_soundtracks
                            (movie_id, payload_json, fetched_at)
                        VALUES (?, ?, ?)
                        """,
                        (
                            str(movie_id),
                            json.dumps(result, ensure_ascii=False),
                            datetime.now(timezone.utc).isoformat(),
                        ),
                    )
                    conn.commit()
                finally:
                    conn.close()
            except sqlite3.Error:
                pass
            return result