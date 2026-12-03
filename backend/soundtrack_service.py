import json
import re
import sqlite3
import threading
import unicodedata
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


def _normalized_phrase(value):
    phrase = unicodedata.normalize("NFKC", str(value or "")).casefold()
    phrase = phrase.replace("’", "'").replace("‘", "'")
    phrase = phrase.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", phrase).strip()


_TV_SOUNDTRACK_SUFFIXES = (
    re.compile(r"\s*[-:]\s*(?:single|ep)\s*$"),
    re.compile(
        r"\s*[\[(]\s*(?:a\s+)?(?:[a-z0-9'&.-]+\s+){0,3}(?:original\s+)?"
        r"(?:(?:motion\s+picture|series|television|tv)\s+)?sound\s*track\s*[\])]\s*$"
    ),
    re.compile(r"\s*[\[(]\s*ost\s*[\])]\s*$"),
    re.compile(
        r"\s*[\[(]\s*(?:music|soundtrack)\s+from\s+(?:the\s+)?"
        r"(?:[a-z0-9'&.-]+\s+){0,3}(?:original\s+)?"
        r"(?:television\s+|tv\s+)?series\s*[\])]\s*$"
    ),
    re.compile(
        r"\s*[\[(]\s*(?:original\s+)?score"
        r"(?:\s+from\s+(?:the\s+)?(?:[a-z0-9'&.-]+\s+){0,3}(?:original\s+)?"
        r"(?:television\s+|tv\s+)?series)?\s*[\])]\s*$"
    ),
    re.compile(
        r"\s*[\[(]\s*from\s+[\"“].*?[\"”]\s*[\])]\s*$"
    ),
    re.compile(
        r"\s*(?:[-:,]\s*)?(?:original\s+)?"
        r"(?:(?:motion\s+picture|series|television|tv)\s+)?sound\s*track\s*$"
    ),
    re.compile(r"\s*(?:[-:,]\s*)?ost\s*$"),
    re.compile(
        r"\s*(?:[-:,]\s*)?(?:music|soundtrack)\s+from\s+(?:the\s+)?"
        r"(?:[a-z0-9'&.-]+\s+){0,3}(?:original\s+)?"
        r"(?:television\s+|tv\s+)?series\s*$"
    ),
    re.compile(
        r"\s*(?:[-:,]\s*)?(?:original\s+)?score"
        r"(?:\s+from\s+(?:the\s+)?(?:[a-z0-9'&.-]+\s+){0,3}(?:original\s+)?"
        r"(?:television\s+|tv\s+)?series)?\s*$"
    ),
    re.compile(r"\s*(?:[-:,]\s*)?from\s+[\"“].*?[\"”]\s*$"),
)


def _tv_album_base_title(value):
    title = _normalized_phrase(value)
    bracketed_season_soundtrack = re.compile(
        r"\s*[\[(]\s*(?P<label>season\s+\d+)\s+(?:original\s+)?"
        r"(?:series\s+)?soundtrack\s*[\])]\s*$"
    )
    season_suffix = re.compile(
        r"(?P<separator>[\s,:-]+)(?P<label>(?:season|series|s|vol(?:ume)?\.?)\s*\d+)\s*$"
    )
    season_label = ""
    while True:
        previous = title
        match = bracketed_season_soundtrack.search(title)
        if match:
            title = title[:match.start()].rstrip(" \t,:-")
            season_label = match.group("label")
        else:
            match = season_suffix.search(title)
            if match:
                title = title[:match.start()].rstrip(" \t,:-")
                season_label = match.group("label")
        for suffix in _TV_SOUNDTRACK_SUFFIXES:
            title = suffix.sub("", title)
        title = title.rstrip(" \t-:,")
        if title == previous:
            return _normalized_phrase(f"{title} {season_label}")


def _season_or_volume_indicator(suffix, series_title):
    extension = re.sub(r"^[\s:,\-(]+", "", suffix)
    indicator = re.match(
        r"(?:season|series|s|vol(?:ume)?)\s*\.?\s*(\d+)\b",
        extension,
    )
    if indicator:
        return 1 <= int(indicator.group(1)) <= 99
    numeric = re.match(r"(\d{1,2})(?:\b|$)", extension)
    return bool(numeric and len(series_title.split()) > 1)


def _tv_album_title_match(series_title, collection_name):
    series_title = _normalized_phrase(series_title)
    album_base = _tv_album_base_title(collection_name)
    if not series_title or not album_base:
        return False, False
    if album_base == series_title:
        return True, False
    main_title, subtitle_separator, subtitle = series_title.partition(":")
    if subtitle_separator and subtitle.strip() and album_base == main_title.strip():
        return True, False
    if not album_base.startswith(series_title):
        return False, False

    suffix = album_base[len(series_title):]
    has_indicator = _season_or_volume_indicator(suffix, series_title)
    allowed_boundary = suffix.startswith((":", " -", " (", ","))
    if allowed_boundary or has_indicator:
        return True, has_indicator
    return False, False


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

    def _cached(self, cache_key, legacy_cache_key=None):
        cache_keys = (cache_key,)
        if isinstance(legacy_cache_key, (tuple, list)):
            cache_keys += tuple(legacy_cache_key)
        elif legacy_cache_key is not None:
            cache_keys += (legacy_cache_key,)
        try:
            conn = self._connect()
            try:
                for key in cache_keys:
                    row = conn.execute(
                        "SELECT payload_json FROM movie_soundtracks WHERE movie_id = ?",
                        (str(key),),
                    ).fetchone()
                    if row:
                        break
            finally:
                conn.close()
            return json.loads(row[0]) if row else None
        except (sqlite3.Error, ValueError):
            return None

    def _cached_series(self, cache_key, legacy_cache_keys):
        cached = self._cached(cache_key)
        if cached is not None:
            return cached
        for legacy_key in legacy_cache_keys:
            cached = self._cached(legacy_key)
            if cached is None:
                continue
            # Legacy TV cache entries predate exact-title and season-aware matching.
            try:
                conn = self._connect()
                try:
                    conn.execute(
                        "DELETE FROM movie_soundtracks WHERE movie_id = ?",
                        (str(legacy_key),),
                    )
                    conn.commit()
                finally:
                    conn.close()
            except sqlite3.Error:
                pass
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

    def _album_score(self, item, title, year, media_type="movie"):
        name = item.get("collectionName") or ""
        if media_type == "tv":
            title_matches, has_season_indicator = _tv_album_title_match(title, name)
            if not title_matches:
                return -1.0
            rel_year = _year_value(item.get("releaseDate"))
            year_delta = int(rel_year) - int(year) if year and rel_year else None
            if year_delta is not None:
                if has_season_indicator:
                    if not -1 <= year_delta <= 8:
                        return -1.0
                elif abs(year_delta) > 2:
                    return -1.0

            score = 12.5
            lower_name = name.casefold()
            if "soundtrack" in lower_name or re.search(r"\bost\b", lower_name):
                score += 1.5
            if any(
                marker in lower_name
                for marker in (
                    "original series soundtrack",
                    "tv soundtrack",
                    "television soundtrack",
                    "music from the series",
                    "music from series",
                    "music from the tv series",
                    "music from the television series",
                )
            ) or re.search(
                r"\bmusic from (?:the )?(?:[a-z0-9'&.-]+ ){0,3}(?:television |tv )?series\b",
                lower_name,
            ):
                score += 4.0
            if "motion picture" in lower_name:
                score -= 12.0
            if (item.get("trackCount") or 0) > 1:
                score += 1.5
            if year_delta is not None:
                score += 2.0 if -1 <= year_delta <= 1 else 1.0
            return score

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

    def _matching_album(self, title, year, media_type="movie"):
        if media_type == "tv":
            search_titles = [title]
            main_title = title.split(":", maxsplit=1)[0].strip()
            if main_title and main_title != title:
                search_titles.append(main_title)
            search_terms = []
            for search_title in search_titles:
                search_terms.extend(
                    [
                        f"{search_title} Original Series Soundtrack",
                        f"{search_title} TV Soundtrack",
                        f"{search_title} Original Soundtrack",
                        f"{search_title} OST",
                        f"{search_title} Soundtrack",
                        search_title,
                    ]
                )
                if year:
                    search_terms.append(f"{search_title} {year}")
        else:
            search_terms = [f"{title} Original Motion Picture Soundtrack"]
        if year and media_type != "tv":
            search_terms.append(f"{title} {year}")

        best_item = None
        best_country = None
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
                    score = self._album_score(item, title, year, media_type)
                    if score > best_score:
                        best_score = score
                        best_item = item
                        best_country = country
                if (
                    media_type == "tv"
                    and country == "IN"
                    and best_item
                    and best_score >= 12.0
                    and (best_item.get("trackCount") or 0) > 0
                ):
                    return best_item, best_country
            if media_type != "tv" and best_item and best_score >= 11.5:
                break
        if media_type == "tv" and best_score < 11.5:
            return None, None
        return best_item, best_country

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

    def _search_tv_tracks(self, title, year, search_terms):
        groups = {}
        for country in ("IN", "US"):
            for term in search_terms:
                try:
                    results = self._search(term, country, "song", 10)
                except SoundtrackServiceError:
                    continue
                for item in results:
                    if not isinstance(item, dict):
                        continue
                    score = self._album_score(item, title, year, "tv")
                    if score < 11.5:
                        continue
                    group_key = (
                        _tv_album_base_title(item.get("collectionName")),
                        _normalized_phrase(item.get("artistName")),
                        _year_value(item.get("releaseDate")) or "",
                    )
                    group = groups.setdefault(
                        group_key,
                        {"score": score, "tracks": {}},
                    )
                    group["score"] = max(group["score"], score)
                    track_key = (
                        item.get("trackName"),
                        item.get("artistName"),
                        item.get("discNumber"),
                        item.get("trackNumber"),
                    )
                    group["tracks"].setdefault(track_key, item)

        if not groups:
            return {"album": None, "tracks": []}

        best_group = max(
            groups.values(),
            key=lambda group: (group["score"], len(group["tracks"])),
        )
        items = list(best_group["tracks"].values())
        items.sort(
            key=lambda item: (
                item.get("discNumber") if isinstance(item.get("discNumber"), int) else 1,
                item.get("trackNumber") if isinstance(item.get("trackNumber"), int) else 9999,
                str(item.get("trackName") or "").casefold(),
            )
        )
        return {
            "album": None,
            "tracks": [
                self._track(item, index)
                for index, item in enumerate(items, start=1)
            ],
        }

    def _fetch_soundtrack(self, title, year, media_type="movie"):
        album_result, album_country = self._matching_album(title, year, media_type)
        if album_result:
            lookup_params = {
                "id": album_result["collectionId"],
                "entity": "song",
            }
            if media_type == "tv" and album_country:
                lookup_params["country"] = album_country
            lookup = self._request_json(
                ITUNES_LOOKUP_URL,
                lookup_params,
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

        if media_type == "tv":
            search_terms = [
                f"{title} Original Series Soundtrack",
                f"{title} TV Soundtrack",
                f"{title} Original Soundtrack",
                f"{title} OST",
                f"{title} Soundtrack",
                title,
            ]
            if year:
                search_terms.append(f"{title} {year}")
            return self._search_tv_tracks(title, year, search_terms)

        search_terms = [title]
        if year:
            search_terms.append(f"{title} {year}")
        for country in ("IN", "US"):
            for term in search_terms:
                try:
                    results = self._search(term, country, "song", 10)
                except SoundtrackServiceError:
                    continue
                matching = []
                for item in results:
                    if not isinstance(item, dict):
                        continue
                    if _title_similarity(
                        title, item.get("collectionName") or item.get("trackName")
                    ) >= 0.6:
                        matching.append(item)
                if matching:
                    return {
                        "album": None,
                        "tracks": [
                            self._track(item, index)
                            for index, item in enumerate(matching, start=1)
                        ],
                    }
        return {"album": None, "tracks": []}

    def get_movie_songs(self, movie_id, title, year=None, media_type="movie"):
        media_type = str(media_type).strip().casefold()
        if media_type not in {"movie", "tv"}:
            raise ValueError("media_type must be 'movie' or 'tv'.")
        if media_type == "tv":
            cache_key = f"tv:ost-v5:{movie_id}"
            legacy_cache_keys = (
                str(movie_id),
                f"tv:{movie_id}",
                f"tv:ost-v4:{movie_id}",
                f"tv:ost-v3:{movie_id}",
                f"tv:ost-v2:{movie_id}",
            )
        else:
            cache_key = f"movie:{movie_id}"
            legacy_cache_keys = (str(movie_id),)
        with self._lock:
            cached = (
                self._cached_series(cache_key, legacy_cache_keys)
                if media_type == "tv"
                else self._cached(cache_key, legacy_cache_keys)
            )
            if cached is not None:
                return cached
            try:
                payload = self._fetch_soundtrack(title, _year_value(year), media_type)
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
                            cache_key,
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