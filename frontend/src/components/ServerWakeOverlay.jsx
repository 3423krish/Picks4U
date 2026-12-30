import { useEffect, useState } from 'react'

const FUN_MESSAGES = [
  'Dusting off the projector lens…',
  'Untangling 55,000+ film reels…',
  'Warming up the recommendation engine…',
  'Teaching the algorithm good taste…',
  'Cueing up the opening credits…',
  'Almost showtime — grabbing the popcorn…',
]

const FEED_TOKENS = ['REELS', 'SCIFI', 'DRAMA', 'HINDI', 'NOIR', 'COMEDY', 'PICKS']

function ServerWakeOverlay({ status, onWake }) {
  const [elapsed, setElapsed] = useState(0)
  const [msgIndex, setMsgIndex] = useState(0)
  const [tokenIndex, setTokenIndex] = useState(0)
  const [boosts, setBoosts] = useState(0)
  const [sparking, setSparking] = useState(false)

  useEffect(() => {
    if (status !== 'waking') {
      setElapsed(0)
      setMsgIndex(0)
      setBoosts(0)
      return undefined
    }

    const secTimer = window.setInterval(() => setElapsed((s) => s + 1), 1000)
    const msgTimer = window.setInterval(
      () => setMsgIndex((i) => (i + 1) % FUN_MESSAGES.length),
      4500,
    )
    const tokenTimer = window.setInterval(
      () => setTokenIndex((i) => (i + 1) % FEED_TOKENS.length),
      1900,
    )

    return () => {
      window.clearInterval(secTimer)
      window.clearInterval(msgTimer)
      window.clearInterval(tokenTimer)
    }
  }, [status])

  if (status === 'online') return null

  function handleEngineTap() {
    setBoosts((b) => b + 1)
    setSparking(true)
    window.setTimeout(() => setSparking(false), 550)
  }

  const activeToken = FEED_TOKENS[tokenIndex]

  return (
    <div className="wake-overlay" role="status" aria-live="polite">
      <div className="wake-stage">
        {/* Background animated wires going into & out of the box */}
        <svg
          className={`wake-wires${status === 'waking' ? ' wake-wires--active' : ''}`}
          viewBox="0 0 800 320"
          preserveAspectRatio="none"
          aria-hidden="true"
        >
          {/* Left incoming wires */}
          <path className="wire-track" d="M 0 60 C 120 60, 140 130, 250 130" />
          <path className="wire-track" d="M 0 160 L 250 160" />
          <path className="wire-track" d="M 0 260 C 120 260, 140 190, 250 190" />

          {/* Right outgoing wires */}
          <path className="wire-track" d="M 550 130 C 660 130, 680 60, 800 60" />
          <path className="wire-track" d="M 550 160 L 800 160" />
          <path className="wire-track" d="M 550 190 C 660 190, 680 260, 800 260" />

          {/* Animated gold energy pulses */}
          <path className="wire-pulse wire-pulse--1" d="M 0 60 C 120 60, 140 130, 250 130" />
          <path className="wire-pulse wire-pulse--2" d="M 0 160 L 250 160" />
          <path className="wire-pulse wire-pulse--3" d="M 0 260 C 120 260, 140 190, 250 190" />

          <path className="wire-pulse wire-pulse--out-1" d="M 550 130 C 660 130, 680 60, 800 60" />
          <path className="wire-pulse wire-pulse--out-2" d="M 550 160 L 800 160" />
          <path className="wire-pulse wire-pulse--out-3" d="M 550 190 C 660 190, 680 260, 800 260" />
        </svg>

        <div className={`wake-card${sparking ? ' wake-card--spark' : ''}`}>
          {/* Interactive engine core button */}
          <button
            type="button"
            className={`wake-engine${status === 'waking' ? ' wake-engine--active' : ''}${sparking ? ' wake-engine--pulse' : ''}`}
            onClick={status === 'waking' ? handleEngineTap : onWake}
            title={status === 'waking' ? 'Tap to boost the engine!' : 'Wake up Picks4U'}
          >
            <span className="wake-engine__ring" />
            <span className="wake-engine__jaw wake-engine__jaw--top" />
            <span className="wake-engine__jaw wake-engine__jaw--bottom" />
            <span className="wake-engine__core" />
            {sparking && (
              <span className="wake-sparks" aria-hidden="true">
                <i /><i /><i /><i /><i /><i />
              </span>
            )}
          </button>

          {/* Letter-eating conveyor belt when waking */}
          {status === 'waking' && (
            <div className="wake-conveyor" aria-hidden="true">
              <span className="wake-token" key={tokenIndex}>
                {activeToken}
              </span>
              <span className="wake-spit" key={`spit-${tokenIndex}`}>
                ✦ ✦ ✦
              </span>
            </div>
          )}

          <span className="eyebrow">
            {status === 'waking' ? 'WARMING UP ENGINE' : 'STANDBY MODE'}
          </span>

          <h2>
            {status === 'waking'
              ? 'Waking up Picks4U…'
              : 'Our cinema engine is resting'}
          </h2>

          <p className="wake-subtitle">
            {status === 'waking'
              ? `${FUN_MESSAGES[msgIndex]} (${elapsed}s elapsed)`
              : 'To stay free, our backend naps after inactivity. Tap below to wake it up and feed the projector.'}
          </p>

          {status === 'sleeping' ? (
            <button
              type="button"
              className="button button--primary wake-button"
              onClick={onWake}
            >
              Wake up Picks4U <span aria-hidden="true">↗</span>
            </button>
          ) : (
            <>
              <div className="wake-progress" aria-hidden="true">
                <span className="wake-progress__bar" />
              </div>
              <button
                type="button"
                className="wake-boost-btn"
                onClick={handleEngineTap}
              >
                Tap engine to send a spark {boosts > 0 ? `(${boosts})` : '⚡'}
              </button>
            </>
          )}
        </div>
      </div>
    </div>
  )
}

export default ServerWakeOverlay