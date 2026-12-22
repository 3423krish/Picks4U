import json
import unittest
from io import BytesIO
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from backend.tmdb_service import (
    TMDB_API_BASE,
    TMDBService,
    TMDBServiceError,
    normalize_tmdb_id,
    tmdb_image_url,
)


class TMDBServiceTests(unittest.TestCase):
    def response(self, payload):
        return BytesIO(json.dumps(payload).encode("utf-8"))

    def test_normalizes_float_ids_and_rejects_invalid_ids(self):
        self.assertEqual(normalize_tmdb_id(19995.0), "19995")
        self.assertEqual(normalize_tmdb_id("19995.0"), "19995")
        self.assertIsNone(normalize_tmdb_id("tt1187043"))
        self.assertIsNone(normalize_tmdb_id(float("nan")))
        self.assertIsNone(normalize_tmdb_id(True))

    def test_image_urls_use_official_host_and_requested_size(self):
        self.assertEqual(
            tmdb_image_url("/abc123.jpg", "w500"),
            "https://image.tmdb.org/t/p/w500/abc123.jpg",
        )
        self.assertIsNone(tmdb_image_url("//example.com/poster.jpg", "w500"))
        self.assertIsNone(tmdb_image_url("/poster.jpg", "w999"))

    def test_tmdb_id_uses_bearer_auth_and_caches_metadata(self):
        service = TMDBService(token="test-token")
        payload = {"poster_path": "/poster.jpg", "backdrop_path": "/backdrop.jpg"}
        with patch("backend.tmdb_service.urlopen", return_value=self.response(payload)) as fetch:
            result = service.get_movie_artwork(19995.0)
            cached = service.get_movie_artwork("19995.0")

        request = fetch.call_args.args[0]
        self.assertEqual(request.full_url, f"{TMDB_API_BASE}/movie/19995")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(result["poster_url"], "https://image.tmdb.org/t/p/w500/poster.jpg")
        self.assertEqual(result["backdrop_url"], "https://image.tmdb.org/t/p/w1280/backdrop.jpg")
        self.assertEqual(cached, result)

    def test_live_discover_normalizes_and_caches_three_shelves(self):
        service = TMDBService(token="test-token")
        responses = [
            self.response({"results": [
                {
                    "id": 101,
                    "media_type": "movie",
                    "title": "Trending Film",
                    "release_date": "2026-01-02",
                    "genre_ids": [28],
                    "vote_average": 8.2,
                    "poster_path": "/film.jpg",
                },
                {
                    "id": 202,
                    "media_type": "tv",
                    "name": "Trending Series",
                    "first_air_date": "2025-03-04",
                    "genre_ids": [10765],
                },
                {"id": 303, "media_type": "person", "name": "Actor"},
            ]}),
            self.response({"results": [{
                "id": 404,
                "title": "Now Playing",
                "release_date": "2026-05-06",
            }]}),
            self.response({"results": [{
                "id": 505,
                "name": "On Air",
                "first_air_date": "2026-04-07",
            }]}),
        ]
        with patch("backend.tmdb_service.urlopen", side_effect=responses) as fetch:
            results = service.get_live_discover()
            cached = service.get_live_discover()

        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(results["trending"][0]["movie_id"], "tmdb:101")
        self.assertEqual(
            [urlsplit(call.args[0].full_url).path for call in fetch.call_args_list],
            [
                "/3/trending/all/week",
                "/3/movie/now_playing",
                "/3/tv/on_the_air",
            ],
        )
        self.assertEqual(
            parse_qs(urlsplit(fetch.call_args_list[1].args[0].full_url).query)["region"],
            ["IN"],
        )
        self.assertEqual(results, cached)
        self.assertEqual(results["trending"][0]["source"], "tmdb_live")
        self.assertEqual(results["trending"][0]["year"], 2026)
        self.assertEqual(results["trending"][0]["genres"], ["Action"])
        self.assertEqual(results["trending"][1]["media_type"], "tv")
        self.assertEqual(len(results["trending"]), 2)

    def test_live_cache_expires_after_six_hours(self):
        service = TMDBService(token="test-token")
        fetch = Mock(side_effect=["first", "second"])
        with patch(
            "backend.tmdb_service.time.monotonic",
            side_effect=[
                100, 100, 100, 100,
                100 + 6 * 60 * 60,
                100 + 6 * 60 * 60,
                100 + 6 * 60 * 60,
            ],
        ):
            first = service._cached_lookup(
                "live-test",
                fetch,
                service.LIVE_CACHE_TTL_SECONDS,
            )
            cached = service._cached_lookup(
                "live-test",
                fetch,
                service.LIVE_CACHE_TTL_SECONDS,
            )
            expired = service._cached_lookup(
                "live-test",
                fetch,
                service.LIVE_CACHE_TTL_SECONDS,
            )

        self.assertEqual((first, cached, expired), ("first", "first", "second"))
        self.assertEqual(fetch.call_count, 2)

    def test_live_search_filters_people_and_full_metadata_builds_soup(self):
        service = TMDBService(token="test-token")
        with patch(
            "backend.tmdb_service.urlopen",
            side_effect=[
                self.response({"results": [
                    {"id": 1, "media_type": "person", "name": "Actor"},
                    {
                        "id": 2,
                        "media_type": "tv",
                        "name": "Live Series",
                        "first_air_date": "2024-01-01",
                    },
                ]}),
                self.response({
                    "id": 2,
                    "name": "Live Series",
                    "original_name": "Live Series",
                    "first_air_date": "2024-01-01",
                    "genres": [{"id": 18, "name": "Drama"}],
                    "keywords": {"results": [{"id": 3, "name": "family"}]},
                    "credits": {
                        "cast": [{"name": "Lead Actor"}],
                        "crew": [{"job": "Creator", "name": "Series Creator"}],
                    },
                    "spoken_languages": [{
                        "iso_639_1": "en",
                        "english_name": "English",
                    }],
                    "original_language": "en",
                    "overview": "A story about a family.",
                    "vote_average": 7.5,
                    "vote_count": 40,
                    "poster_path": "/series.jpg",
                }),
            ],
        ) as fetch:
            results = service.search_tmdb_live("Live Series")
            details = service.get_tmdb_full_metadata(2, "tv")

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["movie_id"], "tmdb:2")
        self.assertEqual(results[0]["source"], "tmdb_live")
        self.assertEqual(details["media_type"], "tv")
        self.assertEqual(details["director"], "Series Creator")
        self.assertEqual(details["primary_language"], "English")
        self.assertEqual(details["metadata_soup"], "A story about a family.")
        self.assertEqual(
            parse_qs(urlsplit(fetch.call_args.args[0].full_url).query)[
                "append_to_response"
            ],
            ["credits,keywords"],
        )

    def test_api_key_fallback_is_sent_only_to_tmdb(self):
        with patch.dict(
            "os.environ",
            {
                "TMDB_ACCESS_TOKEN": "",
                "TMDB_READ_ACCESS_TOKEN": "",
                "TMDB_API_KEY": "test-api-key",
            },
            clear=False,
        ):
            service = TMDBService()
        with patch(
            "backend.tmdb_service.urlopen",
            return_value=self.response({"results": []}),
        ) as fetch:
            service.search_tmdb_live("No Match")

        request = fetch.call_args.args[0]
        self.assertEqual(
            parse_qs(urlsplit(request.full_url).query)["api_key"],
            ["test-api-key"],
        )
        self.assertIsNone(request.get_header("Authorization"))

    def test_tmdb_artwork_cache_and_endpoint_are_media_type_specific(self):
        service = TMDBService(token="test-token")
        responses = [
            self.response({
                "poster_path": "/movie-poster.jpg",
                "backdrop_path": "/movie-backdrop.jpg",
            }),
            self.response({
                "poster_path": "/tv-poster.jpg",
                "backdrop_path": "/tv-backdrop.jpg",
            }),
        ]
        with patch("backend.tmdb_service.urlopen", side_effect=responses) as fetch:
            movie = service.get_movie_artwork(313101, media_type="movie")
            series = service.get_movie_artwork(313101, media_type="tv")
            cached_movie = service.get_movie_artwork(313101, media_type="movie")
            cached_series = service.get_movie_artwork(313101, media_type="tv")

        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(
            [call.args[0].full_url for call in fetch.call_args_list],
            [f"{TMDB_API_BASE}/movie/313101", f"{TMDB_API_BASE}/tv/313101"],
        )
        self.assertEqual(movie["poster_path"], "/movie-poster.jpg")
        self.assertEqual(series["poster_path"], "/tv-poster.jpg")
        self.assertEqual(cached_movie, movie)
        self.assertEqual(cached_series, series)

    def test_tv_lookup_uses_exact_tv_search_and_never_guesses_from_movie_title(self):
        service = TMDBService(token="test-token")
        responses = [
            self.response({}),
            self.response({
                "results": [{
                    "id": 313101,
                    "name": "Musafir Cafe",
                    "first_air_date": "2026-07-24",
                    "poster_path": None,
                    "backdrop_path": None,
                }]
            }),
        ]
        with patch("backend.tmdb_service.urlopen", side_effect=responses) as fetch:
            artwork = service.get_movie_artwork(
                313101,
                title="Musafir Cafe",
                year=2026,
                media_type="tv",
            )

        urls = [call.args[0].full_url for call in fetch.call_args_list]
        self.assertEqual(urls[0], f"{TMDB_API_BASE}/tv/313101")
        self.assertTrue(urls[1].startswith(f"{TMDB_API_BASE}/search/tv?"))
        self.assertFalse(any("/movie/" in url or "/search/movie?" in url for url in urls))
        self.assertIsNone(artwork["poster_path"])
        self.assertIsNone(artwork["poster_url"])

    def test_tmdb_id_is_queried_before_imdb_and_supplies_missing_backdrop(self):
        service = TMDBService(token="test-token")
        responses = [
            self.response({
                "poster_path": "/tmdb-poster.jpg",
                "backdrop_path": None,
            }),
            self.response({
                "movie_results": [{
                    "id": 20453,
                    "poster_path": "/imdb-poster.jpg",
                    "backdrop_path": "/imdb-backdrop.jpg",
                }]
            }),
        ]
        with patch("backend.tmdb_service.urlopen", side_effect=responses) as fetch:
            result = service.get_movie_artwork("20453.0", "tt1187043", "3 Idiots", 2009)
            cached = service.get_movie_artwork("20453", "tt1187043", "3 Idiots", 2009)

        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(
            fetch.call_args_list[0].args[0].full_url,
            f"{TMDB_API_BASE}/movie/20453",
        )
        self.assertIn("/find/tt1187043?", fetch.call_args_list[1].args[0].full_url)
        self.assertEqual(result["poster_path"], "/tmdb-poster.jpg")
        self.assertEqual(result["backdrop_path"], "/imdb-backdrop.jpg")
        self.assertEqual(result["poster_url"], "https://image.tmdb.org/t/p/w500/tmdb-poster.jpg")
        self.assertEqual(
            result["backdrop_url"],
            "https://image.tmdb.org/t/p/w1280/imdb-backdrop.jpg",
        )
        self.assertEqual(cached, result)

    def test_title_and_year_can_be_used_when_both_ids_are_missing(self):
        service = TMDBService(token="test-token")
        with patch(
            "backend.tmdb_service.urlopen",
            return_value=self.response({
                "results": [{
                    "id": 20453,
                    "poster_path": "/three-idiots.jpg",
                    "backdrop_path": "/three-idiots-backdrop.jpg",
                }]
            }),
        ) as fetch:
            result = service.get_movie_artwork(None, None, "3 Idiots", 2009)

        self.assertTrue(fetch.call_args.args[0].full_url.startswith(
            f"{TMDB_API_BASE}/search/movie?"
        ))
        self.assertEqual(result["poster_path"], "/three-idiots.jpg")
        self.assertEqual(result["backdrop_path"], "/three-idiots-backdrop.jpg")

    def test_artwork_and_movie_details_cache_for_24_hours(self):
        service = TMDBService(token="test-token")
        clock = [1000.0]
        artwork_response = {"poster_path": "/poster.jpg"}
        details_response = {"title": "Sample Movie"}
        with (
            patch("backend.tmdb_service.time.monotonic", side_effect=lambda: clock[0]),
            patch(
                "backend.tmdb_service.urlopen",
                side_effect=[
                    self.response(artwork_response),
                    self.response(details_response),
                    self.response(artwork_response),
                    self.response(details_response),
                ],
            ) as fetch,
        ):
            service.get_movie_artwork(123)
            service.get_movie_for_suggestion(123)
            clock[0] += 24 * 60 * 60 - 1
            service.get_movie_artwork(123)
            service.get_movie_for_suggestion(123)
            self.assertEqual(fetch.call_count, 2)

            clock[0] += 2
            service.get_movie_artwork(123)
            service.get_movie_for_suggestion(123)
            self.assertEqual(fetch.call_count, 4)

    def test_missing_tmdb_id_resolves_exact_imdb_id_without_title_search(self):
        service = TMDBService(token="test-token")
        responses = [
            self.response({
                "movie_results": [{
                    "id": 20453,
                    "title": "3 Idiots",
                    "release_date": "2009-12-23",
                    "poster_path": "/three-idiots.jpg",
                    "backdrop_path": "/three-idiots-backdrop.jpg",
                }]
            }),
        ]
        with patch("backend.tmdb_service.urlopen", side_effect=responses) as fetch:
            result = service.get_movie_artwork(None, "tt1187043")
            cached = service.get_movie_artwork(None, "tt1187043")

        find_request = fetch.call_args_list[0].args[0]
        self.assertIn("/find/tt1187043?", find_request.full_url)
        self.assertIn("external_source=imdb_id", find_request.full_url)
        self.assertEqual(fetch.call_count, 1)
        self.assertNotIn("/search/", find_request.full_url)
        self.assertEqual(cached, result)
        self.assertEqual(result["poster_url"], "https://image.tmdb.org/t/p/w500/three-idiots.jpg")
        self.assertEqual(
            result["backdrop_url"],
            "https://image.tmdb.org/t/p/w1280/three-idiots-backdrop.jpg",
        )

    def test_imdb_lookup_falls_back_to_title_search_for_missing_backdrop(self):
        service = TMDBService(token="test-token")
        responses = [
            self.response({
                "movie_results": [{
                    "id": 20453,
                    "poster_path": "/three-idiots.jpg",
                    "backdrop_path": None,
                }]
            }),
            self.response({
                "results": [{
                    "id": 20453,
                    "poster_path": "/search-poster.jpg",
                    "backdrop_path": "/three-idiots-backdrop.jpg",
                }]
            }),
        ]
        with patch("backend.tmdb_service.urlopen", side_effect=responses) as fetch:
            result = service.get_movie_artwork(None, "tt1187043", "3 Idiots", 2009)
            cached = service.get_movie_artwork(None, "tt1187043", "3 Idiots", 2009)

        self.assertEqual(fetch.call_count, 2)
        search_request = fetch.call_args_list[1].args[0]
        self.assertTrue(search_request.full_url.startswith(f"{TMDB_API_BASE}/search/movie?"))
        query = parse_qs(urlsplit(search_request.full_url).query)
        self.assertEqual(query["query"], ["3 Idiots"])
        self.assertEqual(query["year"], ["2009"])
        self.assertEqual(cached, result)
        self.assertEqual(result["poster_url"], "https://image.tmdb.org/t/p/w500/three-idiots.jpg")
        self.assertEqual(
            result["backdrop_url"],
            "https://image.tmdb.org/t/p/w1280/three-idiots-backdrop.jpg",
        )

    def test_imdb_lookup_uses_tv_find_results_when_movie_results_are_empty(self):
        service = TMDBService(token="test-token")
        responses = [
            self.response({
                "movie_results": [],
                "tv_results": [{
                    "id": 123,
                    "poster_path": "/tv-poster.jpg",
                    "backdrop_path": "/tv-backdrop.jpg",
                }],
            }),
        ]
        with patch("backend.tmdb_service.urlopen", side_effect=responses) as fetch:
            result = service.get_movie_artwork(None, "tt1187043", "Example", 2024)

        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(result["poster_path"], "/tv-poster.jpg")
        self.assertEqual(result["backdrop_path"], "/tv-backdrop.jpg")

    def test_imdb_lookup_without_a_match_falls_back_to_title_search(self):
        service = TMDBService(token="test-token")
        responses = [
            self.response({"movie_results": [], "tv_results": []}),
            self.response({
                "results": [{
                    "id": 20453,
                    "poster_path": "/three-idiots.jpg",
                    "backdrop_path": "/three-idiots-backdrop.jpg",
                }]
            }),
        ]
        with patch("backend.tmdb_service.urlopen", side_effect=responses) as fetch:
            result = service.get_movie_artwork(None, "tt1187043", "3 Idiots", 2009)

        self.assertEqual(fetch.call_count, 2)
        self.assertTrue(fetch.call_args_list[1].args[0].full_url.startswith(
            f"{TMDB_API_BASE}/search/movie?"
        ))
        self.assertEqual(result["poster_path"], "/three-idiots.jpg")
        self.assertEqual(result["backdrop_path"], "/three-idiots-backdrop.jpg")

    def test_temporary_url_error_retries_and_succeeds_without_logging_token(self):
        service = TMDBService(token="do-not-log-this-token")
        payload = {"poster_path": "/poster.jpg", "backdrop_path": None}
        with (
            self.assertLogs("backend.tmdb_service", level="WARNING") as captured,
            patch("backend.tmdb_service.urlopen", side_effect=[
                URLError("temporary network issue"),
                self.response(payload),
            ]) as fetch,
            patch("backend.tmdb_service.time.sleep"),
        ):
            artwork = service.get_movie_artwork(19995)

        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(artwork["poster_url"], "https://image.tmdb.org/t/p/w500/poster.jpg")
        messages = "\n".join(captured.output)
        self.assertIn("/movie/19995", messages)
        self.assertIn("URL error", messages)
        self.assertNotIn("do-not-log-this-token", messages)

    def test_timeout_and_invalid_json_are_retried_separately(self):
        service = TMDBService(token="test-token")
        payload = {"poster_path": "/poster.jpg", "backdrop_path": None}
        with (
            patch("backend.tmdb_service.urlopen", side_effect=[
                TimeoutError("request timed out"),
                self.response({"movie_results": []}),
                BytesIO(b"not-json"),
                self.response(payload),
            ]) as fetch,
            patch("backend.tmdb_service.time.sleep"),
        ):
            timeout_payload, _ = service._request_json("https://api.themoviedb.org/3/find/tt4161520?external_source=imdb_id")
            artwork = service.get_movie_artwork(19995)

        self.assertEqual(timeout_payload, {"movie_results": []})
        self.assertEqual(artwork["poster_url"], "https://image.tmdb.org/t/p/w500/poster.jpg")
        self.assertEqual(fetch.call_count, 4)

    def test_retryable_http_error_retries_without_global_backoff(self):
        service = TMDBService(token="test-token")
        error = HTTPError("https://api.themoviedb.org/3/movie/19995", 503, "unavailable", {}, None)
        payload = {"poster_path": "/poster.jpg", "backdrop_path": None}
        with (
            patch("backend.tmdb_service.urlopen", side_effect=[error, self.response(payload)]) as fetch,
            patch("backend.tmdb_service.time.sleep"),
        ):
            artwork = service.get_movie_artwork(19995)

        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(service._backoff_until, 0)
        self.assertEqual(artwork["poster_url"], "https://image.tmdb.org/t/p/w500/poster.jpg")

    def test_one_movie_network_failure_does_not_block_another_movie(self):
        service = TMDBService(token="test-token")
        service.MAX_RETRIES = 0
        payload = {"poster_path": "/other-movie.jpg", "backdrop_path": None}
        with patch(
            "backend.tmdb_service.urlopen",
            side_effect=[URLError("temporary network issue"), self.response(payload)],
        ) as fetch:
            failed = service.get_movie_artwork(111)
            succeeded = service.get_movie_artwork(222)

        self.assertIsNone(failed["poster_url"])
        self.assertEqual(
            succeeded["poster_url"],
            "https://image.tmdb.org/t/p/w500/other-movie.jpg",
        )
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(service._backoff_until, 0)

    def test_failure_cache_expires_and_allows_a_fresh_lookup(self):
        service = TMDBService(token="test-token")
        service.MAX_RETRIES = 0
        service.FAILURE_CACHE_TTL_SECONDS = 5
        clock = [100.0]
        payload = {"poster_path": "/poster.jpg", "backdrop_path": None}
        with (
            patch("backend.tmdb_service.time.monotonic", side_effect=lambda: clock[0]),
            patch(
                "backend.tmdb_service.urlopen",
                side_effect=[URLError("temporary network issue"), self.response(payload)],
            ) as fetch,
        ):
            failed = service.get_movie_artwork(19995)
            cached_failure = service.get_movie_artwork(19995)
            self.assertEqual(fetch.call_count, 1)

            clock[0] += service.FAILURE_CACHE_TTL_SECONDS + 1
            recovered = service.get_movie_artwork(19995)

        self.assertIsNone(failed["poster_url"])
        self.assertEqual(cached_failure, failed)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(
            recovered["poster_url"],
            "https://image.tmdb.org/t/p/w500/poster.jpg",
        )

    def test_missing_id_and_api_failure_return_empty_artwork(self):
        service = TMDBService(token="test-token")
        with patch("backend.tmdb_service.urlopen") as fetch:
            missing = service.get_movie_artwork()
            self.assertIsNone(missing["poster_url"])
            self.assertIsNone(missing["backdrop_url"])
            self.assertEqual(fetch.call_count, 0)

        with (
            patch("backend.tmdb_service.urlopen", side_effect=URLError("offline")),
            patch("backend.tmdb_service.time.sleep"),
        ):
            result = service.get_movie_artwork(12345)
        self.assertIsNone(result["poster_url"])
        self.assertIsNone(result["backdrop_url"])

    def test_batch_deduplicates_movie_ids(self):
        service = TMDBService(token="test-token")
        response = self.response({
            "poster_path": "/poster.jpg",
            "backdrop_path": "/backdrop.jpg",
        })
        movies = [
            {"tmdb_id": 19995.0, "imdb_id": "tt0499549"},
            {"tmdb_id": "19995.0", "imdb_id": "tt0499549"},
        ]
        with patch("backend.tmdb_service.urlopen", return_value=response) as fetch:
            results = service.get_movie_artworks(movies)

        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(results[0], results[1])

    def test_suggestion_search_caches_and_validates_results(self):
        service = TMDBService(token="test-token")
        payload = {
            "results": [
                {
                    "id": 123,
                    "title": "Kantara",
                    "release_date": "2022-09-30",
                    "overview": "A story.",
                    "original_language": "kn",
                    "poster_path": "/kantara.jpg",
                }
            ]
        }
        with patch("backend.tmdb_service.urlopen", return_value=self.response(payload)) as fetch:
            results = service.search_movies("Kantara")
            cached = service.search_movies("Kantara")

        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(results, cached)
        self.assertEqual(results[0]["tmdb_id"], 123)
        self.assertEqual(results[0]["year"], 2022)
        self.assertEqual(results[0]["poster_url"], "https://image.tmdb.org/t/p/w342/kantara.jpg")

    def test_suggestion_search_surfaces_rate_limit_and_invalid_response(self):
        service = TMDBService(token="test-token")
        with patch(
            "backend.tmdb_service.urlopen",
            side_effect=HTTPError("https://api.themoviedb.org/3/search/movie", 429, "rate limited", {}, None),
        ) as fetch:
            with self.assertRaises(TMDBServiceError) as raised:
                service.search_movies("Kantara")
            self.assertEqual(raised.exception.status_code, 429)
            with self.assertRaises(TMDBServiceError) as backed_off:
                service.search_movies("Kantara")
            self.assertEqual(backed_off.exception.status_code, 429)
            self.assertEqual(fetch.call_count, 1)

        invalid_service = TMDBService(token="test-token")
        with patch(
            "backend.tmdb_service.urlopen",
            return_value=self.response({"results": {}}),
        ):
            with self.assertRaises(TMDBServiceError) as invalid:
                invalid_service.search_movies("Kantara")
        self.assertEqual(invalid.exception.status_code, 502)

    def test_suggestion_details_extracts_only_supported_metadata_and_caches(self):
        service = TMDBService(token="test-token")
        payload = {
            "id": 123,
            "imdb_id": "tt9999999",
            "title": "Kantara",
            "original_title": "Kantara",
            "release_date": "2022-09-30",
            "runtime": 148,
            "genres": [{"name": "Drama"}],
            "spoken_languages": [{"english_name": "Kannada", "iso_639_1": "kn"}],
            "original_language": "kn",
            "overview": "A forest story.",
            "tagline": "A tagline",
            "keywords": {"keywords": [{"name": "forest"}]},
            "credits": {
                "crew": [{"job": "Director", "name": "Director One"}],
                "cast": [{"name": "Actor One"}],
            },
            "vote_average": 8.0,
            "vote_count": 1000,
            "poster_path": "/kantara.jpg",
        }
        with patch("backend.tmdb_service.urlopen", return_value=self.response(payload)) as fetch:
            details = service.get_movie_for_suggestion(123)
            cached = service.get_movie_for_suggestion(123)

        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(details, cached)
        self.assertEqual(details["languages"], ["Kannada"])
        self.assertEqual(details["directors"], ["Director One"])
        self.assertEqual(details["cast"], ["Actor One"])
        self.assertEqual(details["poster_url"], "https://image.tmdb.org/t/p/w342/kantara.jpg")

    def test_tv_suggestion_details_use_tv_endpoint_and_fields(self):
        service = TMDBService(token="test-token")
        payload = {
            "id": 456,
            "name": "Eetha",
            "original_name": "Eetha",
            "first_air_date": "2025-03-04",
            "episode_run_time": [42],
            "number_of_seasons": 2,
            "number_of_episodes": 16,
            "genres": [{"name": "Drama"}],
            "keywords": {"results": [{"name": "family"}]},
            "created_by": [{"name": "Creator"}],
            "credits": {"crew": [], "cast": [{"name": "Lead"}]},
            "spoken_languages": [],
            "adult": False,
        }
        with patch("backend.tmdb_service.urlopen", return_value=self.response(payload)) as fetch:
            details = service.get_movie_for_suggestion(456, "tv")

        self.assertEqual(urlsplit(fetch.call_args.args[0].full_url).path, "/3/tv/456")
        self.assertEqual(details["media_type"], "tv")
        self.assertEqual(details["title"], "Eetha")
        self.assertEqual(details["year"], 2025)
        self.assertEqual(details["runtime"], 42)
        self.assertEqual(details["number_of_seasons"], 2)
        self.assertEqual(details["keywords"], ["family"])
        self.assertEqual(details["directors"], ["Creator"])


if __name__ == "__main__":
    unittest.main()
