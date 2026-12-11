import { useState } from 'react'

/** Virtualized rows are already bounded; load their images eagerly and show failures. */
export function GalleryThumbnail({ src, fallback, board = false }: { src: string; fallback?: string; board?: boolean }) {
  const [loaded, setLoaded] = useState(false)
  const [useFallback, setUseFallback] = useState(false)
  const [failed, setFailed] = useState(false)
  return <>
    {!loaded && <span className="thumb-message" role="status">{failed ? 'Preview unavailable · select to inspect' : 'Loading preview…'}</span>}
    {!failed && <img src={useFallback ? fallback : src} alt="" loading="eager" decoding="async"
      className={board ? 'boardcrop' : ''} style={{ visibility: loaded ? 'visible' : 'hidden' }}
      onLoad={() => setLoaded(true)} onError={() => {
        setLoaded(false)
        if (fallback && !useFallback) setUseFallback(true)
        else setFailed(true)
      }} />}
    {useFallback && loaded && <span className="thumb-message fallback">Board area unavailable · full scan</span>}
  </>
}
