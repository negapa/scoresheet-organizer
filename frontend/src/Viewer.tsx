import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'

type View = { x: number; y: number; k: number }

/** Pan (drag) and zoom (wheel, buttons) an image without ever re-decoding it. */
export function Viewer({ src, alt, fitSignal }: { src: string; alt: string; fitSignal: number }) {
  const stage = useRef<HTMLDivElement>(null)
  const [natural, setNatural] = useState<{ w: number; h: number } | null>(null)
  const [view, setView] = useState<View>({ x: 0, y: 0, k: 1 })
  const [dragging, setDragging] = useState(false)
  const [loaded, setLoaded] = useState('')
  const [failed, setFailed] = useState('')
  const drag = useRef<{ x: number; y: number; vx: number; vy: number } | null>(null)

  const fit = useCallback(() => {
    const el = stage.current
    if (!el || !natural) return
    const k = Math.min(el.clientWidth / natural.w, el.clientHeight / natural.h)
    setView({ k, x: (el.clientWidth - natural.w * k) / 2, y: (el.clientHeight - natural.h * k) / 2 })
  }, [natural])

  useLayoutEffect(fit, [fit, fitSignal])
  useEffect(() => {
    const el = stage.current
    if (!el) return
    const ro = new ResizeObserver(fit)
    ro.observe(el)
    return () => ro.disconnect()
  }, [fit])

  const zoomAt = (cx: number, cy: number, factor: number) =>
    setView(v => {
      const k = Math.min(8, Math.max(0.1, v.k * factor))
      const f = k / v.k
      return { k, x: cx - (cx - v.x) * f, y: cy - (cy - v.y) * f }
    })

  // React's onWheel is passive; a native non-passive listener lets us stop page scroll.
  useEffect(() => {
    const el = stage.current
    if (!el) return
    const onWheel = (e: WheelEvent) => {
      e.preventDefault()
      const r = el.getBoundingClientRect()
      zoomAt(e.clientX - r.left, e.clientY - r.top, Math.exp(-e.deltaY * 0.0015))
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [])

  const center = (factor: number) => {
    const el = stage.current
    if (el) zoomAt(el.clientWidth / 2, el.clientHeight / 2, factor)
  }

  return (
    <>
      <div className="bar">
        <button className="btn" onClick={() => center(1.25)} aria-label="Zoom in">＋</button>
        <button className="btn" onClick={() => center(0.8)} aria-label="Zoom out">－</button>
        <button className="btn" onClick={fit} title="Alt+F">Fit</button>
        <span className="hint" style={{ margin: 0 }}>{Math.round(view.k * 100)}% · scroll to zoom, drag to move</span>
      </div>
      <div
        ref={stage}
        className={`stage${dragging ? ' dragging' : ''}`}
        onPointerDown={e => { try { (e.target as HTMLElement).setPointerCapture(e.pointerId) } catch { /* pointer already gone */ } drag.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y }; setDragging(true) }}
        onPointerMove={e => { const d = drag.current; if (d) setView(v => ({ ...v, x: d.vx + e.clientX - d.x, y: d.vy + e.clientY - d.y })) }}
        onPointerUp={() => { drag.current = null; setDragging(false) }}
        onDoubleClick={fit}
      >
        {loaded !== src && <div className="image-loading" role="status">{failed === src ? 'Could not load this image. Reload the page to retry.' : 'Loading page…'}</div>}
        <img
          key={src} className="sheet" src={src} alt={alt} draggable={false} fetchPriority="high"
          onLoad={e => { setNatural({ w: e.currentTarget.naturalWidth, h: e.currentTarget.naturalHeight }); setLoaded(src) }}
          onError={() => setFailed(src)}
          style={{ visibility: loaded === src ? 'visible' : 'hidden', transform: `translate(${view.x}px, ${view.y}px) scale(${view.k})` }}
        />
      </div>
    </>
  )
}
