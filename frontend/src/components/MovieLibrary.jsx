import { useEffect, useMemo, useRef, useState } from 'react'
import { getMovieDetails } from '../services/api.js'
import MovieGrid from './MovieGrid.jsx'
import { imageUrl } from './movieImages.js'

const MOVIE_DETAILS_CACHE_KEY = 'picks4u:movie-details-cache:v1'

function readMovieDetailsCache() {
  if (typeof window === 'undefined') return {}

  try {
    const stored = window.localStorage.getItem(MOVIE_DETAILS_CACHE_KEY)
    if (!stored) return {}
    const cache = JSON.parse(stored)
    if (!cache || typeof cache !== 'object' || Array.isArray(cache)) return {}

    return Object.fromEntries(Object.entries(cache).filter(([movieId, movie]) => (
      movie
      && typeof movie === 'object'
      && movie.movie_id === movieId
      && typeof movie.title === 'string'
    )))
  } catch (error) {
    console.warn('Movie detail local cache could not be read.', error)
    return {}
  }
}

function storeMovieDetails(movie) {
  if (typeof window === 'undefined') return

  try {
    const cache = readMovieDetailsCache()
    cache[movie.movie_id] = movie
    window.localStorage.setItem(MOVIE_DETAILS_CACHE_KEY, JSON.stringify(cache))
  } catch (error) {
    console.warn('Movie detail local cache could not be written.', error)
  }
}

function waitForRetry(signal) {
  return new Promise((resolve, reject) => {
    let timer
    const cleanup = () => signal.removeEventListener('abort', handleAbort)
    const handleAbort = () => {
      window.clearTimeout(timer)
      cleanup()
      const error = new Error('Movie detail refresh was cancelled.')
      error.name = 'AbortError'
      reject(error)
    }

    if (signal.aborted) {
      handleAbort()
      return
    }

    timer = window.setTimeout(() => {
      cleanup()
      resolve()
    }, 4000)
    signal.addEventListener('abort', handleAbort, { once: true })
  })
}

function MovieLibrary({
  rows,
  status,
  error,
  onRetry,
  onSelect,
  onBack,
  displayName,
  updateDisplayName,
}) {
  const [activeTab, setActiveTab] = useState('watched')
  const [detailsById, setDetailsById] = useState(readMovieDetailsCache)
  const detailsByIdRef = useRef(detailsById)
  const [detailsStatus, setDetailsStatus] = useState('idle')
  const [detailsError, setDetailsError] = useState('')
  const [detailsAttempt, setDetailsAttempt] = useState(0)
  const [editingName, setEditingName] = useState(false)
  const [name, setName] = useState(displayName)
  const [nameSaving, setNameSaving] = useState(false)
  const [nameError, setNameError] = useState('')
  const uniqueRows = useMemo(
    () => [...new Map(rows.map((row) => [row.movie_id, row])).values()],
    [rows],
  )

  useEffect(() => {
    setName(displayName)
  }, [displayName])

  async function saveName(event) {
    event.preventDefault()
    setNameError('')
    setNameSaving(true)
    try {
      await updateDisplayName(name)
      setEditingName(false)
    } catch (saveError) {
      setNameError(saveError.message || 'Name could not be updated.')
    } finally {
      setNameSaving(false)
    }
  }

  useEffect(() => {
    if (status !== 'success') return undefined

    const controller = new AbortController()
    let active = true
    setDetailsError('')
    const rowsToRefresh = uniqueRows.filter((row) => (
      !detailsByIdRef.current[row.movie_id]
      || !imageUrl(detailsByIdRef.current[row.movie_id].backdrop_url, 'w1280')
    ))
    if (rowsToRefresh.length === 0) {
      setDetailsStatus('success')
      return () => {
        active = false
        controller.abort()
      }
    }

    setDetailsStatus('loading')

    Promise.all(rowsToRefresh.map(async (row) => {
      try {
        let movie
        try {
          movie = await getMovieDetails(row.movie_id, controller.signal)
        } catch (fetchError) {
          if (fetchError.name === 'AbortError') throw fetchError
          await waitForRetry(controller.signal)
          movie = await getMovieDetails(row.movie_id, controller.signal)
        }

        if (!active) return { movie_id: row.movie_id }
        const cachedMovie = detailsByIdRef.current[row.movie_id]
        const resolvedMovie = {
          ...cachedMovie,
          ...movie,
          backdrop_url: imageUrl(movie.backdrop_url, 'w1280')
            ? movie.backdrop_url
            : cachedMovie?.backdrop_url || movie.backdrop_url,
          tmdb_id: movie.tmdb_id || cachedMovie?.tmdb_id || row.tmdb_id || null,
        }
        storeMovieDetails(resolvedMovie)
        detailsByIdRef.current = { ...detailsByIdRef.current, [resolvedMovie.movie_id]: resolvedMovie }
        setDetailsById(detailsByIdRef.current)
        return resolvedMovie
      } catch (fetchError) {
        if (fetchError.name === 'AbortError') throw fetchError
        return { movie_id: row.movie_id, error: fetchError.message }
      }
    }))
      .then((results) => {
        if (!active) return
        const failed = results.filter((movie) => movie.error)
        setDetailsError(failed.length
          ? `${failed.length} saved ${failed.length === 1 ? 'movie could' : 'movies could'} not be loaded from the catalogue.`
          : '')
        setDetailsStatus(failed.length ? 'error' : 'success')
      })
      .catch((fetchError) => {
        if (!active || fetchError.name === 'AbortError') return
        setDetailsError(fetchError.message || 'Saved movie details could not be loaded.')
        setDetailsStatus('error')
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [detailsAttempt, uniqueRows, status])

  const visibleMovies = uniqueRows
    .filter((row) => row.status === activeTab && detailsById[row.movie_id])
    .map((row) => ({
      ...detailsById[row.movie_id],
      tmdb_id: detailsById[row.movie_id].tmdb_id || row.tmdb_id || null,
    }))
  const hasCachedDetails = uniqueRows.some((row) => detailsById[row.movie_id])
  const count = uniqueRows.filter((row) => row.status === activeTab).length

  return (
    <section className="content-section library-section" id="my-library" aria-labelledby="library-title">
      <div className="library-header-row">
        <button className="library-back" type="button" aria-label="Back to recommendations" onClick={onBack}>
          <span aria-hidden="true">←</span> Back
        </button>
        <div className="library-profile">
          {!editingName ? (
            <button
              className="library-edit-name"
              type="button"
              aria-expanded="false"
              onClick={() => { setNameError(''); setEditingName(true) }}
            >
              Edit Name
            </button>
          ) : (
            <form className="library-name-form" onSubmit={saveName}>
              <label className="auth-field" htmlFor="library-name">Name</label>
              <input
                id="library-name"
                type="text"
                autoComplete="name"
                required
                value={name}
                onChange={(event) => setName(event.target.value)}
                disabled={nameSaving}
              />
              <button className="button button--primary" type="submit" disabled={nameSaving}>
                {nameSaving ? 'Saving…' : 'Save'}
              </button>
              <button
                className="button button--outline"
                type="button"
                disabled={nameSaving}
                onClick={() => { setEditingName(false); setName(displayName); setNameError('') }}
              >
                Cancel
              </button>
            </form>
          )}
          {nameError && <p className="auth-message auth-message--error" role="alert">{nameError}</p>}
        </div>
      </div>
      <div className="section-heading">
        <div>
          <span className="eyebrow">YOUR PERSONAL COLLECTION</span>
          <h2 id="library-title">My Library</h2>
          <p>Welcome, <strong>{displayName}</strong>. Keep track of films you’ve seen and the ones you’re looking forward to.</p>
        </div>
      </div>
      <div className="library-tabs" role="tablist" aria-label="Movie library">
        <button
          className={activeTab === 'watched' ? 'library-tab library-tab--active' : 'library-tab'}
          type="button"
          role="tab"
          aria-selected={activeTab === 'watched'}
          onClick={() => setActiveTab('watched')}
        >
          Watched <span>{rows.filter((row) => row.status === 'watched').length}</span>
        </button>
        <button
          className={activeTab === 'watchlist' ? 'library-tab library-tab--active' : 'library-tab'}
          type="button"
          role="tab"
          aria-selected={activeTab === 'watchlist'}
          onClick={() => setActiveTab('watchlist')}
        >
          Watch Next <span>{rows.filter((row) => row.status === 'watchlist').length}</span>
        </button>
      </div>

      {status === 'loading' && <p className="library-message" role="status">Loading your saved movies…</p>}
      {status === 'error' && (
        <div className="library-message library-message--error" role="alert">
          <p>We couldn’t load your library: {error}</p>
          <button className="text-button" type="button" onClick={onRetry}>Try again</button>
        </div>
      )}
      {status === 'success' && detailsStatus === 'loading' && !hasCachedDetails && (
        <p className="library-message" role="status">Loading movie details…</p>
      )}
      {detailsError && <p className="library-message library-message--error" role="status">{detailsError}</p>}
      {status === 'success' && detailsStatus === 'error' && (
        <button className="text-button" type="button" onClick={() => setDetailsAttempt((attempt) => attempt + 1)}>
          Retry movie details
        </button>
      )}
      {status === 'success' && detailsStatus !== 'error' && count === 0 && (
        <p className="library-message">
          {activeTab === 'watched'
            ? 'Movies you mark as watched will appear here.'
            : 'Movies you save to Watch Next will appear here.'}
        </p>
      )}
      {status === 'success' && count > 0 && visibleMovies.length > 0 && (
        <MovieGrid movies={visibleMovies} onSelect={onSelect} />
      )}
      {status === 'success' && detailsStatus === 'success' && count > 0 && visibleMovies.length === 0 && (
        <p className="library-message">No saved movies in this tab could be loaded from the catalogue.</p>
      )}
    </section>
  )
}

export default MovieLibrary
