import { createPortal } from "react-dom";
import { useEffect, useRef, useState } from 'react'
import { getMovieSongs } from '../services/api.js'

function setAudioSource(audio, source) {
  audio.pause()
  audio.setAttribute('src', source)
  audio.load()
  audio.currentTime = 0
}

function formatDuration(duration) {
  if (!Number.isFinite(duration) || duration <= 0) return '--:--'
  const seconds = Math.floor(duration / 1000)
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`
}

function MovieSongsModal({ movie, initialData = null, onClose }) {
  const [songsState, setSongsState] = useState(() => (
    initialData?.movie_id === movie.movie_id
      ? { status: 'success', data: initialData, error: '' }
      : { status: 'loading', data: null, error: '' }
  ))
  const [playingTrack, setPlayingTrack] = useState(null)
  const [previewError, setPreviewError] = useState('')
  const audioRef = useRef(null)
  const endedHandlerRef = useRef(null)
  const previewTimerRef = useRef(null)

  useEffect(() => {
    if (initialData?.movie_id === movie.movie_id) {
      return undefined
    }

    const controller = new AbortController()
    getMovieSongs(movie.movie_id, controller.signal, movie.media_type)
      .then((data) => setSongsState({ status: 'success', data, error: '' }))
      .catch((error) => {
        if (error.name !== 'AbortError') {
          setSongsState({ status: 'error', data: null, error: error.message })
        }
      })
    return () => controller.abort()
  }, [movie.movie_id, movie.media_type, initialData])

  useEffect(() => {
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    function handleKeyDown(event) {
      if (event.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.body.style.overflow = previousOverflow
      document.removeEventListener('keydown', handleKeyDown)
      window.clearTimeout(previewTimerRef.current)
      audioRef.current?.removeEventListener('ended', endedHandlerRef.current)
      audioRef.current?.pause()
    }
  }, [onClose])

  function stopPreview() {
    window.clearTimeout(previewTimerRef.current)
    audioRef.current?.removeEventListener('ended', endedHandlerRef.current)
    endedHandlerRef.current = null
    audioRef.current?.pause()
    setPlayingTrack(null)
  }

  async function togglePreview(track) {
    if (playingTrack === track.track_number && audioRef.current && !audioRef.current.paused) {
      stopPreview()
      return
    }
    stopPreview()
    setPreviewError('')
    const audio = audioRef.current || new Audio()
    audioRef.current = audio
    setAudioSource(audio, track.preview_url)
    endedHandlerRef.current = () => setPlayingTrack(null)
    audio.addEventListener('ended', endedHandlerRef.current, { once: true })
    try {
      await audio.play()
      setPlayingTrack(track.track_number)
      previewTimerRef.current = window.setTimeout(stopPreview, 30000)
    } catch {
      setPreviewError('This preview could not be played. Please try another track.')
    }
  }

  const album = songsState.data?.album
  const tracks = songsState.data?.tracks || []
  const isSeries = movie.media_type === 'tv'
  const soundtrackLabel = isSeries ? 'SERIES SOUNDTRACK' : 'MOVIE SOUNDTRACK'
  const songsLabel = isSeries ? 'Songs in this series' : 'Songs in this movie'
  const mediaLabel = isSeries ? 'series' : 'movie'

  return createPortal(
    <div
      className="modal-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <section
        className="suggestion-modal soundtrack-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="soundtrack-title"
      >
        <div className="suggestion-modal__heading">
          <div>
            <span className="eyebrow">{soundtrackLabel}</span>
            <h2 id="soundtrack-title">{songsLabel}</h2>
          </div>
          <button className="icon-button" type="button" onClick={onClose} aria-label="Close soundtrack">
            ×
          </button>
        </div>

        {songsState.status === 'loading' && (
          <div className="soundtrack-state" role="status">
            <span className="loader" aria-hidden="true" />
            <p>Finding the {mediaLabel} soundtrack…</p>
          </div>
        )}
        {songsState.status === 'error' && (
          <div className="soundtrack-state soundtrack-state--error" role="alert">
            <p>{songsState.error}</p>
          </div>
        )}
        {songsState.status === 'success' && tracks.length === 0 && (
          <div className="soundtrack-state">
            <p>No soundtrack tracks were found for this {mediaLabel}.</p>
          </div>
        )}
        {songsState.status === 'success' && tracks.length > 0 && (
          <>
            {album && (
              <header className="soundtrack-album">
                {album.artwork_url && (
                  <img src={album.artwork_url} alt="" className="soundtrack-album__art" />
                )}
                <div>
                  <h3>{album.title}</h3>
                  {album.artist && <p>{album.artist}</p>}
                  {album.store_url && (
                    <a href={album.store_url} target="_blank" rel="noopener noreferrer">
                      View album <span aria-hidden="true">↗</span>
                    </a>
                  )}
                </div>
              </header>
            )}
            {previewError && <p className="soundtrack-error" role="alert">{previewError}</p>}
            <ol className="soundtrack-tracklist">
              {tracks.map((track, index) => {
                const trackNumber = track.track_number ?? index + 1
                const isPlaying = playingTrack === trackNumber
                return (
                  <li className="soundtrack-track" key={`${trackNumber}-${track.title}`}>
                    <span className="soundtrack-track__number">{trackNumber}</span>
                    <div className="soundtrack-track__copy">
                      <strong>{track.title || 'Untitled track'}</strong>
                      <span>{track.artist || 'Unknown artist'}</span>
                    </div>
                    <span className="soundtrack-track__duration">{formatDuration(track.duration_ms)}</span>
                    <button
                      className="soundtrack-track__play"
                      type="button"
                      disabled={!track.preview_url}
                      aria-label={`${isPlaying ? 'Pause' : 'Play'} 30-second preview of ${track.title}`}
                      onClick={() => togglePreview({ ...track, track_number: trackNumber })}
                    >
                      {isPlaying ? 'Pause' : 'Play'}
                    </button>
                    {track.store_url && (
                      <a
                        className="soundtrack-track__link"
                        href={track.store_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        aria-label={`Open ${track.title} in the music store`}
                      >
                        ↗
                      </a>
                    )}
                  </li>
                )
              })}
            </ol>
          </>
        )}
      </section>
    </div>,
    document.body
  )
}

export default MovieSongsModal
