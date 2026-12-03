import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.soundtrack_service import (
    SoundtrackService,
    _tv_album_base_title,
    _tv_album_title_match,
)


class SoundtrackServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.db_path = Path(self.temporary_directory.name) / "soundtracks.db"
        self.service = SoundtrackService(self.db_path)

    def test_tv_album_scoring_requires_exact_title_and_nearby_release_year(self):
        series_album = {
            "collectionName": "Musafir Cafe (Original Series Soundtrack)",
            "releaseDate": "2026-07-24T00:00:00Z",
            "trackCount": 8,
        }
        old_partial_title = {
            "collectionName": "Musafir (Original Motion Picture Soundtrack)",
            "releaseDate": "2004-01-01T00:00:00Z",
            "trackCount": 20,
        }
        wrong_media_type = {
            "collectionName": "Musafir Cafe (Original Motion Picture Soundtrack)",
            "releaseDate": "2026-01-01T00:00:00Z",
            "trackCount": 12,
        }
        old_reissue = {
            "collectionName": "Musafir Cafe (Original Series Soundtrack)",
            "releaseDate": "2004-01-01T00:00:00Z",
            "trackCount": 12,
        }
        scam_1992_album = {
            "collectionName": "Scam 1992 Original Soundtrack",
            "releaseDate": "2021-01-01T00:00:00Z",
            "trackCount": 1,
        }
        scam_partial_title = {
            "collectionName": "Scam Original Soundtrack",
            "releaseDate": "2021-01-01T00:00:00Z",
            "trackCount": 1,
        }

        self.assertGreater(
            self.service._album_score(series_album, "Musafir Cafe", "2026", "tv"),
            11.5,
        )
        self.assertEqual(
            self.service._album_score(old_partial_title, "Musafir Cafe", "2026", "tv"),
            -1.0,
        )
        self.assertLess(
            self.service._album_score(wrong_media_type, "Musafir Cafe", "2026", "tv"),
            11.5,
        )
        self.assertEqual(
            self.service._album_score(old_reissue, "Musafir Cafe", "2026", "tv"),
            -1.0,
        )
        self.assertGreater(
            self.service._album_score(scam_1992_album, "Scam 1992", "2020", "tv"),
            11.5,
        )
        self.assertEqual(
            self.service._album_score(scam_partial_title, "Scam 1992", "2020", "tv"),
            -1.0,
        )

    def test_tv_album_suffixes_subtitles_and_season_extensions_match_full_titles(self):
        matching_albums = [
            ("Mirzapur", "Mirzapur", "2020", "2020"),
            ("Mirzapur (Original Soundtrack)", "Mirzapur", "2020", "2021"),
            ("Mirzapur [OST]", "Mirzapur", "2020", "2020"),
            ("Mirzapur (Original Series Soundtrack)", "Mirzapur", "2020", "2020"),
            ("Mirzapur (TV Soundtrack)", "Mirzapur", "2020", "2020"),
            (
                "Scam 1992 (Original Score)",
                "Scam 1992: The Harshad Mehta Story",
                "2020",
                "2020",
            ),
            (
                "Scam 1992: The Harshad Mehta Story (Original Soundtrack)",
                "Scam 1992",
                "2020",
                "2020",
            ),
            (
                "Stranger Things (Music from the Netflix Series)",
                "Stranger Things",
                "2016",
                "2016",
            ),
            (
                "Stranger Things: Soundtrack from the Netflix Series, Season 4",
                "Stranger Things",
                "2016",
                "2022",
            ),
            ("Stranger Things, Vol. 1 (OST)", "Stranger Things", "2016", "2017"),
            ("Stranger Things 4 (Original Soundtrack)", "Stranger Things", "2016", "2022"),
            ("Stranger Things Season 1", "Stranger Things", "2016", "2015"),
            ("Stranger Things Vol. 1", "Stranger Things", "2016", "2024"),
        ]
        for collection_name, series_title, first_air_year, release_year in matching_albums:
            with self.subTest(collection_name=collection_name):
                score = self.service._album_score(
                    {
                        "collectionName": collection_name,
                        "releaseDate": f"{release_year}-01-01",
                    },
                    series_title,
                    first_air_year,
                    "tv",
                )
                self.assertGreaterEqual(score, 11.5)

    def test_subtitle_series_title_matches_its_short_album_without_partial_collisions(self):
        self.assertEqual(
            _tv_album_title_match(
                "Scam 1992: The Harshad Mehta Story",
                "Scam 1992 (Original Score)",
            ),
            (True, False),
        )
        self.assertEqual(
            _tv_album_title_match("Musafir Cafe", "Musafir (Original Soundtrack)"),
            (False, False),
        )

        rejected_albums = [
            ("Stranger Things 4", "Stranger Things", "2016", "2025"),
            ("Stranger Things Season 1", "Stranger Things", "2016", "2014"),
            ("Scam", "Scam 1992", "2020", "2020"),
        ]
        for collection_name, series_title, first_air_year, release_year in rejected_albums:
            with self.subTest(collection_name=collection_name):
                self.assertEqual(
                    self.service._album_score(
                        {
                            "collectionName": collection_name,
                            "releaseDate": f"{release_year}-01-01",
                        },
                        series_title,
                        first_air_year,
                        "tv",
                    ),
                    -1.0,
                )

    def test_tv_album_base_strips_series_soundtrack_suffixes(self):
        examples = [
            ("Mirzapur (Original Series Soundtrack)", "mirzapur"),
            ("Scam 1992 (Original Soundtrack)", "scam 1992"),
            ("Stranger Things [OST]", "stranger things"),
            (
                "Stranger Things (Music from the Netflix Series)",
                "stranger things",
            ),
            (
                "Stranger Things (A Netflix Original Series Soundtrack)",
                "stranger things",
            ),
            (
                "Stranger Things (Music from the Netflix Original Series)",
                "stranger things",
            ),
            ("Scam 1992 (Original Score)", "scam 1992"),
            ("Stranger Things (Television Soundtrack)", "stranger things"),
            (
                'Scam 1992 (From "Scam 1992: The Harshad Mehta Story")',
                "scam 1992",
            ),
            (
                "Stranger Things: Soundtrack from the Netflix Series, Season 4",
                "stranger things season 4",
            ),
            ("Stranger Things 3 (Original Score from the Netflix Original Series)", "stranger things 3"),
            ("Stranger Things Season 4 (Original Series Soundtrack)", "stranger things season 4"),
        ]
        for collection_name, expected_base in examples:
            with self.subTest(collection_name=collection_name):
                self.assertEqual(_tv_album_base_title(collection_name), expected_base)

    def test_tv_album_search_uses_series_queries_and_selects_the_exact_current_series(self):
        series_album = {
            "collectionId": 2,
            "collectionName": "Musafir Cafe (Original Series Soundtrack)",
            "releaseDate": "2026-07-24T00:00:00Z",
            "trackCount": 8,
        }
        old_movie_album = {
            "collectionId": 1,
            "collectionName": "Musafir (Original Motion Picture Soundtrack)",
            "releaseDate": "2004-01-01T00:00:00Z",
            "trackCount": 20,
        }
        with patch.object(
            self.service,
            "_search",
            return_value=[old_movie_album, series_album],
        ) as search:
            result, country = self.service._matching_album(
                "Musafir Cafe", "2026", "tv"
            )

        self.assertIs(result, series_album)
        self.assertEqual(country, "IN")
        terms = [call.args[0] for call in search.call_args_list]
        self.assertEqual(terms, ["Musafir Cafe Original Series Soundtrack"])
        self.assertFalse(any("Original Motion Picture" in term for term in terms))
        self.assertEqual(
            {call.args[1] for call in search.call_args_list},
            {"IN"},
        )

    def test_tv_album_search_rejects_even_exact_title_motion_picture_soundtracks(self):
        movie_album = {
            "collectionId": 3,
            "collectionName": "Scam 1992 (Original Motion Picture Soundtrack)",
            "releaseDate": "2020-12-01T00:00:00Z",
            "trackCount": 20,
        }
        with patch.object(self.service, "_search", return_value=[movie_album]):
            result, country = self.service._matching_album("Scam 1992", "2020", "tv")

        self.assertIsNone(result)
        self.assertIsNone(country)

    def test_subtitle_tv_search_includes_main_title_and_skips_us_after_strong_in_match(self):
        series_album = {
            "collectionId": 4,
            "collectionName": "Scam 1992 (Original Score)",
            "releaseDate": "2020-12-01T00:00:00Z",
            "trackCount": 16,
        }
        search_calls = []

        def search(term, country, entity, _limit):
            search_calls.append((term, country, entity))
            if country == "IN" and term == "Scam 1992 Original Series Soundtrack":
                return [series_album]
            return []

        with patch.object(self.service, "_search", side_effect=search):
            result, country = self.service._matching_album(
                "Scam 1992: The Harshad Mehta Story", "2020", "tv"
            )

        self.assertIs(result, series_album)
        self.assertEqual(country, "IN")
        self.assertIn(
            ("Scam 1992 Original Series Soundtrack", "IN", "album"),
            search_calls,
        )
        self.assertEqual({call[1] for call in search_calls}, {"IN"})

    def test_tv_exact_title_album_lookup_returns_its_full_tracklist(self):
        album = {
            "collectionId": 733,
            "collectionName": "Arcane Original Soundtrack",
            "releaseDate": "2021-11-20T00:00:00Z",
            "trackCount": 2,
        }
        search_calls = []

        def search(term, country, entity, _limit):
            search_calls.append((term, country, entity))
            if country == "US" and term == "Arcane Original Soundtrack" and entity == "album":
                return [album]
            return []

        lookup_tracks = {
            "results": [
                {"wrapperType": "track", "trackNumber": 1, "trackName": "Track One"},
                {"wrapperType": "track", "trackNumber": 2, "trackName": "Track Two"},
            ]
        }
        with (
            patch.object(self.service, "_search", side_effect=search),
            patch.object(self.service, "_request_json", return_value=lookup_tracks) as lookup,
        ):
            result = self.service._fetch_soundtrack("Arcane", "2021", "tv")

        self.assertEqual(len(result["tracks"]), 2)
        self.assertEqual(
            [track["title"] for track in result["tracks"]],
            ["Track One", "Track Two"],
        )
        self.assertEqual(lookup.call_args.args[0], "https://itunes.apple.com/lookup")
        self.assertEqual(
            lookup.call_args.args[1],
            {"id": 733, "entity": "song", "country": "US"},
        )
        self.assertEqual({call[1] for call in search_calls}, {"IN", "US"})

    def test_movie_album_lookup_keeps_the_existing_default_storefront(self):
        album = {
            "collectionId": 734,
            "collectionName": "Arrival (Original Motion Picture Soundtrack)",
            "releaseDate": "2016-11-11T00:00:00Z",
            "trackCount": 12,
        }
        with (
            patch.object(self.service, "_search", return_value=[album]),
            patch.object(
                self.service,
                "_request_json",
                return_value={"results": []},
            ) as lookup,
        ):
            self.service._fetch_soundtrack("Arrival", "2016", "movie")

        self.assertEqual(
            lookup.call_args.args[1],
            {"id": 734, "entity": "song"},
        )

    def test_tv_song_fallback_rejects_partial_and_motion_picture_matches(self):
        wrong_track = {
            "wrapperType": "track",
            "collectionName": "Musafir (Original Motion Picture Soundtrack)",
            "releaseDate": "2004-01-01T00:00:00Z",
            "trackName": "Musafir",
        }
        series_track = {
            "wrapperType": "track",
            "collectionName": "Musafir Cafe (Music from the Series)",
            "releaseDate": "2026-07-24T00:00:00Z",
            "trackName": "A Journey",
            "trackNumber": 1,
        }
        second_series_track = {
            "wrapperType": "track",
            "collectionName": "Musafir Cafe (Music from the Series)",
            "releaseDate": "2026-07-24T00:00:00Z",
            "trackName": "Another Journey",
            "trackNumber": 2,
        }

        def search(_term, country, entity, _limit):
            if entity != "song":
                return []
            if country == "IN":
                return [wrong_track, series_track]
            return [wrong_track, second_series_track]

        with patch.object(self.service, "_search", side_effect=search) as search_mock:
            result = self.service._fetch_soundtrack("Musafir Cafe", "2026", "tv")

        self.assertEqual(
            [track["title"] for track in result["tracks"]],
            ["A Journey", "Another Journey"],
        )
        self.assertEqual(
            {call.args[1] for call in search_mock.call_args_list if call.args[2] == "song"},
            {"IN", "US"},
        )
        self.assertTrue(any("Original Series Soundtrack" in call.args[0] for call in search_mock.call_args_list))

    def test_media_type_separates_cache_entries_and_legacy_movie_cache_still_reads(self):
        calls = []

        def fetch(title, year, media_type):
            calls.append((title, year, media_type))
            return {"album": {"title": media_type}, "tracks": []}

        with patch.object(self.service, "_fetch_soundtrack", side_effect=fetch):
            movie = self.service.get_movie_songs("shared-id", "Same Title", 2024)
            series = self.service.get_movie_songs(
                "shared-id", "Same Title", 2024, media_type="tv"
            )
            self.service.get_movie_songs("shared-id", "Same Title", 2024)
            self.service.get_movie_songs(
                "shared-id", "Same Title", 2024, media_type="tv"
            )

        self.assertEqual(movie["album"]["title"], "movie")
        self.assertEqual(series["album"]["title"], "tv")
        self.assertEqual(calls, [("Same Title", "2024", "movie"), ("Same Title", "2024", "tv")])

        legacy_payload = {
            "movie_id": "legacy-movie",
            "album": {"title": "Previously cached"},
            "tracks": [],
        }
        with sqlite3.connect(str(self.db_path)) as connection:
            connection.execute(
                "INSERT INTO movie_soundtracks (movie_id, payload_json, fetched_at) VALUES (?, ?, ?)",
                ("legacy-movie", json.dumps(legacy_payload), "2026-01-01T00:00:00+00:00"),
            )
        with patch.object(self.service, "_fetch_soundtrack") as fetch:
            cached = self.service.get_movie_songs("legacy-movie", "Legacy title")

        self.assertEqual(cached, legacy_payload)
        fetch.assert_not_called()

        with patch.object(
            self.service,
            "_fetch_soundtrack",
            return_value={"album": {"title": "TV result"}, "tracks": []},
        ) as fetch:
            series = self.service.get_movie_songs(
                "legacy-movie", "Legacy title", media_type="tv"
            )

        self.assertEqual(series["album"]["title"], "TV result")
        fetch.assert_called_once_with("Legacy title", None, "tv")

    def test_stale_series_cache_is_deleted_before_new_lookup(self):
        movie_id = "tv:313101"
        stale_cache_keys = (
            f"tv:{movie_id}",
            f"tv:ost-v4:{movie_id}",
            f"tv:ost-v3:{movie_id}",
            f"tv:ost-v2:{movie_id}",
        )
        stale_payload = {
            "movie_id": movie_id,
            "album": None,
            "tracks": [],
        }
        single_track_payload = {
            "movie_id": movie_id,
            "album": None,
            "tracks": [{"title": "Stale single track"}],
        }
        with sqlite3.connect(str(self.db_path)) as connection:
            connection.execute(
                """
                CREATE TABLE movie_soundtracks (
                    movie_id TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    fetched_at TEXT NOT NULL
                )
                """
            )
            for index, cache_key in enumerate(stale_cache_keys):
                payload = stale_payload if index != 3 else single_track_payload
                connection.execute(
                    "INSERT INTO movie_soundtracks (movie_id, payload_json, fetched_at) VALUES (?, ?, ?)",
                    (
                        cache_key,
                        json.dumps(payload),
                        "2026-01-01T00:00:00+00:00",
                    ),
                )
        with patch.object(
            self.service,
            "_fetch_soundtrack",
            return_value={"album": {"title": "Original Series Soundtrack"}, "tracks": [{"title": "Theme"}]},
        ) as fetch:
            result = self.service.get_movie_songs(
                movie_id, "Musafir Cafe", 2026, media_type="tv"
            )
            cached = self.service.get_movie_songs(
                movie_id, "Musafir Cafe", 2026, media_type="tv"
            )

        self.assertEqual(result["tracks"], [{"title": "Theme"}])
        self.assertEqual(cached, result)
        fetch.assert_called_once_with("Musafir Cafe", "2026", "tv")
        with sqlite3.connect(str(self.db_path)) as connection:
            stale_rows = connection.execute(
                "SELECT movie_id FROM movie_soundtracks WHERE movie_id IN (?, ?, ?, ?)",
                stale_cache_keys,
            ).fetchall()
        self.assertEqual(stale_rows, [])


if __name__ == "__main__":
    unittest.main()
