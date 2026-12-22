from .model_loader import KEEP_COLUMNS


def _names(values):
    if not isinstance(values, (list, tuple)):
        return []
    return [value.strip() for value in values if isinstance(value, str) and value.strip()]


def row_from_tmdb(movie):
    media_type = movie.get("media_type", "movie")
    genres = "|".join(_names(movie.get("genres", [])))
    languages = "|".join(_names(movie.get("languages", [])))
    if not languages and movie.get("primary_language"):
        languages = str(movie["primary_language"]).strip()
    directors = "|".join(_names(movie.get("directors", [])))
    cast = "|".join(_names(movie.get("cast", []))[:10])
    row = {column: None for column in KEEP_COLUMNS}
    row.update({
        "movie_id": f"tmdb:{movie['tmdb_id']}",
        "source_primary": "tmdb",
        "tmdb_id": movie["tmdb_id"],
        "media_type": media_type,
        "number_of_seasons": movie.get("number_of_seasons"),
        "number_of_episodes": movie.get("number_of_episodes"),
        "imdb_id": movie.get("imdb_id"),
        "title": movie["title"],
        "original_title": movie.get("original_title"),
        "year": movie.get("year"),
        "release_date": movie.get("release_date"),
        "runtime": movie.get("runtime"),
        "genres": genres,
        "genres_recommender": genres,
        "keywords": "|".join(_names(movie.get("keywords", []))),
        "overview": movie.get("overview") or "",
        "tagline": movie.get("tagline") or "",
        "director": directors,
        "directors": directors,
        "directors_recommender": directors,
        "cast_top10": cast,
        "cast_recommender": cast,
        "languages_available": languages,
        "primary_language": movie.get("primary_language"),
        "rating": movie.get("rating"),
        "votes": movie.get("votes"),
        "poster_path": movie.get("poster_path"),
        "recsys_query_ok": True,
        "recsys_candidate_default": True,
    })
    return row
