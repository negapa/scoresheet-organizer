import { useCallback, useEffect, useRef, useState } from 'react'
import { api, boardFoundText, wizardImageUrl, type PresetInfo, type TestResult, type WizardSpec } from './api'
import { Annotator, bilinear, orderQuad, poly, type Pt, type Rect } from './Annotator'
import { useAction } from './ui'

type Props = { report: (m: string) => void; onUse: () => void }

// Paper edges relative to the table for the typical rectangular form (used until the user draws their own).
const DEFAULT_PAPER: Pt[] = [[-60 / 890, -260 / 1020], [940 / 890, -260 / 1020], [940 / 890, 1140 / 1020], [-60 / 890, 1140 / 1020]]
const STEP_TITLES = ['Sample page', 'The move table', 'Which way is up', 'Board number', 'Test and save']
const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 40)

export function WizardScreen({ report, onUse }: Props) {
  const [presets, setPresets] = useState<PresetInfo[]>([])
  const [mode, setMode] = useState<'list' | 'wizard' | 'saved'>('list')
  const { busy, run } = useAction(report)
  const importer = useRef<HTMLInputElement>(null)
  const refresh = useCallback(() => api.presets().then(r => setPresets(r.presets)).catch(e => report(e.message)), [report])
  useEffect(() => { refresh() }, [refresh])

  if (mode === 'wizard') return <Wizard report={report} onDone={() => { refresh(); setMode('saved') }} onCancel={() => setMode('list')} />

  return (
    <>
      {mode === 'saved' && <div className="banner ok">Saved. Pick it in the “Sheet type” list when you add PDFs. <button className="btn" onClick={onUse}>Go to PDFs</button></div>}
      <section className="card">
        <h2>Available sheet types</h2>
        <p className="hint">Each tournament can use a different scoresheet. Add yours once and the app detects it from then on.</p>
        <div className="table-scroll" role="region" aria-label="Available sheet types" tabIndex={0}><table className="grid">
          <thead><tr><th>Name</th><th>Moves</th><th>Board number</th><th /></tr></thead>
          <tbody>
            {presets.map(p => (
              <tr key={p.id}>
                <td>{p.name} {p.builtin && <span className="chip">built in</span>}</td>
                <td>{p.total_moves}</td>
                <td>{p.board_location === 'table_cell' ? 'inside the table' : 'above the table'}</td>
                <td>
                  <a className="btn" style={{ display: 'inline-flex', alignItems: 'center', textDecoration: 'none' }} href={`/api/presets/${p.id}/export`}>Export</a>{' '}
                  {!p.builtin && <button className="btn danger" disabled={busy} onClick={() => confirm(`Delete “${p.name}”? PDFs already detected keep working.`) && run(async () => { await api.deletePreset(p.id); await refresh() })}>Delete</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table></div>
        <div className="row">
          <button className="btn primary" onClick={() => setMode('wizard')}>Add a new sheet type</button>
          <input ref={importer} type="file" accept=".sspreset,application/zip" hidden aria-label="Import file"
            onChange={e => { const f = e.target.files?.[0]; if (f) run(async () => { await api.importPreset(f); await refresh() }); e.target.value = '' }} />
          <button className="btn" onClick={() => importer.current?.click()}>Import from a file</button>
        </div>
      </section>
    </>
  )
}

function Wizard({ report, onDone, onCancel }: { report: (m: string) => void; onDone: () => void; onCancel: () => void }) {
  const [step, setStep] = useState(0)
  const { busy, run } = useAction(report)

  // step 1
  const [pdf, setPdf] = useState('')
  const [page, setPage] = useState(1)
  const [sample, setSample] = useState<{ id: string; width: number; height: number; pages: number } | null>(null)
  const [turns, setTurns] = useState(0)
  // step 2
  const [table, setTable] = useState<Pt[] | null>(null)
  const [candidates, setCandidates] = useState<Pt[][]>([])
  const [drawTable, setDrawTable] = useState(false)
  const [rows, setRows] = useState(20)
  const [blocks, setBlocks] = useState(3)
  const [sep, setSep] = useState(2)
  const [start, setStart] = useState(0.16)
  const [guessNote, setGuessNote] = useState('')
  // step 3
  const [useLogo, setUseLogo] = useState(true)
  const [logo, setLogo] = useState<Rect | null>(null)
  const [scores, setScores] = useState<number[] | null>(null)
  // step 4
  const [boardAt, setBoardAt] = useState<'header_region' | 'table_cell'>('header_region')
  const [board, setBoard] = useState<Rect | null>(null)
  const [boardNote, setBoardNote] = useState<{ text: string; ok: boolean } | null>(null)
  // step 5
  const [pages, setPages] = useState('1,2,3')
  const [result, setResult] = useState<TestResult | null>(null)
  const [name, setName] = useState('')

  const natW = sample ? (turns % 2 ? sample.height : sample.width) : 1
  const natH = sample ? (turns % 2 ? sample.width : sample.height) : 1
  const paper: Pt[] | null = table ? DEFAULT_PAPER.map(([u, v]) => bilinear(table, u, v)) : null

  const spec = (): WizardSpec => ({
    id: slug(name) || 'my-sheet', name: name || 'My sheet', table: table!, paper: paper!, rows, blocks, header_separators: sep,
    start_fraction: start, template_box: useLogo ? logo : null, board_box: board, board_location: boardAt,
  })

  const imgSrc = sample ? wizardImageUrl(sample.id, turns, 0) : ''

  const loadSampleNow = async (path: string, pageNumber: number) => {
    const s = await api.wizardSample(path, pageNumber)
    setSample(s); setTurns(0); setTable(null); setCandidates([]); setLogo(null); setBoard(null); setBoardNote(null); setScores(null); setResult(null)
  }
  const loadSample = () => run(() => loadSampleNow(pdf.trim(), page))

  /** The computer's own file window (any drive); the first page loads straight away. */
  const choosePdf = () => run(async () => {
    let start = ''
    try { start = localStorage.getItem('sso-lastdir') || '' } catch { /* private window */ }
    const { paths } = await api.pick('file', start)
    if (!paths.length) return
    try { localStorage.setItem('sso-lastdir', paths[0].replace(/[\\/][^\\/]*$/, '')) } catch { /* private window */ }
    setPdf(paths[0]); setPage(1)
    await loadSampleNow(paths[0], 1)
  })

  const findTable = () => run(async () => {
    const { quads } = await api.wizardTables(sample!.id, turns)
    setCandidates(quads as Pt[][])
    if (!quads.length) { report('No table found. Click its four corners instead.'); return }
    // Several tables (two sheets on a page): take the largest; the others stay clickable.
    const area = (q: number[][]) => Math.abs(q.reduce((a, p, i) => a + p[0] * q[(i + 1) % q.length][1] - q[(i + 1) % q.length][0] * p[1], 0)) / 2
    await chooseTable([...quads].sort((a, b) => area(b) - area(a))[0] as Pt[])
  })
  const findBoard = () => run(async () => {
    const f = await api.wizardFindBoard(sample!.id, turns, { ...spec(), board_box: null }, pdf.trim(), page)
    setBoardNote({ text: boardFoundText(f), ok: f.found && f.sure })
    if (f.found) { setBoardAt(f.location); setBoard(f.box) }
  })
  // The table and the board box are looked for as soon as their step opens; the person checks and can redo them.
  useEffect(() => {
    if (busy || !sample) return
    if (step === 1 && !table && !drawTable && !candidates.length) findTable()
    if (step === 3 && !board && !boardNote) findBoard()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step])
  const chooseTable = async (q: Pt[]) => {
    setTable(q); setDrawTable(false); setLogo(null); setBoard(null); setBoardNote(null); setScores(null)
    try {
      const g = await api.wizardAnalyze(sample!.id, turns, q)
      if (g.rows) {
        setRows(g.rows); setSep(g.header_separators ?? 2); setStart(g.start_fraction ?? 0.16)
        if (g.blocks) setBlocks(g.blocks)
        setGuessNote(`Guessed from the printed lines (${Math.round(g.confidence * 100)}% sure). Check the lines drawn on the sheet and fix any number that is wrong.`)
      } else setGuessNote('Could not read the lines. Enter the numbers yourself and check the lines drawn on the sheet.')
    } catch (e) { report(e instanceof Error ? e.message : String(e)) }
  }

  const checkOrientation = (r: Rect) => run(async () => {
    setLogo(r)
    const d = await api.wizardDraft(sample!.id, turns, { ...spec(), template_box: r })
    setScores(d.orientation_scores)
  })

  const test = () => run(async () => {
    const list = pages.split(/[,\s]+/).map(Number).filter(n => Number.isInteger(n) && n >= 1)
    setResult(await api.wizardTest(sample!.id, turns, spec(), pdf.trim(), list))
  })
  const save = () => run(async () => { await api.wizardSave(sample!.id, turns, spec()); onDone() })

  const lines = table ? Array.from({ length: rows + 1 }, (_, i) => {
    const v = start + (1 - start) * (i / rows)
    return [bilinear(table, 0, v), bilinear(table, 1, v)] as [Pt, Pt]
  }) : []
  const verticals = table ? Array.from({ length: blocks + 1 }, (_, i) => [bilinear(table, i / blocks, start), bilinear(table, i / blocks, 1)] as [Pt, Pt]) : []

  const canNext = [!!sample, !!table, !useLogo || (!!logo && !!scores), !!board, false][step]
  const verdict = result && (result.summary.sheets_found > 0 && result.summary.verified === result.summary.sheets_found && result.summary.pages_without_sheets === 0)

  const orientOk = scores && Math.max(...scores) === scores[0] && scores[0] - [...scores].sort((a, b) => b - a)[1] >= 0.08 && scores[0] >= 0.62

  return (
    <>
      <section className="card">
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <h2 style={{ margin: 0 }}>New sheet type · step {step + 1} of 5: {STEP_TITLES[step]}</h2>
          <button className="btn" onClick={onCancel}>Cancel</button>
        </div>
        <div className="progress" style={{ margin: '10px 0' }}><div style={{ width: `${(step + 1) * 20}%` }} /></div>

        {step === 0 && (
          <>
            <p className="hint">Pick one scanned page that shows a sheet of this type clearly. Then turn it until the header is at the top.</p>
            <div className="row" style={{ marginBottom: 8 }}>
              <button className="btn primary" disabled={busy} onClick={choosePdf}>Choose a PDF…</button>
              {pdf && <span className="hint" style={{ margin: 0 }}>{pdf}</span>}
            </div>
            <details>
              <summary>Type or paste the path instead</summary>
              <label className="field">PDF file<input value={pdf} onChange={e => setPdf(e.target.value)} placeholder="D:\Scans\Round 1.pdf" /></label>
            </details>
            <div className="row">
              <label>Page <input type="number" min={1} value={page} onChange={e => setPage(Number(e.target.value))} style={{ width: 80, minHeight: 40 }} /></label>
              <button className="btn primary" disabled={busy || !pdf.trim()} onClick={loadSample}>Load page</button>
              {sample && <>
                <button className="btn" onClick={() => setTurns(t => (t + 3) % 4)} aria-label="Turn left">↶ Turn left</button>
                <button className="btn" onClick={() => setTurns(t => (t + 1) % 4)} aria-label="Turn right">↷ Turn right</button>
              </>}
            </div>
          </>
        )}
        {step === 1 && (
          <>
            <p className="hint">Mark the move table: the grid with the rows of moves (header rows included).</p>
            <div className="row">
              <button className="btn primary" disabled={busy} onClick={findTable}>Find it automatically</button>
              <button className={`btn${drawTable ? ' on' : ''}`} onClick={() => { setDrawTable(v => !v); setTable(null) }}>Click its 4 corners</button>
              {table && <span className="chip ok">table marked</span>}
            </div>
          </>
        )}
        {step === 2 && (
          <>
            <p className="hint">The app uses a printed mark that is the same on every sheet (a logo or the form title) to tell which way is up.</p>
            <label className="row"><input type="checkbox" checked={useLogo} onChange={e => { setUseLogo(e.target.checked); setScores(null) }} /> This sheet has a printed logo or title I can draw a box around</label>
            {useLogo ? <p>Draw a box around it on the sheet.</p> : <p className="hint">Without a logo the app uses the pattern of the header lines. That works for most printed forms.</p>}
            {scores && (
              <div className={`banner ${orientOk ? 'ok' : ''}`}>
                {orientOk ? 'Good: the mark is recognised clearly when the sheet is upright and not when it is turned.'
                  : 'The mark is not clearly recognised. Draw the box again, a little tighter around something dark and distinctive.'}
                <div className="row" style={{ marginTop: 6 }}>{['Upright', 'Turned 90° right', 'Upside down', 'Turned 90° left'].map((l, i) => <span key={l} className={`chip ${i === 0 ? 'ok' : ''}`}>{l}: {scores[i].toFixed(2)}</span>)}</div>
              </div>
            )}
          </>
        )}
        {step === 3 && (
          <>
            <p className="hint">Where is the board number written?</p>
            <div className="row">
              <label><input type="radio" checked={boardAt === 'header_region'} onChange={() => setBoardAt('header_region')} /> Above or beside the table</label>
              <label><input type="radio" checked={boardAt === 'table_cell'} onChange={() => setBoardAt('table_cell')} /> In a cell of the table</label>
            </div>
            <div className="row">
              <button className="btn primary" disabled={busy} onClick={findBoard}>Find it automatically</button>
              {busy && <span className="hint" style={{ margin: 0 }}>Reading the boxes on the next pages…</span>}
            </div>
            {boardNote && <div className={`banner ${boardNote.ok ? 'ok' : ''}`}>{boardNote.text}</div>}
            <p>Or draw a box around where the number is written. Make it a little bigger than the number.</p>
          </>
        )}
        {step === 4 && (
          <>
            <p className="hint">Try it on other pages of the same PDF. Every sheet should be found upright, with the board number in the picture and a sensible move count.</p>
            <div className="row">
              <label>Pages to test <input value={pages} onChange={e => setPages(e.target.value)} style={{ width: 180, minHeight: 40 }} /></label>
              <button className="btn primary" disabled={busy} onClick={test}>Run test</button>
            </div>
          </>
        )}
      </section>

      {sample && step < 4 && (
        <section className="card">
          <Annotator
            src={imgSrc} width={natW} height={natH} resetKey={`${step}-${turns}-${drawTable}`}
            mode={step === 1 && drawTable ? 'quad' : step === 2 && useLogo ? 'rect' : step === 3 ? 'rect' : 'none'}
            onQuad={q => chooseTable(orderQuad(q))}
            onRect={r => (step === 2 ? checkOrientation(r) : (setBoard(r), setBoardNote(null)))}>
            {step === 1 && candidates.map((q, i) => (
              <polygon key={i} points={poly(q)} fill="rgba(31,95,209,.12)" stroke="#1f5fd1" strokeWidth={natW / 300}
                style={{ cursor: 'pointer' }} onPointerDown={e => { e.stopPropagation(); chooseTable(q) }} />
            ))}
            {step >= 1 && table && <polygon points={poly(table)} fill="none" stroke="#d2691e" strokeWidth={natW / 250} />}
            {step === 1 && table && lines.map(([a, b], i) => <line key={i} x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} stroke="#e11d48" strokeWidth={natW / 600} />)}
            {step === 1 && table && verticals.map(([a, b], i) => <line key={i} x1={a[0]} y1={a[1]} x2={b[0]} y2={b[1]} stroke="#0e9f6e" strokeWidth={natW / 400} />)}
            {step >= 2 && useLogo && logo && <rect x={logo[0]} y={logo[1]} width={logo[2] - logo[0]} height={logo[3] - logo[1]} fill="rgba(31,95,209,.15)" stroke="#1f5fd1" strokeWidth={natW / 300} />}
            {step >= 3 && board && <rect x={board[0]} y={board[1]} width={board[2] - board[0]} height={board[3] - board[1]} fill="rgba(225,29,72,.15)" stroke="#e11d48" strokeWidth={natW / 300} />}
          </Annotator>
          {step === 1 && table && (
            <div style={{ marginTop: 12 }}>
              {guessNote && <p className="hint">{guessNote}</p>}
              <div className="row">
                <label>Rows of moves in each column <input type="number" min={10} max={60} value={rows} onChange={e => setRows(Number(e.target.value))} style={{ width: 80, minHeight: 40 }} /></label>
                <label>Columns of moves <input type="number" min={1} max={6} value={blocks} onChange={e => setBlocks(Number(e.target.value))} style={{ width: 80, minHeight: 40 }} /></label>
                <label>Header lines above the first row <input type="number" min={0} max={8} value={sep} onChange={e => setSep(Number(e.target.value))} style={{ width: 80, minHeight: 40 }} /></label>
                <span className="chip ok">{rows * blocks} moves in total</span>
              </div>
              <p className="hint">Red lines are the rows, green lines separate the columns. They should sit on the printed lines.</p>
            </div>
          )}
        </section>
      )}

      {step === 4 && result && (
        <section className="card">
          <div className={`banner ${verdict ? 'ok' : ''}`}>
            {verdict ? `All ${result.summary.sheets_found} sheets were found upright.`
              : `${result.summary.verified} of ${result.summary.sheets_found} sheets verified; ${result.summary.pages_without_sheets} page(s) without a sheet. Go back and adjust, or exclude bad pages.`}
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))', gap: 12 }}>
            {result.pages.map(p => p.sheets.length ? p.sheets.map((s, i) => (
              <div key={`${p.page}-${i}`} className="sheetcard">
                <h3>Page {p.page}</h3>
                <img src={s.sheet_image} alt={`Page ${p.page} sheet`} style={{ width: '100%' }} />
                <img src={s.board_image} alt="Board number area" style={{ width: '100%', marginTop: 6, border: '1px solid var(--border)' }} />
                <div className="row" style={{ marginTop: 6 }}>
                  <span className={`chip ${s.header_verified ? 'ok' : 'warn'}`}>{s.header_verified ? 'header matches' : 'header unclear'}</span>
                  <span className="chip">{s.filled} of {s.total_moves} moves written</span>
                </div>
              </div>
            )) : (
              <div key={p.page} className="sheetcard"><h3>Page {p.page}</h3><span className="chip bad">no sheet found</span>{p.error && <p className="hint">{p.error}</p>}</div>
            ))}
          </div>
          <label className="field">Name of this sheet type<input value={name} onChange={e => setName(e.target.value)} placeholder="e.g. Asian Championship, 40 moves" /></label>
          <button className="btn primary" disabled={busy || !name.trim() || !verdict} onClick={save}>Save sheet type</button>
          {!verdict && <p className="hint">Saving is available once every tested sheet is found and verified.</p>}
        </section>
      )}

      <div className="row" style={{ maxWidth: 1100 }}>
        <button className="btn" disabled={step === 0} onClick={() => setStep(s => s - 1)}>← Back</button>
        {step < 4 && <button className="btn primary" disabled={!canNext || busy} onClick={() => setStep(s => s + 1)}>Next →</button>}
      </div>
    </>
  )
}
