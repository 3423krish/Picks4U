import { useEffect, useState } from 'react'

function AuthModal({ open, onClose, signIn, signUp, isSupabaseConfigured }) {
  const [mode, setMode] = useState('sign-in')
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [loading, setLoading] = useState(false)

  useEffect(() => {
    if (!open) return undefined
    function handleKeyDown(event) {
      if (event.key === 'Escape' && !loading) onClose()
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => document.removeEventListener('keydown', handleKeyDown)
  }, [loading, onClose, open])

  if (!open) return null

  async function handleSubmit(event) {
    event.preventDefault()
    setError('')
    setNotice('')
    setLoading(true)
    try {
      if (mode === 'sign-in') {
        await signIn(email.trim(), password)
        onClose()
        return
      }
      const data = await signUp(email.trim(), password, name.trim())
      if (data.session) {
        onClose()
      } else {
        setNotice('Your account is ready. Check your email to confirm your address, then sign in.')
        setMode('sign-in')
      }
    } catch (submitError) {
      setError(submitError.message || 'Authentication could not be completed. Please try again.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div
      className="auth-modal-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !loading) onClose()
      }}
    >
      <section
        className="auth-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="auth-modal-title"
      >
        <button className="auth-modal__close" type="button" aria-label="Close sign-in dialog" disabled={loading} onClick={onClose}>
          ×
        </button>
        <span className="eyebrow">YOUR PICKS4U LIBRARY</span>
        <h2 id="auth-modal-title">{mode === 'sign-in' ? 'Welcome back' : 'Create your account'}</h2>
        <p className="auth-modal__intro">Sign in to keep your movie picks close.</p>
        <div className="auth-tabs" role="tablist" aria-label="Choose authentication mode">
          <button
            className={mode === 'sign-in' ? 'auth-tab auth-tab--active' : 'auth-tab'}
            type="button"
            role="tab"
            aria-selected={mode === 'sign-in'}
            onClick={() => { setMode('sign-in'); setError(''); setNotice('') }}
          >
            Sign In
          </button>
          <button
            className={mode === 'sign-up' ? 'auth-tab auth-tab--active' : 'auth-tab'}
            type="button"
            role="tab"
            aria-selected={mode === 'sign-up'}
            onClick={() => { setMode('sign-up'); setError(''); setNotice('') }}
          >
            Sign Up
          </button>
        </div>
        <form className="auth-form" onSubmit={handleSubmit}>
          {mode === 'sign-up' && (
            <label className="auth-field">
              <span>Name</span>
              <input
                type="text"
                autoComplete="name"
                required
                value={name}
                onChange={(event) => setName(event.target.value)}
                placeholder="Enter your name"
              />
            </label>
          )}
          <label className="auth-field">
            <span>Email</span>
            <input
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              placeholder="you@example.com"
            />
          </label>
          <label className="auth-field">
            <span>Password</span>
            <input
              type="password"
              autoComplete={mode === 'sign-in' ? 'current-password' : 'new-password'}
              minLength="6"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder="At least 6 characters"
            />
          </label>
          {!isSupabaseConfigured && (
            <p className="auth-message auth-message--error" role="alert">
              Add VITE_SUPABASE_URL and VITE_SUPABASE_ANON_KEY to the frontend environment to enable accounts.
            </p>
          )}
          {error && <p className="auth-message auth-message--error" role="alert">{error}</p>}
          {notice && <p className="auth-message auth-message--success" role="status">{notice}</p>}
          <button className="button button--primary auth-submit" type="submit" disabled={loading || !isSupabaseConfigured}>
            {loading ? 'Please wait…' : mode === 'sign-in' ? 'Sign In' : 'Create Account'}
          </button>
        </form>
      </section>
    </div>
  )
}

export default AuthModal
