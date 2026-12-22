import { useEffect, useState } from 'react'
import MovieArtwork from './MovieArtwork.jsx'
import { imageUrl } from './movieImages.js'
import MovieStatusActions from './MovieStatusActions.jsx'
import MovieSongsModal from './MovieSongsModal.jsx'
import { getMovieSongs } from '../services/api.js'

function hasValue(value) {
  if (Array.isArray(value)) return value.some((item) => hasValue(item))
  if (typeof value === 'number') return Number.isFinite(value)
  return typeof value === 'string' && value.trim() !== '' && value.toLowerCase() !== 'nan'
}

function MovieDetails({ movie, customActionUrl = '' }) {
  const [songsOpen, setSongsOpen] = useState(false)
  const [seriesSongsLookup, setSeriesSongsLookup] = useState(null)
  const backdrop = imageUrl(movie.backdrop_url, 'w1280') || imageUrl(movie.poster_url, 'w1280')
  const isSeries = movie.media_type === 'tv'
  const songsButtonLabel = isSeries ? 'Songs in this series' : 'Songs in this movie'
  const seriesSongsStatus = seriesSongsLookup?.movieId === movie.movie_id
    ? seriesSongsLookup.status
    : 'checking'
  const seriesSongsPayload = seriesSongsLookup?.movieId === movie.movie_id
    ? seriesSongsLookup.data
    : null
  const showSongsButton = !isSeries || seriesSongsStatus !== 'unavailable'
  const songsButtonDisabled = isSeries && seriesSongsStatus === 'checking'
  const movieTitle = typeof movie.title === 'string' ? movie.title.trim() : ''

  useEffect(() => {
    if (!isSeries || !movie.movie_id) return undefined

    const controller = new AbortController()
    getMovieSongs(movie.movie_id, controller.signal, movie.media_type)
      .then((data) => {
        setSeriesSongsLookup({
          movieId: movie.movie_id,
          status: data.tracks.length > 0 ? 'available' : 'unavailable',
          data,
        })
      })
      .catch((error) => {
        if (error.name !== 'AbortError') {
          setSeriesSongsLookup({ movieId: movie.movie_id, status: 'error', data: null })
        }
      })
    return () => controller.abort()
  }, [isSeries, movie.movie_id, movie.media_type])
  const actionUrl = customActionUrl && movieTitle
    ? `${customActionUrl}${movieTitle
      .split(/\s+/)
      .filter(Boolean)
      .map(encodeURIComponent)
      .join('+')}`
    : ''
  const meta = [
    hasValue(movie.year) && { label: 'Year', value: movie.year },
    hasValue(movie.release_date) && { label: 'Release date', value: movie.release_date },
    hasValue(movie.runtime) && Number(movie.runtime) > 0 && { label: 'Runtime', value: `${Math.round(Number(movie.runtime))} min` },
    isSeries && hasValue(movie.number_of_seasons) && { label: 'Seasons', value: movie.number_of_seasons },
    hasValue(movie.rating) && { label: 'Rating', value: `★ ${Number(movie.rating).toFixed(1)}` },
    hasValue(movie.votes) && Number(movie.votes) > 0 && { label: 'Votes', value: Number(movie.votes).toLocaleString() },
    hasValue(movie.primary_language) && { label: 'Primary language', value: movie.primary_language },
    hasValue(movie.director) && { label: 'Director', value: movie.director },
  ].filter(Boolean)

  return (
    <article className="movie-details">
      <div
        className="details-backdrop"
        style={backdrop ? { '--backdrop-image': `url("${backdrop}")` } : undefined}
      />
      <div className="details-content">
        <div className="details-left">
          <div className="details-poster">
            <MovieArtwork
              key={`${movie.movie_id}:${movie.poster_url ?? ''}`}
              url={movie.poster_url}
              title={movie.title}
            />
          </div>
          {actionUrl && (
            <div className="details-actions">
              <a
                className="details-action-button"
                href={actionUrl}
                target="_blank"
                rel="noopener noreferrer"
              >
                View action
              </a>
              {showSongsButton && (
                <button
                  className="details-songs-button"
                  type="button"
                  disabled={songsButtonDisabled}
                  aria-busy={songsButtonDisabled}
                  onClick={() => setSongsOpen(true)}
                >
                  <span aria-hidden="true">♪</span> {songsButtonLabel}
                </button>
              )}
            </div>
          )}
          {!actionUrl && showSongsButton && (
            <button
              className="details-songs-button"
              type="button"
              disabled={songsButtonDisabled}
              aria-busy={songsButtonDisabled}
              onClick={() => setSongsOpen(true)}
            >
              <span aria-hidden="true">♪</span> {songsButtonLabel}
            </button>
          )}
        </div>
        <div className="details-copy">
          <span className="eyebrow">{isSeries ? 'WEB SERIES PROFILE' : 'MOVIE PROFILE'}</span>
          <h2>{movie.title}</h2>
          <MovieStatusActions movie={movie} />
          {hasValue(movie.original_title) && movie.original_title !== movie.title && (
            <p className="details-original">{movie.original_title}</p>
          )}
          {hasValue(movie.tagline) && <p className="details-tagline">&ldquo;{movie.tagline}&rdquo;</p>}
          {hasValue(movie.overview) && <p className="details-overview">{movie.overview}</p>}
          {meta.length > 0 && (
            <dl className="details-meta">
              {meta.map(({ label, value }) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
            </dl>
          )}
          {hasValue(movie.genres) && (
            <div className="details-tags" aria-label="Genres">
              {movie.genres.filter(hasValue).map((genre) => <span key={genre}>{genre}</span>)}
            </div>
          )}
          {hasValue(movie.cast) && (
            <div className="details-people">
              <span>CAST</span>
              <p>{movie.cast.filter(hasValue).join(' · ')}</p>
            </div>
          )}
          {hasValue(movie.languages) && (
            <div className="details-people">
              <span>LANGUAGES</span>
              <p>{movie.languages.filter(hasValue).join(' · ')}</p>
            </div>
          )}
          {hasValue(movie.directors) && movie.directors.length > 1 && (
            <div className="details-people">
              <span>DIRECTORS</span>
              <p>{movie.directors.filter(hasValue).join(' · ')}</p>
            </div>
          )}
        </div>
      </div>
      {songsOpen && (
        <MovieSongsModal
          key={movie.movie_id}
          movie={movie}
          initialData={seriesSongsPayload}
          onClose={() => setSongsOpen(false)}
        />
      )}
    </article>
  )
}

export default MovieDetails
