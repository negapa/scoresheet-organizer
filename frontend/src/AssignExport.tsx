import { useEffect, useRef, useState } from 'react'
import { api, type Review } from './api'
import { LinksPanel, loadLinks } from './LinksPanel'
import { StartingBoards } from './StartingBoards'
import { FolderField, Progress, useAction, useJob } from './ui'

type Props = { run: string; report: (m: string) => void }
type Plan = Record<string, any>

const STATUS_TEXT: Record<string, string> = {
  ready: 'Every board is matched and ready to export.',
  partial: 'Some boards are ready. The rest will be skipped and listed in the export report.',
  blocked: 'Some things still need your attention before anything can be exported.',
}

export function AssignExport({ run, report }: Props) {
  const [scopes, setScopes] = useState<{ category: string; round: number; boards: number }[] | null>(null)
  const [plan, setPlan] = useState<Plan | null>(null)
  const [partial, setPartial] = useState(true)     // exporting what is ready is the usual wish; the rest is listed in the report
  const [output, setOutput] = useState('')
  const [size, setSize] = useState('compact')
  const [jobId, setJobId] = useState<string | null>(null)
  const file = useRef<HTMLInputElement>(null)
  const [source, setSource] = useState<'web' | 'csv'>('web')
  const [links, setLinks] = useState<Record<string, string>>(loadLinks)
  const [pairJobId, setPairJobId] = useState<string | null>(null)
  const [overrides, setOverrides] = useState<Record<string, { board: number; white: string; black: string }>>({})
  const [review, setReview] = useState<Review | null>(null)
  const [unticked, setUnticked] = useState<Set<string>>(new Set())      // files the person chose not to export; every new file starts ticked
  useEffect(() => { api.review(run).then(setReview).catch(e => report(e.message)) }, [run, report])
  const { busy, run: act } = useAction(report)
  // Pairings already fetched during the review (from the Links button) are used here too.
  useEffect(() => {
    api.boards(run).then(b => {
      if (!b.available) return
      const seen = new Map<string, { category: string; round: number; boards: number }>()
      for (const s of b.scopes) seen.set(`${s.category}|${s.round}`, { category: s.category, round: s.round, boards: s.expected })
      setScopes(cur => cur ?? [...seen.values()])
    }).catch(() => undefined)
  }, [run])
  const job = useJob(jobId)
  const pairJob = useJob(pairJobId)
  const categories = review ? [...new Set(Object.values(review.pages).map(p => p.category).filter(Boolean))].sort() : []
  useEffect(() => { try { setOutput(localStorage.getItem('sso-export') || '') } catch { /* private window */ } api.health().then(h => setOutput(o => o || h.default_output + '\\Organized')).catch(() => undefined) }, [])
  useEffect(() => {
    if (pairJob?.status === 'finished') { setScopes((pairJob.result as { scopes: { category: string; round: number; boards: number }[] }).scopes); setPlan(null); setPairJobId(null) }
    if (pairJob?.status === 'failed') { report((pairJob.error || 'Could not download the pairings.').replace(/\s*Evidence:.*$/s, '').replace(/\s*Load a saved pairing HTML page or CSV in Assign\.?/, ' You can also load a CSV file.')); setPairFailed(true); setPairJobId(null) }
  }, [pairJob?.status])  // eslint-disable-line react-hooks/exhaustive-deps

  const upload = () => act(async () => {
    const f = file.current?.files?.[0]
    if (!f) throw new Error('Choose the pairings CSV first.')
    const res = await api.pairings(run, f)
    setScopes(res.scopes)
    setPlan(null)
  })
  const [pairFailed, setPairFailed] = useState(false)
  const download = () => act(async () => {
    setPairFailed(false)
    const wanted = Object.fromEntries(categories.filter(c => links[c]?.trim()).map(c => [c, links[c].trim()]))
    if (!Object.keys(wanted).length) throw new Error('Paste a chess-results link first.')
    setPairJobId((await api.fetchPairings(run, wanted)).id)
  })
  const check = () => act(async () => { setOverrides({}); setUnticked(new Set()); setPlan(await api.assign(run, partial)) })
  const start = () => act(async () => {
    try { localStorage.setItem('sso-export', output.trim()) } catch { /* private window */ }
    if (!ticked.length) throw new Error('Tick at least one file to export.')
    setJobId((await api.exportRun(run, output.trim(), size, partial, overrides, ticked)).id)
  })

  const issues: string[] = (plan?.issues ?? []).map((i: unknown) => (typeof i === 'string' ? i : JSON.stringify(i)))
  const exportable = plan && (plan.status === 'ready' || plan.status === 'partial')
  const files: Plan[] = ((plan?.assignments ?? []) as Plan[]).filter(a => !a.empty)
  const ticked = files.map(a => a.sheet_ids[0] as string).filter(id => !unticked.has(id))
  const setAll = (on: boolean) => setUnticked(on ? new Set() : new Set(files.map(a => a.sheet_ids[0] as string)))
  const toggle = (id: string, on: boolean) => setUnticked(cur => { const next = new Set(cur); if (on) next.delete(id); else next.add(id); return next })

  return (
    <>
      {review && <StartingBoards run={run} review={review} onChange={setReview} report={report} />}
      <section className="card">
        <h2>1. Connect tournament pairings</h2>
        <p className="hint">Names come from the tournament's pairings, never from the handwriting.</p>
        <div className="seg" role="group" aria-label="Pairings source">
          <button aria-pressed={source === 'web'} onClick={() => setSource('web')}>Chess-Results</button>
          <button aria-pressed={source === 'csv'} onClick={() => setSource('csv')}>Import CSV</button>
        </div>
        {source === 'web' ? (
          <div style={{ marginTop: 12 }}>
            <LinksPanel categories={categories} links={links} onChange={setLinks} report={report} />
            <p><button className="btn primary" disabled={busy || pairJob?.status === 'running'} onClick={download}>
              {pairJob?.status === 'running' ? 'Downloading…' : pairFailed ? 'Try again' : 'Download the pairings'}</button>
              {pairFailed && <span className="hint" style={{ marginLeft: 10 }}>The download did not work. Check your internet connection and try again, or switch to “Use a CSV file”.</span>}</p>
          </div>
        ) : (
          <div style={{ marginTop: 12 }}>
            <p className="hint">A CSV with the columns <code>category,round,board,white,black</code>.</p>
            <div className="row">
              <input ref={file} type="file" accept=".csv,text/csv" aria-label="Pairings CSV" />
              <button className="btn primary" disabled={busy} onClick={upload}>Load pairings</button>
            </div>
          </div>
        )}
        {scopes && <p>{scopes.map(s => `${s.category} R${s.round}: ${s.boards} boards`).join(' · ')}</p>}
      </section>

      <section className="card">
        <h2>2. Match boards to players</h2>
        <label className="row"><input type="checkbox" checked={partial} onChange={e => { setPartial(e.target.checked); setPlan(null) }} />
          Export the boards that are ready and skip the rest</label>
        <p><button className="btn primary" disabled={busy || pairJob?.status === 'running'} onClick={check}>Validate board matches</button></p>
        {plan && (
          <>
            <div className={`banner ${plan.status === 'blocked' ? '' : 'ok'}`}>{STATUS_TEXT[plan.status] ?? plan.status}</div>
            {issues.length > 0 && <ul>{issues.slice(0, 30).map((i, n) => <li key={n}>{i}</li>)}{issues.length > 30 && <li>…and {issues.length - 30} more</li>}</ul>}
            {(plan.assignments ?? []).some((a: Plan) => !a.empty) && (
              <details open={!!exportable}>
                <summary>Choose the files and check the names ({ticked.length} of {files.length} files ticked)</summary>
                <p className="hint">Tick the files to export. Change a board number or a name here if the match is wrong. Only the exported file changes.</p>
                <p className="row"><button className="btn" onClick={() => setAll(true)}>Tick all</button><button className="btn" onClick={() => setAll(false)}>Untick all</button></p>
                <div className="table-scroll" role="region" aria-label="Player name overrides" tabIndex={0}><table className="grid">
                  <thead><tr><th>Export</th><th>Category</th><th>Round</th><th>Board</th><th>White</th><th>Black</th></tr></thead>
                  <tbody>
                    {(plan.assignments as Plan[]).filter(a => !a.empty).map(a => {
                      const id = a.sheet_ids[0] as string
                      const cur = overrides[id] ?? { board: a.board as number, white: a.white as string, black: a.black as string }
                      const set = (patch: Partial<typeof cur>) => setOverrides(o => ({ ...o, [id]: { ...cur, ...patch } }))
                      return (
                        <tr key={id}>
                          <td><input type="checkbox" aria-label={`Export ${a.category} round ${a.round} board ${cur.board}`} checked={!unticked.has(id)} onChange={e => toggle(id, e.target.checked)} /></td>
                          <td>{a.category}</td><td>{a.round}</td>
                          <td><input aria-label="Board" type="number" min={1} style={{ width: 70 }} value={cur.board} onChange={e => set({ board: Number(e.target.value) })} /></td>
                          <td><input aria-label="White player" value={cur.white} onChange={e => set({ white: e.target.value })} /></td>
                          <td><input aria-label="Black player" value={cur.black} onChange={e => set({ black: e.target.value })} /></td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table></div>
              </details>
            )}
            {(plan.scope_checks ?? plan.checks ?? []).length > 0 && (
              <div className="table-scroll" role="region" aria-label="Board match checks" tabIndex={0}><table className="grid">
                <thead><tr><th>Category</th><th>Round</th><th>Boards</th><th>Sheets found</th><th>Expected</th></tr></thead>
                <tbody>{(plan.checks ?? []).map((c: Plan) => (
                  <tr key={`${c.category}-${c.round}`}><td>{c.category}</td><td>{c.round}</td><td>{c.boards}</td><td>{c.packets}</td><td>{c.expected}</td></tr>
                ))}</tbody>
              </table></div>
            )}
          </>
        )}
      </section>

      <section className="card">
        <h2>3. Export organized files</h2>
        <FolderField label="Save the organized files to" value={output} onChange={setOutput} report={report} disabled={busy || job?.status === 'running'} />
        <label className="field">Image quality
          <select value={size} onChange={e => setSize(e.target.value)}>
            <option value="compact">Extra small files (16 shades of gray)</option>
            <option value="small">Small files (full grayscale)</option>
            <option value="original">Original quality (full colour)</option>
          </select>
        </label>
        <button className="btn primary" disabled={busy || !exportable || !output.trim() || !ticked.length || job?.status === 'running'} onClick={start}>Export {exportable ? `${ticked.length} file${ticked.length === 1 ? '' : 's'}` : 'files'}</button>
        {!plan && <p className="hint">Validate board matches above to see which boards can be exported.</p>}
        {plan?.status === 'blocked' && <p className="hint">Resolve the issues listed above, then check the match again.</p>}
        {exportable && !output.trim() && <p className="hint">Enter a folder to save the exported files.</p>}
        {exportable && !ticked.length && <p className="hint">Tick at least one file above.</p>}
        {job && (
          <div style={{ marginTop: 12 }}>
            <Progress done={job.done} total={job.total} />
            <p className="hint">{job.status === 'running' ? `Writing file ${job.done} of ${job.total || '…'}` : job.status === 'finished' ? 'Export finished.' : job.status}</p>
            {job.status === 'running' && <button className="btn" onClick={() => api.cancel(job.id)}>Cancel</button>}
            {job.status === 'failed' && <div className="banner">{job.error}</div>}
          </div>
        )}
      </section>
    </>
  )
}
