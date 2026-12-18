// Thin, dependency-free API client (fetch). Works in React Native, browsers and Node 18+.
import type { Balance, Challenge, Network, Page, Prepared, TokenPair, Transaction, Wallet } from './types.ts'

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: unknown
  readonly requestId: string | null
  constructor (status: number, code: string, message: string, details: unknown, requestId: string | null) {
    super(`${code}: ${message}`)
    this.status = status; this.code = code; this.details = details; this.requestId = requestId
  }
}

/** Where tokens live. On a phone: iOS Keychain / Android Keystore, never AsyncStorage. */
export interface TokenStore {
  get (): Promise<TokenPair | null>
  set (tokens: TokenPair | null): Promise<void>
}

export class MemoryTokenStore implements TokenStore {
  private t: TokenPair | null = null
  async get () { return this.t }
  async set (t: TokenPair | null) { this.t = t }
}

export interface HistoryFilter {
  network?: string; status?: string[]; direction?: 'incoming' | 'outgoing' | 'self'
  token?: string; wallet_id?: string; since?: string; until?: string; limit?: number
}

export class UsdtApi {
  private readonly base: string
  private readonly tokens: TokenStore
  private refreshing: Promise<void> | null = null

  constructor (baseUrl: string, tokens: TokenStore = new MemoryTokenStore()) {
    this.base = baseUrl.replace(/\/+$/, '') + '/api/v1'
    this.tokens = tokens
  }

  // -- plumbing ---------------------------------------------------------------------------------

  private async raw (method: string, path: string, body?: unknown, headers: Record<string, string> = {}, auth = true): Promise<Response> {
    const h: Record<string, string> = { Accept: 'application/json', ...headers }
    if (body !== undefined) h['Content-Type'] = 'application/json'
    if (auth) {
      const t = await this.tokens.get()
      if (t) h.Authorization = `Bearer ${t.access_token}`
    }
    return fetch(this.base + path, { method, headers: h, body: body === undefined ? undefined : JSON.stringify(body) })
  }

  private async call<T> (method: string, path: string, body?: unknown, headers?: Record<string, string>, auth = true): Promise<T> {
    let res = await this.raw(method, path, body, headers, auth)
    if (res.status === 401 && auth && (await this.tokens.get())) {
      await this.refreshOnce() // access tokens are short-lived; refresh once, then retry
      res = await this.raw(method, path, body, headers, auth)
    }
    return this.parse<T>(res)
  }

  private async parse<T> (res: Response): Promise<T> {
    if (res.status === 204) return undefined as T
    const text = await res.text()
    const data = text ? JSON.parse(text) : undefined
    if (!res.ok) {
      const e = data?.error ?? { code: 'http_' + res.status, message: res.statusText }
      throw new ApiError(res.status, e.code, e.message, e.details, res.headers.get('x-request-id'))
    }
    return data as T
  }

  private refreshOnce (): Promise<void> {
    // Concurrent 401s share one refresh: the backend rotates refresh tokens and treats reuse of
    // an old one as theft (it ends the session), so two parallel refreshes would log the user out.
    this.refreshing ??= (async () => {
      try {
        const t = await this.tokens.get()
        if (!t) throw new ApiError(401, 'unauthorized', 'Not signed in', null, null)
        const res = await this.raw('POST', '/auth/refresh', { refresh_token: t.refresh_token }, {}, false)
        if (!res.ok) await this.tokens.set(null) // refresh refused: the user must sign in again
        await this.tokens.set(await this.parse<TokenPair>(res)) // throws ApiError when refused
      } finally { this.refreshing = null }
    })()
    return this.refreshing
  }

  // -- auth -------------------------------------------------------------------------------------

  register (email: string, password: string, full_name?: string) {
    return this.call<{ id: string; email: string }>('POST', '/auth/register', { email, password, full_name }, {}, false)
  }

  /** device: a stable per-install id (generated once, kept in secure storage) lets users see and revoke sessions. */
  async login (email: string, password: string, device?: { device_id: string; platform?: string; device_name?: string; app_version?: string }) {
    const t = await this.call<TokenPair>('POST', '/auth/login', { email, password, device }, {}, false)
    await this.tokens.set(t)
    return t
  }

  async logout (allDevices = false) {
    const t = await this.tokens.get()
    if (t) await this.call<void>('POST', '/auth/logout', { all_devices: allDevices }).catch(() => {})
    await this.tokens.set(null)
  }

  me () { return this.call<{ id: string; email: string; full_name: string | null; role: string }>('GET', '/users/me') }

  // -- registry and health ----------------------------------------------------------------------

  networks () { return this.call<Network[]>('GET', '/networks') }
  tokens_ () { return this.call<unknown[]>('GET', '/tokens') }
  health () { return this.call<unknown[]>('GET', '/blockchain/health') }

  // -- wallets: register public addresses, prove ownership by signature -------------------------

  connectWallet (req: { network: string; address: string; wallet_id?: string; wallet_type?: 'connected' | 'created'; label?: string; provider?: string }) {
    return this.call<Challenge>('POST', '/wallets/connect', req)
  }

  verifyOwnership (challenge_id: string, signature: string) {
    return this.call<Wallet>('POST', '/wallets/verify-ownership', { challenge_id, signature })
  }

  wallets () { return this.call<Wallet[]>('GET', '/wallets') }
  walletBalances (walletId: string) { return this.call<unknown>('GET', `/wallets/${walletId}/balances`) }
  balances (network: string, address: string) { return this.call<Balance[]>('GET', `/balances/${network}/${address}`) }

  // -- transfers --------------------------------------------------------------------------------

  /** idempotencyKey: generate once per "Send" tap and reuse it on retries (crypto.randomUUID()). */
  prepare (req: { network: string; wallet_id: string; token_contract: string; to_address: string; amount: string }, idempotencyKey?: string) {
    return this.call<Prepared>('POST', '/transactions/prepare', req, idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {})
  }

  submit (req: { network: string; wallet_id: string; transaction_hash: string; intent_id?: string }) {
    return this.call<Transaction>('POST', '/transactions/submit', req)
  }

  verify (network: string, transaction_hash: string) {
    return this.call<Transaction>('POST', '/transactions/verify', { network, transaction_hash })
  }

  transaction (id: string) { return this.call<Transaction>('GET', `/transactions/${id}`) }

  history (f: HistoryFilter = {}, cursor?: string) {
    const q = new URLSearchParams()
    for (const [k, v] of Object.entries(f)) if (v !== undefined) q.set(k, Array.isArray(v) ? v.join(',') : String(v))
    if (cursor) q.set('cursor', cursor)
    return this.call<Page<Transaction>>('GET', `/transactions?${q}`)
  }

  /** Iterate the whole history page by page (cursor paging: no duplicates while new rows arrive). */
  async * allHistory (f: HistoryFilter = {}) {
    let cursor: string | undefined
    do {
      const page = await this.history(f, cursor)
      yield * page.items
      cursor = page.next_cursor ?? undefined
    } while (cursor)
  }

  /**
   * Poll until the status can no longer change, backing off. The backend also verifies on its
   * own (listener + worker), so the app may stop polling at any time and just read history later.
   */
  async waitForFinal (id: string, opts: { timeoutMs?: number; onUpdate?: (t: Transaction) => void } = {}) {
    const deadline = Date.now() + (opts.timeoutMs ?? 15 * 60_000)
    let delay = 3000
    let last = ''
    for (;;) {
      const tx = await this.transaction(id)
      if (tx.status !== last) { last = tx.status; opts.onUpdate?.(tx) }
      if (tx.is_final || Date.now() > deadline) return tx
      await new Promise(r => setTimeout(r, delay))
      delay = Math.min(delay * 1.5, 30_000)
    }
  }

  notifications (unreadOnly = false) {
    return this.call<Page<{ id: string; type: string; payload: Record<string, unknown>; read: boolean }> & { unread: number }>(
      'GET', `/notifications?unread_only=${unreadOnly}`)
  }

  markRead (id: string) { return this.call<unknown>('POST', `/notifications/${id}/read`) }
}
