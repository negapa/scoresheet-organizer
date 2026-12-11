import { useEffect, useState } from 'react'
import { api, type EventItem } from './api'
import { useAction, useJob } from './ui'

type Props = {
  categories: string[]                       // categories that need a pairings link
  links: Record<string, string>
  onChange: (links: Record<string, string>) => void
  report: (m: string) => void
}

const STORE = 'sso-links'
export const loadLinks = (): Record<string, string> => {
  try { return JSON.parse(localStorage.getItem(STORE) || '{}') } catch { return {} }
}
export const saveLinks = (links: Record<string, string>) => {
  try { localStorage.setItem(STORE, JSON.stringify(links)) } catch { /* private window */ }
}

/** Paste one chess-results link; the app finds every category of that event. */
export function LinksPanel({ categories, links, onChange, report }: Props) {
  const [url, setUrl] = useState('')
  const [jobId, setJobId] = useState<string | null>(null)
  const [note, setNote] = useState('')
  const { busy, run } = useAction(report)
  const job = useJob(jobId)

  const set = (next: Record<string, string>) => { onChange(next); saveLinks(next) }

  useEffect(() => {
    if (!job) return
    if (job.status === 'failed') { report(job.error || 'Could not read that link.'); setJobId(null) }
    if (job.status !== 'finished') return
    const { event, items, unreadable } = job.result as unknown as { event: string; items: EventItem[]; unreadable?: number }
    const found: Record<string, string> = {}
    for (const i of items) if (i.category) found[i.category] = i.link
    const next = { ...links }
    let matched = 0
    for (const c of categories) if (found[c]) { next[c] = found[c]; matched++ }
    // A page with no section name belongs to the only category still missing a link.
    const unnamed = items.find(i => !i.category)
    const missing = categories.filter(c => !next[c])
    if (unnamed && missing.length === 1) { next[missing[0]] = unnamed.link; matched++ }
    set(next)
    const names = Object.keys(found)
    setNote(`${event}: found ${names.length || items.length} categor${(names.length || items.length) === 1 ? 'y' : 'ies'}` +
      (categories.length ? `; ${matched} of your ${categories.length} matched.` : '.') +
      (unreadable ? ` Warning: ${unreadable} nearby page${unreadable === 1 ? '' : 's'} could not be loaded (internet problem?), so some categories may be missing. Press Find again.` : ''))
    setJobId(null)
  }, [job?.status])  // eslint-disable-line react-hooks/exhaustive-deps

  const find = () => run(async () => {
    if (!url.trim()) throw new Error('Paste a chess-results link first.')
    setNote('')
    setJobId((await api.discover(url.trim())).id)
  })

  const scanning = job?.status === 'running'
  const missing = categories.filter(c => !links[c])

  return (
    <div>
      <label className="field">Paste a chess-results link (any category of the event)
        <input value={url} onChange={e => setUrl(e.target.value)} placeholder="https://chess-results.com/tnr1296699.aspx?lan=1"
          onKeyDown={e => { if (e.key === 'Enter') find() }} />
      </label>
      <div className="row">
        <button className="btn primary" disabled={busy || scanning} onClick={find}>{scanning ? 'Looking for the other categories…' : 'Find all categories'}</button>
        {scanning && <button className="btn" onClick={() => job && api.cancel(job.id)}>Cancel</button>}
      </div>
      {scanning && <div className="progress" style={{ marginTop: 8 }}><div style={{ width: '100%', opacity: .35 }} /></div>}
      {note && <div className="banner ok">{note}</div>}
      {categories.length > 0 && (
        <div className="table-scroll" role="region" aria-label="Category pairings links" tabIndex={0}><table className="grid">
          <thead><tr><th>Category</th><th>Pairings link</th><th /></tr></thead>
          <tbody>
            {categories.map(c => (
              <tr key={c}>
                <td><strong>{c}</strong></td>
                <td><input aria-label={`Link for ${c}`} style={{ width: '100%', minWidth: 220 }} value={links[c] ?? ''} placeholder="paste this category's link"
                  onChange={e => set({ ...links, [c]: e.target.value })} /></td>
                <td>{links[c] ? <span className="chip ok">link entered</span> : <span className="chip warn">needs a link</span>}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
      {categories.length > 0 && missing.length > 0 && !scanning && <p className="hint">{missing.length} categor{missing.length === 1 ? 'y has' : 'ies have'} no link yet. You can still continue; pairings can also be loaded from a CSV later.</p>}
    </div>
  )
}
