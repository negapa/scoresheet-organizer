import { useEffect, useRef, useState } from 'react'
import { api, imageUrl, sheetVersion, type Review, type Sheet } from './api'
import { Annotator, orderQuad, poly, type Pt, type Rect } from './Annotator'
import { useAction } from './ui'

export type Tool = 'add' | 'crop' | 'insert'

type Props = {
  run: string
  tool: Tool
  pageKey: string
  sheet: Sheet | undefined
  initialBefore?: boolean
  apply: (result: Promise<Review>) => Promise<void>
  onClose: () => void
  report: (m: string) => void
}

type Info = { width: number; height: number; sheets_per_page: number; arrangement: 'single' | 'side_by_side' | 'stacked' }
const MARGIN = 0.015   // keep sheets a little inside the page edge

const rect = (x0: number, y0: number, x1: number, y1: number): Pt[] => [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]

/** Corner sets for "whole page" and for dividing the page into two equal sheets. */
export function layoutSheets(w: number, h: number, mode: 'whole' | 'side' | 'stack'): Pt[][] {
  const mx = w * MARGIN, my = h * MARGIN
  if (mode === 'whole') return [rect(mx, my, w - mx, h - my)]
  if (mode === 'side') return [rect(mx, my, w / 2 - mx / 2, h - my), rect(w / 2 + mx / 2, my, w - mx, h - my)]
  return [rect(mx, my, w - mx, h / 2 - my / 2), rect(mx, h / 2 + my / 2, w - mx, h - my)]
}

/** Draw a missing sheet, redraw a sheet's edges, or insert an empty page. */
export function DrawPanel({ run, tool, pageKey, sheet, initialBefore = false, apply, onClose, report }: Props) {
  const [info, setInfo] = useState<Info | null>(null)
  const [whole, setWhole] = useState(false)
  const [before, setBefore] = useState(initialBefore)
  const [board, setBoard] = useState('')
  const [box, setBox] = useState<{ w: number; h: number }>({ w: 800, h: 600 })
  const [draft, setDraft] = useState<Pt[] | null>(null)
  const [pickBoard, setPickBoard] = useState(false)     // drawing the board-number cell instead of the sheet's border
  const [finding, setFinding] = useState(false)
  const [boardRect, setBoardRect] = useState<Rect | null>(null)
  const stage = useRef<HTMLDivElement>(null)
  const { busy, run: act } = useAction(report)

  useEffect(() => {
    setInfo(null)
    setDraft(null); setPickBoard(false); setBoardRect(null)
    if (tool === 'insert') return
    api.pageInfo(run, pageKey).then(setInfo).catch(e => { report(e.message); onClose() })
  }, [run, pageKey, tool])  // eslint-disable-line react-hooks/exhaustive-deps

  // The picture is scaled to fit the space that is left, so the page never grows or scrolls.
  useEffect(() => {
    const el = stage.current
    if (!el) return
    const measure = () => setBox({ w: Math.max(200, el.clientWidth - 24), h: Math.max(200, el.clientHeight - 24) })
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [info, tool])

  if (tool === 'insert') {
    return (
      <div className="card" style={{ margin: 16, maxWidth: 560 }}>
        <h2>Insert an empty page</h2>
        <p className="hint">Use this when a scanned page is missing. The empty page holds the place of the missing sheet(s) so board numbers stay right.</p>
        <div className="row">
          <label><input type="radio" checked={!before} onChange={() => setBefore(false)} /> After this page</label>
          <label><input type="radio" checked={before} onChange={() => setBefore(true)} /> Before this page</label>
        </div>
        <label className="row" style={{ margin: '10px 0' }}><input type="checkbox" checked={whole} onChange={e => setWhole(e.target.checked)} /> A whole board is missing (both sheets)</label>
        <label className="field">Board number of the missing {whole ? 'board' : 'sheet'} {whole ? '' : '(optional)'}
          <input inputMode="numeric" value={board} onChange={e => setBoard(e.target.value)} style={{ maxWidth: 140 }} />
        </label>
        <div className="row">
          <button className="btn primary" disabled={busy} onClick={() => act(async () => {
            const n = board.trim() ? Number(board) : null
            if (n !== null && (!Number.isInteger(n) || n < 1)) throw new Error('Board number must be a whole number, 1 or more.')
            if (whole && n === null) throw new Error('Enter the number of the missing board.')
            await apply(api.insertEmpty(run, pageKey, before, n, whole))
            onClose()
          })}>Insert</button>
          <button className="btn" onClick={onClose}>Cancel</button>
        </div>
      </div>
    )
  }

  if (!info) return <div className="empty-state">Loading the page…</div>
  const adding = tool === 'add'
  const scale = Math.min(box.w / info.width, box.h / info.height)
  const displayWidth = Math.round(info.width * scale)
  const recommended = info.sheets_per_page >= 2 ? (info.arrangement === 'stacked' ? 'stack' : 'side') : 'whole'
  const clamp = (q: Pt[]): Pt[] => q.map(([x, y]) => [Math.max(0, Math.min(info.width, x)), Math.max(0, Math.min(info.height, y))])
  // Editing a sheet starts from its current border; adding starts empty (drag to draw one).
  const border: Pt[] | null = draft ?? (!adding && sheet?.corners ? clamp(sheet.corners as Pt[]) : null)

  const addLayout = (mode: 'whole' | 'side' | 'stack') => act(async () => {
    for (const q of layoutSheets(info.width, info.height, mode)) await apply(api.addSheet(run, pageKey, q))
    onClose()
  })
  const findAgain = () => act(async () => {
    setFinding(true)
    try {
    const found = await api.redetectPage(run, pageKey)
    await apply(Promise.resolve(found))
    if (found.added > 0) onClose()
    else report('The app could not find another sheet on this page, even with looser settings. Draw its border instead.')
    } finally { setFinding(false) }
  })
  const save = () => act(async () => {
    if (!border) throw new Error('Draw the sheet\'s border first: drag on the picture.')
    const ordered = orderQuad(border)
    await apply(adding ? api.addSheet(run, pageKey, ordered, boardRect) : api.editCrop(run, sheet!.id, ordered, boardRect))
    onClose()
  })
  const choice = (mode: 'whole' | 'side' | 'stack', label: string, hint: string) => (
    <button className="btn" disabled={busy} onClick={() => addLayout(mode)} title={hint}>
      {label}{recommended === mode ? ' ★' : ''}
    </button>
  )

  return (
    <div className="drawpanel">
      <div className="drawhead">
        <div className="row" style={{ justifyContent: 'space-between' }}>
          <strong>{adding ? 'Add a missed sheet' : 'Edit this sheet: rotate or fix its edges'}</strong>
          <button className="btn" onClick={onClose}>Cancel</button>
        </div>
        {adding && (
          <>
            <div className="row" role="group" aria-label="Quick choices">
              <button className="btn primary" disabled={busy} onClick={findAgain} title="Looks for the sheet again with looser settings. Use this when you can see a sheet the app missed.">{finding ? 'Finding sheets…' : 'Find it automatically'}</button>
              <span className="hint" style={{ margin: 0 }}>or</span>
              {choice('whole', 'Whole page', 'One sheet that fills the page')}
              {choice('side', 'Split in 2, side by side', 'Two sheets, left and right')}
              {choice('stack', 'Split in 2, top and bottom', 'Two sheets, one above the other')}
            </div>
            <p className="hint" style={{ margin: 0 }}>Or draw the border yourself: drag on the picture, then drag the corner dots to fit.{recommended !== 'whole' || info.sheets_per_page === 1 ? ' ★ is the usual layout for this sheet type.' : ''}</p>
          </>
        )}
        {!adding && sheet && (
          <>
            <div className="row" role="group" aria-label="Rotate the sheet">
              <button className="btn" disabled={busy} onClick={() => act(() => apply(api.rotate(run, sheet.id, -1)))}>↶ Rotate left</button>
              <button className="btn" disabled={busy} onClick={() => act(() => apply(api.rotate(run, sheet.id, 1)))}>↷ Rotate right</button>
              <button className="btn" disabled={busy} onClick={() => act(() => apply(api.rotate(run, sheet.id, 2)))}>Turn upside down</button>
              <img alt="The sheet as it is now" src={imageUrl(run, 'sheet', sheet.id, 160, sheetVersion(sheet))} style={{ height: 64, border: '1px solid var(--border)', borderRadius: 4 }} />
            </div>
            <p className="hint" style={{ margin: 0 }}>Rotate until the header is at the top. To change the edges, drag the corner dots, then save.</p>
          </>
        )}
        <div className="row">
          <button className={`btn${pickBoard ? ' on' : ''}`} disabled={busy || !border} aria-pressed={pickBoard} onClick={() => setPickBoard(v => !v)}
            title="Drag a box over the cell that holds the board number">{pickBoard ? 'Drawing the board-number area…' : boardRect ? 'Redraw the board-number area' : 'Set the board-number area'}</button>
          {boardRect && <span className="chip ok">board area set</span>}
          <button className="btn primary" disabled={busy || !border || (!adding && !draft && !boardRect)} onClick={save}>{adding ? 'Add this sheet' : 'Save the new edges'}</button>
          {draft && <button className="btn" onClick={() => setDraft(null)}>Start over</button>}
        </div>
      </div>
      <div className="drawstage" ref={stage}>
        {pickBoard
          ? <Annotator src={imageUrl(run, 'page', pageKey, 1400)} width={info.width} height={info.height} mode="rect" displayWidth={displayWidth}
              resetKey={`board-${tool}-${pageKey}`} onRect={r => { setBoardRect(r); setPickBoard(false) }}>
              {border && <polygon points={poly(border)} fill="none" stroke="#1f5fd1" strokeWidth={info.width / 300} />}
            </Annotator>
          : <Annotator src={imageUrl(run, 'page', pageKey, 1400)} width={info.width} height={info.height} mode="edit" displayWidth={displayWidth}
              resetKey={`${tool}-${pageKey}`} value={border} onChange={setDraft}>
              {boardRect && <rect x={boardRect[0]} y={boardRect[1]} width={boardRect[2] - boardRect[0]} height={boardRect[3] - boardRect[1]} fill="rgba(18,112,58,.25)" stroke="#12703a" strokeWidth={info.width / 300} style={{ pointerEvents: 'none' }} />}
            </Annotator>}
      </div>
    </div>
  )
}
