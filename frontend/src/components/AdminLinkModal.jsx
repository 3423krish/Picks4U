import { useEffect, useRef, useState } from 'react'

function AdminLinkModal({ open, initialUrl, onClose, onSuccess }) {
  const [password, setPassword] = useState('')
  const [url, setUrl] = useState(initialUrl || '')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [loading, setLoading] = useState(false)
  const dialogRef = useRef(null)

  useEffect(() => {
    if (open) {
      setUrl(initialUrl || '')
      setPassword('')
      setError('')
      setNotice('')
    }
  }, [initialUrl, open])

  useEffect(() => {
    if (!open) return undefined
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const dialog = dialogRef.current
    function trapFocus(event) {
      if (event.key === 'Escape' && !loading) {
        event.preventDefault()
        onClose()
      }
      if (event.key !== 'Tab' || !dialog) return
      const focusable = [...dialog.querySelectorAll(
        'button:not(:disabled), input:not(:disabled), [tabindex]:not([tabindex="-1"])',
      )]
      if (!focusable.length) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      }
    }
    dialog?.addEventListener('keydown', trapFocus)
    dialog?.querySelector('input[type="password"]')?.focus()
    return () => {
      document.body.style.overflow = previousOverflow
      dialog?.removeEventListener('keydown', trapFocus)
    }
  }, [loading, onClose, open])

  if (!open) return null

  async function handleSubmit(event) {
    event.preventDefault()
    setError('')
    setNotice('')
    setLoading(true)
    try {
      const response = await fetch('/api/admin/link', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password, url: url.trim() }),
      })
      const data = await response.json().catch(() => ({}))
      if (!response.ok) {
        throw new Error(data.error || 'Could not update the action link.')
      }
      onSuccess(data.url || '')
      setNotice(data.url ? 'Action link updated.' : 'Action link cleared.')
    } catch (submitError) {
      setError(submitError.message || 'Could not update the action link.')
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
        ref={dialogRef}
        className="auth-modal admin-link-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="admin-link-modal-title"
      >
        <button
          className="auth-modal__close"
          type="button"
          aria-label="Close action link dialog"
          disabled={loading}
          onClick={onClose}
        >
          ×
        </button>
        <span className="eyebrow">ACTION LINK</span>
        <h2 id="admin-link-modal-title">Configure base URL</h2>
        <p className="auth-modal__intro">Leave the URL empty to clear the movie action button.</p>
        <form className="auth-form" onSubmit={handleSubmit}>
          <label className="auth-field">
            <span>Password</span>
            <input
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              placeholder="Enter admin password"
            />
          </label>
          <label className="auth-field">
            <span>Base URL</span>
            <input
              type="text"
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              placeholder="https://example.com/watch/"
              maxLength={500}
            />
          </label>
          {error && <p className="auth-message auth-message--error" role="alert">{error}</p>}
          {notice && <p className="auth-message auth-message--success" role="status">{notice}</p>}
          <button className="button button--primary auth-submit" type="submit" disabled={loading}>
            {loading ? 'Saving…' : 'Save Action Link'}
          </button>
        </form>
      </section>
    </div>
  )
}

export default AdminLinkModal