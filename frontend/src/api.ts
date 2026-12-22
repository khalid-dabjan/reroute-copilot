export type HealthStatus = {
  status: 'ok' | 'degraded'
  database: 'ok' | 'unavailable'
}

export type HealthResult =
  | { kind: 'ok'; body: HealthStatus }
  | { kind: 'degraded'; body: HealthStatus }
  | { kind: 'unreachable'; message: string }

function isHealthStatus(value: unknown): value is HealthStatus {
  if (typeof value !== 'object' || value === null) return false
  const v = value as Record<string, unknown>
  return (
    (v.status === 'ok' || v.status === 'degraded') &&
    (v.database === 'ok' || v.database === 'unavailable')
  )
}

export async function fetchHealth(signal?: AbortSignal): Promise<HealthResult> {
  let response: Response
  try {
    response = await fetch('/api/health', { signal })
  } catch {
    return { kind: 'unreachable', message: 'The backend did not respond.' }
  }
  let body: unknown
  try {
    body = await response.json()
  } catch {
    return { kind: 'unreachable', message: `The backend replied with HTTP ${response.status}.` }
  }
  if (!isHealthStatus(body)) {
    return { kind: 'unreachable', message: 'The backend replied in an unexpected format.' }
  }
  return body.status === 'ok' ? { kind: 'ok', body } : { kind: 'degraded', body }
}
