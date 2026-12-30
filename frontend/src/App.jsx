import { useEffect, useRef, useState } from 'react'
import { imageAssets } from './config/imageAssets.js'
import './App.css'
import ServerWakeOverlay from './components/ServerWakeOverlay.jsx'
import AuthModal from './components/AuthModal.jsx'
import Hero from './components/Hero.jsx'
import MovieLibrary from './components/MovieLibrary.jsx'
import MovieDetails from './components/MovieDetails.jsx'
import MovieGrid from './components/MovieGrid.jsx'
import Navbar, { SearchScopeMenu } from './components/Navbar.jsx'
import RecommendationControls from './components/RecommendationControls.jsx'
import SuggestionModal from './components/SuggestionModal.jsx'
import AdminLinkModal from './components/AdminLinkModal.jsx'
import { useUserMovies } from './context/AuthContext.jsx'
import {
  getLiveDiscover,
  getMovieDetails,
  getRecommendations,
  getSuggestionJobStatus,
  searchMovies,
  submitSuggestion,
} from './services/api.js'
import { useDebounce } from './hooks/useDebounce.js'

const MOVIE_SEARCH_PAGE_SIZE = 20
const SUGGESTION_JOBS_CACHE_KEY = 'picks4u:suggestion-jobs:v1'
const MEDIA_TYPE_OPTIONS = [
  { value: 'movie', label: 'Movies' },
  { value: 'tv', label: 'Web Series' },
  { value: 'all', label: 'All' },
]

function readSuggestionJobs() {
  try {
    const saved = window.localStorage.getItem(SUGGESTION_JOBS_CACHE_KEY)
    if (!saved) return []
    const jobs = JSON.parse(saved)
    return Array.isArray(jobs)
      ? jobs.filter((job) => (
        job
        && typeof job.job_id === 'string'
        && typeof job.title === 'string'
      )).slice(0, 20)
      : []
  } catch (error) {
    console.warn('Suggestion job status could not be restored.', error)
    return []
  }
}

function SuggestionJobStatus({ jobs, onOpen, onRetry, onDismiss }) {
  const visibleJobs = jobs.slice(0, 4)
  if (!visibleJobs.length) return null

  return (
    <aside
      className="suggestion-job-status"
      aria-label="Suggestion status"
      aria-live="polite"
    >
      {visibleJobs.map((job) => (
        <div className={`suggestion-job suggestion-job--${job.status}`} key={job.job_id}>
          {job.status === 'processing' && (
            <span className="suggestion-job__spinner" aria-hidden="true" />
          )}
          {job.status === 'completed' && (
            <span className="suggestion-job__icon" aria-hidden="true">✓</span>
          )}
          {job.status === 'failed' && (
            <span className="suggestion-job__icon" aria-hidden="true">!</span>
          )}
          {job.status === 'completed' ? (
            <button type="button" className="suggestion-job__message" onClick={() => onOpen(job)}>
              Added {job.title} — thanks for your Suggestion!
            </button>
          ) : (
            <span className="suggestion-job__message">
              {job.status === 'processing'
                ? `Adding ${job.title}…`
                : `Couldn't add ${job.title}. Please try again.`}
            </span>
          )}
          {job.status === 'failed' && (
            <button type="button" className="suggestion-job__action" onClick={() => onRetry(job)}>
              Retry
            </button>
          )}
          {job.status !== 'processing' && (
            <button
              type="button"
              className="suggestion-job__dismiss"
              aria-label={`Dismiss ${job.title} status`}
              onClick={() => onDismiss(job.job_id)}
            >
              ×
            </button>
          )}
        </div>
      ))}
    </aside>
  )
}

function MediaTypeSwitcher({
  mediaType,
  onChange,
  ariaLabel = 'Choose catalogue media type',
}) {
  return (
    <div className="media-switcher" role="group" aria-label={ariaLabel}>
      {MEDIA_TYPE_OPTIONS.map((option) => (
        <button
          key={option.value}
          className="media-switcher__option"
          type="button"
          aria-pressed={mediaType === option.value}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  )
}

function StatusMessage({ kind = 'empty', title, children, onRetry, actionLabel, onAction }) {
  return (
    <div className={`status-message status-message--${kind}`} role={kind === 'error' ? 'alert' : 'status'}>
      {kind === 'loading' && <span className="loader" aria-hidden="true" />}
      <div>
        <strong>{title}</strong>
        {children && <p>{children}</p>}
        {onRetry && <button className="text-button" type="button" onClick={onRetry}>Try again</button>}
        {onAction && <button className="text-button" type="button" onClick={onAction}>{actionLabel}</button>}
      </div>
    </div>
  )
}

function App() {
  const {
    authError,
    authModalOpen,
    clearAuthError,
    closeAuthModal,
    displayName,
    isSupabaseConfigured,
    libraryError,
    libraryRows,
    libraryStatus,
    openAuthModal,
    refreshLibrary,
    signIn,
    signOut,
    signUp,
    updateDisplayName,
    user,
  } = useUserMovies()
  const [query, setQuery] = useState('')
  const [mediaType, setMediaType] = useState('movie')
  const debouncedQuery = useDebounce(query, 350)
  const [immediateSearchQuery, setImmediateSearchQuery] = useState('')
  const [searchResult, setSearchResult] = useState({
    query: '',
    attempt: -1,
    field: 'all',
    mediaType: 'movie',
    movies: [],
    status: 'idle',
    error: '',
  })
  const [searchAttempt, setSearchAttempt] = useState(0)
  const [liveDiscoverAttempt, setLiveDiscoverAttempt] = useState(0)
  const [liveDiscover, setLiveDiscover] = useState({
    status: 'loading',
    available: false,
    trending: [],
    new_movies: [],
    new_series: [],
    error: '',
  })
  const [searchField, setSearchField] = useState('all')
  const [hasMoreMovies, setHasMoreMovies] = useState(false)
  const [nextMoviesOffset, setNextMoviesOffset] = useState(0)
  const [isLoadingMoreMovies, setIsLoadingMoreMovies] = useState(false)
  const [loadMoreMoviesError, setLoadMoreMoviesError] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [selectedMediaType, setSelectedMediaType] = useState('movie')
  const [detailsResult, setDetailsResult] = useState({
    movieId: '',
    attempt: -1,
    movie: null,
    status: 'idle',
    error: '',
  })
  const [detailsAttempt, setDetailsAttempt] = useState(0)
  const [recommendations, setRecommendations] = useState([])
  const [recommendationState, setRecommendationState] = useState({ status: 'idle', error: '' })
  const [recommendMediaType, setRecommendMediaType] = useState('movie')
  const [suggestionOpen, setSuggestionOpen] = useState(false)
  const [adminLinkOpen, setAdminLinkOpen] = useState(false)
  const [customActionUrl, setCustomActionUrl] = useState(() => {
    try {
      return window.localStorage.getItem('picks4u_admin_link') || ''
    } catch {
      return ''
    }
  })
  const [suggestionTitle, setSuggestionTitle] = useState('')
  const [suggestionJobs, setSuggestionJobs] = useState(readSuggestionJobs)
  const [libraryOpen, setLibraryOpen] = useState(false)
  const [searchNavigationAttempt, setSearchNavigationAttempt] = useState(0)
  const [options, setOptions] = useState({
    n: 10,
    language_mode: 'balanced',
    preset: 'balanced',
    diversify: true,
    quality_weight: 0.1,
    languages: [],
    language_balance: true,
  })
  const suggestionReturnFocusRef = useRef(null)
  const searchInputRef = useRef(null)
  const homeSearchInputRef = useRef(null)
  const loadMoreMoviesAbortRef = useRef(null)
  const searchSectionRef = useRef(null)
  const detailsRef = useRef(null)
  const libraryRef = useRef(null)
  const healthPingStartedRef = useRef(false)
  const [serverStatus, setServerStatus] = useState('online') // 'online' | 'sleeping' | 'waking'
  const wakePollRef = useRef(null)
  const recommendationAttemptRef = useRef(0)
  const [selectionVersion, setSelectionVersion] = useState(0)
  const selectionVersionRef = useRef(0)
  const pendingDetailsScrollRef = useRef(0)
  const processingSuggestionJobIds = suggestionJobs
    .filter((job) => job.status === 'processing')
    .map((job) => job.job_id)
    .join(',')
  const normalizedQuery = query.trim()
  const normalizedDebouncedQuery = (immediateSearchQuery || debouncedQuery).trim()
  const isDebouncing = normalizedQuery.length > 0 && normalizedQuery !== normalizedDebouncedQuery
  const isCurrentSearch = searchResult.query === normalizedDebouncedQuery
    && searchResult.attempt === searchAttempt
    && searchResult.field === searchField
    && searchResult.mediaType === mediaType
  const searchStatus = !normalizedQuery
    ? 'idle'
    : isDebouncing || !isCurrentSearch
      ? 'loading'
      : searchResult.status
  const isCurrentDetails = detailsResult.movieId === selectedId && detailsResult.attempt === detailsAttempt
  const detailsStatus = !selectedId
    ? 'idle'
    : isCurrentDetails
      ? detailsResult.status
      : 'loading'
  const movie = isCurrentDetails ? detailsResult.movie : null
  const recommendationLabels = recommendMediaType === 'tv'
    ? { action: 'Find similar series', heading: 'Similar series' }
    : recommendMediaType === 'all'
      ? { action: 'Find matching titles', heading: 'Matching movies & series' }
      : { action: 'Find similar movies', heading: 'Similar movies' }

  useEffect(() => {
    if (healthPingStartedRef.current) return
    healthPingStartedRef.current = true
    const controller = new AbortController()
    const timeout = window.setTimeout(() => controller.abort(), 3500)

    fetch('/api/health', { method: 'GET', cache: 'no-store', signal: controller.signal })
      .then((res) => {
        window.clearTimeout(timeout)
        if (!res.ok) setServerStatus('sleeping')
      })
      .catch(() => {
        window.clearTimeout(timeout)
        setServerStatus('sleeping')
      })

    return () => {
      window.clearTimeout(timeout)
      controller.abort()
    }
  }, [])

  useEffect(() => () => {
    if (wakePollRef.current) window.clearInterval(wakePollRef.current)
  }, [])

  function handleWakeServer() {
    setServerStatus('waking')
    const checkHealth = () => {
      fetch('/api/health', { method: 'GET', cache: 'no-store' })
        .then((res) => {
          if (!res.ok) return
          if (wakePollRef.current) {
            window.clearInterval(wakePollRef.current)
            wakePollRef.current = null
          }
          setServerStatus('online')
          setLiveDiscoverAttempt((attempt) => attempt + 1)
        })
        .catch(() => {})
    }
    checkHealth()
    if (!wakePollRef.current) {
      wakePollRef.current = window.setInterval(checkHealth, 3000)
    }
  }

  useEffect(() => {
    const controller = new AbortController()
    getLiveDiscover(controller.signal)
      .then((data) => {
        setLiveDiscover({ ...data, status: 'success', error: '' })
      })
      .catch((error) => {
        if (error.name !== 'AbortError') {
          setLiveDiscover((current) => ({
            ...current,
            status: 'error',
            error: error.message,
          }))
        }
      })
    return () => controller.abort()
  }, [liveDiscoverAttempt])

  function handleAdminLinkSuccess(url) {
    const nextUrl = typeof url === 'string' ? url : ''
    try {
      if (nextUrl) {
        window.localStorage.setItem('picks4u_admin_link', nextUrl)
      } else {
        window.localStorage.removeItem('picks4u_admin_link')
      }
    } catch {}
    setCustomActionUrl(nextUrl)
  }

  useEffect(() => {
    if (libraryOpen) libraryRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [libraryOpen])

  useEffect(() => {
    if (libraryOpen || !searchNavigationAttempt) return undefined

    const frame = window.requestAnimationFrame(() => {
      searchSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
    return () => window.cancelAnimationFrame(frame)
  }, [libraryOpen, searchNavigationAttempt])

  useEffect(() => {
    if (!user) setLibraryOpen(false)
  }, [user])

  useEffect(() => {
    try {
      window.localStorage.setItem(
        SUGGESTION_JOBS_CACHE_KEY,
        JSON.stringify(suggestionJobs.slice(0, 20)),
      )
    } catch (error) {
      console.warn('Suggestion job status could not be saved.', error)
    }
  }, [suggestionJobs])

  useEffect(() => {
    if (!processingSuggestionJobIds) return undefined
    const jobIds = processingSuggestionJobIds.split(',')
    let active = true
    let refreshing = false
    async function refreshJobStatuses() {
      if (refreshing) return
      refreshing = true
      try {
        await Promise.all(jobIds.map(async (jobId) => {
          try {
            const result = await getSuggestionJobStatus(jobId)
            if (active) {
              setSuggestionJobs((current) => current.map((job) => (
                job.job_id === jobId ? { ...job, ...result } : job
              )))
            }
          } catch (error) {
            if (active && error.status === 404) {
              setSuggestionJobs((current) => current.map((job) => (
                job.job_id === jobId
                  ? {
                    ...job,
                    status: 'failed',
                    message: 'This addition expired. Please retry it.',
                  }
                  : job
              )))
            }
          }
        }))
      } finally {
        refreshing = false
      }
    }
    refreshJobStatuses()
    const interval = window.setInterval(refreshJobStatuses, 2000)
    return () => {
      active = false
      window.clearInterval(interval)
    }
  }, [processingSuggestionJobIds])
  
  useEffect(() => {
    const finishedJobs = suggestionJobs.filter(
      (job) => job.status === 'completed' || job.status === 'failed',
    )
    if (!finishedJobs.length) return undefined

    const timers = finishedJobs.map((job) => {
      const delay = job.status === 'failed' ? 7000 : 4500
      return window.setTimeout(() => {
        setSuggestionJobs((current) => current.filter((item) => item.job_id !== job.job_id))
      }, delay)
    })

    return () => {
      timers.forEach((timer) => window.clearTimeout(timer))
    }
  }, [suggestionJobs])

  useEffect(() => {
    if (!normalizedDebouncedQuery) return undefined

    const controller = new AbortController()

    searchMovies(
      normalizedDebouncedQuery,
      MOVIE_SEARCH_PAGE_SIZE,
      0,
      searchField,
      controller.signal,
      mediaType,
    )
      .then(({ movies, hasMore, nextOffset }) => {
        setSearchResult({
          query: normalizedDebouncedQuery,
          attempt: searchAttempt,
          field: searchField,
          mediaType,
          movies,
          status: 'success',
          error: '',
        })
        setHasMoreMovies(hasMore)
        setNextMoviesOffset(nextOffset)
      })
      .catch((error) => {
        if (error.name !== 'AbortError') {
          setSearchResult({
            query: normalizedDebouncedQuery,
            attempt: searchAttempt,
            field: searchField,
            mediaType,
            movies: [],
            status: 'error',
            error: error.message,
          })
        }
      })

    return () => controller.abort()
  }, [normalizedDebouncedQuery, searchAttempt, searchField, mediaType])

  useEffect(() => {
    if (!selectedId) return undefined

    const controller = new AbortController()

    getMovieDetails(selectedId, controller.signal, selectedMediaType)
      .then((details) => {
        setDetailsResult({
          movieId: selectedId,
          attempt: detailsAttempt,
          movie: details,
          status: 'success',
          error: '',
        })
      })
      .catch((error) => {
        if (error.name !== 'AbortError') {
          setDetailsResult({
            movieId: selectedId,
            attempt: detailsAttempt,
            movie: null,
            status: 'error',
            error: error.message,
          })
        }
      })

    return () => controller.abort()
  }, [selectedId, selectedMediaType, detailsAttempt])

  useEffect(() => {
    const pendingVersion = pendingDetailsScrollRef.current
    if (
      detailsStatus !== 'success'
      || !pendingVersion
      || pendingVersion !== selectionVersion
    ) return

    pendingDetailsScrollRef.current = 0
    detailsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [detailsStatus, selectionVersion])

  function handleSelectMovie(movieId, selectedMediaType) {
    if (!movieId) return
    const selectedSeed = [...searchResult.movies, ...recommendations].find(
      (item) => (item.movie_id ?? item.Movie_ID) === movieId,
    )
    const seedMediaType = selectedMediaType
      ?? selectedSeed?.media_type
      ?? selectedSeed?.Media_Type
    const resolvedSeedMediaType = seedMediaType === 'tv' ? 'tv' : 'movie'
    setRecommendMediaType(mediaType === 'all'
      ? 'all'
      : seedMediaType === 'tv' || seedMediaType === 'movie'
        ? seedMediaType
        : mediaType)
    setSelectedMediaType(resolvedSeedMediaType)
    setLibraryOpen(false)
    recommendationAttemptRef.current += 1
    const nextVersion = selectionVersionRef.current + 1
    selectionVersionRef.current = nextVersion
    pendingDetailsScrollRef.current = nextVersion
    setSelectionVersion(nextVersion)
    setSelectedId(movieId)
    setRecommendations([])
    setRecommendationState({ status: 'idle', error: '' })
  }

  function rememberSuggestionJob(job) {
    setSuggestionJobs((current) => [
      job,
      ...current.filter((item) => item.job_id !== job.job_id),
    ].slice(0, 20))
  }

  function openAddedSuggestion(job) {
    if (!job.movie_id) return
    setSuggestionOpen(false)
    handleSelectMovie(job.movie_id, job.media_type)
    setRecommendMediaType(job.media_type === 'tv' ? 'tv' : 'movie')
    setRecommendations(job.recommendations || [])
    setRecommendationState({ status: 'success', error: '' })
  }

  async function retrySuggestionJob(job) {
    try {
      const result = await submitSuggestion({
        title: job.title,
        tmdb_id: job.tmdb_id,
        media_type: job.media_type,
        autofilled: true,
      })
      if (result.status === 'processing') {
        rememberSuggestionJob({ ...job, ...result })
      } else if (result.status === 'exists') {
        rememberSuggestionJob({
          ...job,
          status: 'completed',
          movie_id: result.movie_id,
          message: result.message,
        })
      }
    } catch (error) {
      setSuggestionJobs((current) => current.map((item) => (
        item.job_id === job.job_id
          ? { ...item, message: error.message || 'Please try again.' }
          : item
      )))
    }
  }

  function dismissSuggestionJob(jobId) {
    setSuggestionJobs((current) => current.filter((job) => job.job_id !== jobId))
  }

  function handleHomeClick(event) {
    event.preventDefault()
    setLibraryOpen(false)
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  function handleSearchQueryChange(value) {
    resetMoviePagination()
    pendingDetailsScrollRef.current = 0
    setImmediateSearchQuery('')
    setQuery(value)
  }

  function handleSearchSubmit(value) {
    const searchQuery = value.trim()
    if (!searchQuery) return
    resetMoviePagination()
    pendingDetailsScrollRef.current = 0
    setLibraryOpen(false)
    setQuery(searchQuery)
    setImmediateSearchQuery(searchQuery)
    setSearchAttempt((attempt) => attempt + 1)
    setSearchNavigationAttempt((attempt) => attempt + 1)
  }

  function handleSearchFieldChange(field) {
    if (field === searchField) return
    resetMoviePagination()
    setSearchField(field)
  }

  function handleMediaTypeChange(nextMediaType) {
    if (nextMediaType === mediaType) return
    resetMoviePagination()
    setMediaType(nextMediaType)
  }

  function resetMoviePagination() {
    loadMoreMoviesAbortRef.current?.abort()
    loadMoreMoviesAbortRef.current = null
    setHasMoreMovies(false)
    setNextMoviesOffset(0)
    setIsLoadingMoreMovies(false)
    setLoadMoreMoviesError('')
  }

  async function handleLoadMoreMovies() {
    if (
      isLoadingMoreMovies
      || !hasMoreMovies
      || !isCurrentSearch
      || searchStatus !== 'success'
    ) return

    const controller = new AbortController()
    loadMoreMoviesAbortRef.current = controller
    setIsLoadingMoreMovies(true)
    setLoadMoreMoviesError('')
    try {
      const { movies, hasMore, nextOffset } = await searchMovies(
        normalizedDebouncedQuery,
        MOVIE_SEARCH_PAGE_SIZE,
        nextMoviesOffset,
        searchField,
        controller.signal,
        mediaType,
      )
      if (controller.signal.aborted) return
      setSearchResult((current) => (
        current.query === normalizedDebouncedQuery
        && current.attempt === searchAttempt
        && current.field === searchField
        && current.mediaType === mediaType
          ? { ...current, movies: [...current.movies, ...movies] }
          : current
      ))
      setHasMoreMovies(hasMore)
      setNextMoviesOffset(nextOffset)
    } catch (error) {
      if (error.name !== 'AbortError') setLoadMoreMoviesError(error.message)
    } finally {
      if (loadMoreMoviesAbortRef.current === controller) {
        loadMoreMoviesAbortRef.current = null
        setIsLoadingMoreMovies(false)
      }
    }
  }

  function handleSearchRetry() {
    resetMoviePagination()
    setSearchAttempt((attempt) => attempt + 1)
  }

  function openSuggestion(title = '') {
    suggestionReturnFocusRef.current = document.activeElement
    setSuggestionTitle(title)
    setSuggestionOpen(true)
  }

  async function handleRecommend(recommendationMediaType = recommendMediaType) {
    if (!movie?.movie_id) return
    const attempt = recommendationAttemptRef.current + 1
    recommendationAttemptRef.current = attempt
    setRecommendations([])
    setRecommendationState({ status: 'loading', error: '' })
    try {
      const { languages, language_balance: balanceLanguages, ...recommendationOptions } = options
      const results = await getRecommendations(movie.movie_id, {
        ...recommendationOptions,
        ...(languages.length ? { languages } : {}),
        language_balance: languages.length > 1 && balanceLanguages,
        media_type: recommendationMediaType,
        seed_media_type: movie.media_type,
      })
      if (attempt !== recommendationAttemptRef.current) return
      setRecommendations(results)
      setRecommendationState({ status: 'success', error: '' })
    } catch (error) {
      if (attempt !== recommendationAttemptRef.current) return
      setRecommendations([])
      setRecommendationState({ status: 'error', error: error.message })
    }
  }

  function handleRecommendationMediaTypeChange(nextMediaType) {
    if (nextMediaType === recommendMediaType) return
    setRecommendMediaType(nextMediaType)
    if (movie?.movie_id) handleRecommend(nextMediaType)
  }

  function focusHomeSearch() {
    setLibraryOpen(false)
    homeSearchInputRef.current?.focus()
  }

  function handleSignOut() {
    signOut()
      .then(() => setLibraryOpen(false))
      .catch(() => {})
  }

  return (
    <div className="app-shell" id="home">
      <ServerWakeOverlay status={serverStatus} onWake={handleWakeServer} />
      <Navbar
        query={query}
        onQueryChange={handleSearchQueryChange}
        inputRef={searchInputRef}
        suggestions={isCurrentSearch ? searchResult.movies : []}
        searchStatus={searchStatus}
        onSelectMovie={handleSelectMovie}
        onSearchSubmit={handleSearchSubmit}
        onSuggest={openSuggestion}
        user={user}
        onSignIn={openAuthModal}
        onSignOut={handleSignOut}
        onLibrary={() => setLibraryOpen(true)}
        onHome={() => setLibraryOpen(false)}
        displayName={displayName}
        searchField={searchField}
        onSearchFieldChange={handleSearchFieldChange}
        mediaType={mediaType}
      />
      {authError && (
        <div className="account-alert" role="alert">
          <span>Account error: {authError}</span>
          <button type="button" onClick={clearAuthError}>Dismiss</button>
        </div>
      )}
      {user && libraryError && !libraryOpen && (
        <div className="account-alert" role="alert">
          <span>Library error: {libraryError}</span>
          <button type="button" onClick={refreshLibrary}>Retry</button>
        </div>
      )}
      <main>
        {libraryOpen ? (
          <div ref={libraryRef}>
            <MovieLibrary
              rows={libraryRows}
              status={user ? libraryStatus : 'idle'}
              error={libraryError}
              onRetry={refreshLibrary}
              onSelect={handleSelectMovie}
              onBack={() => setLibraryOpen(false)}
              displayName={displayName}
              updateDisplayName={updateDisplayName}
            />
          </div>
        ) : (
          <>
        <Hero onExplore={focusHomeSearch} />

        <section className="content-section discover-section" id="discover" ref={searchSectionRef}>
          <div className="section-heading">
            <div>
              <span className="eyebrow">YOUR NEXT FAVORITE WATCH</span>
              <h2>
                {mediaType === 'tv'
                  ? 'Find your kind of series'
                  : mediaType === 'all'
                    ? 'Find your next watch'
                    : 'Find your kind of movie'}
              </h2>
              <p>Search the catalogue and live TMDB titles by title to choose a {mediaType === 'tv' ? 'series' : mediaType === 'all' ? 'title' : 'film'} to explore.</p>
            </div>
            <div className="section-heading__tools">
              <MediaTypeSwitcher mediaType={mediaType} onChange={handleMediaTypeChange} />
              {normalizedQuery && (
                <span className="result-count">
                  {searchStatus === 'success'
                    ? `Showing ${searchResult.movies.length}${hasMoreMovies ? '+' : ''} ${mediaType === 'tv' ? 'series' : mediaType === 'all' ? 'titles' : searchResult.movies.length === 1 ? 'movie' : 'movies'}`
                    : 'Searching'}
                </span>
              )}
            </div>
          </div>

          <form className="home-search" role="search" onSubmit={(event) => event.preventDefault()}>
            <SearchScopeMenu
              searchField={searchField}
              onChange={handleSearchFieldChange}
            />
            <input
              ref={homeSearchInputRef}
              type="search"
              aria-label={searchField === 'all' ? 'Search titles, cast, and directors' : `Search by ${searchField}`}
              placeholder={searchField === 'all' ? 'Search the catalogue and live titles…' : `Search by ${searchField}...`}
              autoComplete="off"
              value={query}
              onChange={(event) => handleSearchQueryChange(event.target.value)}
            />
          </form>

          {!normalizedQuery && !selectedId && (
            <StatusMessage kind="empty" title={`Start with a ${mediaType === 'tv' ? 'series' : mediaType === 'all' ? 'title' : 'movie'} title`}>
              Search the catalogue to explore a pick and build a recommendation.
            </StatusMessage>
          )}
          {normalizedQuery && searchStatus === 'loading' && (
            <StatusMessage kind="loading" title="Searching the catalogue">
              Looking for “{normalizedQuery}”…
            </StatusMessage>
          )}
          {normalizedQuery && searchStatus === 'error' && (
            <StatusMessage kind="error" title="Search could not be completed" onRetry={handleSearchRetry}>
              {searchResult.error}
            </StatusMessage>
          )}
          {normalizedQuery && searchStatus === 'success' && searchResult.movies.length === 0 && (
            <StatusMessage
              kind="empty"
              title={`No ${mediaType === 'tv' ? 'series' : mediaType === 'all' ? 'titles' : 'movies'} found for “${normalizedQuery}”`}
              actionLabel="Can’t find it? Suggest this movie"
              onAction={() => openSuggestion(normalizedQuery)}
            >
              Try a different title/cast/director or check the spelling.
            </StatusMessage>
          )}
          {normalizedQuery && searchStatus === 'success' && searchResult.movies.length > 0 && (
            <MovieGrid movies={searchResult.movies} onSelect={handleSelectMovie} />
          )}
          {normalizedQuery && searchStatus === 'success' && hasMoreMovies && (
            <div className="search-pagination">
              {loadMoreMoviesError && (
                <p className="search-pagination__error" role="alert">{loadMoreMoviesError}</p>
              )}
              <button
                className="button button--outline"
                type="button"
                onClick={handleLoadMoreMovies}
                disabled={isLoadingMoreMovies}
              >
                {isLoadingMoreMovies && <span className="button-loader" aria-hidden="true" />}
                {isLoadingMoreMovies ? 'Loading next 20…' : 'Load next 20'}
              </button>
            </div>
          )}
        </section>

        {!normalizedQuery && !selectedId && (
          <section className="content-section live-discovery" aria-label="Live TMDB discovery">
            {liveDiscover.status === 'loading' && (
              <StatusMessage kind="loading" title="Loading what’s popular">
                Bringing in live trending and recently released titles…
              </StatusMessage>
            )}
            {liveDiscover.status === 'error' && (
              <StatusMessage
                kind="error"
                title="Live discovery could not be loaded"
                onRetry={() => setLiveDiscoverAttempt((attempt) => attempt + 1)}
              >
                {liveDiscover.error}
              </StatusMessage>
            )}
            {liveDiscover.status === 'success' && liveDiscover.available && (
              <>
                {liveDiscover.trending.length > 0 && (
                  <section className="live-shelf" aria-labelledby="trending-title">
                    <div className="live-shelf__heading">
                      <div>
                        <span className="eyebrow">WHAT EVERYONE IS WATCHING</span>
                        <h2 id="trending-title">Trending Now</h2>
                      </div>
                      <span className="live-shelf__source">LIVE FROM TMDB</span>
                    </div>
                    <div className="live-shelf__track">
                      <MovieGrid movies={liveDiscover.trending} onSelect={handleSelectMovie} />
                    </div>
                  </section>
                )}
                {(liveDiscover.new_movies.length > 0 || liveDiscover.new_series.length > 0) && (
                  <section className="live-shelf" aria-labelledby="new-releases-title">
                    <div className="live-shelf__heading">
                      <div>
                        <span className="eyebrow">FRESH STORIES TO EXPLORE</span>
                        <h2 id="new-releases-title">New Movies &amp; Web Series</h2>
                      </div>
                      <span className="live-shelf__source">LIVE FROM TMDB</span>
                    </div>
                    {liveDiscover.new_movies.length > 0 && (
                      <div className="live-shelf__group">
                        <h3>Now Playing</h3>
                        <div className="live-shelf__track">
                          <MovieGrid movies={liveDiscover.new_movies} onSelect={handleSelectMovie} />
                        </div>
                      </div>
                    )}
                    {liveDiscover.new_series.length > 0 && (
                      <div className="live-shelf__group">
                        <h3>On the Air</h3>
                        <div className="live-shelf__track">
                          <MovieGrid movies={liveDiscover.new_series} onSelect={handleSelectMovie} />
                        </div>
                      </div>
                    )}
                  </section>
                )}
              </>
            )}
          </section>
        )}

        {selectedId && (
          <section className="content-section details-section" id="movie-details" ref={detailsRef}>
            {detailsStatus === 'loading' && (
              <StatusMessage kind="loading" title="Loading movie details">Gathering information from the catalogue…</StatusMessage>
            )}
            {detailsStatus === 'error' && (
              <StatusMessage kind="error" title="Movie details could not be loaded" onRetry={() => setDetailsAttempt((attempt) => attempt + 1)}>
                {detailsResult.error}
              </StatusMessage>
            )}
            {detailsStatus === 'success' && movie && (
              <>
                <MovieDetails movie={movie} customActionUrl={customActionUrl} />
                <div className="recommendation-workspace">
                  <div className="section-heading recommendation-heading">
                    <div>
                      <span className="eyebrow">MADE FOR YOUR TASTE</span>
                      <h2>{recommendationLabels.heading}</h2>
                      <p>Fine-tune what matters, then let Picks4U find your next watch.</p>
                    </div>
                    <div
                      className="section-heading__tools"
                      aria-busy={recommendationState.status === 'loading'}
                    >
                      <MediaTypeSwitcher
                        ariaLabel="Choose recommendation media type"
                        mediaType={recommendMediaType}
                        onChange={handleRecommendationMediaTypeChange}
                      />
                      {['loading', 'success'].includes(recommendationState.status) && (
                        <span className="result-count">
                          {recommendationState.status === 'loading'
                            ? 'Updating…'
                            : `${recommendations.length} recommendations`}
                        </span>
                      )}
                    </div>
                  </div>
                  <RecommendationControls
                    options={options}
                    onChange={setOptions}
                    onSubmit={handleRecommend}
                    isLoading={recommendationState.status === 'loading'}
                    submitLabel={recommendationLabels.action}
                  />
                  {recommendationState.status === 'loading' && (
                    <StatusMessage kind="loading" title="Finding your next favorite">
                      Comparing themes, genres, language, and more…
                    </StatusMessage>
                  )}
                  {recommendationState.status === 'error' && (
                    <StatusMessage kind="error" title="Recommendations could not be generated" onRetry={() => handleRecommend()}>
                      {recommendationState.error}
                    </StatusMessage>
                  )}
                  {recommendationState.status === 'success' && recommendations.length === 0 && (
                    <StatusMessage
                      kind="empty"
                      title={recommendMediaType === 'tv'
                        ? 'No similar series found'
                        : recommendMediaType === 'all'
                          ? 'No similar titles found'
                          : 'No similar movies found'}
                    >
                      Try a different language mode or another title.
                    </StatusMessage>
                  )}
                  {recommendations.length > 0 && (
                    <div className="recommendation-results">
                      <div className="results-subheading">
                        <h3>Picked for you</h3>
                      </div>
                      {recommendations.some((item) => item.Why === 'TMDB recommendation') && (
                        <p className="control-help recommendation-preview-note" role="status">
                          Showing quick picks based on this title’s details. Full Picks4U recommendations—with deeper language and mood filters—will unlock once it’s indexed in our catalogue.
                        </p>
                      )}
                      <MovieGrid
                        movies={recommendations}
                        variant="recommendation"
                        onSelect={handleSelectMovie}
                      />
                    </div>
                  )}
                </div>
              </>
            )}
          </section>
        )}

        <section className="content-section about-section" id="about">
          <div className="about-copy">
            <span className="eyebrow">THOUGHTFUL BY DESIGN</span>
            <h2>Recommendations with a little more meaning.</h2>
            <p>
              Picks4U uses a content-based movie recommender. On the Python and
              Scikit-learn backend, TF-IDF feature extraction helps represent
              catalogue content; weighted movie similarity, your language
              preference, and optional MMR diversification shape each list.
              React brings those controls and discoveries together in one place.
            </p>
          </div>
          <div className="about-facts" aria-label="How Picks4U works">
            <div><span>01</span><strong>Content signals</strong><small>Genres, keywords, story, cast &amp; crew</small></div>
            <div><span>02</span><strong>Your preferences</strong><small>Language mode and recommendation style</small></div>
            <div><span>03</span><strong>More variety</strong><small>Optional MMR diversification</small></div>
          </div>
        </section>
          </>
        )}
      </main>
      <SuggestionJobStatus
        jobs={suggestionJobs}
        onOpen={openAddedSuggestion}
        onRetry={retrySuggestionJob}
        onDismiss={dismissSuggestionJob}
      />
      <footer className="site-footer">
        <a className="brand brand--footer" href="#home" aria-label="Picks4U home" onClick={handleHomeClick}><img className="brand-mark" src={imageAssets.logo} alt="" aria-hidden="true" /><span>Picks4U</span></a>
        <span>A better movie night starts with a good match.</span>
        <div className="tmdb-attribution">
          <a href="https://www.themoviedb.org/" target="_blank" rel="noreferrer" aria-label="TMDB website">
            <img
              src="https://www.themoviedb.org/assets/v4/logos/v2/blue_square_1-5bdc75aaebeb75dc7ae79426ddd9be3b2be1e342510f8202baf6bffa71d7f5c4.svg"
              alt="TMDB"
            />
          </a>
          <span>This product uses the TMDB API but is not endorsed or certified by TMDB.</span>
        </div>
        <span className="footer-actions">
          <a href="#home" onClick={handleHomeClick}>Back to top ↑</a>
          <button
            className="footer-admin-trigger"
            type="button"
            aria-label="Configure action link"
            title="Configure action link"
            onClick={() => setAdminLinkOpen(true)}
          >
            •
          </button>
        </span>
      </footer>
      <AdminLinkModal
        open={adminLinkOpen}
        initialUrl={customActionUrl}
        onClose={() => setAdminLinkOpen(false)}
        onSuccess={handleAdminLinkSuccess}
      />
      {suggestionOpen && (
        <SuggestionModal
          initialTitle={suggestionTitle}
          returnFocusRef={suggestionReturnFocusRef}
          onClose={() => setSuggestionOpen(false)}
          onSelectMovie={(movieId) => {
            setSuggestionOpen(false)
            handleSelectMovie(movieId)
          }}
          onQueued={rememberSuggestionJob}
        />
      )}
      <AuthModal
        open={authModalOpen}
        onClose={closeAuthModal}
        signIn={signIn}
        signUp={signUp}
        isSupabaseConfigured={isSupabaseConfigured}
      />
    </div>
  )
}

export default App
