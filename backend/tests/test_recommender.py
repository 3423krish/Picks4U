import os
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

from backend.app import _movie_details, _resolve_artworks_fast, create_app
from backend.model_loader import load_recommender
from backend.suggestions import RateLimiter
from backend.tmdb_service import TMDBServiceError


class OfflineTMDBService:
    configured = False

    def get_movie_artwork(
        self, tmdb_id=None, imdb_id=None, title=None, year=None,
        media_type="movie", original_title=None,
    ):
        return {}

    def get_movie_artworks(self, movies):
        return [{} for _movie in movies]


class RecommenderIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.recommender = load_recommender()
        cls.client = create_app(
            cls.recommender,
            tmdb_service=OfflineTMDBService(),
        ).test_client()

    def test_avatar_matches_v2_notebook_baseline(self):
        results = self.recommender.recommend(
            "Avatar",
            year=2009,
            n=10,
            language_mode="ignore",
            diversify=False,
            verbose=False,
        )
        self.assertEqual(
            results["Movie_ID"].head(3).tolist(),
            ["tmdb:83533", "tmdb:76600", "tmdb:54138"],
        )

    def test_sparse_low_vote_romance_records_do_not_dominate(self):
        results = self.recommender.recommend(
            "London Paris New York",
            year=2012,
            verbose=False,
        )

        top_titles = results["Title"].head(5).tolist()
        self.assertNotIn("Pehla Sitara", top_titles)
        self.assertNotIn("Lagna Pahave Karun", top_titles)
        self.assertNotIn("MMS Kand", top_titles)
        self.assertTrue(
            {"Sir", "Mere Dad Ki Maruti"}.issubset(top_titles[:3]),
            top_titles[:3],
        )

    def test_strict_language_mode_with_mmr(self):
        results = self.recommender.recommend(
            "3 Idiots",
            year=2009,
            language="Hindi",
            language_mode="strict",
            diversify=True,
            n=5,
            verbose=False,
        )
        self.assertTrue(len(results))
        self.assertEqual(results["Movie_ID"].nunique(), len(results))
        self.assertTrue(
            all("Hindi" in languages.split(", ") for languages in results["Language"])
        )

    def test_cold_start_preference_recommendations(self):
        results = self.recommender.recommend_by_preferences(
            genres=["Comedy"],
            language_mode="ignore",
            diversify=True,
            n=5,
        )
        self.assertGreater(len(results), 0)
        self.assertLessEqual(len(results), 5)

    def test_api_health_search_and_movie_details(self):
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json["catalogue_count"], self.recommender.N)

        search = self.client.get("/api/movies/search?q=Inception")
        self.assertEqual(search.status_code, 200)
        self.assertEqual(search.json["results"][0]["title"], "Inception")

        movie_id = search.json["results"][0]["movie_id"]
        details = self.client.get(f"/api/movie/{movie_id}")
        self.assertEqual(details.status_code, 200)
        self.assertEqual(details.json["movie_id"], movie_id)
        self.assertIn("overview", details.json)

    def test_api_movie_search_paginates_without_duplicates(self):
        first = self.client.get("/api/movies?q=a&limit=2")
        second = self.client.get("/api/movies?q=a&limit=2&offset=2")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json["movies"], first.json["results"])
        self.assertEqual(first.json["next_offset"], 2)
        self.assertTrue(first.json["has_more"])
        first_ids = {movie["movie_id"] for movie in first.json["movies"]}
        second_ids = {movie["movie_id"] for movie in second.json["movies"]}
        self.assertFalse(first_ids & second_ids)

        for offset in ("-1", "invalid"):
            with self.subTest(offset=offset):
                response = self.client.get(f"/api/movies/search?q=a&offset={offset}")
                self.assertEqual(response.status_code, 400)

    def test_live_discovery_and_local_only_search_with_live_title_routes(self):
        source_index = self.recommender.find_movie("3 Idiots", year=2009)
        source = self.recommender.m.iloc[source_index]
        recommendations = self.recommender.recommend_by_movie_id(
            "tv:21561",
            n=1,
            language_mode="ignore",
            media_type="tv",
            verbose=False,
        )
        metadata = {
            "movie_id": "tmdb:777",
            "tmdb_id": 777,
            "title": "Live Series",
            "year": 2024,
            "release_year": 2024,
            "media_type": "tv",
            "genres": ["Drama"],
            "keywords": ["family"],
            "overview": "A story about a family.",
            "metadata_soup": "Live Series Drama family A story about a family.",
            "source": "tmdb_live",
        }

        class LiveTMDBService(OfflineTMDBService):
            configured = True

            def get_live_discover(self, region="IN"):
                return {
                    "trending": [{
                        "movie_id": "tmdb:777",
                        "tmdb_id": 777,
                        "title": "Trending Film",
                        "year": 2026,
                        "genres": ["Drama"],
                        "media_type": "movie",
                        "source": "tmdb_live",
                    }],
                    "new_movies": [],
                    "new_series": [],
                }

            def search_tmdb_live(self, _query):
                return [
                    {
                        "movie_id": f"tmdb:{source.tmdb_id}",
                        "tmdb_id": int(source.tmdb_id),
                        "title": source.title,
                        "release_year": int(source.year),
                        "year": int(source.year),
                        "genres": source.genres,
                        "overview": source.overview,
                        "vote_average": 7.0,
                        "rating": 7.0,
                        "poster_path": None,
                        "poster_url": None,
                        "media_type": "movie",
                        "source": "tmdb_live",
                    },
                    {
                        "movie_id": "tmdb:777",
                        "tmdb_id": 777,
                        "title": "Live Series",
                        "release_year": 2024,
                        "year": 2024,
                        "genres": ["Drama"],
                        "overview": "A story about a family.",
                        "vote_average": 7.5,
                        "rating": 7.5,
                        "poster_path": None,
                        "poster_url": None,
                        "media_type": "tv",
                        "source": "tmdb_live",
                    },
                ]

            def get_tmdb_full_metadata(self, _tmdb_id, _media_type):
                return metadata

        service = LiveTMDBService()
        client = create_app(self.recommender, tmdb_service=service).test_client()

        discover = client.get("/api/live-discover")
        self.assertEqual(discover.status_code, 200)
        self.assertEqual(discover.json["trending"][0]["source"], "tmdb_live")

        with (
            patch.object(service, "search_tmdb_live") as live_search,
            patch.object(service, "get_movie_artworks") as artwork_lookup,
        ):
            search = client.get(
                "/api/movies",
                query_string={
                    "q": "3 Idiots",
                    "field": "title",
                    "media_type": "all",
                },
            )
        live_search.assert_not_called()
        artwork_lookup.assert_not_called()
        self.assertEqual(search.status_code, 200)
        self.assertEqual(
            sum(movie["tmdb_id"] == str(int(source.tmdb_id)) for movie in search.json["movies"]),
            1,
        )
        self.assertNotIn("tmdb:777", {
            movie["movie_id"] for movie in search.json["movies"]
        })

        details = client.get("/api/movie/tmdb:777?media_type=tv")
        self.assertEqual(details.status_code, 200)
        self.assertEqual(details.json["source"], "tmdb_live")

        with patch.object(
            self.recommender,
            "recommend_by_metadata",
            return_value=recommendations,
        ) as recommend_by_metadata:
            response = client.post(
                "/api/recommend",
                json={
                    "movie_id": "tmdb:777",
                    "n": 1,
                    "media_type": "same",
                    "seed_media_type": "tv",
                    "language_mode": "ignore",
                },
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json["recommendations"]), 1)
        self.assertEqual(
            recommend_by_metadata.call_args.kwargs["media_type"],
            "tv",
        )

        class CaptureSoundtrackService:
            def __init__(self):
                self.lookup = None

            def get_movie_songs(self, movie_id, title, year=None, media_type="movie"):
                self.lookup = (movie_id, title, year, media_type)
                return {"movie_id": movie_id, "album": None, "tracks": []}

        soundtrack = CaptureSoundtrackService()
        songs_client = create_app(
            self.recommender,
            tmdb_service=LiveTMDBService(),
            soundtrack_service=soundtrack,
        ).test_client()
        songs = songs_client.get("/api/movie/tmdb:777/songs?media_type=tv")
        self.assertEqual(songs.status_code, 200)
        self.assertEqual(
            soundtrack.lookup,
            ("tmdb:777", "Live Series", 2024, "tv"),
        )

    def test_live_metadata_recommendations_use_catalogue_mmr(self):
        results = self.recommender.recommend_by_metadata(
            {
                "title": "Some Live Series",
                "year": 2024,
                "media_type": "tv",
                "genres": ["Drama"],
                "keywords": ["family", "mystery"],
                "overview": "A family discovers secrets in a quiet town.",
                "tagline": "Everything is connected.",
                "cast": ["New Actor"],
                "directors": ["New Creator"],
                "metadata_soup": (
                    "A family discovers secrets in a quiet town. Everything is connected."
                ),
            },
            n=3,
            language_mode="ignore",
            diversify=True,
            media_type="same",
        )

        self.assertEqual(len(results), 3)
        self.assertEqual(results["Movie_ID"].nunique(), 3)
        self.assertTrue(all(
            self.recommender.m.iloc[
                self.recommender.id_to_index[movie_id]
            ].media_type == "tv"
            for movie_id in results["Movie_ID"]
        ))

    def test_api_movie_search_filters_by_cast_and_director(self):
        def find_unique_person(column):
            frequency = {}
            for names in self.recommender.m[column]:
                for name in set(names):
                    frequency[name] = frequency.get(name, 0) + 1
            for _, row in self.recommender.m.iterrows():
                for name in row[column]:
                    if (
                        frequency[name] == 1
                        and name.casefold() not in row["title"].casefold()
                    ):
                        return row, name
            self.fail(f"No unique search name found in {column}.")

        cast_movie, cast_name = find_unique_person("cast_display")
        director_movie, director_name = find_unique_person("directors_list")

        cast_response = self.client.get(
            "/api/movies",
            query_string={"q": cast_name, "field": "cast"},
        )
        director_response = self.client.get(
            "/api/movies",
            query_string={"q": director_name, "field": "director"},
        )
        title_response = self.client.get(
            "/api/movies",
            query_string={"q": cast_name, "field": "title"},
        )

        self.assertIn(cast_movie["movie_id"], {
            movie["movie_id"] for movie in cast_response.json["movies"]
        })
        self.assertIn(director_movie["movie_id"], {
            movie["movie_id"] for movie in director_response.json["movies"]
        })
        self.assertNotIn(cast_movie["movie_id"], {
            movie["movie_id"] for movie in title_response.json["movies"]
        })
        invalid_field = self.client.get("/api/movies?q=film&field=genre")
        self.assertEqual(invalid_field.status_code, 400)

    def test_api_filters_and_recommends_by_media_type(self):
        engine = self.recommender
        original_media_types = engine.m["media_type"].copy()
        try:
            engine.m["media_type"] = "movie"
            seed_id = "tmdb:19995"
            baseline = engine.recommend_by_movie_id(
                seed_id,
                n=1,
                language_mode="ignore",
                verbose=False,
                media_type="all",
            )
            series_id = baseline.iloc[0]["Movie_ID"]
            series_index = engine.id_to_index[series_id]
            engine.m.loc[series_index, "media_type"] = "tv"
            client = create_app(
                engine,
                tmdb_service=OfflineTMDBService(),
            ).test_client()

            series = engine.m.iloc[series_index]
            search = client.get(
                "/api/movies",
                query_string={"q": series["title"], "media_type": "tv"},
            )
            self.assertEqual(search.status_code, 200)
            self.assertEqual(search.json["movies"][0]["movie_id"], series_id)
            self.assertEqual(search.json["movies"][0]["media_type"], "tv")
            details = client.get(f"/api/movies/{series_id}")
            self.assertEqual(details.status_code, 200)
            self.assertEqual(details.json["media_type"], "tv")

            recommendations = client.get(
                f"/api/recommend/{seed_id}",
                query_string={"media_type": "tv", "n": "1", "language_mode": "ignore"},
            )
            self.assertEqual(recommendations.status_code, 200)
            self.assertEqual(
                recommendations.json["recommendations"][0]["Movie_ID"],
                series_id,
            )
            self.assertEqual(
                recommendations.json["recommendations"][0]["media_type"],
                "tv",
            )

            invalid_search = client.get("/api/movies?q=Avatar&media_type=invalid")
            invalid_recommendation = client.post(
                "/api/recommend",
                json={"movie_id": seed_id, "media_type": "invalid"},
            )
            self.assertEqual(invalid_search.status_code, 400)
            self.assertEqual(invalid_recommendation.status_code, 400)
        finally:
            engine.m["media_type"] = original_media_types

    def test_tv_details_and_default_recommendations_stay_within_series(self):
        series_id = "tv:21561"
        details = self.client.get(f"/api/movies/{series_id}")
        self.assertEqual(details.status_code, 200)
        self.assertEqual(details.json["media_type"], "tv")
        self.assertEqual(details.json["number_of_seasons"], 7.0)
        self.assertTrue(details.json["poster_url"].startswith(
            "https://image.tmdb.org/t/p/w500/"
        ))

        recommendations = self.client.post(
            "/api/recommend",
            json={
                "movie_id": series_id,
                "n": 3,
                "language_mode": "ignore",
            },
        )
        self.assertEqual(recommendations.status_code, 200)
        self.assertTrue(recommendations.json["recommendations"])
        self.assertTrue(all(
            result["media_type"] == "tv"
            for result in recommendations.json["recommendations"]
        ))

    def test_tv_detail_lookup_uses_tv_type_and_keeps_catalogue_poster(self):
        class CaptureTMDBService:
            def __init__(self):
                self.media_type = None

            def get_movie_artwork(
                self, tmdb_id=None, imdb_id=None, title=None, year=None,
                media_type="movie", original_title=None,
            ):
                self.media_type = media_type
                return {
                    "poster_path": "/wrong-movie-poster.jpg",
                    "poster_url": "https://image.tmdb.org/t/p/w500/wrong-movie-poster.jpg",
                }

        service = CaptureTMDBService()
        client = create_app(self.recommender, tmdb_service=service).test_client()
        series_id = "tv:21561"
        response = client.get(f"/api/movies/{series_id}")
        source_row = self.recommender.m.iloc[self.recommender.id_to_index[series_id]]

        self.assertEqual(response.status_code, 200)
        self.assertEqual(service.media_type, "tv")
        self.assertEqual(response.json["media_type"], "tv")
        self.assertEqual(response.json["poster_path"], source_row["poster_path"])

    def test_tv_soundtrack_route_passes_media_type_and_first_air_year(self):
        class CaptureSoundtrackService:
            def __init__(self):
                self.lookup = None

            def get_movie_songs(self, movie_id, title, year=None, media_type="movie"):
                self.lookup = (movie_id, title, year, media_type)
                return {"movie_id": movie_id, "album": None, "tracks": []}

        service = CaptureSoundtrackService()
        client = create_app(self.recommender, soundtrack_service=service).test_client()
        series_id = "tv:21561"
        source_row = self.recommender.m.iloc[self.recommender.id_to_index[series_id]]
        response = client.get(f"/api/movie/{series_id}/songs")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            service.lookup,
            (series_id, source_row["title"], source_row["year"], "tv"),
        )

    def test_api_recommendations_are_rate_limited(self):
        with patch.dict(os.environ, {"RATE_LIMIT_RECOMMEND_PER_HOUR": "1"}):
            client = create_app(
                self.recommender,
                tmdb_service=OfflineTMDBService(),
            ).test_client()

        payload = {"movie_id": "tmdb:19995", "n": 1, "language_mode": "ignore"}
        first = client.post("/api/recommend", json=payload)
        limited = client.post("/api/recommend", json=payload)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(limited.status_code, 429)
        self.assertIn("too many recommendations", limited.json["error"].lower())

    def _configured_rate_limits(self, environment):
        real_limiter = RateLimiter
        limits = []

        def capture_limiter(limit, window):
            limits.append((limit, window))
            return real_limiter(limit=limit, window=window)

        with (
            patch.dict(os.environ, environment, clear=True),
            patch("backend.app.RateLimiter", side_effect=capture_limiter),
        ):
            create_app(
                self.recommender,
                tmdb_service=OfflineTMDBService(),
            )
        return limits

    def test_rate_limit_environment_defaults(self):
        self.assertEqual(
            self._configured_rate_limits({}),
            [(5, 3600), (120, 60), (600, 3600), (600, 3600)],
        )

    def test_rate_limit_environment_overrides(self):
        self.assertEqual(
            self._configured_rate_limits({
                "RATE_LIMIT_RECOMMEND_PER_HOUR": "45",
                "RATE_LIMIT_TMDB_PER_HOUR": "90",
                "RATE_LIMIT_SUGGESTIONS_PER_HOUR": "8",
            }),
            [(8, 3600), (120, 60), (45, 3600), (90, 3600)],
        )

    def test_invalid_rate_limit_environment_uses_defaults(self):
        self.assertEqual(
            self._configured_rate_limits({
                "RATE_LIMIT_RECOMMEND_PER_HOUR": "not-a-number",
                "RATE_LIMIT_TMDB_PER_HOUR": "-1",
                "RATE_LIMIT_SUGGESTIONS_PER_HOUR": "0",
            }),
            [(5, 3600), (120, 60), (600, 3600), (600, 3600)],
        )

    def test_api_adds_tmdb_artwork_urls_to_current_movie_responses(self):
        class FakeTMDBService:
            def __init__(self):
                self.artwork_batches = []
                self.detail_lookups = []

            def get_movie_artwork(
                self, tmdb_id=None, imdb_id=None, title=None, year=None,
                media_type="movie", original_title=None,
            ):
                self.detail_lookups.append((tmdb_id, imdb_id, title, year, media_type))
                return {
                    "poster_path": "/poster.jpg",
                    "backdrop_path": "/backdrop.jpg",
                    "poster_url": "https://image.tmdb.org/t/p/w500/poster.jpg",
                    "backdrop_url": "https://image.tmdb.org/t/p/w1280/backdrop.jpg",
                }

            def get_movie_artworks(self, movies):
                self.artwork_batches.append(movies)
                return [
                    {
                        "poster_path": "/poster.jpg",
                        "backdrop_path": "/backdrop.jpg",
                        "poster_url": "https://image.tmdb.org/t/p/w500/poster.jpg",
                        "backdrop_url": "https://image.tmdb.org/t/p/w1280/backdrop.jpg",
                    }
                    for _ in movies
                ]

        fake_service = FakeTMDBService()
        with patch("backend.app.TMDBService", return_value=fake_service):
            client = create_app(self.recommender).test_client()

        search = client.get("/api/movies/search?q=3%20Idiots")
        self.assertEqual(search.status_code, 200)
        movie = search.json["results"][0]
        self.assertEqual(movie["title"], "3 Idiots")
        self.assertIsNotNone(movie["poster_path"])
        self.assertIsNotNone(movie["poster_url"])
        if fake_service.artwork_batches:
            self.assertEqual(fake_service.artwork_batches[0][0]["imdb_id"], "tt1187043")

        details = client.get(f"/api/movie/{movie['movie_id']}")
        self.assertEqual(details.status_code, 200)
        self.assertIn("overview", details.json)
        self.assertEqual(details.json["backdrop_path"], "/backdrop.jpg")
        self.assertEqual(
            details.json["backdrop_url"],
            "https://image.tmdb.org/t/p/w1280/backdrop.jpg",
        )
        self.assertEqual(fake_service.detail_lookups[0][0], "20453")

        recommendations = client.post(
            "/api/recommend",
            json={
                "movie_id": movie["movie_id"],
                "n": 5,
                "language_mode": "ignore",
                "diversify": False,
                "quality_weight": 0.1,
                "preset": "balanced",
            },
        )
        self.assertEqual(recommendations.status_code, 200)
        self.assertTrue(recommendations.json["recommendations"])
        self.assertTrue(
            all(
                result["poster_url"].startswith("https://image.tmdb.org/t/p/w500/")
                and "Why" in result
                for result in recommendations.json["recommendations"]
            )
        )

    def test_api_resolves_imdb_artwork_with_catalogue_title_and_year(self):
        class FakeTMDBService:
            configured = True

            def __init__(self):
                self.detail_lookups = []

            def get_movie_artwork(
                self, tmdb_id=None, imdb_id=None, title=None, year=None,
                media_type="movie", original_title=None,
            ):
                self.detail_lookups.append((tmdb_id, imdb_id, title, year, media_type))
                return {
                    "poster_path": "/poster.jpg",
                    "backdrop_path": "/backdrop.jpg",
                    "poster_url": "https://image.tmdb.org/t/p/w500/poster.jpg",
                    "backdrop_url": "https://image.tmdb.org/t/p/w1280/backdrop.jpg",
                }

        fake_service = FakeTMDBService()
        with patch("backend.app.TMDBService", return_value=fake_service):
            client = create_app(self.recommender).test_client()

        details = client.get("/api/movie/imdb:tt1442481")
        self.assertEqual(details.status_code, 200)
        self.assertEqual(details.json["title"], "#73, Shaanthi Nivaasa")
        self.assertEqual(
            fake_service.detail_lookups[0][1:],
            ("tt1442481", "#73, Shaanthi Nivaasa", 2007, "movie"),
        )
        self.assertEqual(details.json["poster_path"], "/poster.jpg")
        self.assertEqual(details.json["backdrop_path"], "/backdrop.jpg")
        self.assertEqual(
            details.json["poster_url"],
            "https://image.tmdb.org/t/p/w500/poster.jpg",
        )
        self.assertEqual(
            details.json["backdrop_url"],
            "https://image.tmdb.org/t/p/w1280/backdrop.jpg",
        )

    def test_movie_details_preserves_csv_poster_when_tmdb_has_no_poster_path(self):
        details = _movie_details(
            {
                "poster_path": "/catalogue-poster.jpg",
                "poster_url": "https://image.tmdb.org/t/p/w500/catalogue-poster.jpg",
            },
            {
                "poster_path": None,
                "poster_url": None,
                "backdrop_path": "/tmdb-backdrop.jpg",
                "backdrop_url": "https://image.tmdb.org/t/p/w1280/tmdb-backdrop.jpg",
            },
        )

        self.assertEqual(
            details["poster_url"],
            "https://image.tmdb.org/t/p/w500/catalogue-poster.jpg",
        )
        self.assertEqual(details["backdrop_path"], "/tmdb-backdrop.jpg")
        self.assertEqual(
            details["backdrop_url"],
            "https://image.tmdb.org/t/p/w1280/tmdb-backdrop.jpg",
        )

    def test_tv_details_prefer_stored_tv_poster_over_lookup_artwork(self):
        details = _movie_details(
            {
                "movie_id": "tv:313101",
                "media_type": "tv",
                "poster_path": "/1SbKjtoRKIpVQG5iYnumnfQIqhd.jpg",
                "number_of_seasons": 1,
            },
            {
                "poster_path": "/wrong-movie-poster.jpg",
                "poster_url": "https://image.tmdb.org/t/p/w500/wrong-movie-poster.jpg",
            },
        )

        self.assertEqual(details["media_type"], "tv")
        self.assertEqual(details["number_of_seasons"], 1)
        self.assertEqual(details["poster_path"], "/1SbKjtoRKIpVQG5iYnumnfQIqhd.jpg")
        self.assertEqual(
            details["poster_url"],
            "https://image.tmdb.org/t/p/w500/1SbKjtoRKIpVQG5iYnumnfQIqhd.jpg",
        )

    def test_missing_tv_poster_lookup_keeps_media_type_and_title(self):
        class CaptureTMDBService:
            def __init__(self):
                self.queries = []

            def get_movie_artworks(self, movies):
                self.queries.extend(movies)
                return [{} for _movie in movies]

        service = CaptureTMDBService()
        _resolve_artworks_fast(
            [{
                "tmdb_id": "313101",
                "title": "Musafir Cafe",
                "original_title": "मुसाफ़िर कैफ़े",
                "year": 2026,
                "media_type": "tv",
                "poster_path": None,
            }],
            service,
        )

        self.assertEqual(len(service.queries), 1)
        self.assertEqual(service.queries[0]["media_type"], "tv")
        self.assertEqual(service.queries[0]["title"], "Musafir Cafe")
        self.assertEqual(service.queries[0]["year"], 2026)
        self.assertEqual(
            _movie_details({"tmdb_id": 20453.0})["tmdb_id"],
            "20453",
        )

    def test_movie_details_never_copies_poster_into_backdrop(self):
        details = _movie_details(
            {
                "movie_id": "imdb:tt1187043",
                "poster_path": "/poster.jpg",
                "poster_url": "https://image.tmdb.org/t/p/w500/poster.jpg",
            },
            {
                "poster_path": "/poster.jpg",
                "poster_url": "https://image.tmdb.org/t/p/w500/poster.jpg",
                "backdrop_path": None,
                "backdrop_url": None,
            },
        )

        self.assertEqual(details["poster_path"], "/poster.jpg")
        self.assertEqual(details["poster_url"], "https://image.tmdb.org/t/p/w500/poster.jpg")
        self.assertIsNone(details["backdrop_path"])
        self.assertIsNone(details["backdrop_url"])

    def test_api_recommendation_options_and_validation(self):
        seed_index = self.recommender.find_movie("3 Idiots", year=2009)
        movie_id = self.recommender.keys[seed_index]
        response = self.client.post(
            "/api/recommend",
            json={
                "movie_id": movie_id,
                "n": 5,
                "language": "Hindi",
                "language_mode": "strict",
                "diversify": True,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertGreater(response.json["count"], 0)
        self.assertTrue(
            all(
                "Hindi" in movie["Language"].split(", ")
                for movie in response.json["recommendations"]
            )
        )

        invalid = self.client.post("/api/recommend", json={"movie_id": "missing"})
        self.assertEqual(invalid.status_code, 404)
        self.assertIn("error", invalid.json)

        bad_query = self.client.get("/api/movies/search")
        self.assertEqual(bad_query.status_code, 400)
        self.assertIn("error", bad_query.json)

    def test_api_rejects_invalid_options(self):
        seed_index = self.recommender.find_movie("Avatar", year=2009)
        movie_id = self.recommender.keys[seed_index]
        invalid_bodies = [
            {"movie_id": movie_id, "n": 0},
            {"movie_id": movie_id, "language_mode": "unknown"},
            {"movie_id": movie_id, "language": "Not A Language"},
        ]
        for body in invalid_bodies:
            with self.subTest(body=body):
                response = self.client.post("/api/recommend", json=body)
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.json)

        invalid_limit = self.client.get("/api/movies/search?q=Avatar&limit=1000")
        self.assertEqual(invalid_limit.status_code, 400)

    def test_api_languages_and_balanced_multi_language_recommendations(self):
        response = self.client.get("/api/languages")
        self.assertEqual(response.status_code, 200)
        language_rows = response.json["languages"]
        names = [row["name"] for row in language_rows]
        self.assertEqual(len(names), len(set(names)))
        self.assertTrue(all(row["id"] == row["name"] for row in language_rows))

        response = self.client.post(
            "/api/recommend",
            json={
                "movie_id": "tmdb:19995",
                "n": 10,
                "languages": ["hindi", "tamil"],
                "language_mode": "strict",
                "language_balance": True,
                "diversify": True,
            },
        )
        self.assertEqual(response.status_code, 200, response.json)
        results = response.json["recommendations"]
        self.assertEqual(response.json["count"], 10)
        self.assertEqual(len({result["Movie_ID"] for result in results}), 10)
        language_values = [result["Language"].split(", ") for result in results]
        self.assertTrue(all({"Hindi", "Tamil"} & set(languages) for languages in language_values))
        for language in ("Hindi", "Tamil"):
            self.assertGreaterEqual(
                sum(language in values for values in language_values),
                5,
            )

    def test_api_validates_multi_language_parameters(self):
        invalid_bodies = [
            {"movie_id": "tmdb:19995", "languages": "Hindi"},
            {"movie_id": "tmdb:19995", "languages": ["Klingon"]},
            {"movie_id": "tmdb:19995", "languages": ["Hindi"] * 6},
            {"movie_id": "tmdb:19995", "languages": ["Hindi"], "language_balance": True},
        ]
        for payload in invalid_bodies:
            with self.subTest(payload=payload):
                response = self.client.post("/api/recommend", json=payload)
                self.assertEqual(response.status_code, 400)
                self.assertIn("error", response.json)

    def test_tmdb_lookup_endpoints_and_suggestion_submission(self):
        class FakeTMDBService:
            configured = True

            def search_tmdb_live(self, query):
                if query.casefold() == "kantara":
                    return [{
                        "tmdb_id": 991,
                        "title": query,
                        "year": 2022,
                        "poster_url": None,
                        "media_type": "movie",
                    }]
                return []

            def get_movie_for_suggestion(self, tmdb_id, _media_type="movie"):
                return {"tmdb_id": tmdb_id, "title": "Suggested Film"}

            def get_movie_artwork(
                self, tmdb_id=None, imdb_id=None, title=None, year=None,
                media_type="movie", original_title=None,
            ):
                return {}

            def get_movie_artworks(self, movies):
                return [{} for _movie in movies]

        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            log_path = Path(directory) / "suggestions.jsonl"
            client = create_app(
                self.recommender,
                tmdb_service=FakeTMDBService(),
                suggestions_log=log_path,
            ).test_client()
            search = client.get("/api/tmdb/search?q=Kantara")
            self.assertEqual(search.status_code, 200)
            self.assertEqual(search.json["results"][0]["tmdb_id"], 991)
            details = client.get("/api/tmdb/movie/991")
            self.assertEqual(details.status_code, 200)
            self.assertEqual(details.json["title"], "Suggested Film")

            with patch("backend.app.send_email", return_value=False):
                submitted = client.post(
                    "/api/suggestions",
                    json={"title": "New Film", "year": 2022, "contact_email": "a@example.com"},
                )
                duplicate = client.post(
                    "/api/suggestions",
                    json={"title": "new film", "year": 2022},
                )
            self.assertEqual(submitted.status_code, 201)
            self.assertEqual(submitted.json["status"], "received")
            self.assertEqual(duplicate.status_code, 200)
            self.assertEqual(duplicate.json["status"], "duplicate")
            self.assertTrue(log_path.is_file())

            exists = client.post(
                "/api/suggestions",
                json={"title": "Avatar", "tmdb_id": 19995},
            )
            self.assertEqual(exists.status_code, 200)
            self.assertEqual(exists.json["status"], "exists")
            self.assertEqual(exists.json["movie_id"], "tmdb:19995")

    def test_suggestion_save_failure_returns_a_friendly_error(self):
        client = create_app(
            self.recommender,
            tmdb_service=OfflineTMDBService(),
        ).test_client()
        with (
            patch("backend.app.save_suggestion", side_effect=OSError("disk unavailable")),
            patch("backend.app.send_email", return_value=True) as send_email,
        ):
            response = client.post(
                "/api/suggestions",
                json={"title": "Mail-delivered Film"},
            )

        self.assertEqual(response.status_code, 500)
        self.assertIn("could not be saved", response.json["error"])
        self.assertNotIn("disk unavailable", response.json["error"])
        send_email.assert_not_called()

    def test_tmdb_routes_report_upstream_rate_limit(self):
        class RateLimitedTMDBService:
            configured = True

            def search_tmdb_live(self, _query):
                raise TMDBServiceError("TMDB rate limit reached.", 429)

        client = create_app(self.recommender, tmdb_service=RateLimitedTMDBService()).test_client()
        response = client.get("/api/tmdb/search?q=Kantara")
        self.assertEqual(response.status_code, 429)
        self.assertIn("rate limit", response.json["error"].lower())


if __name__ == "__main__":
    unittest.main()
