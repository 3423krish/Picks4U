import { createContext, useContext, useEffect, useMemo, useState } from 'react'
import { isSupabaseConfigured, supabase } from '../lib/supabase.js'

const AuthContext = createContext(null)

export function AuthProvider({ children }) {
  const [session, setSession] = useState(null)
  const [authLoading, setAuthLoading] = useState(isSupabaseConfigured)
  const [authError, setAuthError] = useState('')
  const [libraryRows, setLibraryRows] = useState([])
  const [libraryStatus, setLibraryStatus] = useState('idle')
  const [libraryError, setLibraryError] = useState('')
  const [libraryRevision, setLibraryRevision] = useState(0)
  const [pendingMovieIds, setPendingMovieIds] = useState([])
  const [authModalOpen, setAuthModalOpen] = useState(false)

  const user = session?.user ?? null
  const displayName = user?.user_metadata?.full_name?.trim()
    || user?.user_metadata?.display_name?.trim()
    || 'Member'
  const movieStatuses = useMemo(
    () => new Map(libraryRows.map((row) => [row.movie_id, row.status])),
    [libraryRows],
  )

  useEffect(() => {
    if (!supabase) return undefined

    let active = true
    const { data: { subscription } } = supabase.auth.onAuthStateChange((_event, nextSession) => {
      if (active) setSession(nextSession)
    })

    supabase.auth.getSession()
      .then(({ data, error }) => {
        if (!active) return
        if (error) {
          setAuthError(error.message)
          return
        }
        setSession(data.session)
      })
      .catch((error) => {
        if (active) setAuthError(error.message || 'Unable to restore your sign-in session.')
      })
      .finally(() => {
        if (active) setAuthLoading(false)
      })

    return () => {
      active = false
      subscription.unsubscribe()
    }
  }, [])

  useEffect(() => {
    if (!user) {
      setLibraryRows([])
      setLibraryStatus('idle')
      setLibraryError('')
      return undefined
    }

    let active = true
    setLibraryStatus('loading')
    setLibraryError('')

    supabase
      .from('user_movies')
      .select('movie_id, tmdb_id, status')
      .eq('user_id', user.id)
      .then(({ data, error }) => {
        if (!active) return
        if (error) {
          setLibraryError(error.message)
          setLibraryStatus('error')
          return
        }
        setLibraryRows(data || [])
        setLibraryStatus('success')
      })
      .catch((error) => {
        if (!active) return
        setLibraryError(error.message || 'Unable to load your movie library.')
        setLibraryStatus('error')
      })

    return () => {
      active = false
    }
  }, [user?.id, libraryRevision])

  async function signIn(email, password) {
    if (!supabase) throw new Error('Sign-in is unavailable until Supabase is configured.')
    const { data, error } = await supabase.auth.signInWithPassword({ email, password })
    if (error) throw error
    setAuthError('')
    return data
  }

  async function signUp(email, password, name) {
    if (!supabase) throw new Error('Sign-up is unavailable until Supabase is configured.')
    const displayName = name.trim()
    if (!displayName) throw new Error('Enter your name to create your account.')
    const { data, error } = await supabase.auth.signUp({
      email,
      password,
      options: { data: { full_name: displayName, display_name: displayName } },
    })
    if (error) throw error
    setAuthError('')
    return data
  }

  async function updateDisplayName(newName) {
    if (!supabase || !user) throw new Error('Sign in before editing your name.')
    const displayName = newName.trim()
    if (!displayName) throw new Error('Name cannot be empty.')
    const { data, error } = await supabase.auth.updateUser({
      data: { full_name: displayName, display_name: displayName },
    })
    if (error) throw error
    if (data.user) {
      setSession((current) => current ? { ...current, user: data.user } : current)
    }
    return data.user
  }

  async function signOut() {
    if (!supabase) throw new Error('Sign-out is unavailable until Supabase is configured.')
    try {
      const { error } = await supabase.auth.signOut()
      if (error) throw error
      setAuthError('')
    } catch (error) {
      setAuthError(error.message || 'Sign-out could not be completed.')
      throw error
    }
  }

  function refreshLibrary() {
    setLibraryRevision((revision) => revision + 1)
  }

  async function toggleMovieStatus(movie, status) {
    if (!user) {
      setAuthModalOpen(true)
      return
    }
    if (libraryStatus !== 'success') {
      throw new Error('Your movie library is not ready. Try again after it has loaded.')
    }
    if (!['watched', 'watchlist'].includes(status)) {
      throw new Error('Choose either Watched or Watch Next.')
    }

    const movieId = String(movie?.movie_id ?? '').trim()
    if (!movieId) throw new Error('This movie is missing its catalogue ID and cannot be saved.')
    if (pendingMovieIds.includes(movieId)) return

    const previousRow = libraryRows.find((row) => row.movie_id === movieId)
    const isRemoving = previousRow?.status === status
    const nextRows = isRemoving
      ? libraryRows.filter((row) => row.movie_id !== movieId)
      : previousRow
        ? libraryRows.map((row) => (
          row.movie_id === movieId
            ? { ...row, tmdb_id: movie.tmdb_id || null, status }
            : row
        ))
        : [...libraryRows, { movie_id: movieId, tmdb_id: movie.tmdb_id || null, status }]

    setLibraryRows(nextRows)
    setPendingMovieIds((ids) => [...ids, movieId])

    try {
      let result
      if (isRemoving) {
        result = await supabase
          .from('user_movies')
          .delete()
          .eq('user_id', user.id)
          .eq('movie_id', movieId)
          .select('movie_id')
          .maybeSingle()
      } else if (previousRow) {
        result = await supabase
          .from('user_movies')
          .update({ tmdb_id: movie.tmdb_id || null, status })
          .eq('user_id', user.id)
          .eq('movie_id', movieId)
          .select('movie_id')
          .maybeSingle()
      } else {
        result = await supabase
          .from('user_movies')
          .insert({ user_id: user.id, movie_id: movieId, tmdb_id: movie.tmdb_id || null, status })
          .select('movie_id')
          .single()
      }

      if (result.error) throw result.error
      if (!result.data) throw new Error('Your library did not save this change. Refresh it and try again.')
    } catch (error) {
      setLibraryRows((rows) => {
        const withoutMovie = rows.filter((row) => row.movie_id !== movieId)
        return previousRow ? [...withoutMovie, previousRow] : withoutMovie
      })
      throw error
    } finally {
      setPendingMovieIds((ids) => ids.filter((id) => id !== movieId))
    }
  }

  const value = {
    authError,
    authLoading,
    authModalOpen,
    clearAuthError: () => setAuthError(''),
    closeAuthModal: () => setAuthModalOpen(false),
    displayName,
    isSupabaseConfigured,
    libraryError,
    libraryRows,
    libraryStatus,
    movieStatuses,
    openAuthModal: () => setAuthModalOpen(true),
    pendingMovieIds,
    refreshLibrary,
    session,
    signIn,
    signOut,
    signUp,
    toggleMovieStatus,
    updateDisplayName,
    user,
  }

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useUserMovies() {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useUserMovies must be used within an AuthProvider.')
  return context
}
