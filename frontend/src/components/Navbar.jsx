import { useEffect, useId, useRef, useState } from 'react'
import { imageAssets } from '../config/imageAssets.js'
import MovieArtwork from './MovieArtwork.jsx'

function SearchIcon() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path
        d="M12 3.5l1.9 5.6L19.5 11l-5.6 1.9L12 18.5l-1.9-5.6L4.5 11l5.6-1.9L12 3.5Z"
        strokeLinejoin="round"
      />
      <path d="M18.5 3.5v3M17 5h3" strokeLinecap="round" />
    </svg>
  )
}

const SEARCH_FIELD_OPTIONS = [
  { value: 'all', label: 'All (Title, Cast & Director)' },
  { value: 'title', label: 'Title' },
  { value: 'cast', label: 'Cast' },
  { value: 'director', label: 'Director' },
]

export function SearchScopeMenu({ searchField, onChange }) {
  const [open, setOpen] = useState(false)
  const wrapperRef = useRef(null)
  const triggerRef = useRef(null)
  const menuId = useId()

  useEffect(() => {
    if (!open) return undefined

    function closeOnOutsideClick(event) {
      if (!wrapperRef.current?.contains(event.target)) setOpen(false)
    }

    function closeOnEscape(event) {
      if (event.key === 'Escape') {
        event.preventDefault()
        setOpen(false)
        triggerRef.current?.focus()
      }
    }

    document.addEventListener('pointerdown', closeOnOutsideClick)
    document.addEventListener('keydown', closeOnEscape)
    return () => {
      document.removeEventListener('pointerdown', closeOnOutsideClick)
      document.removeEventListener('keydown', closeOnEscape)
    }
  }, [open])

  const activeOption = SEARCH_FIELD_OPTIONS.find((option) => option.value === searchField)

  return (
    <div className="search-scope" ref={wrapperRef}>
      <button
        ref={triggerRef}
        className="search-scope__trigger"
        type="button"
        aria-label={`Search scope: ${activeOption?.label || 'All'}`}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => setOpen((current) => !current)}
      >
        <SearchIcon />
        <svg className="search-scope__chevron" viewBox="0 0 12 12" aria-hidden="true">
          <path d="m2 4 4 4 4-4" />
        </svg>
      </button>
      {open && (
        <div className="search-scope__menu" id={menuId} role="menu" aria-label="Search scope">
          {SEARCH_FIELD_OPTIONS.map((option) => (
            <button
              key={option.value}
              className="search-scope__option"
              type="button"
              role="menuitemradio"
              aria-checked={searchField === option.value}
              onClick={() => {
                onChange(option.value)
                setOpen(false)
                triggerRef.current?.focus()
              }}
            >
              {option.label}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

function Navbar({
  query,
  onQueryChange,
  inputRef,
  suggestions,
  searchStatus,
  onSelectMovie,
  onSearchSubmit,
  onSuggest,
  user,
  onSignIn,
  onSignOut,
  onLibrary,
  onHome,
  displayName,
  searchField,
  onSearchFieldChange,
  mediaType,
}) {
  const [focused, setFocused] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1)
  const [dismissed, setDismissed] = useState(false)
  const [hiddenOnScroll, setHiddenOnScroll] = useState(false)
  const wrapperRef = useRef(null)
  const accountMenuRef = useRef(null)
  const accountTriggerRef = useRef(null)
  const previousScrollYRef = useRef(0)
  const [accountMenuOpen, setAccountMenuOpen] = useState(false)
  const queryText = query.trim()
  const visibleSuggestions = suggestions.slice(0, 12)
  const expanded = focused && !dismissed && queryText.length > 0
  const listId = 'movie-search-results'
  const fullDisplayName = typeof displayName === 'string' ? displayName : ''
  const mobileDisplayName = fullDisplayName.length > 5
    ? `${fullDisplayName.slice(0, 5)}…`
    : fullDisplayName
  const searchPlaceholder = searchField !== 'all'
    ? `Search by ${searchField}...`
    : mediaType === 'tv'
      ? 'Search web series'
      : mediaType === 'all'
        ? 'Search movies and series'
        : 'Search movies'

  useEffect(() => {
    if (!focused) return undefined
    function closeOnOutsideClick(event) {
      if (!wrapperRef.current?.contains(event.target)) setFocused(false)
    }
    document.addEventListener('pointerdown', closeOnOutsideClick)
    return () => document.removeEventListener('pointerdown', closeOnOutsideClick)
  }, [focused])

  useEffect(() => {
    if (!accountMenuOpen) return undefined

    function closeOnOutsideClick(event) {
      if (!accountMenuRef.current?.contains(event.target)) setAccountMenuOpen(false)
    }

    function closeOnEscape(event) {
      if (event.key === 'Escape') {
        event.preventDefault()
        setAccountMenuOpen(false)
        accountTriggerRef.current?.focus()
      }
    }

    document.addEventListener('pointerdown', closeOnOutsideClick)
    document.addEventListener('keydown', closeOnEscape)
    return () => {
      document.removeEventListener('pointerdown', closeOnOutsideClick)
      document.removeEventListener('keydown', closeOnEscape)
    }
  }, [accountMenuOpen])

  useEffect(() => {
    previousScrollYRef.current = window.scrollY

    function updateVisibility() {
      const currentScrollY = window.scrollY
      if (window.innerWidth > 768 || currentScrollY <= 60) {
        setHiddenOnScroll(false)
      } else if (currentScrollY > previousScrollYRef.current + 2) {
        setHiddenOnScroll(true)
      } else if (currentScrollY < previousScrollYRef.current - 2) {
        setHiddenOnScroll(false)
      }
      previousScrollYRef.current = currentScrollY
    }

    window.addEventListener('scroll', updateVisibility, { passive: true })
    window.addEventListener('resize', updateVisibility)
    return () => {
      window.removeEventListener('scroll', updateVisibility)
      window.removeEventListener('resize', updateVisibility)
    }
  }, [])

  function goHome(event) {
    event.preventDefault()
    onHome()
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  function choose(movie) {
    const movieId = movie.movie_id ?? movie.Movie_ID
    setFocused(false)
    setDismissed(true)
    setActiveIndex(-1)
    onSelectMovie(movieId)
    inputRef.current?.blur()
  }

  function submitSearch() {
    setFocused(false)
    setDismissed(true)
    setActiveIndex(-1)
    onSearchSubmit(queryText)
    inputRef.current?.blur()
  }

  function handleKeyDown(event) {
    if (event.key === 'ArrowDown' && visibleSuggestions.length) {
      event.preventDefault()
      setActiveIndex((index) => (index + 1) % visibleSuggestions.length)
    } else if (event.key === 'ArrowUp' && visibleSuggestions.length) {
      event.preventDefault()
      setActiveIndex((index) => (index <= 0 ? visibleSuggestions.length - 1 : index - 1))
    } else if (event.key === 'Enter') {
      event.preventDefault()
      submitSearch()
    } else if (event.key === 'Escape' && expanded) {
      event.preventDefault()
      setDismissed(true)
      setActiveIndex(-1)
    }
  }

  function suggestTypedMovie() {
    setFocused(false)
    setDismissed(true)
    onSuggest(queryText)
  }

  return (
    <header className={hiddenOnScroll ? 'site-header site-header--hidden' : 'site-header'}>
      <nav className="nav-wrap" aria-label="Main navigation">
        <a className="brand" href="#home" aria-label="Picks4U home" onClick={goHome}>
          <img className="brand-mark" src={imageAssets.logo} alt="" aria-hidden="true" />
          <span className="brand-name">Picks4U</span>
        </a>
        <div className="nav-search-wrap" ref={wrapperRef}>
          <form
            className="nav-search"
            role="search"
            onSubmit={(event) => {
              event.preventDefault()
              submitSearch()
            }}
          >
            <SearchScopeMenu searchField={searchField} onChange={onSearchFieldChange} />
            <input
              ref={inputRef}
              type="search"
              role="combobox"
              aria-label={searchField === 'all' ? 'Search titles, cast, and directors' : `Search by ${searchField}`}
              aria-autocomplete="list"
              aria-expanded={expanded}
              aria-controls={listId}
              aria-activedescendant={activeIndex >= 0 ? `${listId}-${activeIndex}` : undefined}
              placeholder={searchPlaceholder}
              value={query}
              onFocus={() => setFocused(true)}
              onChange={(event) => {
                onQueryChange(event.target.value)
                setActiveIndex(-1)
                setDismissed(false)
              }}
              onKeyDown={handleKeyDown}
            />
          </form>
          {expanded && (
            <div className="search-panel">
              <div className="search-panel__results" id={listId} role="listbox" aria-label="Movie search suggestions">
                {searchStatus === 'loading' && (
                  <p className="search-panel__message" role="status">Searching the catalogue…</p>
                )}
                {searchStatus === 'error' && (
                  <p className="search-panel__message search-panel__message--error" role="status">
                    Search suggestions are temporarily unavailable.
                  </p>
                )}
                {searchStatus === 'success' && visibleSuggestions.map((movie, index) => {
                  const movieId = movie.movie_id ?? movie.Movie_ID
                  const title = movie.title ?? movie.Title
                  const year = movie.year || movie.Year || 'Year unknown'
                  const languages = Array.isArray(movie.languages)
                    ? movie.languages
                    : String(movie.languages || movie.Language || '').split(',').map((item) => item.trim()).filter(Boolean)
                  const language = movie.primary_language
                    || movie.language
                    || languages[0]
                    || 'Language unknown'
                  const director = Array.isArray(movie.directors)
                    ? movie.directors.find(Boolean)
                    : movie.director || movie.directors
                  const genres = Array.isArray(movie.genres)
                    ? movie.genres
                    : String(movie.genres || movie.Genres || '').split(',').map((genre) => genre.trim()).filter(Boolean)
                  const hint = [
                    director && `Dir. ${director}`,
                    genres.length > 0 && `Genres: ${genres.slice(0, 2).join(', ')}`,
                  ].filter(Boolean).join(' · ')

                  return (
                    <button
                      className="search-option"
                      id={`${listId}-${index}`}
                      key={movieId}
                      type="button"
                      role="option"
                      tabIndex={-1}
                      aria-selected={index === activeIndex}
                      onMouseDown={(event) => event.preventDefault()}
                      onClick={() => choose(movie)}
                    >
                      <span className="search-option__art"><MovieArtwork url={movie.poster_url} title={title} /></span>
                      <span className="search-option__copy">
                        <strong>{title}</strong>
                        <span>{year} · {language}</span>
                        {hint && <span className="search-option__hint">{hint}</span>}
                      </span>
                    </button>
                  )
                })}
                {searchStatus === 'success' && visibleSuggestions.length === 0 && (
                  <p className="search-panel__message">No matching titles in the catalogue.</p>
                )}
              </div>
              <div className="search-panel__footer">
                {searchStatus === 'success' && suggestions.length > 0 && (
                  <button
                    className="search-panel__view-all"
                    type="button"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={submitSearch}
                  >
                    View all {suggestions.length} results for '{queryText}'
                  </button>
                )}
                <button
                  className="search-panel__suggest"
                  type="button"
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={suggestTypedMovie}
                >
                  Can’t find it? Suggest this movie
                </button>
              </div>
            </div>
          )}
        </div>
        <div className="nav-actions">
          <button className="button button--outline nav-suggest" type="button" onClick={() => onSuggest('')}>
            Suggest a movie
          </button>
          {user ? (
            <>
              <button className="button button--outline nav-library" type="button" onClick={onLibrary}>
                My Library
              </button>
              <div className="nav-account" ref={accountMenuRef}>
                <button
                  ref={accountTriggerRef}
                  className="nav-user-name"
                  type="button"
                  title={fullDisplayName}
                  aria-haspopup="menu"
                  aria-expanded={accountMenuOpen}
                  aria-controls={accountMenuOpen ? 'account-menu' : undefined}
                  onClick={() => setAccountMenuOpen((current) => !current)}
                >
                  <span className="nav-user-name__desktop">{fullDisplayName}</span>
                  <span className="nav-user-name__mobile">{mobileDisplayName}</span>
                </button>
                {accountMenuOpen && (
                  <div className="nav-account-menu" id="account-menu" role="menu" aria-label="Account">
                    <button
                      type="button"
                      role="menuitem"
                      onClick={() => {
                        setAccountMenuOpen(false)
                        onSignOut()
                      }}
                    >
                      Sign out
                    </button>
                  </div>
                )}
              </div>
            </>
          ) : (
            <button className="button button--primary nav-sign-in" type="button" onClick={onSignIn}>
              Sign In
            </button>
          )}
        </div>
      </nav>
    </header>
  )
}

export default Navbar
