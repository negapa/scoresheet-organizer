import { useEffect, useRef, useState, type ReactNode } from 'react'

export type Pt = [number, number]
export type Rect = [number, number, number, number]

type Props = {
  src: string
  width: number          // image size in the coordinates callers draw in (natural pixels)
  height: number
  mode: 'none' | 'rect' | 'quad' | 'edit'
  onRect?: (r: Rect) => void
  onQuad?: (q: Pt[]) => void
  value?: Pt[] | null          // 'edit' mode: the border being edited (null = none yet: drag to draw one)
  onChange?: (q: Pt[]) => void
  children?: ReactNode   // extra SVG shapes, in natural pixel coordinates
  resetKey?: unknown     // change to clear the in-progress drawing
  displayWidth?: number  // on-screen width in CSS pixels; default is the full width of the container
}

/** An image with an SVG overlay: drag a rectangle or click four corners; everything is in natural pixels. */
export function Annotator({ src, width, height, mode, onRect, onQuad, value, onChange, children, resetKey, displayWidth }: Props) {
  const [handle, setHandle] = useState<number | null>(null)
  const svg = useRef<SVGSVGElement>(null)
  const [drag, setDrag] = useState<{ a: Pt; b: Pt } | null>(null)
  const [points, setPoints] = useState<Pt[]>([])

  useEffect(() => { setDrag(null); setPoints([]) }, [resetKey, mode])

  const at = (e: React.PointerEvent): Pt => {
    const el = svg.current!
    const ctm = el.getScreenCTM()!.inverse()
    const p = new DOMPoint(e.clientX, e.clientY).matrixTransform(ctm)
    return [Math.max(0, Math.min(width, p.x)), Math.max(0, Math.min(height, p.y))]
  }

  const down = (e: React.PointerEvent) => {
    if (mode === 'edit') {
      try { (e.target as Element).setPointerCapture(e.pointerId) } catch { /* pointer already gone */ }
      const h = (e.target as Element).getAttribute('data-handle')
      if (h !== null) { setHandle(Number(h)); return }
      if (!value) { const p = at(e); setDrag({ a: p, b: p }) }
      return
    }
    if (mode === 'rect') { try { (e.target as Element).setPointerCapture(e.pointerId) } catch { /* pointer already gone */ } const p = at(e); setDrag({ a: p, b: p }) }
    if (mode === 'quad') {
      const next = [...points, at(e)]
      if (next.length === 4) { setPoints([]); onQuad?.(next) } else setPoints(next)
    }
  }
  const move = (e: React.PointerEvent) => {
    if (mode === 'edit' && handle !== null && value) { const next = value.map((p, i) => (i === handle ? at(e) : p)); onChange?.(next); return }
    if (drag) setDrag({ ...drag, b: at(e) })
  }
  const up = () => {
    if (mode === 'edit') {
      setHandle(null)
      if (drag) {
        const x0 = Math.min(drag.a[0], drag.b[0]), x1 = Math.max(drag.a[0], drag.b[0]), y0 = Math.min(drag.a[1], drag.b[1]), y1 = Math.max(drag.a[1], drag.b[1])
        setDrag(null)
        if (x1 - x0 > 12 && y1 - y0 > 12) onChange?.([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
      }
      return
    }
    if (!drag) return
    const r: Rect = [Math.min(drag.a[0], drag.b[0]), Math.min(drag.a[1], drag.b[1]), Math.max(drag.a[0], drag.b[0]), Math.max(drag.a[1], drag.b[1])]
    setDrag(null)
    if (r[2] - r[0] > 4 && r[3] - r[1] > 4) onRect?.(r)
  }

  const stroke = Math.max(2, width / 400)
  return (
    <div style={{ position: 'relative', width: displayWidth ?? '100%', flex: 'none', lineHeight: 0, background: 'var(--surface-2)', border: '1px solid var(--border)', borderRadius: 8, overflow: 'hidden' }}>
      <img src={src} alt="Sample sheet" style={{ width: '100%', display: 'block', userSelect: 'none' }} draggable={false} />
      <svg ref={svg} viewBox={`0 0 ${width} ${height}`} style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', cursor: mode === 'none' ? 'default' : mode === 'edit' && value ? 'default' : 'crosshair', touchAction: 'none' }}
        onPointerDown={down} onPointerMove={move} onPointerUp={up}>
        {children}
        {drag && <rect x={Math.min(drag.a[0], drag.b[0])} y={Math.min(drag.a[1], drag.b[1])} width={Math.abs(drag.b[0] - drag.a[0])} height={Math.abs(drag.b[1] - drag.a[1])}
          fill="rgba(31,95,209,.18)" stroke="#1f5fd1" strokeWidth={stroke} />}
        {mode === 'edit' && value && (
          <g>
            <polygon points={value.map(p => p.join(',')).join(' ')} fill="rgba(31,95,209,.14)" stroke="#1f5fd1" strokeWidth={stroke * 1.5} strokeLinejoin="round" style={{ pointerEvents: 'none' }} />
            {value.map((p, i) => <circle key={i} data-handle={i} cx={p[0]} cy={p[1]} r={stroke * 5} fill="#fff" stroke="#1f5fd1" strokeWidth={stroke * 1.5} style={{ cursor: 'grab' }} />)}
          </g>
        )}
        {points.length > 0 && <polyline points={points.map(p => p.join(',')).join(' ')} fill="none" stroke="#1f5fd1" strokeWidth={stroke} />}
        {points.map((p, i) => <circle key={i} cx={p[0]} cy={p[1]} r={stroke * 3} fill="#1f5fd1" />)}
      </svg>
    </div>
  )
}

export const poly = (pts: Pt[]) => pts.map(p => p.join(',')).join(' ')

/** Point inside a quad (TL,TR,BR,BL) at table units (u across, v down). */
export function bilinear(q: Pt[], u: number, v: number): Pt {
  const top: Pt = [q[0][0] + (q[1][0] - q[0][0]) * u, q[0][1] + (q[1][1] - q[0][1]) * u]
  const bottom: Pt = [q[3][0] + (q[2][0] - q[3][0]) * u, q[3][1] + (q[2][1] - q[3][1]) * u]
  return [top[0] + (bottom[0] - top[0]) * v, top[1] + (bottom[1] - top[1]) * v]
}

/** Order four clicked corners as TL, TR, BR, BL regardless of click order. */
export function orderQuad(pts: Pt[]): Pt[] {
  const c: Pt = [pts.reduce((s, p) => s + p[0], 0) / 4, pts.reduce((s, p) => s + p[1], 0) / 4]
  const sorted = [...pts].sort((a, b) => Math.atan2(a[1] - c[1], a[0] - c[0]) - Math.atan2(b[1] - c[1], b[0] - c[0]))
  const start = sorted.reduce((best, p, i) => (p[0] + p[1] < sorted[best][0] + sorted[best][1] ? i : best), 0)
  return [0, 1, 2, 3].map(i => sorted[(start + i) % 4])
}
