const API_BASE = '/api'
const tmdbMovieCache = new Map()
const tmdbMovieRequests = new Map()
const TMDB_MOVIE_CACHE_PREFIX = 'picks4u:tmdb:'

function tmdbCacheKey(tmdbId, mediaType) {
  return `${mediaType}:${tmdbId}`
}

function readTmdbMovieCache(tmdbId, mediaType) {
  const key = tmdbCacheKey(tmdbId, mediaType)
  const cachedMovie = tmdbMovieCache.get(key)
  if (cachedMovie) return cachedMovie
  if (typeof window === 'undefined') return null

  const cacheKey = `${TMDB_MOVIE_CACHE_PREFIX}${key}`
  try {
    const storedMovie = window.sessionStorage.getItem(cacheKey)
    if (!storedMovie) return null
    const movie = JSON.parse(storedMovie)
    if (
      movie?.tmdb_id !== tmdbId
      || movie?.media_type !== mediaType
      || typeof movie.title !== 'string'
    ) {
      window.sessionStorage.removeItem(cacheKey)
      return null
    }
    tmdbMovieCache.set(key, movie)
    return movie
  } catch (error) {
    console.warn('TMDB movie session cache could not be read.', error)
    return null
  }
}

function writeTmdbMovieCache(tmdbId, mediaType, movie) {
  const key = tmdbCacheKey(tmdbId, mediaType)
  tmdbMovieCache.set(key, movie)
  if (typeof window === 'undefined') return

  try {
    window.sessionStorage.setItem(`${TMDB_MOVIE_CACHE_PREFIX}${key}`, JSON.stringify(movie))
  } catch (error) {
    console.warn('TMDB movie session cache could not be written.', error)
  }
}

export class ApiError extends Error {
  constructor(message, status) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function request(path, options = {}) {
  let response
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...options,
      headers: {
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
        ...options.headers,
      },
    })
  } catch (error) {
    if (error.name === 'AbortError') throw error
    throw new Error('Unable to reach the movie service. Check that Flask is running and try again.')
  }

  let payload
  try {
    payload = await response.json()
  } catch (error) {
    if (error.name === 'AbortError') throw error
    throw new Error('The movie service returned an invalid response.')
  }

  if (!response.ok) {
    throw new ApiError(
      typeof payload?.error === 'string' ? payload.error : `The request failed (${response.status}).`,
      response.status,
    )
  }
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    throw new Error('The movie service returned an invalid response.')
  }
  return payload
}

export async function searchMovies(query, limit = 20, offset = 0, field = 'all', signal, mediaType = 'movie') {
  if (typeof offset !== 'number') {
    const previousSignal = offset
    offset = Number.isInteger(field) ? field : 0
    field = typeof signal === 'string' ? signal : 'all'
    signal = previousSignal
  } else if (typeof field !== 'string') {
    const previousSignal = field
    field = typeof signal === 'string' ? signal : 'all'
    signal = previousSignal
  }
  const params = new URLSearchParams({
    q: query,
    limit: String(limit),
    offset: String(offset),
    field,
    media_type: mediaType,
  })
  const payload = await request(`/movies?${params}`, { signal })
  const movies = Array.isArray(payload.movies) ? payload.movies : payload.results
  if (!Array.isArray(movies)) throw new Error('Search results were not in the expected format.')
  return {
    movies,
    hasMore: typeof payload.has_more === 'boolean' ? payload.has_more : false,
    nextOffset: Number.isInteger(payload.next_offset) ? payload.next_offset : offset + movies.length,
  }
}

export async function getLiveDiscover(signal) {
  const payload = await request('/live-discover', { signal })
  if (
    typeof payload.available !== 'boolean'
    || !Array.isArray(payload.trending)
    || !Array.isArray(payload.new_movies)
    || !Array.isArray(payload.new_series)
  ) {
    throw new Error('Live discovery results were not in the expected format.')
  }
  return payload
}

export async function getMovieDetails(movieId, signal, mediaType) {
  const params = mediaType ? `?media_type=${encodeURIComponent(mediaType)}` : ''
  const payload = await request(`/movie/${encodeURIComponent(movieId)}${params}`, { signal })
  if (typeof payload.movie_id !== 'string' || typeof payload.title !== 'string') {
    throw new Error('Movie details were not in the expected format.')
  }
  return payload
}

export async function getMovieSongs(movieId, signal, mediaType) {
  const params = mediaType ? `?media_type=${encodeURIComponent(mediaType)}` : ''
  const payload = await request(`/movie/${encodeURIComponent(movieId)}/songs${params}`, { signal })
  if (
    payload.movie_id !== movieId
    || !Array.isArray(payload.tracks)
    || (payload.album !== null && (
      typeof payload.album !== 'object' || Array.isArray(payload.album)
    ))
  ) {
    throw new Error('The soundtrack response was not in the expected format.')
  }
  return payload
}

export async function getRecommendations(movieId, options = {}) {
  const {
    media_type: mediaType = 'same',
    seed_media_type: seedMediaType,
    ...recommendationOptions
  } = options
  const payload = await request('/recommend', {
    method: 'POST',
    body: JSON.stringify({
      movie_id: movieId,
      ...recommendationOptions,
      media_type: mediaType,
      ...(seedMediaType ? { seed_media_type: seedMediaType } : {}),
    }),
  })
  if (!Array.isArray(payload.recommendations)) {
    throw new Error('Recommendations were not in the expected format.')
  }
  return payload.recommendations
}

export async function searchLanguages(signal) {
  const payload = await request('/languages', { signal })
  if (!Array.isArray(payload.languages) || !payload.languages.every((language) => (
    typeof language?.id === 'string'
    && typeof language?.name === 'string'
    && Number.isFinite(language.movies)
    && Number.isFinite(language.recommendable)
  ))) {
    throw new Error('The language list was not in the expected format.')
  }
  return payload.languages
}

export async function tmdbSearch(query, signal) {
  const params = new URLSearchParams({ q: query })
  const payload = await request(`/tmdb/search?${params}`, { signal })
  if (typeof payload.available !== 'boolean' || !Array.isArray(payload.results)) {
    throw new Error('TMDB search results were not in the expected format.')
  }
  return payload
}

export async function checkLocalMovie(identity, signal) {
  const params = new URLSearchParams()
  if (identity.tmdb_id) params.set('tmdb_id', String(identity.tmdb_id))
  if (identity.title) params.set('title', identity.title)
  if (identity.media_type) params.set('media_type', identity.media_type)
  const payload = await request(`/catalogue/check?${params}`, { signal })
  if (typeof payload.exists !== 'boolean') {
    throw new Error('The local catalog check was not in the expected format.')
  }
  return payload
}

export async function tmdbMovie(tmdbId, signal, mediaType = 'movie') {
  const id = Number(tmdbId)
  if (!Number.isInteger(id) || id <= 0 || !['movie', 'tv'].includes(mediaType)) {
    throw new Error('A valid TMDB ID and media type are required.')
  }
  const cachedMovie = readTmdbMovieCache(id, mediaType)
  if (cachedMovie) return cachedMovie

  const key = tmdbCacheKey(id, mediaType)
  const pendingRequest = tmdbMovieRequests.get(key)
  if (pendingRequest) return pendingRequest

  const requestPromise = request(
    `/tmdb/movie/${id}?media_type=${encodeURIComponent(mediaType)}`,
    { signal },
  )
    .then((payload) => {
      if (
        payload.tmdb_id !== id
        || payload.media_type !== mediaType
        || typeof payload.title !== 'string'
      ) {
        throw new Error('TMDB title details were not in the expected format.')
      }
      writeTmdbMovieCache(id, mediaType, payload)
      return payload
    })
    .finally(() => tmdbMovieRequests.delete(key))
  tmdbMovieRequests.set(key, requestPromise)
  return requestPromise
}

export async function submitSuggestion(suggestion) {
  const payload = await request('/suggestions', {
    method: 'POST',
    body: JSON.stringify(suggestion),
  })
  if (!['received', 'exists', 'duplicate', 'added', 'queued', 'processing'].includes(payload.status)) {
    throw new Error('The suggestion response was not in the expected format.')
  }
  if (payload.status === 'processing' && typeof payload.job_id !== 'string') {
    throw new Error('The suggestion job response was not in the expected format.')
  }
  if (
    payload.status === 'added'
    && (typeof payload.movie_id !== 'string' || !Array.isArray(payload.recommendations))
  ) {
    throw new Error('The catalog response was not in the expected format.')
  }
  return payload
}

export async function getSuggestionJobStatus(jobId, signal) {
  const payload = await request(
    `/suggestions/jobs/${encodeURIComponent(jobId)}`,
    { signal },
  )
  if (
    payload.job_id !== jobId
    || !['processing', 'completed', 'failed'].includes(payload.status)
  ) {
    throw new Error('The suggestion status response was not in the expected format.')
  }
  return payload
}
