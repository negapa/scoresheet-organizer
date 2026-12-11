import { useCallback, useEffect, useState } from 'react'
import { api, REQUIRED_API_LEVEL } from './api'
import { AssignExport } from './AssignExport'
import { InputScreen } from './InputScreen'
import { WizardScreen } from './WizardScreen'
import { ReviewScreen } from './ReviewScreen'
import { Toast } from './ui'

type Step = 'input' | 'review' | 'assign' | 'types'
const STEPS: { id: Step; label: string; needsRun: boolean }[] = [
  { id: 'input', label: 'Import PDFs', needsRun: false },
  { id: 'review', label: 'Review sheets', needsRun: true },
  { id: 'assign', label: 'Match & export', needsRun: true },
]
const PAGE_COPY: Record<Step, { title: string; description: string }> = {
  input: { title: 'Every scoresheet. In order.', description: 'Turn tournament scans into organized game files. Import your PDFs, review the sheets, and match them to your players.' },
  review: { title: 'Review sheets', description: 'Check the scans, confirm board numbers, and resolve anything that needs attention.' },
  assign: { title: 'Match players. Export with confidence.', description: 'Confirm board order, connect tournament pairings, and save your organized game files.' },
  types: { title: 'Your scoresheet library.', description: 'Manage the forms your tournaments use. Add a custom sheet type once and use it whenever you import scans.' },
}
const readStep = (): Step => {
  const hash = location.hash.slice(1)
  return ['input', 'review', 'assign', 'types'].includes(hash) ? hash as Step : 'input'
}

export function App() {
  const [step, setStep] = useState<Step>(readStep)
  const [run, setRun] = useState<string | null>(() => sessionStorage.getItem('sso-run'))
  const [error, setError] = useState('')
  const [outdated, setOutdated] = useState(false)
  const [theme, setTheme] = useState<'light' | 'dark'>(() => {
    try { const saved = localStorage.getItem('sso-theme'); if (saved === 'light' || saved === 'dark') return saved } catch { /* private window */ }
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
  })
  useEffect(() => {
    document.documentElement.dataset.theme = theme
    try { localStorage.setItem('sso-theme', theme) } catch { /* private window */ }
  }, [theme])

  useEffect(() => { location.hash = step }, [step])
  useEffect(() => {
    const sync = () => { if (location.hash !== '#main') setStep(readStep()) }
    window.addEventListener('hashchange', sync)
    return () => window.removeEventListener('hashchange', sync)
  }, [])
  useEffect(() => { api.health().then(h => setOutdated((h.api_level ?? 0) < REQUIRED_API_LEVEL)).catch(() => undefined) }, [])
  const openRun = useCallback((id: string) => { sessionStorage.setItem('sso-run', id); setRun(id); setStep('review') }, [])
  const report = useCallback((m: string) => setError(m), [])
  const dismissError = useCallback(() => setError(''), [])

  const current = run || step === 'input' || step === 'types' ? step : 'input'
  return (
    <div className={`app app-${current}`}>
      <a className="skip" href="#main">Skip to the content</a>
      <header className="topbar">
        <div className="brand"><span className="brand-mark" aria-hidden="true">♞</span><span>Scoresheet Organizer<small>TOURNAMENT WORKSPACE</small></span></div>
        <nav className="steps" aria-label="Tournament workflow">
          {STEPS.map((s, i) => (
            <button key={s.id} className="step" aria-current={current === s.id ? 'step' : undefined}
              title={s.needsRun && !run ? 'Import PDFs or open a previous session to continue' : s.label}
              disabled={s.needsRun && !run} onClick={() => setStep(s.id)}><span className="step-number" aria-hidden="true">{i + 1}</span>{s.label}</button>
          ))}
        </nav>
        <button className="step library-link" aria-current={current === 'types' ? 'page' : undefined} onClick={() => setStep('types')}>Sheet types</button>
        <button className="theme-toggle" aria-label={`Switch to ${theme === 'light' ? 'dark' : 'light'} theme`} title={`Switch to ${theme === 'light' ? 'dark' : 'light'} theme`} onClick={() => setTheme(t => t === 'light' ? 'dark' : 'light')}><span aria-hidden="true">{theme === 'light' ? '☾' : '☀'}</span></button>
        {run && <span className="chip run-chip" title={`Current session: ${run}`}>{run}</span>}
      </header>
      {outdated && (
        <div className="banner" role="alert" style={{ margin: 0, borderRadius: 0 }}>
          The app is still running an older version, so some buttons will not work. Close the black window the app runs in
          (or press Ctrl+C in it), then start it again with run.bat and reload this page.
        </div>
      )}
      <main id="main" tabIndex={-1} className={`main${current === 'review' ? ' main-review' : ''}`}>
        {current !== 'review' && <div className="page-hero"><div className="page-hero-inner"><span className="eyebrow">ARBITER TOOLS / {current === 'types' ? 'SHEET TYPES' : current === 'assign' ? 'MATCH & EXPORT' : 'SCORESHEET ORGANIZER'}</span><h1>{PAGE_COPY[current].title}</h1><p>{PAGE_COPY[current].description}</p><div className="hero-note"><span aria-hidden="true">✓</span> Your original PDFs stay unchanged.</div></div><span className="hero-knight" aria-hidden="true">♞</span></div>}
        <div className={current === 'review' ? 'workspace-content' : `page-content ${current}-content`}>
        <div hidden={current !== 'input'}><InputScreen active={current === 'input'} report={report} onRun={openRun} onAddType={() => setStep('types')} /></div>
        {current === 'types' && <WizardScreen report={report} onUse={() => setStep('input')} />}
        {current === 'review' && run && <ReviewScreen run={run} report={report} onNext={() => setStep('assign')} />}
        {current === 'assign' && run && <AssignExport run={run} report={report} />}
        </div>
        {current !== 'review' && <footer className="page-footer">Scoresheet Organizer <span>Built for the arbiter’s workflow.</span></footer>}
      </main>
      {error && <Toast message={error} onClose={dismissError} />}
    </div>
  )
}
