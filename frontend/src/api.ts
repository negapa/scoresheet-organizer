export type Sheet = {
  id: string; page: string; empty: boolean; continuation: boolean; single: boolean; reviewed: boolean
  position: number; board_pin?: number; board_override?: number; review_reasons?: string[]
  corners?: number[][]; automatic_rule?: string; automatic_confidence?: number; automatic_reasons?: string[]
  packet_parent?: string; edited: boolean; board_bbox?: number[]
  continuation_review?: string
  first_move?: { value?: number | null; status?: string; components?: unknown[] }
  pdf_board_check?: { board: number; direction: 'ascending' | 'descending' | 'auto' }
}
export type EventItem = { tnr: number; section: string; category: string | null; link: string }
export type Page = { source_pdf: string; page_number: number; category: string; round: number; empty_page?: boolean; coverage?: number }
export type Review = {
  order: string[]; pages: Record<string, Page>; sheets: Record<string, Sheet>
  inventory: Record<string, boolean>; blockers: unknown[]
}
export type Job = {
  id: string; kind: string; status: 'running' | 'finished' | 'failed' | 'cancelled'
  done: number; total: number; result: Record<string, unknown>; error: string
}
export type Pdf = {
  path: string; pages: number; category: string; round: number | null; parse_issue: string
  form_format: string; format_manual: boolean; format_reason: string; preset_id?: string
}
export type BoardGuess = {
  available: boolean
  scopes: { category: string; round: number; pdf: string; source: string; expected: number; detected: number; grouping: string }[]
  sheets: Record<string, BoardEntry>
}
/** The board number read from the sheet's cell. `sure` means the reader trusts every digit (see src/board_readings.py). */
export type BoardReading = { text: string; value: number | null; confidence: number; sure: boolean }
export type BoardCheck = 'confirmed' | 'no_expected' | 'agrees' | 'differs' | 'unsure' | 'unread'
export type BoardEntry = { board: number | null; confirmed: boolean; status?: string | null; reading?: BoardReading; check?: BoardCheck }
export type PresetInfo = { id: string; name: string; engine: string; builtin: boolean; total_moves: number; legacy_format: string; revision: number; board_location: string }
export type WizardSpec = {
  id: string; name: string; table: number[][]; paper: number[][]; rows: number; blocks: number; header_separators: number
  start_fraction: number; template_box: number[] | null; board_box: number[] | null; board_location: 'header_region' | 'table_cell'
}
export type TestSheet = { rotation: number; signal: string | null; header_verified: boolean; status: string; filled: number; total_moves: number; looks_full: boolean; sheet_image: string; board_image: string }
export type TestPage = { page: number; sheets: TestSheet[]; error?: string; rejected: number }
export type TestResult = { pages: TestPage[]; summary: { pages: number; sheets_found: number; verified: number; pages_without_sheets: number } }

export type Job2<T> = Job & { result: T }

const token = (() => {
  try {
    const fromUrl = new URLSearchParams(location.search).get('token')
    if (fromUrl) sessionStorage.setItem('sso-token', fromUrl)
    return sessionStorage.getItem('sso-token') || ''
  } catch { return '' }
})()

/** The server this page needs. A server that is older (still running from before an update) is reported to the user. */
export const REQUIRED_API_LEVEL = 8

export class ApiError extends Error {}

/** A short, human sentence for any failed response (the server explains itself; this is the fallback). */
async function explain(response: Response): Promise<string> {
  try {
    const body = await response.json()
    const d = body.detail
    if (typeof d === 'string') return d
    if (Array.isArray(d)) {   // validation errors from the server: say which field is wrong
      return 'Something is missing or wrong in what was sent: ' + d.map((e: { loc?: unknown[]; msg?: string }) => `${(e.loc ?? []).slice(1).join('.')} ${e.msg ?? ''}`.trim()).join('; ')
    }
  } catch { /* not JSON */ }
  if (response.status === 404) return 'That item no longer exists. Reload the page and try again.'
  if (response.status === 401) return 'The access token is missing or wrong.'
  return `The app had a problem (${response.status} ${response.statusText}). Look at the black window the app runs in for details.`
}

async function call<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  if (token) headers.set('Authorization', `Bearer ${token}`)
  if (init.body && !(init.body instanceof FormData)) headers.set('Content-Type', 'application/json')
  let response: Response
  try { response = await fetch(path, { ...init, headers }) }
  catch { throw new ApiError('Cannot reach the app. Is the black window it runs in still open?') }
  if (!response.ok) throw new ApiError(await explain(response))
  return response.json() as Promise<T>
}

const post = <T,>(path: string, body?: unknown) => call<T>(path, { method: 'POST', body: body === undefined ? undefined : JSON.stringify(body) })

export const api = {
  health: () => call<{ ok: boolean; api_level?: number; runs_dir: string; default_output: string }>('/api/health'),
  discover: (url: string) => post<Job>('/api/links/discover', { url }),
  fetchPairings: (run: string, links: Record<string, string>) => post<Job>(`/api/runs/${run}/pairings/fetch`, { links }),
  boards: (run: string) => call<BoardGuess>(`/api/runs/${run}/boards`),
  redetectPage: (run: string, key: string) => post<Review & { added: number }>(`/api/runs/${run}/redetect_page`, { key }),
  redetectRun: (run: string) => post<Job>(`/api/runs/${run}/redetect`),
  rotate: (run: string, id: string, turns: number) => post<Review>(`/api/runs/${run}/rotate`, { id, turns }),
  pageInfo: (run: string, key: string) => call<{ width: number; height: number; default_board_bbox: number[]; sheets_per_page: number; arrangement: 'single' | 'side_by_side' | 'stacked' }>(`/api/runs/${run}/page_info?key=${encodeURIComponent(key)}`),
  addSheet: (run: string, key: string, corners: number[][], board_rect: number[] | null = null) => post<Review>(`/api/runs/${run}/add_sheet`, { key, corners, board_rect }),
  editCrop: (run: string, id: string, corners: number[][], board_rect: number[] | null = null) => post<Review>(`/api/runs/${run}/edit_crop`, { id, corners, board_rect }),
  reorder: (run: string, category: string, round: number, keys: string[]) => post<Review>(`/api/runs/${run}/reorder`, { category, round, keys }),
  deletePages: (run: string, keys: string[]) => post<Review>(`/api/runs/${run}/delete_pages`, { keys }),
  insertEmpty: (run: string, key: string, before: boolean, board: number | null, whole_board: boolean) => post<Review>(`/api/runs/${run}/insert_empty`, { key, before, board, whole_board }),
  presets: () => call<{ presets: PresetInfo[]; problems: Record<string, string> }>('/api/presets'),
  deletePreset: (id: string) => call<{ deleted: string }>(`/api/presets/${id}`, { method: 'DELETE' }),
  importPreset: (file: File) => { const f = new FormData(); f.append('file', file); return call<PresetInfo>('/api/presets/import', { method: 'POST', body: f }) },
  wizardSample: (pdf: string, page: number) => post<{ id: string; width: number; height: number; pages: number }>('/api/wizard/sample', { pdf, page }),
  wizardTables: (sid: string, turns: number) => post<{ quads: number[][][] }>(`/api/wizard/${sid}/tables`, { turns }),
  wizardAnalyze: (sid: string, turns: number, table: number[][]) => post<{ rows: number | null; blocks: number | null; header_separators: number | null; start_fraction: number | null; confidence: number }>(`/api/wizard/${sid}/analyze`, { turns, table }),
  wizardDraft: (sid: string, turns: number, spec: WizardSpec) => post<{ orientation_scores: number[] | null; template: string | null; preset: { grid: { total_moves: number } } }>(`/api/wizard/${sid}/draft`, { turns, spec }),
  wizardFindBoard: (sid: string, turns: number, spec: WizardSpec, pdf: string, page: number) => post<BoardFound>(`/api/wizard/${sid}/find-board`, { turns, spec, pdf, page }),
  wizardTest: (sid: string, turns: number, spec: WizardSpec, pdf: string, pages: number[]) => post<TestResult>(`/api/wizard/${sid}/test`, { turns, spec, pdf, pages }),
  wizardSave: (sid: string, turns: number, spec: WizardSpec) => post<{ id: string; name: string; total_moves: number }>(`/api/wizard/${sid}/save`, { turns, spec }),
  match: (path: string) => post<{ status: 'auto' | 'choose' | 'none'; preset_id: string | null; candidates: { preset_id: string; score: number }[] }>('/api/inputs/match', { path }),
  inspect: (paths: string[], folders: string[] = []) => post<{ pdfs: Pdf[]; errors: { path: string; error: string }[] }>('/api/inputs/inspect', { paths, folders }),
  pick: (kind: 'files' | 'file' | 'folder' | 'output', start: string) => post<{ paths: string[] }>('/api/dialog/pick', { kind, start }),
  detect: (pdfs: Pdf[], output: string, form_format: string, links: Record<string, string> = {}) => post<Job>('/api/jobs/detect', { pdfs, output, links, form_format }),
  job: (id: string) => call<Job>(`/api/jobs/${id}`),
  cancel: (id: string) => post<Job>(`/api/jobs/${id}/cancel`),
  runs: () => call<{ id: string; status: string; pages: number; sheets: number }[]>('/api/runs'),
  review: (run: string) => call<Review>(`/api/runs/${run}/review`),
  mark: (run: string, id: string, name: 'single' | 'continuation', enabled: boolean) => post<Review>(`/api/runs/${run}/mark`, { id, name, enabled }),
  confirm: (run: string, id: string) => post<Review>(`/api/runs/${run}/confirm`, { id }),
  confirmPage: (run: string, key: string) => post<Review>(`/api/runs/${run}/confirm_page`, { key }),
  board: (run: string, id: string, board: number) => post<Review>(`/api/runs/${run}/board`, { id, board, preserve_later: false }),
  pdfBoard: (run: string, id: string, board: number, direction: string) => post<Review>(`/api/runs/${run}/pdf_board`, { id, board, direction }),
  undo: (run: string) => post<Review>(`/api/runs/${run}/undo`),
  redo: (run: string) => post<Review>(`/api/runs/${run}/redo`),
  save: (run: string) => post<Review>(`/api/runs/${run}/save`),
  pairings: (run: string, file: File) => { const f = new FormData(); f.append('file', file); return call<{ scopes: { category: string; round: number; boards: number }[] }>(`/api/runs/${run}/pairings`, { method: 'POST', body: f }) },
  assign: (run: string, allow_partial: boolean) => post<Record<string, any>>(`/api/runs/${run}/assign`, { allow_partial }),
  exportRun: (run: string, output: string, output_size: string, allow_partial: boolean, overrides: Record<string, { board: number; white: string; black: string }> = {}, selected?: string[]) => post<Job>(`/api/runs/${run}/export`, { output, output_size, allow_partial, overrides, selected }),
}

export const pagesInScope = (review: Review, key: string) => {
  const p = review.pages[key]
  return review.order.filter(k => review.pages[k]?.category === p?.category && review.pages[k]?.round === p?.round)
}

/** The board-number box the wizard found by itself, in pixels of the upright sample page. */
export type BoardFound = { found: false; sheets: number } | {
  found: true; sure: boolean; box: [number, number, number, number]; location: 'header_region' | 'table_cell'
  values: number[]; sheets: number; score: number
  /** box: a printed box held the numbers; written: numbers written outside any box; both: the two finders agree */
  method: 'box' | 'written' | 'both'; agree: boolean | null
}

/** What the wizard says about the box it found. */
export function boardFoundText(f: BoardFound): string {
  if (!f.found) return f.sheets < 6
    ? `Only ${f.sheets} sheet${f.sheets === 1 ? '' : 's'} found on these pages; at least 6 are needed to find the box. Draw it yourself.`
    : `No printed box held board numbers on the ${f.sheets} sheets read. Draw the box yourself.`
  const shown = f.values.slice(0, 8).join(', ') + (f.values.length > 8 ? ', …' : '')
  const where = f.method === 'written' ? 'No printed box held them: the numbers are written here, outside any box.'
    : f.method === 'both' ? 'The numbers written on the sheets point at the same box.' : ''
  if (f.agree === false) return `Not sure: this printed box read ${shown} on ${f.values.length} of ${f.sheets} sheets, but the numbers written elsewhere on the sheets point at another place. Check it, or draw the box yourself.`
  return f.sure
    ? `Found by itself: here the reader read ${shown} on ${f.values.length} of ${f.sheets} sheets. ${where} Check it on the sheet; draw another box if it is wrong.`.replace('  ', ' ')
    : `Not sure: the best place read ${shown} on ${f.values.length} of ${f.sheets} sheets, and other places came close. Check it, or draw the box yourself.`
}

export const wizardImageUrl = (sid: string, turns: number, stamp: number) =>
  `/api/wizard/${sid}/image?turns=${turns}&w=1400&_=${stamp}${token ? `&token=${encodeURIComponent(token)}` : ''}`

/** `version` changes the address when the picture changes (after a rotation or new edges), because images are cached for good. */
export const imageUrl = (run: string, kind: 'page' | 'sheet' | 'board', key: string, w: number, version = '') =>
  `/api/runs/${run}/image?kind=${kind}&key=${encodeURIComponent(key)}&w=${w}${kind === 'board' ? '&render=4' : ''}${version ? `&v=${encodeURIComponent(version)}` : ''}${token ? `&token=${encodeURIComponent(token)}` : ''}`

export const sheetVersion = (s: { corners?: number[][]; edited?: boolean; board_bbox?: number[] } | undefined) => (s ? JSON.stringify([s.corners, s.edited, s.board_bbox]) : '')

/** Sheets of one page in reading order. */
export const sheetsOnPage = (review: Review, key: string) =>
  Object.values(review.sheets).filter(s => s.page === key).sort((a, b) => a.position - b.position)

/** The reading of a sheet's board cell is not sure, or is not the board the app expects, and the person has not confirmed the board yet. */
export const boardNeedsUser = (boards: BoardGuess | null | undefined, s: Sheet) => {
  const check = boards?.sheets[s.id]?.check
  return !s.empty && (check === 'differs' || check === 'unsure' || check === 'unread')
}

/** A page needs the user when any of its real sheets is unreviewed or its inventory is unconfirmed, or a board number must be checked. */
export const pageNeedsUser = (review: Review, key: string, boards?: BoardGuess | null) =>
  sheetsOnPage(review, key).some(s => ((!s.reviewed || !!s.continuation_review) && !s.empty) || boardNeedsUser(boards, s)) || review.inventory[key] === false

/** In words: what the reader read in the board cell, and how sure it is. */
export const readingText = (r: BoardReading | undefined) =>
  !r ? '' : r.value == null ? (r.text ? 'no clear number' : 'nothing written found') : `reads ${r.value}${r.sure ? '' : '?'} · ${Math.round(r.confidence * 100)}% sure`

/** What a page needs, in the order a person cares about: no sheet found (act), needs a decision, all checked. */
export type PageState = 'missing' | 'needs' | 'ok'
export const pageState = (review: Review, key: string, boards?: BoardGuess | null): PageState => {
  const real = sheetsOnPage(review, key).filter(s => !s.empty)
  if (!real.length && !review.pages[key]?.empty_page) return 'missing'
  return pageNeedsUser(review, key, boards) ? 'needs' : 'ok'
}

export const pageLabel = (p: Page) => `${p.category} R${p.round} · page ${p.page_number}`
