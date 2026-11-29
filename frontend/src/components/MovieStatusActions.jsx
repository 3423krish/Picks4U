import { useState } from 'react'
import { useUserMovies } from '../context/AuthContext.jsx'

function MovieStatusActions({ movie }) {
  const { libraryStatus, movieStatuses, pendingMovieIds, toggleMovieStatus, user } = useUserMovies()
  const [error, setError] = useState('')
  const movieId = String(movie.movie_id ?? movie.Movie_ID ?? '')
  const currentStatus = movieStatuses.get(movieId)
  const isPending = pendingMovieIds.includes(movieId) || (user && libraryStatus !== 'success')

  async function toggle(status) {
    setError('')
    try {
      await toggleMovieStatus({ ...movie, movie_id: movieId }, status)
    } catch (toggleError) {
      setError(toggleError.message || 'Your movie could not be saved.')
    }
  }

  return (
    <div className="movie-status">
      <div className="movie-status__buttons" aria-label="Save movie to your library">
        <button
          className={`movie-status__button${currentStatus === 'watched' ? ' movie-status__button--active' : ''}`}
          type="button"
          aria-pressed={currentStatus === 'watched'}
          disabled={isPending}
          onClick={() => toggle('watched')}
        >
          ✓ Watched
        </button>
        <button
          className={`movie-status__button${currentStatus === 'watchlist' ? ' movie-status__button--active' : ''}`}
          type="button"
          aria-pressed={currentStatus === 'watchlist'}
          disabled={isPending}
          onClick={() => toggle('watchlist')}
        >
          + Watch Next
        </button>
      </div>
      {error && <span className="movie-status__error" role="alert">{error}</span>}
    </div>
  )
}

export default MovieStatusActions
