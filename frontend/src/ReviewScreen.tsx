import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, boardNeedsUser, imageUrl, pageLabel, pageNeedsUser, pagesInScope, readingText, sheetVersion, sheetsOnPage, type BoardEntry, type BoardGuess, type Review, type Sheet } from './api'
import { DrawPanel, type Tool } from './DrawPanel'
import { Gallery, type GalleryAction } from './Gallery'
import { Neighbours } from './Neighbours'
import { LinksPanel, loadLinks } from './LinksPanel'
import { ScanView } from './ScanView'
import { Viewer } from './Viewer'
import { Dialog } from './ui'

type Props = { run: string; report: (m: string) => void; onNext: () => void }

export function ReviewScreen({ run, report, onNext }: Props) {
  const [review, setReview] = useState<Review | null>(null)
  const [current, setCurrent] = useState(0)
  const [sheetId, setSheetId] = useState<string | null>(null)
  const [view, setView] = useState<'sheet' | 'board' | 'scan'>('sheet')
  const [fit, setFit] = useState(0)
  const [board, setBoard] = useState('')
  const [tool, setTool] = useState<Tool | null>(null)
  const [insertBefore, setInsertBefore] = useState(false)
  const [boards, setBoardsState] = useState<BoardGuess | null>(null)
  const boardsRef = useRef<BoardGuess | null>(null)
  const setBoards = useCallback((b: BoardGuess | null) => { boardsRef.current = b; setBoardsState(b) }, [])
  const [linksOpen, setLinksOpen] = useState(false)
  const [links, setLinks] = useState<Record<string, string>>(loadLinks)
  const [showNear, setShowNear] = useState(() => { try { return localStorage.getItem('sso-near') === 'on' } catch { return false } })
  const [boardStatus, setBoardStatus] = useState('')
  const [boardsTry, setBoardsTry] = useState(0)
  const [panelWidth, setPanelWidth] = useState(() => { try { return Number(localStorage.getItem('sso-gallery-w')) || 340 } catch { return 340 } })
  const reviewBox = useRef<HTMLDivElement>(null)
  const [autoAdvance, setAutoAdvance] = useState(() => { try { return localStorage.getItem('sso-advance') !== 'off' } catch { return true } })
  const queue = useRef<Promise<unknown>>(Promise.resolve())
  const latest = useRef<Review | null>(null)
  const boardInput = useRef<HTMLInputElement>(null)

  useEffect(() => { api.review(run).then(r => { latest.current = r; setReview(r) }).catch(e => report(e.message)) }, [run, report])

  // Expected board numbers come from the pairings. If links are known but no pairings were loaded yet, fetch them once,
  // so the first detection already shows a guessed number on every sheet.
  const refreshBoards = useCallback(() => api.boards(run).then(setBoards).catch(() => undefined), [run, setBoards])
  useEffect(() => {
    let stop = false
    ;(async () => {
      const first = await api.boards(run).catch(() => null)
      if (stop || !first) return
      setBoards(first)       // without pairings it still holds what the board reader read
      if (first.available) return
      const links = loadLinks()
      const cats = [...new Set(Object.values(latest.current?.pages ?? {}).map(pg => pg.category))]
      const wanted = Object.fromEntries(cats.filter(c => links[c]?.trim()).map(c => [c, links[c].trim()]))
      if (!Object.keys(wanted).length) { setBoardStatus('Add tournament pairings to see expected board numbers.'); return }
      setBoardStatus('Getting the expected boards from chess-results…')
      try {
        const job = await api.fetchPairings(run, wanted)
        for (;;) {
          await new Promise(r => setTimeout(r, 700))
          const j = await api.job(job.id)
          if (stop) return
          if (j.status === 'failed') { setBoardStatus('Could not get the expected boards: ' + (j.error || 'unknown problem').replace(/\s*Evidence:.*$/s, '')); return }
          if (j.status !== 'running') break
        }
        setBoards(await api.boards(run)); setBoardStatus('')
      } catch (e) { setBoardStatus(e instanceof Error ? e.message : String(e)) }
    })()
    return () => { stop = true }
  }, [run, boardsTry])  // eslint-disable-line react-hooks/exhaustive-deps
  // After a decision the guesses may change; look again once things have settled.
  useEffect(() => {
    if (!boards) return
    const t = window.setTimeout(refreshBoards, 700)
    return () => window.clearTimeout(t)
  }, [review])  // eslint-disable-line react-hooks/exhaustive-deps

  const order = review?.order ?? []
  const key = order[current]
  const sheets = useMemo(() => (review && key ? sheetsOnPage(review, key) : []), [review, key])
  const sheet = sheets.find(s => s.id === sheetId) ?? sheets.find(s => (!s.reviewed || s.continuation_review) && !s.empty) ?? sheets[0]
  useEffect(() => {
    if (!key || (sheet && !sheet.empty)) return
    const image = new Image()
    image.fetchPriority = 'high'
    image.src = imageUrl(run, 'page', key, 1400)
  }, [run, key, sheet?.id, sheet?.empty])
  const needing = useMemo(() => (review ? order.filter(k => pageNeedsUser(review, k, boards)) : []), [review, order, boards])

  // Fetch a few likely destinations after the selected image has had a head
  // start. Sequential, low-priority preloads avoid flooding the thumbnail queue.
  useEffect(() => {
    if (!review || !key) return
    let cancelled = false
    const pending = review.order.find(k => k !== key && pageNeedsUser(review, k, boardsRef.current))
    const targets = [...new Set([order[current + 1], order[current - 1], pending].filter((k): k is string => !!k))]
    const timer = window.setTimeout(async () => {
      for (const target of targets) {
        if (cancelled) break
        const next = sheetsOnPage(review, target).find(s => !s.empty)
        const kind = !next || view === 'scan' ? 'page' : view === 'board' ? 'board' : 'sheet'
        const url = imageUrl(run, kind, kind === 'page' ? target : next!.id, kind === 'board' ? 1000 : 1400, kind !== 'page' && next ? sheetVersion(next) : '')
        await new Promise<void>(resolve => {
          const image = new Image()
          image.fetchPriority = 'low'
          image.onload = image.onerror = () => resolve()
          image.src = url
        })
      }
    }, 250)
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [run, review, current, key, view])

  /** Optimistic edit: show it now, send it in order, then adopt the server's answer (or roll back). */
  const edit = useCallback((patch: (r: Review) => Review, send: () => Promise<Review>) => {
    const before = latest.current
    if (!before) return
    latest.current = patch(before)
    setReview(latest.current)
    queue.current = queue.current.then(async () => {
      try { latest.current = await send(); setReview(latest.current) }
      catch (e) { latest.current = before; setReview(before); report(e instanceof Error ? e.message : String(e)) }
    })
  }, [report])

  const patchSheet = (id: string, change: Partial<Sheet>) => (r: Review): Review =>
    ({ ...r, sheets: { ...r.sheets, [id]: { ...r.sheets[id], ...change } } })

  /** After a decision: stay on the page if another sheet there still needs you, otherwise go to the next page that does. */
  const advance = () => {
    const r = latest.current
    if (!autoAdvance || !r || !key) return
    const b = boardsRef.current
    const left = sheetsOnPage(r, key).find(s => ((!s.reviewed || s.continuation_review) && !s.empty) || boardNeedsUser(b, s))
    if (left) { setSheetId(left.id); return }
    if (pageNeedsUser(r, key, b)) return            // e.g. the page still needs its "is that every sheet?" answer
    const pending = r.order.filter(k => pageNeedsUser(r, k, b))
    const target = pending.find(k => r.order.indexOf(k) > r.order.indexOf(key)) ?? pending[0]
    if (target) goTo(r.order.indexOf(target))
  }

  /** After any decision: once the page's last sheet is decided the page counts as checked too, then go to the next one. */
  const settle = () => {
    const r = latest.current
    if (!r || !key) return
    const undecided = sheetsOnPage(r, key).some(s => (!s.reviewed || s.continuation_review) && !s.empty)
    if (!undecided && r.inventory[key] === false) {
      edit(x => ({ ...x, inventory: { ...x.inventory, [key]: true } }), () => api.confirmPage(run, key))
    }
    advance()
  }
  const pageDone = !!review && !!key && !pageNeedsUser(review, key, boards)
  /** The big button: accept this sheet (and the page, if it was the last one). On a finished page it just moves on. */
  const approve = () => {
    if (!sheet || sheet.empty || !key) return
    if (pageDone) { nextNeeding(); return }
    if (!sheet.reviewed || sheet.continuation_review) edit(patchSheet(sheet.id, { reviewed: true, continuation_review: undefined }), () => api.confirm(run, sheet.id))
    settle()
  }

  const toggle = (s: Sheet, name: 'single' | 'continuation') => {
    const on = !s[name]
    const other = name === 'single' ? 'continuation' : 'single'
    edit(patchSheet(s.id, { [name]: on, ...(on ? { [other]: false } : {}), reviewed: true, continuation_review: undefined }), () => api.mark(run, s.id, name, on))
    settle()
  }
  const confirmPage = () => { if (!key) return; edit(r => ({ ...r, inventory: { ...r.inventory, [key]: true } }), () => api.confirmPage(run, key)); advance() }
  const setBoardNumber = (s: Sheet, typed: string | number = board) => {
    const n = Number(typed)
    if (!Number.isInteger(n) || n < 1) { report('Enter the printed board number as a whole number, 1 or more.'); return }
    edit(patchSheet(s.id, { board_pin: n, reviewed: true }), () => api.board(run, s.id, n))
    // The person has now checked this board number; the board reader's question is answered until the boards are read again.
    const b = boardsRef.current
    if (b?.sheets[s.id]) setBoards({ ...b, sheets: { ...b.sheets, [s.id]: { ...b.sheets[s.id], board: n, confirmed: true, check: 'confirmed' } } })
    setBoard('')
    settle()
  }
  /** Operations that restructure pages are confirmed by the server first, then shown. */
  const apply = useCallback(async (result: Promise<Review>) => {
    const next = await result
    const added = Object.values(next.sheets).find(s => !latest.current?.sheets[s.id] && !s.empty)
    if (added) { setSheetId(added.id); setView('sheet') }
    latest.current = next
    setReview(next)
  }, [])
  const movePage = (delta: -1 | 1, pageKey = key) => {
    if (!review || !pageKey) return
    const scope = pagesInScope(review, pageKey)
    const i = scope.indexOf(pageKey)
    const j = i + delta
    if (j < 0 || j >= scope.length) return
    const keys = [...scope]; [keys[i], keys[j]] = [keys[j], keys[i]]
    reorderScope(pageKey, keys)
  }
  /** Same pages, new order inside one category and round. */
  const reorderScope = (pageKey: string, keys: string[]) => {
    if (!review) return
    const scope = pagesInScope(review, pageKey)
    const p = review.pages[pageKey]
    const it = keys[Symbol.iterator]()
    const newOrder = review.order.map(k => (scope.includes(k) ? it.next().value as string : k))
    edit(r => ({ ...r, order: newOrder }), () => api.reorder(run, p.category, p.round, keys))
    setCurrent(newOrder.indexOf(pageKey))
  }
  const dropPage = (dragKey: string, targetKey: string, after: boolean) => {
    if (!review || dragKey === targetKey) return
    const scope = pagesInScope(review, dragKey)
    if (!scope.includes(targetKey)) { report('Pages can only be moved within the same category and round.'); return }
    const keys = scope.filter(k => k !== dragKey)
    keys.splice(keys.indexOf(targetKey) + (after ? 1 : 0), 0, dragKey)
    reorderScope(dragKey, keys)
  }
  const removePage = (pageKey = key) => {
    if (!pageKey || !review) return
    if (!window.confirm('Remove this page from the review? Your PDF is not changed, and Undo brings it back.')) return
    const last = order.length - 1
    edit(r => ({ ...r, order: r.order.filter(k => k !== pageKey) }), () => api.deletePages(run, [pageKey]))
    setCurrent(Math.min(current, last - 1))
    setSheetId(null)
  }
  const galleryAction = (action: GalleryAction, index: number, sid?: string) => {
    const k = order[index]
    goTo(index)
    if (sid) setSheetId(sid)
    if (action === 'add') setTool('add')
    else if (action === 'edit') setTool('crop')
    else if (action === 'insert-before') { setInsertBefore(true); setTool('insert') }
    else if (action === 'insert-after') { setInsertBefore(false); setTool('insert') }
    else if (action === 'up') movePage(-1, k)
    else if (action === 'down') movePage(1, k)
    else if (action === 'remove') removePage(k)
  }
  /** "A sheet was missed": the person says it is there, so look again with looser settings before asking them to draw it. */
  const sheetMissed = async () => {
    if (!key) return
    try {
      const found = await api.redetectPage(run, key)
      await apply(Promise.resolve(found))
      if (found.added > 0) return
      report('The app could not find another sheet on this page, even with looser settings. Draw its border instead.')
    } catch (e) { report(e instanceof Error ? e.message : String(e)) }
    setTool('add')
  }
  const undo = () => edit(r => r, () => api.undo(run))
  const redo = () => edit(r => r, () => api.redo(run))

  const goTo = useCallback((i: number) => { setCurrent(Math.max(0, Math.min(order.length - 1, i))); setSheetId(null) }, [order.length])
  const nextNeeding = useCallback(() => {
    if (!needing.length) return
    const after = needing.find(k => order.indexOf(k) > current) ?? needing[0]
    goTo(order.indexOf(after))
  }, [needing, order, current, goTo])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const k = e.key.toLowerCase()
      if (e.ctrlKey && k === 'z' && !e.shiftKey) { e.preventDefault(); undo() }
      else if (e.ctrlKey && (k === 'y' || (k === 'z' && e.shiftKey))) { e.preventDefault(); redo() }
      else if (e.ctrlKey && k === 'enter' && sheet) { e.preventDefault(); approve() }
      else if (e.altKey && k === 'c' && sheet) { e.preventDefault(); toggle(sheet, 'continuation') }
      else if (e.altKey && k === 's' && sheet) { e.preventDefault(); toggle(sheet, 'single') }
      else if (e.altKey && k === 'f') { e.preventDefault(); setFit(n => n + 1) }
      else if (e.altKey && k === 'b') { e.preventDefault(); boardInput.current?.focus() }
      else if (e.altKey && k === 'n') { e.preventDefault(); nextNeeding() }
      else if (e.altKey && e.shiftKey && e.key === 'ArrowDown') { e.preventDefault(); movePage(1) }
      else if (e.altKey && e.shiftKey && e.key === 'ArrowUp') { e.preventDefault(); movePage(-1) }
      else if (e.altKey && e.key === 'ArrowDown') { e.preventDefault(); goTo(current + 1) }
      else if (e.altKey && e.key === 'ArrowUp') { e.preventDefault(); goTo(current - 1) }
      else if (e.altKey && k === 'a') { e.preventDefault(); setTool('add') }
      else if (e.altKey && k === 'i') { e.preventDefault(); setTool('insert') }
      else if (e.key === 'Escape') setTool(null)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  if (!review) return <div className="empty-state">Loading review…</div>
  if (!order.length) return <div className="empty-state">This run has no pages left. Press Undo to bring pages back.<p><button className="btn" onClick={undo}>Undo</button></p></div>
  if (!key) { setTimeout(() => goTo(order.length - 1), 0); return null }

  const page = review.pages[key]
  const hasSheet = !!sheet && !sheet.empty
  const shown = hasSheet ? view : 'scan'      // without a detected sheet only the scanned page can be shown
  const imgSrc = shown === 'scan' ? imageUrl(run, 'page', key, 1400)
    : shown === 'board' ? imageUrl(run, 'board', sheet!.id, 1000, sheetVersion(sheet))
    : imageUrl(run, 'sheet', sheet!.id, 1400, sheetVersion(sheet))

  return (
    <div className="review" ref={reviewBox} style={{ ['--gw' as string]: `${panelWidth}px` }}>
      <h1 className="visually-hidden">Review scoresheets</h1>
      <Gallery run={run} review={review} boards={boards} boardStatus={boardStatus} onRetryBoards={() => setBoardsTry(n => n + 1)} onLinks={() => setLinksOpen(true)}
        current={current} sheetId={sheet?.id} onSelect={(i, sid) => { goTo(i); if (sid) setSheetId(sid) }} onAction={galleryAction}
        onDrop={dropPage} onNext={nextNeeding} needing={needing.length} />
      <Splitter width={panelWidth} onChange={setPanelWidth} container={reviewBox} />
      <div className="viewer">
        <div className="bar">
          <strong>{page ? pageLabel(page) : key}</strong>
          <div className="seg" role="group" aria-label="What to show">
            <button aria-pressed={shown === 'sheet'} disabled={!hasSheet} onClick={() => setView('sheet')} title="The sheet, straightened and cropped">Sheet</button>
            <button aria-pressed={shown === 'board'} disabled={!hasSheet} onClick={() => setView('board')} title="Only the board-number cell, enlarged">Board number</button>
            <button aria-pressed={shown === 'scan'} onClick={() => setView('scan')} title="The original scanned page, before anything was cut out">Full scan</button>
          </div>
          <span style={{ flex: 1 }} />
          <details className="menu">
            <summary className="btn">Page tools ▾</summary>
            <div className="menu-items" onClick={e => { (e.currentTarget.parentElement as HTMLDetailsElement).open = false; void e }}>
              <button className="btn" onClick={() => setTool('add')} title="Alt+A">Add a missed sheet…</button>
              <button className="btn" disabled={!sheet || sheet.empty} onClick={() => setTool('crop')}>Edit this sheet (edges, rotate)…</button>
              <button className="btn" onClick={() => setTool('insert')} title="Alt+I">Insert an empty page…</button>
              <button className="btn" onClick={() => movePage(-1)} title="Alt+Shift+↑">Move page earlier</button>
              <button className="btn" onClick={() => movePage(1)} title="Alt+Shift+↓">Move page later</button>
              <button className="btn danger" onClick={() => removePage()}>Remove this page</button>
            </div>
          </details>
          <button className="btn" onClick={undo} title="Ctrl+Z">Undo</button>
          <button className="btn" onClick={redo} title="Ctrl+Y">Redo</button>
          <button className={`btn${needing.length ? '' : ' primary'}`} onClick={() => api.save(run).then(onNext).catch(e => report(e.message))}>
            {needing.length ? 'Done reviewing →' : '✓ All checked: continue →'}
          </button>
        </div>
        {tool ? <DrawPanel run={run} tool={tool} pageKey={key} sheet={sheet} initialBefore={insertBefore} apply={apply} onClose={() => setTool(null)} report={report} />
          : shown === 'scan' ? <ScanView run={run} review={review} pageKey={key} selected={sheet?.id} onSelect={setSheetId} report={report} />
          : <Viewer src={imgSrc} alt={sheet ? `Sheet ${sheet.id}` : 'Page'} fitSignal={fit + current * 1000 + (shown === 'sheet' ? 0 : shown === 'board' ? 1 : 2)} />}
        {!tool && (
          <ActionBar sheets={sheets} sheet={sheet} onSelect={setSheetId} onToggle={name => sheet && toggle(sheet, name)} onApprove={approve} pageDone={pageDone}
            board={board} setBoard={setBoard} boardInput={boardInput} onBoard={() => sheet && setBoardNumber(sheet)}
            entry={sheet ? boards?.sheets[sheet.id] : undefined} onConfirmBoard={n => sheet && setBoardNumber(sheet, n)}
            onAdd={sheetMissed} onNext={nextNeeding} remaining={needing.length}
            autoAdvance={autoAdvance} setAutoAdvance={v => { setAutoAdvance(v); try { localStorage.setItem('sso-advance', v ? 'on' : 'off') } catch { /* private window */ } }} />
        )}
      </div>
      <aside className="side" aria-label="Decisions for this page">
        {sheets.map((s, i) => (
          <SheetCard key={s.id} sheet={s} index={i} active={s.id === sheet?.id} onSelect={() => setSheetId(s.id)} />
        ))}
        <button className="btn" aria-pressed={showNear} onClick={() => setShowNear(v => { try { localStorage.setItem('sso-near', v ? 'off' : 'on') } catch { /* private window */ } return !v })}
          title="Show the sheets before and after this one, to check continuations">{showNear ? 'Hide nearby sheets' : 'Show nearby sheets'}</button>
        {showNear && <Neighbours run={run} review={review} boards={boards} pageKey={key} sheetId={sheet?.id} onGo={(i, sid) => { goTo(i); setSheetId(sid) }} />}
        {review.inventory[key] ? (
          <p className="hint">✓ You confirmed this page has no missed sheets.</p>
        ) : (
          <div className="sheetcard">
            <h3>Did the app miss a sheet?</h3>
            <p className="hint">
              {page?.coverage != null && page.coverage < 0.5
                ? `The sheet${sheets.filter(s => !s.empty).length === 1 ? '' : 's'} found here cover${sheets.filter(s => !s.empty).length === 1 ? 's' : ''} only ${Math.round(page.coverage * 100)}% of the page, so another sheet may be missing. `
                : `The app found ${sheets.filter(s => !s.empty).length} sheet${sheets.filter(s => !s.empty).length === 1 ? '' : 's'} on this page and is not sure that is all. `}
              Look at the Full scan. If everything on it is listed, confirm. If a sheet is missing, say so and the app will look again.
            </p>
            <div className="row">
              <button className="btn primary" onClick={confirmPage}>Yes, that is every sheet</button>
              <button className="btn" onClick={sheetMissed}>A sheet is missing…</button>
            </div>
          </div>
        )}
        <details>
          <summary>Keyboard shortcuts</summary>
          <p className="hint"><span className="kbd">Alt+C</span> continuation · <span className="kbd">Alt+S</span> single · <span className="kbd">Ctrl+Enter</span> looks correct · <span className="kbd">Alt+B</span> board number · <span className="kbd">Alt+N</span> next to review · <span className="kbd">Alt+↑/↓</span> page · <span className="kbd">Alt+A</span> add sheet · <span className="kbd">Alt+I</span> insert empty page · <span className="kbd">Alt+Shift+↑/↓</span> move page · <span className="kbd">Alt+F</span> fit · <span className="kbd">Ctrl+Z / Y</span> undo / redo</p>
        </details>
      </aside>
      {linksOpen && (
        <Dialog label="Tournament pairings" onClose={() => setLinksOpen(false)}>
            <h2 style={{ marginTop: 0 }}>Tournament pairings</h2>
            <p className="hint">Paste one link from the tournament and the app finds the other categories. The expected board numbers then appear on every sheet.</p>
            <LinksPanel categories={[...new Set(Object.values(review.pages).map(pg => pg.category).filter(Boolean))].sort()} links={links} onChange={setLinks} report={report} />
            <div className="row" style={{ marginTop: 12 }}>
              <button className="btn primary" onClick={() => { setLinksOpen(false); setBoardsTry(n => n + 1) }}>Use these links</button>
              <button className="btn" onClick={() => setLinksOpen(false)}>Close</button>
            </div>
        </Dialog>
      )}
    </div>
  )
}

function SheetCard(p: { sheet: Sheet; index: number; active: boolean; onSelect: () => void }) {
  const { sheet: s } = p
  if (s.empty) return <div className="sheetcard"><h3>Placeholder for a missing sheet</h3><span className="chip">Recorded in the export report</span>{(s.board_pin ?? s.board_override) ? <span className="chip" style={{ marginLeft: 6 }}>board {s.board_pin ?? s.board_override}</span> : null}</div>
  const pin = s.board_pin ?? s.board_override
  return (
    <div className="sheetcard" aria-current={p.active} onClick={p.onSelect}>
      <h3>Sheet {p.index + 1} {s.reviewed && !s.continuation_review ? <span className="chip ok">checked</span> : <span className="chip warn">Review needed</span>}</h3>
      {s.continuation_review && <div className="banner info">{s.continuation_review}</div>}
      <div className="row" style={{ marginBottom: 6 }}>
        {s.continuation && <span className="chip">has continuation</span>}
        {(s.packet_parent || s.first_move?.value === 61) && <span className="chip info">Continuation sheet</span>}
        {s.single && <span className="chip">single sheet</span>}
        {pin ? <span className="chip">board {pin}</span> : null}
      </div>
      {s.automatic_rule && (
        <p className="hint" title={(s.automatic_reasons ?? []).join(' ')}>
          Decided automatically ({Math.round((s.automatic_confidence ?? 0) * 100)}% sure). {(s.automatic_reasons ?? [])[0]}
        </p>
      )}
      {(s.review_reasons ?? []).map(r => <div key={r} className="banner info">{r}</div>)}
    </div>
  )
}

/** The decisions for the selected sheet. Always on screen under the picture, whatever the window size. */
function ActionBar(p: {
  sheets: Sheet[]; sheet: Sheet | undefined; onSelect: (id: string) => void; onToggle: (n: 'single' | 'continuation') => void
  onApprove: () => void; pageDone: boolean; board: string; setBoard: (v: string) => void; boardInput: React.RefObject<HTMLInputElement>; onBoard: () => void
  entry?: BoardEntry; onConfirmBoard: (n: number) => void
  onAdd: () => void; onNext: () => void; remaining: number; autoAdvance: boolean; setAutoAdvance: (v: boolean) => void
}) {
  const real = p.sheets.filter(s => !s.empty)
  const s = p.sheet
  return (
    <div className="actionbar" role="group" aria-label="Decisions for the selected sheet">
      {real.length > 1 && (
        <div className="row">
          {real.map((x, i) => (
            <button key={x.id} className={`btn${x.id === s?.id ? ' on' : ''}`} aria-pressed={x.id === s?.id} onClick={() => p.onSelect(x.id)}>
              Sheet {i + 1}{x.reviewed ? ' ✓' : ''}
            </button>
          ))}
        </div>
      )}
      {!s || s.empty ? (
        <div className="row">
          <span>{s ? 'This is a placeholder for a missing sheet.' : 'No sheet was found on this page.'} If a sheet is on the page, mark it:</span>
          <button className="btn primary" onClick={p.onAdd}>Add the missed sheet…</button>
          {s && (
            <>
              <label className="row" style={{ gap: 6 }}>Board of the missing sheet
                <input ref={p.boardInput} inputMode="numeric" aria-label="Board number of the missing sheet" value={p.board} placeholder={String(s.board_pin ?? s.board_override ?? '')}
                  onChange={e => p.setBoard(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); p.onBoard() } }} style={{ width: 80, minHeight: 40, padding: '4px 8px', border: '1px solid var(--border)', borderRadius: 8, background: 'var(--surface)' }} />
              </label>
              <button className="btn" onClick={p.onBoard} disabled={!p.board.trim()}>Set</button>
            </>
          )}
        </div>
      ) : (
        <div className="row">
          <button className={`btn${s.continuation ? ' on' : ''}`} aria-pressed={s.continuation} onClick={() => p.onToggle('continuation')}
            title="This game continues on another sheet (Alt+C)">Has continuation</button>
          <button className={`btn${s.single ? ' on' : ''}`} aria-pressed={s.single} onClick={() => p.onToggle('single')}
            title="This one sheet is the whole board (Alt+S)">Single sheet</button>
          <button className="btn primary" onClick={p.onApprove} title="Ctrl+Enter">
            {p.pageDone ? '✓ Checked: go to the next →' : s.reviewed ? 'Page looks correct' : 'Looks correct'}
          </button>
          <label className="row" style={{ gap: 6 }}>Board
            <input ref={p.boardInput} inputMode="numeric" aria-label="Printed board number" value={p.board} placeholder={String(s.board_pin ?? s.board_override ?? '')}
              onChange={e => p.setBoard(e.target.value)} onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); p.onBoard() } }} style={{ width: 80, minHeight: 40, padding: '4px 8px', border: '1px solid var(--border)', borderRadius: 8, background: 'var(--surface)' }} />
          </label>
          <button className="btn" onClick={p.onBoard} disabled={!p.board.trim()}>Set</button>
        </div>
      )}
      {s && !s.empty && <ReadingBar entry={p.entry} onConfirm={p.onConfirmBoard} />}
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <label className="row" style={{ gap: 6 }}><input type="checkbox" checked={p.autoAdvance} onChange={e => p.setAutoAdvance(e.target.checked)} /> Go to the next one that needs checking automatically</label>
        <button className="btn" onClick={p.onNext} disabled={!p.remaining} title="Alt+N">{p.remaining ? `Next to check (${p.remaining} left) →` : 'Nothing left to check'}</button>
      </div>
    </div>
  )
}

/** What the board reader read in this sheet's board cell, next to the board the app expects. It never changes a number itself. */
function ReadingBar({ entry, onConfirm }: { entry?: BoardEntry; onConfirm: (n: number) => void }) {
  if (!entry?.reading || !entry.check) return null
  const r = entry.reading
  const expected = entry.board
  const said: Record<string, string> = {
    agrees: `matches the expected board ${expected}.`,
    differs: `but the app expects board ${expected} here. Look at the cell: type the right number, or keep ${expected}.`,
    unsure: `The app expects board ${expected}. Look at the cell and confirm the board.`,
    unread: `The app expects board ${expected}. Look at the cell and confirm the board.`,
    no_expected: 'add the pairings to compare it with the expected board.',
    confirmed: expected != null && r.value != null && r.value !== expected ? `You confirmed board ${expected}.` : 'You confirmed this board.',
  }
  return (
    <div className={`readingbar check-${entry.check}`} role="status" aria-label="Board number read from the cell">
      <span><strong>Board reader:</strong> {readingText(r)}{entry.check === 'unsure' || entry.check === 'unread' ? '.' : ','} {said[entry.check]}</span>
      {expected != null && (entry.check === 'differs' || entry.check === 'unsure' || entry.check === 'unread') && (
        <button className="btn" onClick={() => onConfirm(expected)} title="The cell shows the expected number; confirm it">Board {expected} is right</button>
      )}
      {r.value != null && r.value !== expected && (entry.check === 'differs' || entry.check === 'unsure') && (
        <button className="btn" onClick={() => onConfirm(r.value!)} title="Use the number the reader found; later sheets are renumbered from it">Use {r.value}</button>
      )}
    </div>
  )
}

/** The draggable edge between the left panel and the picture. Arrow keys resize it too; double-click resets it. */
function Splitter({ width, onChange, container }: { width: number; onChange: (w: number) => void; container: React.RefObject<HTMLDivElement> }) {
  const [dragging, setDragging] = useState(false)
  const clamp = (w: number) => Math.max(260, Math.min(640, Math.round(w)))
  const save = (w: number) => { try { localStorage.setItem('sso-gallery-w', String(w)) } catch { /* private window */ } }
  return (
    <div className={`splitter${dragging ? ' dragging' : ''}`} role="separator" aria-orientation="vertical" aria-label="Resize the left panel"
      aria-valuenow={width} aria-valuemin={260} aria-valuemax={640} tabIndex={0} title="Drag to resize. Double-click to reset."
      onPointerDown={e => { (e.target as Element).setPointerCapture(e.pointerId); setDragging(true) }}
      onPointerMove={e => { if (dragging && container.current) onChange(clamp(e.clientX - container.current.getBoundingClientRect().left)) }}
      onPointerUp={() => { setDragging(false); save(width) }}
      onDoubleClick={() => { onChange(340); save(340) }}
      onKeyDown={e => {
        if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
          e.preventDefault()
          const w = clamp(width + (e.key === 'ArrowRight' ? 20 : -20))
          onChange(w); save(w)
        }
      }} />
  )
}
