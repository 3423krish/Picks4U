import json
import pickle
import sqlite3
import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from scipy import sparse

from backend import catalog_additions
from backend.catalog_additions import (
    FeatureMatrixMismatchError,
    add_movie_to_catalogue,
    append_persisted_feature_rows,
    recommendations_for_new_movie,
)
from backend.app import create_app
from backend.model_loader import KEEP_COLUMNS, _load_from_sqlite_and_artifacts
from backend.recommender import MovieRecommender, build_feature_matrices, prepare_catalogue
from backend.tmdb_service import TMDBServiceError
from scripts import build_database


def catalogue_row(movie_id, tmdb_id, title, overview, keywords, cast, director):
    row = {column: None for column in KEEP_COLUMNS}
    row.update({
        "movie_id": movie_id,
        "source_primary": "tmdb",
        "tmdb_id": tmdb_id,
        "imdb_id": None,
        "title": title,
        "original_title": title,
        "year": 2020,
        "release_date": "2020-01-01",
        "runtime": 100,
        "genres": "Drama|Adventure",
        "genres_recommender": "Drama|Adventure",
        "keywords": keywords,
        "overview": overview,
        "tagline": "",
        "director": director,
        "directors": director,
        "directors_recommender": director,
        "cast_top10": cast,
        "cast_recommender": cast,
        "languages_available": "English",
        "primary_language": "English",
        "rating": 7.0,
        "votes": 300,
        "poster_path": None,
        "recsys_query_ok": True,
        "recsys_candidate_default": True,
    })
    return row


class CatalogAdditionTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory(
            dir=Path(__file__).parent
        )
        self.addCleanup(self.temporary_directory.cleanup)
        self.directory = Path(self.temporary_directory.name)
        source = pd.DataFrame([
            catalogue_row(
                "tmdb:1", 1, "Space Family", "space family adventure story",
                "family|friendship", "Actor One", "Director One",
            ),
            catalogue_row(
                "tmdb:2", 2, "Family Adventure", "space family drama story",
                "family|friendship", "Actor Two", "Director Two",
            ),
        ], columns=KEEP_COLUMNS)
        self.prepared = prepare_catalogue(source)
        self.vectorizers, self.matrices = build_feature_matrices(self.prepared)
        self.engine = MovieRecommender(
            self.prepared,
            self.matrices,
            self.vectorizers,
        )
        self.database_path = self.directory / "catalogue.db"
        with patch.object(build_database, "DB_PATH", str(self.database_path)):
            build_database.build_sqlite(self.prepared)
        self.added_path = self.directory / "movies_added.csv"
        self.movie = {
            "tmdb_id": 777,
            "imdb_id": "tt7777777",
            "title": "New Space Family",
            "original_title": "New Space Family",
            "year": 2024,
            "release_date": "2024-01-01",
            "runtime": 110,
            "genres": ["Drama", "Adventure"],
            "languages": ["English"],
            "primary_language": "English",
            "overview": "space family adventure story",
            "tagline": "",
            "keywords": ["family", "friendship"],
            "directors": ["Director Three"],
            "cast": ["Actor Three"],
            "rating": 7.5,
            "votes": 500,
            "poster_path": "/new-poster.jpg",
        }

    def test_persists_metadata_and_transformed_rows_and_is_idempotent(self):
        updated, status, movie_id = add_movie_to_catalogue(
            self.engine,
            self.movie,
            self.database_path,
            self.added_path,
        )

        self.assertEqual((status, movie_id), ("added", "tmdb:777"))
        self.assertEqual(updated.N, self.engine.N + 1)
        self.assertEqual(updated.m.iloc[-1]["title"], self.movie["title"])
        self.assertEqual(len(recommendations_for_new_movie(updated, movie_id)), 2)

        with sqlite3.connect(self.database_path) as connection:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM movies").fetchone()[0],
                3,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM movie_feature_rows"
                ).fetchone()[0],
                1,
            )

        added = pd.read_csv(self.added_path)
        self.assertEqual(added["tmdb_id"].astype(int).tolist(), [777])
        restored = append_persisted_feature_rows(
            pd.DataFrame(index=range(3)),
            self.matrices,
            self.database_path,
        )
        for block in self.matrices:
            self.assertEqual(restored[block].shape, updated.X[block].shape)
            self.assertEqual(
                (restored[block][-1] != updated.X[block][-1]).nnz,
                0,
            )

        duplicate_engine, duplicate_status, duplicate_id = add_movie_to_catalogue(
            updated,
            self.movie,
            self.database_path,
            self.added_path,
        )
        self.assertIs(duplicate_engine, updated)
        self.assertEqual((duplicate_status, duplicate_id), ("exists", "tmdb:777"))

    def test_rebuilds_stale_feature_model_before_addition(self):
        artifact_directory = self.directory / "artifacts"
        artifact_directory.mkdir()
        saved_vectorizers = dict(self.vectorizers)
        saved_vectorizers["cast"] = saved_vectorizers["director"]
        with (artifact_directory / "feature_vectorizers.pkl").open("wb") as handle:
            pickle.dump(saved_vectorizers, handle)
        self.engine.X["cast"] = sparse.hstack(
            [
                self.engine.X["cast"],
                sparse.csr_matrix((self.engine.N, 1), dtype="float32"),
            ],
            format="csr",
        )

        with patch.object(
            catalog_additions.model_loader,
            "DEFAULT_ARTIFACTS_DIR",
            artifact_directory,
        ):
            updated, status, movie_id = add_movie_to_catalogue(
                self.engine,
                self.movie,
                self.database_path,
                self.added_path,
            )

        self.assertEqual((status, movie_id), ("added", "tmdb:777"))
        self.assertEqual(updated.X["cast"].shape[1], len(updated.vecs["cast"].vocabulary_))
        with sqlite3.connect(self.database_path) as connection:
            vectors_json = connection.execute(
                "SELECT vectors_json FROM movie_feature_rows WHERE uid = 2"
            ).fetchone()[0]
        self.assertEqual(json.loads(vectors_json)["cast"]["width"], updated.X["cast"].shape[1])

        for block, matrix in self.matrices.items():
            sparse.save_npz(artifact_directory / f"X_{block}.npz", matrix)
        with patch.object(
            catalog_additions.model_loader,
            "DEFAULT_ARTIFACTS_DIR",
            artifact_directory,
        ):
            restored = _load_from_sqlite_and_artifacts(
                self.database_path,
                artifact_directory,
            )
        self.assertEqual(restored.N, 3)
        self.assertTrue(all(
            restored.X[block].shape[1] == len(restored.vecs[block].vocabulary_)
            for block in restored.X
        ))

        stale_matrices = dict(self.matrices)
        stale_matrices["cast"] = sparse.hstack(
            [
                stale_matrices["cast"],
                sparse.csr_matrix((self.engine.N, 1), dtype="float32"),
            ],
            format="csr",
        )
        with self.assertRaises(FeatureMatrixMismatchError):
            append_persisted_feature_rows(
                pd.DataFrame(index=range(3)),
                stale_matrices,
                self.database_path,
            )

    def test_persists_selected_tv_media_type_and_series_metadata(self):
        series = {
            **self.movie,
            "media_type": "tv",
            "number_of_seasons": 2,
            "number_of_episodes": 16,
        }
        updated, status, movie_id = add_movie_to_catalogue(
            self.engine,
            series,
            self.database_path,
            self.added_path,
        )

        self.assertEqual((status, movie_id), ("added", "tmdb:777"))
        self.assertEqual(updated.m.iloc[-1]["media_type"], "tv")
        self.assertEqual(updated.m.iloc[-1]["number_of_seasons"], 2)
        with sqlite3.connect(self.database_path) as connection:
            row = connection.execute(
                "SELECT media_type, number_of_seasons, number_of_episodes "
                "FROM movies WHERE tmdb_id = '777'"
            ).fetchone()
        self.assertEqual(row, ("tv", 2, 16))

    def test_suggestion_submission_adds_tmdb_movies_and_keeps_search_local(self):
        class FakeTMDBService:
            configured = True

            def __init__(self, movie):
                self.movie = movie
                self.movie_requests = 0
                self.live_search_requests = 0

            def get_movie_for_suggestion(self, tmdb_id, media_type="movie"):
                self.movie_requests += 1
                return {
                    **self.movie,
                    "tmdb_id": tmdb_id,
                    "media_type": media_type,
                }

            def search_tmdb_live(self, _query):
                self.live_search_requests += 1
                return []

        service = FakeTMDBService(self.movie)
        suggestions_log = self.directory / "suggestions.jsonl"
        app = create_app(
            self.engine,
            tmdb_service=service,
            suggestions_log=suggestions_log,
        )
        app.config["MOVIE_DB_PATH"] = self.database_path
        app.config["MOVIE_ADDED_PATH"] = str(self.added_path)
        client = app.test_client()
        add_started = threading.Event()
        resume_add = threading.Event()

        def delayed_add(*args):
            add_started.set()
            if not resume_add.wait(timeout=5):
                raise TimeoutError("The test did not release background catalog processing.")
            return add_movie_to_catalogue(*args)

        with patch("backend.app.add_movie_to_catalogue", side_effect=delayed_add):
            response = client.post(
                "/api/suggestions",
                json={
                    "title": self.movie["title"],
                    "tmdb_id": self.movie["tmdb_id"],
                    "media_type": "movie",
                    "autofilled": True,
                },
            )
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json["status"], "processing")
            self.assertIn("job_id", response.json)
            self.assertTrue(add_started.wait(timeout=5))
            resume_add.set()
        app.config["CATALOGUE_EXECUTOR"].shutdown(wait=True)
        self.assertTrue(suggestions_log.is_file())
        job_status = client.get(
            f"/api/suggestions/jobs/{response.json['job_id']}"
        )
        self.assertEqual(job_status.status_code, 200)
        self.assertEqual(job_status.json["status"], "completed")

        duplicate = client.post(
            "/api/suggestions",
            json={
                "title": self.movie["title"],
                "tmdb_id": self.movie["tmdb_id"],
                "autofilled": True,
            },
        )
        self.assertEqual(duplicate.json["status"], "exists")
        self.assertEqual(service.movie_requests, 1)

        search = client.get("/api/movies/search?q=New%20Space%20Family")
        self.assertEqual(search.status_code, 200)
        self.assertEqual(search.json["movies"][0]["movie_id"], "tmdb:777")
        self.assertEqual(service.live_search_requests, 0)

    def test_tmdb_failure_returns_friendly_error_without_saving_a_suggestion(self):
        class OfflineTMDBService:
            configured = True

            def get_movie_for_suggestion(self, _tmdb_id, _media_type="movie"):
                raise TMDBServiceError("upstream unavailable", 503)

        app = create_app(self.engine, tmdb_service=OfflineTMDBService())
        app.config["MOVIE_DB_PATH"] = self.database_path
        app.config["MOVIE_ADDED_PATH"] = str(self.added_path)
        response = app.test_client().post(
            "/api/suggestions",
            json={"title": "Missing Film", "tmdb_id": 888, "autofilled": True},
        )
        self.assertEqual(response.status_code, 202)
        app.config["CATALOGUE_EXECUTOR"].shutdown(wait=True)
        job_status = app.test_client().get(
            f"/api/suggestions/jobs/{response.json['job_id']}"
        )
        self.assertEqual(job_status.json["status"], "failed")
        self.assertFalse(self.added_path.exists())

    def test_title_only_suggestion_is_saved_for_manual_review(self):
        class TitleLookupTMDB:
            configured = True

            def __init__(self, movie):
                self.movie = movie

        app = create_app(self.engine, tmdb_service=TitleLookupTMDB(self.movie))
        app.config["MOVIE_DB_PATH"] = self.database_path
        app.config["MOVIE_ADDED_PATH"] = str(self.added_path)
        app.config["SUGGESTIONS_LOG"] = self.directory / "suggestions.jsonl"
        response = app.test_client().post(
            "/api/suggestions",
            json={"title": self.movie["title"]},
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["status"], "received")
        self.assertEqual(
            response.json["message"],
            "Thanks for your Suggestion! We'll add this after confirming it.",
        )
        app.config["CATALOGUE_EXECUTOR"].shutdown(wait=True)
        self.assertNotIn("tmdb:777", app.config["MOVIE_RECOMMENDER"].id_to_index)

    def test_tmdb_catalog_failure_keeps_the_suggestion_for_review(self):
        class FakeTMDBService:
            configured = True

            def __init__(self, movie):
                self.movie = movie

            def get_movie_for_suggestion(self, tmdb_id, media_type="movie"):
                return {
                    **self.movie,
                    "tmdb_id": tmdb_id,
                    "media_type": media_type,
                }

        app = create_app(
            self.engine,
            tmdb_service=FakeTMDBService(self.movie),
            suggestions_log=self.directory / "suggestions.jsonl",
        )
        app.config["MOVIE_DB_PATH"] = self.database_path
        app.config["MOVIE_ADDED_PATH"] = str(self.added_path)
        with (
            patch("backend.app.add_movie_to_catalogue", side_effect=ValueError("database mismatch")),
            patch("backend.app.send_email", return_value=False) as send_email,
        ):
            response = app.test_client().post(
                "/api/suggestions",
                json={
                    "title": self.movie["title"],
                    "tmdb_id": self.movie["tmdb_id"],
                    "media_type": "movie",
                },
            )
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json["status"], "processing")
            app.config["CATALOGUE_EXECUTOR"].shutdown(wait=True)

        status = app.test_client().get(
            f"/api/suggestions/jobs/{response.json['job_id']}"
        )
        self.assertEqual(status.json["status"], "failed")

        self.assertTrue((self.directory / "suggestions.jsonl").is_file())
        send_email.assert_called_once()

    def test_sqlite_model_saves_its_reconstructed_feature_vectorizers(self):
        sqlite_engine = MovieRecommender(self.prepared, self.matrices, {})
        artifact_directory = self.directory / "artifacts"
        with patch(
            "backend.catalog_additions.model_loader.DEFAULT_ARTIFACTS_DIR",
            artifact_directory,
        ):
            updated, status, _movie_id = add_movie_to_catalogue(
                sqlite_engine,
                self.movie,
                self.database_path,
                self.added_path,
            )

        self.assertEqual(status, "added")
        self.assertEqual(updated.N, 3)
        self.assertTrue((artifact_directory / "feature_vectorizers.pkl").is_file())


if __name__ == "__main__":
    unittest.main()
