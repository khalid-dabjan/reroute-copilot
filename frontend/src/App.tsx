import { useEffect, useState } from 'react'
import { fetchHealth, type HealthResult } from './api'

type View = { kind: 'loading' } | HealthResult

const STYLES: Record<View['kind'], { label: string; badge: string }> = {
  loading: { label: 'Checking', badge: 'bg-slate-100 text-slate-800 ring-slate-300' },
  ok: { label: 'Healthy', badge: 'bg-emerald-50 text-emerald-900 ring-emerald-600' },
  degraded: { label: 'Degraded', badge: 'bg-amber-50 text-amber-900 ring-amber-600' },
  unreachable: { label: 'Unreachable', badge: 'bg-red-50 text-red-900 ring-red-600' },
}

function detail(view: View): string {
  switch (view.kind) {
    case 'loading':
      return 'Contacting the backend.'
    case 'ok':
      return 'The API is up and the database answered.'
    case 'degraded':
      return 'The API is up, but the database did not answer.'
    case 'unreachable':
      return view.message
  }
}

export default function App() {
  const [view, setView] = useState<View>({ kind: 'loading' })

  useEffect(() => {
    const controller = new AbortController()
    fetchHealth(controller.signal).then((result) => {
      if (!controller.signal.aborted) setView(result)
    })
    return () => controller.abort()
  }, [])

  async function checkAgain() {
    setView({ kind: 'loading' })
    setView(await fetchHealth())
  }

  const style = STYLES[view.kind]

  return (
    <main className="mx-auto flex min-h-screen max-w-xl flex-col justify-center gap-6 p-6 text-slate-900">
      <header>
        <h1 className="text-2xl font-semibold">Reroute Copilot</h1>
        <p className="text-sm text-slate-600">
          Falcrest Air is a fictional airline. All data in this demo is invented.
        </p>
      </header>

      <section aria-labelledby="health-heading" className="rounded-lg border border-slate-200 p-5">
        <h2 id="health-heading" className="text-sm font-medium text-slate-600">
          System status
        </h2>
        <div role="status" aria-live="polite" className="mt-3 flex flex-col gap-2">
          <span
            className={`inline-flex w-fit items-center rounded-md px-2.5 py-1 text-base font-semibold ring-1 ring-inset ${style.badge}`}
          >
            {style.label}
          </span>
          <p>{detail(view)}</p>
          {view.kind !== 'loading' && view.kind !== 'unreachable' && (
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 text-sm">
              <dt className="text-slate-600">API</dt>
              <dd>{view.body.status}</dd>
              <dt className="text-slate-600">Database</dt>
              <dd>{view.body.database}</dd>
            </dl>
          )}
        </div>
        <button
          type="button"
          onClick={() => void checkAgain()}
          disabled={view.kind === 'loading'}
          className="mt-4 rounded-md bg-slate-900 px-3 py-2 text-sm font-medium text-white hover:bg-slate-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-slate-900 disabled:opacity-50"
        >
          Check again
        </button>
      </section>
    </main>
  )
}
