import { useEffect, useMemo, useRef, useState } from 'react'
import { boardNeedsUser, imageUrl, pageState, readingText, sheetsOnPage, sheetVersion, type BoardEntry, type BoardGuess, type PageState, type Review, type Sheet } from './api'
import { GalleryThumbnail } from './GalleryThumbnail'

const HEADER_ROW = 38
const MIN_COLUMN = 250        // narrowest a page may get before the list drops back to fewer columns
const ROW_CHROME = 70          // page label, board label under the picture and the spacing around a row

export type GalleryAction = 'add' | 'insert-before' | 'insert-after' | 'edit' | 'up' | 'down' | 'remove'
type Tone = 'ok' | 'needs' | 'continuation' | 'single'

type Props = {
  run: string
  review: Review
  boards: BoardGuess | null
  boardStatus: string
  onRetryBoards: () => void
  current: number
  sheetId: string | undefined
  onSelect: (pageIndex: number, sheetId?: string) => void
  onAction: (action: GalleryAction, pageIndex: number, sheetId?: string) => void
  onDrop: (dragKey: string, targetKey: string, after: boolean) => void
  onNext: () => void
  onLinks: () => void
  needing: number
}

/** Border colour tells the story: green checked, amber needs you, blue continuation, purple single. */
export function sheetTone(review: Review, pageKey: string, s: Sheet, boards?: BoardGuess | null): Tone {
  if (s.single) return 'single'
  if (s.continuation || s.packet_parent || (s.first_move?.value === 61 && (s.first_move.status === 'manual' || (s.first_move.status === 'measured' && s.first_move.components?.length === 2)))) return 'continuation'
  return !s.reviewed || s.continuation_review || review.inventory[pageKey] === false || boardNeedsUser(boards, s) ? 'needs' : 'ok'
}

/** What the board reader says about the cell, next to the expected number: a short word and a longer explanation. */
const CHECK_TEXT: Record<string, [string, string]> = {
  agrees: ['✓', 'It is the board the app expects.'],
  differs: ['≠', 'It is not the board the app expects. Check the cell, then confirm the board.'],
  unsure: ['?', 'The board reader is not sure of the number written in the cell. Check it, then confirm the board.'],
  unread: ['?', 'The board reader found no clear number in the cell. Check it, then confirm the board.'],
  no_expected: ['', 'No board is expected here yet (add the pairings to compare).'],
  confirmed: ['', 'You confirmed this board number.'],
}
export function ReadingChip({ entry }: { entry?: BoardEntry }) {
  if (!entry?.reading || !entry.check) return null
  const [mark, why] = CHECK_TEXT[entry.check] ?? ['', '']
  const r = entry.reading
  const short = r.value == null ? 'no number' : `${r.value}${r.sure ? '' : '?'}`
  return <span className={`reading check-${entry.check}`} title={`Board reader: ${readingText(r)}. ${why}`}>✎ {short}{mark && ` ${mark}`}</span>
}

const TONE_TEXT: Record<Tone | 'missing', string> = { ok: 'checked', needs: 'needs you', continuation: 'has continuation', single: 'single sheet', missing: 'no sheet found' }
const TONE_ICON: Record<Tone | 'missing', string> = { ok: '✓', needs: '●', continuation: '→', single: '1', missing: '!' }

type Row =
  | { type: 'header'; pdf: string; name: string; top: number }
  | { type: 'page'; key: string; top: number; col: number }

const stored = (name: string, fallback: number) => { try { return Number(localStorage.getItem(name)) || fallback } catch { return fallback } }

export function Gallery(p: Props) {
  const order = p.review.order
  const scroller = useRef<HTMLDivElement>(null)
  const [top, setTop] = useState(0)
  const [height, setHeight] = useState(600)
  const [width, setWidth] = useState(300)
  const [thumb, setThumb] = useState(() => stored('sso-thumb', 130))
  const [mode, setMode] = useState<'sheet' | 'board'>(() => { try { return localStorage.getItem('sso-thumbmode') === 'board' ? 'board' : 'sheet' } catch { return 'sheet' } })
  const [menu, setMenu] = useState<{ x: number; y: number; index: number; sheetId?: string } | null>(null)
  const [drag, setDrag] = useState<{ key: string; over?: string; after?: boolean } | null>(null)

  // Board-number view shows only the number cell (wide and short), so rows are much shorter.
  const cellHeight = mode === 'board' ? Math.round(thumb * 0.5) : thumb
  const pageRow = cellHeight + ROW_CHROME
  const save = (name: string, value: string) => { try { localStorage.setItem(name, value) } catch { /* private window */ } }

  const cols = Math.max(1, Math.floor(width / MIN_COLUMN))     // as many pages side by side as the panel has room for
  const { rows, total, headers } = useMemo(() => {
    const rows: Row[] = []
    const headers: { pdf: string; name: string; top: number }[] = []
    let y = 0
    let last: string | null = null
    let n = 0
    for (const key of order) {
      const pdf = p.review.pages[key]?.source_pdf ?? ''
      if (pdf !== last) {
        if (n % cols) y += pageRow
        n = 0
        last = pdf
        const name = pdf.split(/[\\/]/).pop() || pdf
        rows.push({ type: 'header', pdf, name, top: y })
        headers.push({ pdf, name, top: y })
        y += HEADER_ROW
      }
      rows.push({ type: 'page', key, top: y, col: n % cols })
      n++
      if (n % cols === 0) y += pageRow
    }
    if (n % cols) y += pageRow
    return { rows, total: y, headers }
  }, [order, p.review.pages, pageRow, cols])

  useEffect(() => {
    const el = scroller.current
    if (!el) return
    const measure = () => { setHeight(el.clientHeight); setWidth(el.clientWidth) }
    measure()
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  // Ctrl + mouse wheel changes the picture size (a non-passive listener is needed to stop the browser zooming the page).
  useEffect(() => {
    const el = scroller.current
    if (!el) return
    const onWheel = (e: WheelEvent) => {
      if (!e.ctrlKey) return
      e.preventDefault()
      setThumb(t => { const n = Math.max(90, Math.min(240, t + (e.deltaY < 0 ? 10 : -10))); try { localStorage.setItem('sso-thumb', String(n)) } catch { /* private window */ } return n })
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [])

  // Keep the selected page in view when the keyboard moves it.
  useEffect(() => {
    const el = scroller.current
    const row = rows.find(r => r.type === 'page' && r.key === order[p.current])
    if (!el || !row) return
    if (row.top < el.scrollTop + HEADER_ROW) el.scrollTop = Math.max(0, row.top - HEADER_ROW)
    else if (row.top + pageRow > el.scrollTop + el.clientHeight) el.scrollTop = row.top + pageRow - el.clientHeight
  }, [p.current])  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!menu) return
    const close = () => setMenu(null)
    window.addEventListener('click', close)
    window.addEventListener('keydown', close)
    return () => { window.removeEventListener('click', close); window.removeEventListener('keydown', close) }
  }, [menu])

  const counts = useMemo(() => {
    const c: Record<PageState, number> = { missing: 0, needs: 0, ok: 0 }
    for (const k of order) c[pageState(p.review, k, p.boards)]++
    return c
  }, [p.review, order, p.boards])

  const expectedFor = (pdf: string) => p.boards?.scopes.find(s => s.source === pdf)
  const totals = useMemo(() => {
    const scopes = p.boards?.scopes ?? []
    return scopes.length ? { found: scopes.reduce((a, s) => a + s.detected, 0), expected: scopes.reduce((a, s) => a + s.expected, 0) } : null
  }, [p.boards])

  // The bar at the top names the PDF that is at the top of the list right now, and can jump to any other.
  const activeHeader = [...headers].reverse().find(h => h.top <= top + 4) ?? headers[0]
  const jump = (pdf: string) => {
    const h = headers.find(x => x.pdf === pdf)
    if (h && scroller.current) scroller.current.scrollTo({ top: h.top, behavior: 'smooth' })
  }

  const visible = rows.filter(r => r.top + (r.type === 'header' ? HEADER_ROW : pageRow) >= top - 300 && r.top <= top + height + 300)
  const done = order.length - p.needing
  const activeBoards = activeHeader ? expectedFor(activeHeader.pdf) : undefined
  const failed = /could not|failed|problem|not list/i.test(p.boardStatus)

  return (
    <nav className="gallery" aria-label="Pages and sheets">
      <div className="pdfbar">
        <label className="visually-hidden" htmlFor="pdf-jump">Current PDF</label>
        <select id="pdf-jump" value={activeHeader?.pdf ?? ''} onChange={e => jump(e.target.value)} title="The PDF you are looking at. Choose another to jump to it.">
          {headers.map(h => {
            const e = expectedFor(h.pdf)
            return <option key={h.pdf} value={h.pdf}>{h.name}{e ? `  ·  ${e.detected}/${e.expected} boards` : ''}</option>
          })}
        </select>
        {activeBoards && (
          <span className={`chip ${activeBoards.detected >= activeBoards.expected ? 'ok' : 'warn'}`} title="Boards found in this PDF of the boards the tournament expects">
            {activeBoards.detected}/{activeBoards.expected} boards
          </span>
        )}
      </div>
      <div className="summary">
        <div className="row" style={{ justifyContent: 'space-between', gap: 8 }}>
          <strong>{p.needing === 0 ? 'Everything is checked' : `${p.needing} of ${order.length} pages to review`}</strong>
          {totals && <span className="chip" title="All PDFs together">Boards {totals.found}/{totals.expected}</span>}
        </div>
        <div className="progress" style={{ margin: '4px 0' }}><div style={{ width: `${(100 * done) / Math.max(1, order.length)}%` }} /></div>
        <div className="legend" aria-label="Page status counts">
          <span><span className="dot missing" />{counts.missing} no sheet</span>
          <span><span className="dot needs" />{counts.needs} to review</span>
          <span><span className="dot ok" />{counts.ok} checked</span>
        </div>
        <div className="row compact" style={{ marginTop: 6 }}>
          <div className="seg" role="group" aria-label="What the small pictures show">
            <button aria-pressed={mode === 'sheet'} onClick={() => { setMode('sheet'); save('sso-thumbmode', 'sheet') }} title="Show each whole sheet">Sheets</button>
            <button aria-pressed={mode === 'board'} onClick={() => { setMode('board'); save('sso-thumbmode', 'board') }} title="Show only the board-number cell of each sheet. Ctrl + scroll changes the picture size.">Board no.</button>
          </div>
          <button className="btn" onClick={p.onLinks} title="Paste the chess-results link to get the expected board numbers">Pairings</button>
          <button className="btn" disabled={!p.needing} onClick={p.onNext} title="Alt+N">Next to review</button>
        </div>
        {p.boardStatus && (
          <div className={`status ${failed ? 'bad' : ''}`} role="status">
            <span className="statusline" title={p.boardStatus}>{p.boardStatus}</span>
            {failed && <button className="btn" onClick={p.onRetryBoards}>Try again</button>}
          </div>
        )}
      </div>
      <div className="scroll" ref={scroller} onScroll={e => setTop(e.currentTarget.scrollTop)}>
        <div style={{ height: total, position: 'relative' }}>
          {visible.map(r => {
            if (r.type === 'header') {
              const e = expectedFor(r.pdf)
              return (
                <div key={`h${r.pdf}`} className="grouphead" style={{ top: r.top, height: HEADER_ROW }} title={r.pdf}>
                  <strong>{r.name}</strong>
                  {e && <span className={`chip ${e.detected >= e.expected ? 'ok' : 'warn'}`}>{e.detected}/{e.expected} boards</span>}
                </div>
              )
            }
            const idx = order.indexOf(r.key)
            const page = p.review.pages[r.key]
            const state = pageState(p.review, r.key, p.boards)
            const real = sheetsOnPage(p.review, r.key).filter(s => !s.empty)
            const active = idx === p.current
            const dropClass = drag?.over === r.key ? (drag.after ? ' drop-after' : ' drop-before') : ''
            return (
              <div key={r.key} className={`pagerow${dropClass}`} style={{ top: r.top, height: pageRow, left: `${(100 * r.col) / cols}%`, width: `${100 / cols}%`, right: 'auto' }} data-state={state}
                draggable onDragStart={e => { e.dataTransfer.setData('text/plain', r.key); e.dataTransfer.effectAllowed = 'move'; setDrag({ key: r.key }) }}
                onDragEnd={() => setDrag(null)}
                onDragOver={e => {
                  if (!drag || drag.key === r.key) return
                  e.preventDefault()
                  const box = e.currentTarget.getBoundingClientRect()
                  setDrag({ key: drag.key, over: r.key, after: e.clientY > box.top + box.height / 2 })
                }}
                onDrop={e => { e.preventDefault(); if (drag && drag.over) p.onDrop(drag.key, drag.over, !!drag.after); setDrag(null) }}
                onContextMenu={e => { e.preventDefault(); p.onSelect(idx); setMenu({ x: e.clientX, y: e.clientY, index: idx }) }}>
                <div className="pagelabel">
                  <span>Page {page?.page_number}</span>
                  {state === 'missing' && <span className="chip bad">no sheet found</span>}
                  {page?.coverage != null && page.coverage < 0.5 && real.length > 0 && p.review.inventory[r.key] === false && <span className="chip warn" title="The sheets fill less than half of this page; another may be missing">small</span>}
                </div>
                <div className="cells" style={{ height: cellHeight + 28 }}>
                  {real.length === 0 ? (
                    <button className={`cell${active ? ' selected' : ''}`} data-tone="missing" onClick={() => p.onSelect(idx)}
                      aria-label={`Page ${page?.page_number}: no sheet found`}>
                      <span className="thumbwrap" style={{ height: cellHeight }}><GalleryThumbnail key={imageUrl(p.run, 'page', r.key, 160)} src={imageUrl(p.run, 'page', r.key, 160)} /></span>
                      <span className="celllabel"><span className="tag">{TONE_ICON.missing}</span> no sheet</span>
                    </button>
                  ) : real.map((s, i) => {
                    const tone = sheetTone(p.review, r.key, s, p.boards)
                    const guess = p.boards?.sheets[s.id]
                    const pin = s.board_pin ?? s.board_override
                    const board = pin ?? guess?.board ?? null
                    const sure = pin != null || !!guess?.confirmed
                    return (
                      <button key={s.id} className={`cell${active && s.id === p.sheetId ? ' selected' : ''}`} data-tone={tone}
                        onClick={() => p.onSelect(idx, s.id)}
                        onContextMenu={e => { e.preventDefault(); e.stopPropagation(); p.onSelect(idx, s.id); setMenu({ x: e.clientX, y: e.clientY, index: idx, sheetId: s.id }) }}
                        aria-label={`Page ${page?.page_number}, sheet ${i + 1}: ${TONE_TEXT[tone]}${board != null ? `, board ${board}${sure ? '' : ' (expected)'}` : ''}`}>
                        <span className="thumbwrap" style={{ height: cellHeight }}>
                          <GalleryThumbnail key={`${mode}-${sheetVersion(s)}`}
                            src={mode === 'board' ? imageUrl(p.run, 'board', s.id, 320, sheetVersion(s)) : imageUrl(p.run, 'sheet', s.id, 160, sheetVersion(s))}
                            fallback={mode === 'board' ? imageUrl(p.run, 'page', r.key, 160) : undefined} board={mode === 'board'} />
                        </span>
                        <span className="celllabel">
                          <span className={`boardno${sure ? ' sure' : ''}`} title={board == null ? 'No board number expected here yet' : sure ? 'Board number you confirmed' : 'Board number the app expects here. Compare it with the number written on the sheet.'}>
                            {board != null ? `${sure ? '' : '≈ '}Board ${board}` : 'Board ?'}
                          </span>
                          <ReadingChip entry={guess} />
                          <span className={`tag tone-${tone}`} title={TONE_TEXT[tone]}>{TONE_ICON[tone]}</span>
                        </span>
                      </button>
                    )
                  })}
                </div>
              </div>
            )
          })}
        </div>
      </div>
      {menu && (
        <ul className="ctxmenu" role="menu" style={{ left: Math.min(menu.x, window.innerWidth - 250), top: Math.min(menu.y, window.innerHeight - 300) }}
          onClick={e => e.stopPropagation()}>
          {([
            ['edit', 'Edit this sheet (edges, rotate)…', !!menu.sheetId],
            ['add', 'Add a missed sheet…', true],
            ['insert-before', 'Insert an empty page before', true],
            ['insert-after', 'Insert an empty page after', true],
            ['up', 'Move page earlier', true],
            ['down', 'Move page later', true],
            ['remove', 'Remove this page', true],
          ] as [GalleryAction, string, boolean][]).map(([action, label, enabled]) => (
            <li key={action} role="none">
              <button role="menuitem" className={action === 'remove' ? 'danger' : ''} disabled={!enabled}
                onClick={() => { const m = menu; setMenu(null); p.onAction(action, m.index, m.sheetId) }}>{label}</button>
            </li>
          ))}
        </ul>
      )}
    </nav>
  )
}
