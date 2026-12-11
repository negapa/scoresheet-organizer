import { useEffect, useRef, useState } from 'react'
import { api, imageUrl, sheetsOnPage, type Review, type Sheet } from './api'
import { Annotator, poly, type Pt } from './Annotator'
import { sheetTone } from './Gallery'

export const TONE_COLOUR: Record<string, string> = { ok: '#12703a', needs: '#d98a00', continuation: '#1f5fd1', single: '#6b3fb5', missing: '#b3261e' }

/** The original scanned page with each detected sheet outlined: green checked, amber needs you, blue continuation, purple single. */
export function ScanView({ run, review, pageKey, selected, onSelect, report }: {
  run: string; review: Review; pageKey: string; selected: string | undefined; onSelect: (id: string) => void; report: (m: string) => void
}) {
  const [size, setSize] = useState<{ width: number; height: number } | null>(null)
  const [box, setBox] = useState({ w: 800, h: 600 })
  const stage = useRef<HTMLDivElement>(null)
  const [zoom, setZoom] = useState(1)
  useEffect(() => setZoom(1), [pageKey])

  useEffect(() => {
    setSize(null)
    api.pageInfo(run, pageKey).then(setSize).catch(e => report(e.message))
  }, [run, pageKey, report])
  useEffect(() => {
    const el = stage.current
    if (!el) return
    const measure = () => setBox({ w: Math.max(200, el.clientWidth - 24), h: Math.max(200, el.clientHeight - 24) })
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [size])

  // Mouse wheel zooms around the pointer; the stage scrolls when the page is larger than the space.
  useEffect(() => {
    const el = stage.current
    if (!el) return
    const onWheel = (e: WheelEvent) => {
      e.preventDefault()
      const rect = el.getBoundingClientRect()
      const px = e.clientX - rect.left, py = e.clientY - rect.top
      setZoom(z => {
        const next = Math.max(1, Math.min(6, z * (e.deltaY < 0 ? 1.15 : 1 / 1.15)))
        const k = next / z
        requestAnimationFrame(() => { el.scrollLeft = (el.scrollLeft + px) * k - px; el.scrollTop = (el.scrollTop + py) * k - py })
        return next
      })
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [size])

  const sheets = sheetsOnPage(review, pageKey).filter((s: Sheet) => !s.empty && s.corners)
  return (
    <div className="drawstage zoomable" ref={stage} style={{ flex: 1 }}>
      {size && (
        <div className="zoombar" role="group" aria-label="Zoom">
          <button className="btn" aria-label="Zoom out" onClick={() => setZoom(z => Math.max(1, z / 1.3))}>−</button>
          <button className="btn" onClick={() => setZoom(1)} title="Fit the whole page">Fit</button>
          <button className="btn" aria-label="Zoom in" onClick={() => setZoom(z => Math.min(6, z * 1.3))}>+</button>
        </div>
      )}
      {!size ? <div className="empty-state">Loading the page…</div> : (
        <Annotator src={imageUrl(run, 'page', pageKey, 1400)} width={size.width} height={size.height} mode="none"
          displayWidth={Math.round(size.width * Math.min(box.w / size.width, box.h / size.height) * zoom)}>
          {sheets.map((s, i) => {
            const tone = sheetTone(review, pageKey, s)
            const colour = TONE_COLOUR[tone]
            const pts = s.corners as Pt[]
            const on = s.id === selected
            return (
              <g key={s.id} style={{ cursor: 'pointer' }} onPointerDown={e => { e.stopPropagation(); onSelect(s.id) }}>
                <polygon points={poly(pts)} fill={on ? `${colour}22` : 'transparent'} stroke={colour} strokeWidth={size.width / (on ? 140 : 300)} strokeLinejoin="round" />
                <text x={pts[0][0] + size.width / 60} y={pts[0][1] + size.width / 22} fontSize={size.width / 22} fontWeight="700" fill={colour}
                  stroke="#fff" strokeWidth={size.width / 400} paintOrder="stroke">{i + 1}</text>
              </g>
            )
          })}
        </Annotator>
      )}
    </div>
  )
}
