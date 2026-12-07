// HTTP client for the TrdoMode backend (/api/v1). Holds the JWT pair, refreshes the
// short-lived access token transparently, and signals a global sign-out when the
// session can no longer be renewed.

const BASE = ((import.meta.env.VITE_API_URL as string | undefined) ?? '/api/v1').replace(/\/$/, '')
const REFRESH_KEY = 'trdomode-refresh'
export const SIGNED_OUT_EVENT = 'trdomode:signed-out'

let accessToken: string | null = null
type RefreshResult = 'ok' | 'invalid' | 'unavailable'
let refreshing: Promise<RefreshResult> | null = null

export class ApiError extends Error {
  status: number
  code?: string
  data: unknown
  constructor(status: number, message: string, data?: unknown, code?: string) {
    super(message)
    this.status = status
    this.data = data
    this.code = code
  }
}

function readRefresh(): string | null {
  try {
    return localStorage.getItem(REFRESH_KEY)
  } catch {
    return null
  }
}

function writeRefresh(token: string | null) {
  try {
    if (token) localStorage.setItem(REFRESH_KEY, token)
    else localStorage.removeItem(REFRESH_KEY)
  } catch {
    /* storage blocked: session lasts for this tab only */
  }
}

export const session = {
  has: () => !!(accessToken || readRefresh()),
  set(access: string, refresh?: string) {
    accessToken = access
    if (refresh) writeRefresh(refresh)
  },
  refreshToken: readRefresh,
  clear() {
    accessToken = null
    writeRefresh(null)
  },
}

/** 'invalid' = the refresh token was rejected (sign out); 'unavailable' = network/rate-limit/server error (keep the session). */
async function refreshAccess(): Promise<RefreshResult> {
  const refresh = readRefresh()
  if (!refresh) return 'invalid'
  if (!refreshing) {
    refreshing = (async (): Promise<RefreshResult> => {
      try {
        const r = await fetch(`${BASE}/auth/refresh`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ refresh }) })
        if (r.status === 401 || r.status === 400) return 'invalid'
        if (!r.ok) return 'unavailable'
        const body = (await r.json()) as { access: string; refresh?: string }
        session.set(body.access, body.refresh)
        return 'ok'
      } catch {
        return 'unavailable'
      } finally {
        setTimeout(() => (refreshing = null), 0)
      }
    })()
  }
  return refreshing
}

function signOutLocally() {
  session.clear()
  window.dispatchEvent(new Event(SIGNED_OUT_EVENT))
}

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
  body?: unknown
  /** Send the bearer token (default true) */
  auth?: boolean
  signal?: AbortSignal
}

export async function api<T = unknown>(path: string, opts: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, auth = true, signal } = opts
  const send = async () => {
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (body !== undefined) headers['Content-Type'] = 'application/json'
    if (auth && accessToken) headers.Authorization = `Bearer ${accessToken}`
    return fetch(`${BASE}${path}`, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), signal })
  }

  if (auth && !accessToken && readRefresh()) {
    const r = await refreshAccess()
    if (r === 'unavailable') throw new ApiError(503, 'Could not renew your session right now. Please try again in a moment.')
  }
  let res: Response
  try {
    res = await send()
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e
    throw new ApiError(0, 'Cannot reach the TrdoMode server. Check your connection and try again.')
  }
  if (res.status === 401 && auth) {
    const r = await refreshAccess()
    if (r === 'unavailable') throw new ApiError(503, 'Could not renew your session right now. Please try again in a moment.')
    if (r === 'ok') res = await send()
    if (res.status === 401) {
      signOutLocally()
      throw new ApiError(401, 'Your session has expired. Please sign in again.')
    }
  }
  if (res.status === 204) return undefined as T
  const text = await res.text()
  let data: unknown = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = text
  }
  if (!res.ok) {
    const d = data as { error?: string; code?: string } | null
    const msg = d?.error ?? (res.status === 429 ? 'Too many requests — please wait a moment.' : `Request failed (HTTP ${res.status}).`)
    throw new ApiError(res.status, msg, data, d?.code)
  }
  return data as T
}

/** Download a file from an authenticated endpoint (export buttons) and save it under `filename`. */
export async function apiDownload(path: string, filename: string): Promise<void> {
  if (!accessToken && readRefresh()) await refreshAccess()
  const get = () => fetch(`${BASE}${path}`, { headers: accessToken ? { Authorization: `Bearer ${accessToken}` } : {} })
  let res = await get()
  if (res.status === 401 && (await refreshAccess()) === 'ok') res = await get()
  if (!res.ok) {
    const d = (await res.json().catch(() => null)) as { error?: string } | null
    throw new ApiError(res.status, d?.error ?? `Download failed (HTTP ${res.status}).`)
  }
  const url = URL.createObjectURL(await res.blob())
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

/**
 * Read a Server-Sent Events stream with the bearer token in a header (EventSource can't send
 * headers). Calls onData for each `data:` event; resolves when the server ends the stream.
 */
export async function openStream(path: string, onData: (data: unknown) => void, signal: AbortSignal): Promise<void> {
  if (!accessToken && readRefresh()) await refreshAccess()
  const go = () => fetch(`${BASE}${path}`, { headers: { Accept: '*/*', ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}) }, signal })
  let res = await go()
  if (res.status === 401 && (await refreshAccess()) === 'ok') res = await go()
  if (!res.ok || !res.body) throw new ApiError(res.status, `Live stream unavailable (HTTP ${res.status})`)
  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) return
    buf += dec.decode(value, { stream: true })
    let cut: number
    while ((cut = buf.indexOf('\n\n')) >= 0) {
      const event = buf.slice(0, cut)
      buf = buf.slice(cut + 2)
      const data = event.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trim()).join('\n')
      if (data) {
        try {
          onData(JSON.parse(data))
        } catch {
          /* ignore malformed event */
        }
      }
    }
  }
}

/** Short random id for idempotency keys. */
export function clientId(prefix = 'c') {
  const rnd = typeof crypto !== 'undefined' && 'randomUUID' in crypto ? crypto.randomUUID().replace(/-/g, '') : Math.random().toString(36).slice(2) + Date.now().toString(36)
  return `${prefix}_${rnd.slice(0, 24)}`
}

/** POST a multipart form (file upload) to an authenticated endpoint and read its JSON reply. */
export async function apiUpload<T = unknown>(path: string, form: FormData): Promise<T> {
  if (!accessToken && readRefresh()) await refreshAccess()
  const send = () => fetch(`${BASE}${path}`, { method: 'POST', headers: { Accept: 'application/json', ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}) }, body: form })
  let res: Response
  try {
    res = await send()
  } catch {
    throw new ApiError(0, 'Cannot reach the TrdoMode server. Check your connection and try again.')
  }
  if (res.status === 401 && (await refreshAccess()) === 'ok') res = await send()
  const text = await res.text()
  let data: unknown = null
  try {
    data = text ? JSON.parse(text) : null
  } catch {
    data = text
  }
  if (!res.ok) {
    const d = data as { error?: string; code?: string } | null
    throw new ApiError(res.status, d?.error ?? `Upload failed (HTTP ${res.status}).`, data, d?.code)
  }
  return data as T
}
