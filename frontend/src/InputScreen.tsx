import { useEffect, useState } from 'react'
import { api, type Pdf, type PresetInfo } from './api'
import { LinksPanel, loadLinks } from './LinksPanel'
import { SessionSettings } from './SessionSettings'
import { FolderField, Progress, useAction, useJob } from './ui'

type Props = { active: boolean; report: (m: string) => void; onRun: (run: string) => void; onAddType: () => void }

export function InputScreen({ active, report, onRun, onAddType }: Props) {
  const [files, setFiles] = useState('')
  const [folder, setFolder] = useState('')
  const [pdfs, setPdfs] = useState<Pdf[]>([])
  const [problems, setProblems] = useState<string[]>([])
  const [presets, setPresets] = useState<PresetInfo[]>([])
  const [output, setOutput] = useState(() => { try { return localStorage.getItem('sso-output') || '' } catch { return '' } })
  const [links, setLinks] = useState<Record<string, string>>(loadLinks)
  const [jobId, setJobId] = useState<string | null>(null)
  const [match, setMatch] = useState<Record<string, 'auto' | 'choose' | 'none' | 'checking' | 'manual'>>({})
  const [inspecting, setInspecting] = useState<string | null>(null)
  const [runs, setRuns] = useState<{ id: string; status: string; pages: number; sheets: number }[]>([])
  const { busy, run } = useAction(report)
  const job = useJob(jobId)

  useEffect(() => {
    if (!active) return
    setLinks(loadLinks())
    api.presets().then(r => setPresets(r.presets)).catch(e => report(String(e.message)))
    api.runs().then(setRuns).catch(() => undefined)
    api.health().then(h => setOutput(o => o || h.default_output)).catch(() => undefined)
  }, [active, report])

  useEffect(() => {
    if (job?.status === 'finished' && typeof job.result.run === 'string') {
      onRun(job.result.run.split(/[\\/]/).pop() as string)
    }
    if (job?.status === 'failed') report(job.error || 'Detection failed.')
  }, [job?.status])  // eslint-disable-line react-hooks/exhaustive-deps

  /** Add PDFs and/or whole folders (every PDF inside, subfolders included). Already-added files are kept as they are. */
  const addPathsNow = async (paths: string[], folders: string[]) => {
    const res = await api.inspect(paths, folders)
    const known = new Set(pdfs.map(p => p.path.toLowerCase()))
    const fresh = res.pdfs.filter(p => !known.has(p.path.toLowerCase()))
    setPdfs(list => [...list, ...fresh])
    setProblems(res.errors.map(e => `${e.path}: ${e.error}`))
    if (!res.pdfs.length && !res.errors.length) report('No PDFs were found there.')
    else if (res.pdfs.length > fresh.length && !fresh.length) report('Those PDFs are already in the list.')
    setMatch(m => ({ ...m, ...Object.fromEntries(fresh.map(p => [p.path, 'checking' as const])) }))
    // Each PDF's sheet type is worked out in the background; the user only steps in when it is unclear.
    for (const p of fresh) {
      api.match(p.path).then(d => {
        setMatch(m => ({ ...m, [p.path]: d.status }))
        if (d.status === 'auto' && d.preset_id) {
          setPdfs(list => list.map(x => (x.path === p.path && !x.format_manual ? { ...x, preset_id: d.preset_id!, form_format: presets.find(pr => pr.id === d.preset_id)?.legacy_format ?? x.form_format } : x)))
        }
      }).catch(() => setMatch(m => ({ ...m, [p.path]: 'choose' })))
    }
  }
  const addPaths = (paths: string[], folders: string[]) => run(() => addPathsNow(paths, folders))

  /** Opens the computer's own file window (any drive), then adds whatever was chosen. */
  const choose = (kind: 'files' | 'folder') => run(async () => {
    let start = ''
    try { start = localStorage.getItem('sso-lastdir') || '' } catch { /* private window */ }
    const { paths } = await api.pick(kind, start)
    if (!paths.length) return
    const first = paths[0]
    try { localStorage.setItem('sso-lastdir', kind === 'folder' ? first : first.replace(/[\\/][^\\/]*$/, '')) } catch { /* private window */ }
    // addPathsNow, not addPaths: this already runs inside the guarded action, so a nested guarded call would silently do nothing
    await addPathsNow(kind === 'files' ? paths : [], kind === 'folder' ? paths : [])
  })
  const addTyped = () => {
    const lines = files.split('\n').map(s => s.trim().replace(/^"|"$/g, '')).filter(Boolean)
    const dirs = [folder.trim().replace(/^"|"$/g, '')].filter(Boolean)
    setFiles(''); setFolder('')
    return addPaths(lines, dirs)
  }
  const removePdf = (path: string) => setPdfs(list => list.filter(p => p.path !== path))

  const edit = (i: number, patch: Partial<Pdf>) => setPdfs(list => list.map((p, k) => (k === i ? { ...p, ...patch } : p)))
  const categories = [...new Set(pdfs.map(p => p.category).filter(Boolean))].sort()
  const unsure = pdfs.some(p => match[p.path] === 'choose' || match[p.path] === 'none')
  const incomplete = pdfs.some(p => !p.category || p.round == null)
  const running = job?.status === 'running'

  const start = () => run(async () => {
    const formats = new Set(pdfs.map(p => p.form_format))
    if (formats.size > 1) throw new Error('Detection currently needs one sheet type per run. Use the same type for every PDF.')
    try { localStorage.setItem('sso-output', output.trim()) } catch { /* private window */ }
    const wanted = Object.fromEntries(categories.filter(c => links[c]?.trim()).map(c => [c, links[c].trim()]))
    // Each PDF carries its own sheet type; the run-wide mode stays at its default.
    const started = await api.detect(pdfs, output.trim(), 'notch', wanted)
    setJobId(started.id)
  })

  return (
    <>
      <section className="card import-card">
        <div className="section-heading"><span className="section-icon" aria-hidden="true">↥</span><div><span className="eyebrow">START A SESSION</span><h2>Import your scanned PDFs</h2></div></div>
        <p className="hint">Add files from any drive, or select a folder to include its PDFs and subfolders. You can add more files at any time before detection.</p>
        <div className="import-zone">
        <span className="import-symbol" aria-hidden="true">▤</span>
        <h3>Your tournament starts here</h3>
        <p className="hint">Choose scanned scoresheets to prepare them for review.</p>
        <div className="row">
          <button className="btn primary" disabled={busy || running} onClick={() => choose('files')}>Choose PDF files…</button>
          <button className="btn" disabled={busy || running} onClick={() => choose('folder')}>Add a folder…</button>
          {busy && <span className="hint" style={{ margin: 0 }}>A window may have opened. Check your taskbar if you do not see it.</span>}
        </div>
        </div>
        <details style={{ marginTop: 12 }}>
          <summary>Type or paste paths instead</summary>
          <label className="field">PDF files, one path per line
            <textarea value={files} onChange={e => setFiles(e.target.value)} placeholder={'D:\\Scans\\G18-R1.pdf'} />
          </label>
          <label className="field">A folder
            <input value={folder} onChange={e => setFolder(e.target.value)} placeholder="E:\\Tournament\\Round 1" />
          </label>
          <button className="btn" disabled={busy || running || (!files.trim() && !folder.trim())} onClick={addTyped}>Add paths</button>
        </details>
        {problems.map(p => <div key={p} className="banner">{p}</div>)}
      </section>

      {pdfs.length > 0 && (
        <>
        <div className="session-stats" aria-label="Import summary"><div><span className="eyebrow">PDF FILES</span><strong>{pdfs.length}</strong></div><div><span className="eyebrow">TOTAL PAGES</span><strong>{pdfs.reduce((n, p) => n + p.pages, 0)}</strong></div><div><span className="eyebrow">CATEGORIES</span><strong>{categories.length}</strong></div><div><span className="eyebrow">NEXT STEP</span><strong className="stat-text">{incomplete ? 'Complete file details' : 'Detect sheets'}</strong></div></div>
        <section className="card">
          <h2>Confirm file details</h2>
          <p className="hint">The app read these from the file names. Fix anything that is wrong.</p>
          <div className="table-scroll" role="region" aria-label="Imported PDFs" tabIndex={0}><table className="grid">
            <thead><tr><th>File</th><th>Pages</th><th>Category</th><th>Round</th><th>Sheet type</th><th /></tr></thead>
            <tbody>
              {pdfs.map((p, i) => (
                <tr key={p.path}>
                  <td title={p.path}>{p.path.split(/[\\/]/).pop()}<div className="hint" style={{ margin: 0, fontSize: 12 }}>{p.path.replace(/[\\/][^\\/]*$/, '')}</div>{p.parse_issue && <div><span className="chip warn">{p.parse_issue}</span></div>}</td>
                  <td>{p.pages}</td>
                  <td><input aria-label="Category" size={6} value={p.category} onChange={e => edit(i, { category: e.target.value.toUpperCase() })} /></td>
                  <td><input aria-label="Round" type="number" min={1} style={{ width: 70 }} value={p.round ?? ''} onChange={e => edit(i, { round: e.target.value ? Number(e.target.value) : null })} /></td>
                  <td>
                    <select aria-label="Sheet type" value={p.preset_id || (presets.find(pr => pr.builtin && pr.legacy_format === p.form_format)?.id ?? '')}
                      onChange={e => { const pr = presets.find(x => x.id === e.target.value); if (pr) { edit(i, { preset_id: pr.id, form_format: pr.legacy_format, format_manual: true }); setMatch(m => ({ ...m, [p.path]: 'manual' })) } }}>
                      {presets.map(pr => <option key={pr.id} value={pr.id}>{pr.name}</option>)}
                    </select>
                    <div>
                      {match[p.path] === 'checking' && <span className="chip">checking the sheet type…</span>}
                      {match[p.path] === 'auto' && <span className="chip ok">recognised automatically</span>}
                      {match[p.path] === 'choose' && <span className="chip warn">not sure — please check this</span>}
                      {match[p.path] === 'none' && <span className="chip bad">no known sheet type fits</span>}
                    </div>
                  </td>
                  <td><button className="btn" aria-label={`Remove ${p.path.split(/[\\/]/).pop()}`} disabled={running} onClick={() => removePdf(p.path)}>Remove</button></td>
                </tr>
              ))}
            </tbody>
          </table></div>
          <p className="hint">Your sheet is not in the list? <button className="btn" onClick={onAddType}>Add a new sheet type</button></p>
        </section>
        <section className="card">
          <h2>Connect player names <span className="chip">Optional</span></h2>
          <p className="hint">Paste one chess-results link from the tournament and the app finds the link of every category for you.</p>
          <LinksPanel categories={categories} links={links} onChange={setLinks} report={report} />
        </section>
        <section className="card">
          <h2>Detect scoresheets</h2>
          <p className="hint">Choose a working folder, then find the sheets in your scans. You’ll review the results in the next step.</p>
          <FolderField label="Where to save working files" value={output} onChange={setOutput} report={report} disabled={busy || running} />
          {incomplete && <div className="banner">Every PDF needs a category and a round before detection.</div>}
          {unsure && <div className="banner info">The app could not tell the sheet type of some PDFs. Pick it in the list, or add it as a new sheet type.</div>}
          <button className="btn primary" disabled={busy || running || incomplete || !output.trim()} onClick={start}>{running ? 'Detecting sheets…' : 'Detect sheets & review →'}</button>
          {job && (
            <div style={{ marginTop: 12 }}>
              <Progress done={job.done} total={job.total} />
              <p className="hint">{job.status === 'running' ? `Reading page ${job.done} of ${job.total || '…'}` : job.status}</p>
              {running && <button className="btn" onClick={() => api.cancel(job.id)}>Cancel</button>}
            </div>
          )}
        </section>
        </>
      )}

      {runs.length > 0 && (
        <section className="card">
          <h2>Recent sessions</h2>
          <p className="hint">Pick up where you left off, with your saved review decisions.</p>
          {running && job && <div style={{ margin: '8px 0' }}><Progress done={job.done} total={job.total} /><p className="hint">Detecting again: page {job.done} of {job.total || '…'}</p></div>}
          <div className="table-scroll" role="region" aria-label="Recent sessions" tabIndex={0}><table className="grid">
            <thead><tr><th>Session</th><th>Pages</th><th>Sheets</th><th>Actions</th></tr></thead>
            <tbody>
              {runs.map(r => (
                <tr key={r.id}><td>{r.id}</td><td>{r.pages}</td><td>{r.sheets}</td>
                  <td className="row">
                    <button className="btn" onClick={() => onRun(r.id)}>Resume review →</button>
                    <button className="btn" aria-expanded={inspecting === r.id} title="See the files of this session and change their settings, such as the board each PDF starts at"
                      onClick={() => setInspecting(cur => (cur === r.id ? null : r.id))}>Files & settings</button>
                    <button className="btn" disabled={busy || running} title="Runs detection again on the same PDFs with the app's current settings. A run keeps its old results, so this makes a new run; the old one stays as it is."
                      onClick={() => { if (window.confirm('Detect again on the same PDFs? This starts a new run. Your decisions in this run stay here and are not copied over.')) run(async () => setJobId((await api.redetectRun(r.id)).id)) }}>Detect again</button>
                  </td></tr>
              ))}
            </tbody>
          </table></div>
        </section>
      )}
      {inspecting && <SessionSettings run={inspecting} report={report} onOpen={() => onRun(inspecting)} onClose={() => setInspecting(null)} />}
    </>
  )
}
