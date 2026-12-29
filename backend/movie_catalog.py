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
    return {
        "movie_id": f"tmdb:{movie['tmdb_id']}",
        "tmdb_id": str(movie["tmdb_id"]),
        "imdb_id": movie.get("imdb_id"),
        "title": movie["title"],
        "original_title": movie.get("original_title"),
        "media_type": media_type,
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
        "cast_top10": cast,
        "languages_available": languages,
        "primary_language": movie.get("primary_language"),
        "rating": movie.get("rating"),
        "votes": movie.get("votes"),
        "poster_path": movie.get("poster_path"),
        "query_ok": True,
        "eligible": True,
        "quality": 0,
        "number_of_seasons": movie.get("number_of_seasons"),
        "number_of_episodes": movie.get("number_of_episodes"),
        "is_permanent": True,
        "backdrop_path": movie.get("backdrop_path"),
    }
