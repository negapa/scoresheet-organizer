import { useEffect, useState } from 'react'
import { api, type Review } from './api'
import { StartingBoards } from './StartingBoards'

type Props = { run: string; report: (m: string) => void; onOpen: () => void; onClose: () => void }

/** The files of a saved session and the settings kept for each (starting board and direction), reachable without entering the review. */
export function SessionSettings({ run, report, onOpen, onClose }: Props) {
  const [review, setReview] = useState<Review | null>(null)
  useEffect(() => {
    let current = true
    setReview(null)
    api.review(run).then(r => { if (current) setReview(r) }).catch(e => report(e.message))
    return () => { current = false }
  }, [run, report])

  const files = new Map<string, { category: string; round: number; pages: number; sheets: number }>()
  if (review) {
    for (const key of review.order) {
      const page = review.pages[key]
      if (!page || page.empty_page) continue
      const entry = files.get(page.source_pdf) ?? { category: page.category, round: page.round, pages: 0, sheets: 0 }
      entry.pages += 1
      entry.sheets += Object.values(review.sheets).filter(s => s.page === key && !s.empty).length
      files.set(page.source_pdf, entry)
    }
  }
  return (
    <section className="card" aria-label={`Files and settings of ${run}`}>
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <h2>Files and settings <span className="chip">{run}</span></h2>
        <span className="row"><button className="btn primary" onClick={onOpen}>Open the review →</button><button className="btn" onClick={onClose}>Close</button></span>
      </div>
      {!review && <p className="hint">Loading the session…</p>}
      {review && (
        <>
          <div className="table-scroll" role="region" aria-label="Files in this session" tabIndex={0}><table className="grid">
            <thead><tr><th>File</th><th>Category</th><th>Round</th><th>Pages</th><th>Sheets found</th></tr></thead>
            <tbody>
              {[...files].map(([pdf, f]) => (
                <tr key={pdf}>
                  <td title={pdf}>{pdf.split(/[\/]/).pop()}<div className="hint" style={{ margin: 0, fontSize: 12 }}>{pdf.replace(/[\/][^\/]*$/, '')}</div></td>
                  <td>{f.category}</td><td>{f.round}</td><td>{f.pages}</td><td>{f.sheets}</td>
                </tr>
              ))}
              {!files.size && <tr><td colSpan={5}>This session has no pages.</td></tr>}
            </tbody>
          </table></div>
          <p className="hint">A file's category and round were set when it was imported. To change them, import the file again.</p>
          <StartingBoards run={run} review={review} onChange={setReview} report={report} />
        </>
      )}
    </section>
  )
}
