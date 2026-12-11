import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { api, type Job } from './api'

export function FolderField({ label, value, onChange, report, disabled = false }: {
  label: string; value: string; onChange: (path: string) => void; report: (message: string) => void; disabled?: boolean
}) {
  const { busy, run } = useAction(report)
  const id = useId()
  return <div className="folder-field">
    <label className="field" htmlFor={id}>{label}</label><div className="folder-input">
      <input id={id} value={value} disabled={disabled || busy} onChange={e => onChange(e.target.value)} placeholder="Choose a folder or paste its path" />
      <button type="button" className="btn" disabled={disabled || busy} onClick={() => run(async () => {
        const result = await api.pick('output', value.trim())
        if (result.paths[0]) onChange(result.paths[0])
      })}>{busy ? 'Opening…' : 'Browse…'}</button>
    </div>
    {busy && <p className="hint" role="status">Choose a folder in the window. Check your taskbar if it is behind the browser.</p>}
  </div>
}

export function Progress({ done, total }: { done: number; total: number }) {
  const pct = total ? Math.min(100, Math.round((100 * done) / total)) : 0
  return (
    <div className="progress" role="progressbar" aria-label="Task progress" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
      <div style={{ width: `${pct}%` }} />
    </div>
  )
}

/** Polls a background job until it ends. */
export function useJob(jobId: string | null) {
  const [job, setJob] = useState<Job | null>(null)
  useEffect(() => {
    if (!jobId) { setJob(null); return }
    let stop = false
    const tick = async () => {
      try {
        const j = await api.job(jobId)
        if (stop) return
        setJob(j)
        if (j.status === 'running') timer = window.setTimeout(tick, 400)
      } catch { if (!stop) timer = window.setTimeout(tick, 1500) }
    }
    let timer = window.setTimeout(tick, 0)
    return () => { stop = true; window.clearTimeout(timer) }
  }, [jobId])
  return job
}

export function Toast({ message, onClose }: { message: string; onClose: () => void }) {
  return <div className="banner toast" role="alert"><span>{message}</span><button className="toast-close" aria-label="Dismiss message" onClick={onClose}>×</button></div>
}

/** Native modal keeps keyboard focus inside and restores it to the opener. */
export function Dialog({ label, onClose, children }: { label: string; onClose: () => void; children: ReactNode }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const el = dialog.current
    el?.showModal()
    return () => el?.close()
  }, [])
  return <dialog ref={dialog} className="modal native-dialog" aria-label={label}
    onCancel={e => { e.preventDefault(); onClose() }}
    onClick={e => { if (e.target === e.currentTarget) { const r = e.currentTarget.getBoundingClientRect(); if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) onClose() } }}>
    {children}
  </dialog>
}

/** Run an async action, reporting failure to the toast and ignoring stale re-entry. */
export function useAction(report: (m: string) => void) {
  const [busy, setBusy] = useState(false)
  const lock = useRef(false)
  const run = async <T,>(fn: () => Promise<T>): Promise<T | undefined> => {
    if (lock.current) return undefined
    lock.current = true; setBusy(true)
    try { return await fn() }
    catch (e) { report(e instanceof Error ? e.message : String(e)); return undefined }
    finally { lock.current = false; setBusy(false) }
  }
  return { busy, run }
}
