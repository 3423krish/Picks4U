import { useEffect, useState } from 'react'
import { getMovieDetails } from '../services/api.js'
import MovieGrid from './MovieGrid.jsx'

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
  const [details, setDetails] = useState([])
  const [detailsStatus, setDetailsStatus] = useState('idle')
  const [detailsError, setDetailsError] = useState('')
  const [detailsAttempt, setDetailsAttempt] = useState(0)
  const [editingName, setEditingName] = useState(false)
  const [name, setName] = useState(displayName)
  const [nameSaving, setNameSaving] = useState(false)
  const [nameError, setNameError] = useState('')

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
    setDetailsStatus('loading')
    setDetailsError('')
    const uniqueRows = [...new Map(rows.map((row) => [row.movie_id, row])).values()]

    Promise.all(uniqueRows.map(async (row) => {
      try {
        const movie = await getMovieDetails(row.movie_id, controller.signal)
        return { ...movie, tmdb_id: movie.tmdb_id || row.tmdb_id || null }
      } catch (fetchError) {
        if (fetchError.name === 'AbortError') throw fetchError
        return { movie_id: row.movie_id, error: fetchError.message }
      }
    }))
      .then((results) => {
        if (!active) return
        const failed = results.filter((movie) => movie.error)
        setDetails(results.filter((movie) => !movie.error))
        setDetailsError(failed.length
          ? `${failed.length} saved ${failed.length === 1 ? 'movie could' : 'movies could'} not be loaded from the catalogue.`
          : '')
        setDetailsStatus('success')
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
  }, [detailsAttempt, rows, status])

  const visibleMovies = details.filter((movie) => (
    rows.some((row) => row.movie_id === movie.movie_id && row.status === activeTab)
  ))
  const count = rows.filter((row) => row.status === activeTab).length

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
      {status === 'success' && detailsStatus === 'loading' && (
        <p className="library-message" role="status">Loading movie details…</p>
      )}
      {detailsError && <p className="library-message library-message--error" role="status">{detailsError}</p>}
      {status === 'success' && detailsStatus === 'error' && (
        <button className="text-button" type="button" onClick={() => setDetailsAttempt((attempt) => attempt + 1)}>
          Retry movie details
        </button>
      )}
      {status === 'success' && detailsStatus === 'success' && count === 0 && (
        <p className="library-message">
          {activeTab === 'watched'
            ? 'Movies you mark as watched will appear here.'
            : 'Movies you save to Watch Next will appear here.'}
        </p>
      )}
      {status === 'success' && detailsStatus === 'success' && count > 0 && visibleMovies.length > 0 && (
        <MovieGrid movies={visibleMovies} onSelect={onSelect} />
      )}
      {status === 'success' && detailsStatus === 'success' && count > 0 && visibleMovies.length === 0 && (
        <p className="library-message">No saved movies in this tab could be loaded from the catalogue.</p>
      )}
    </section>
  )
}

export default MovieLibrary
