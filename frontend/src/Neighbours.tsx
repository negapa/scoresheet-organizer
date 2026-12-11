import { useMemo, useState } from 'react'
import { imageUrl, sheetVersion, sheetsOnPage, type BoardGuess, type Review } from './api'

type Props = { run: string; review: Review; boards: BoardGuess | null; pageKey: string; sheetId?: string; onGo: (pageIndex: number, sheetId: string) => void }

/** The sheets just before and after the one being checked, so a continuation can be compared with what it continues. */
export function Neighbours(p: Props) {
  const [mode, setMode] = useState<'sheet' | 'board'>(() => { try { return localStorage.getItem('sso-nbmode') === 'board' ? 'board' : 'sheet' } catch { return 'sheet' } })
  const flat = useMemo(() => p.review.order.flatMap((key, pageIndex) => sheetsOnPage(p.review, key).filter(s => !s.empty).map(s => ({ s, pageIndex }))), [p.review])
  const at = flat.findIndex(f => f.s.id === p.sheetId)
  if (at < 0) return null
  const items = [-2, -1, 1, 2].map(d => ({ d, f: flat[at + d] })).filter(x => x.f)
  const label = (id: string) => { const b = p.boards?.sheets[id]; return b?.board != null ? `Board ${b.board}${b.confirmed ? '' : ' (expected)'}` : 'Board unknown' }
  return (
    <section className="sheetcard neighbours" aria-label="Neighbouring sheets">
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <h3 style={{ margin: 0 }}>Nearby sheets</h3>
        <div className="seg" role="group" aria-label="What to show">
          {(['sheet', 'board'] as const).map(m => (
            <button key={m} aria-pressed={mode === m} onClick={() => { setMode(m); try { localStorage.setItem('sso-nbmode', m) } catch { /* private window */ } }}>{m === 'sheet' ? 'Sheet' : 'Board no.'}</button>
          ))}
        </div>
      </div>
      {items.map(({ d, f }) => (
        <button key={f.s.id} className="nbitem" onClick={() => p.onGo(f.pageIndex, f.s.id)} aria-label={`${d < 0 ? 'Previous' : 'Next'} sheet: ${label(f.s.id)}`}>
          <span className="hint" style={{ margin: 0 }}>{d < 0 ? (d === -1 ? 'Previous' : 'Before that') : (d === 1 ? 'Next' : 'After that')} · {label(f.s.id)}</span>
          <img className={mode === 'board' ? 'nbboard' : 'nbsheet'} loading="lazy" alt=""
            src={imageUrl(p.run, mode, f.s.id, 320, sheetVersion(f.s))} />
        </button>
      ))}
    </section>
  )
}
