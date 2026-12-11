import { useState } from 'react'
import { api, type Review, type Sheet } from './api'
import { useAction } from './ui'

/** Each PDF needs its first board number and direction confirmed before boards can be numbered. */
export function StartingBoards({ run, review, onChange, report }: { run: string; review: Review; onChange: (r: Review) => void; report: (m: string) => void }) {
  const firsts = new Map<string, Sheet>()
  for (const key of review.order) {
    const page = review.pages[key]
    const sheet = Object.values(review.sheets).filter(s => s.page === key && !s.empty).sort((a, b) => a.position - b.position)[0]
    if (page && sheet && !firsts.has(page.source_pdf)) firsts.set(page.source_pdf, sheet)
  }
  const [draft, setDraft] = useState<Record<string, { board: string; direction: string }>>({})
  const { busy, run: act } = useAction(report)
  if (!firsts.size) return null
  return (
    <section className="card">
      <h2>Starting board of each PDF</h2>
      <p className="hint">Enter the board number printed on the first sheet of each PDF, and whether numbers go up or down. Everything after it is numbered automatically.</p>
      <div className="table-scroll" role="region" aria-label="Starting board numbers" tabIndex={0}><table className="grid">
        <thead><tr><th>PDF</th><th>First board</th><th>Direction</th><th /></tr></thead>
        <tbody>
          {[...firsts].map(([pdf, sheet]) => {
            const saved = sheet.pdf_board_check
            const d = draft[pdf] ?? { board: saved ? String(saved.board) : '', direction: saved?.direction ?? 'ascending' }
            const set = (patch: Partial<typeof d>) => setDraft(x => ({ ...x, [pdf]: { ...d, ...patch } }))
            return (
              <tr key={pdf}>
                <td title={pdf}>{pdf.split(/[\\/]/).pop()}</td>
                <td><input aria-label="First board" inputMode="numeric" style={{ width: 80 }} value={d.board} onChange={e => set({ board: e.target.value })} /></td>
                <td><select aria-label="Direction" value={d.direction} onChange={e => set({ direction: e.target.value })}>
                  <option value="ascending">Going up (1, 2, 3…)</option><option value="descending">Going down (…3, 2, 1)</option></select></td>
                <td>
                  <button className="btn" disabled={busy} onClick={() => act(async () => {
                    const n = Number(d.board)
                    if (!Number.isInteger(n) || n < 1) throw new Error('Enter the first board number as a whole number, 1 or more.')
                    onChange(await api.pdfBoard(run, sheet.id, n, d.direction))
                  })}>Confirm</button>
                  {saved && <span className="chip ok" style={{ marginLeft: 8 }}>board {saved.board}, {saved.direction}</span>}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table></div>
    </section>
  )
}
