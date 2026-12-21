// The dashboard's API: the reference client, with tokens kept for the browser tab session.
import { ApiError, UsdtApi, type TokenStore } from '@client/api.ts'
import type { Network, TokenPair, TokenRef, Transaction } from '@client/types.ts'

const KEY = 'usdt.session'

class SessionTokenStore implements TokenStore {
  async get (): Promise<TokenPair | null> {
    const v = sessionStorage.getItem(KEY)
    return v ? JSON.parse(v) as TokenPair : null
  }

  async set (t: TokenPair | null) {
    if (t) sessionStorage.setItem(KEY, JSON.stringify(t))
    else sessionStorage.removeItem(KEY)
    window.dispatchEvent(new Event('usdt-session'))
  }
}

export const tokens = new SessionTokenStore()
export const api = new UsdtApi('', tokens)
export { ApiError }

export type NetworkInfo = Network & {
  address_format: string; finality_mode: string; confirmations_required: number; explorer_url: string | null
}

export interface TokenInfo {
  id: string; network: string; contract_address: string; symbol: string; name: string; decimals: number
  classification: TokenRef['classification']; issuer: string; enabled: boolean
}

export interface BalanceRow {
  network: string; token_symbol: string; token_name: string; token_contract: string
  token_classification: TokenRef['classification']; token_issuer: string; wallet_address: string
  balance_raw: string; decimals: number; balance: string; block_number: number; block_time: string
  commitment: string; provider: string; fetched_at: string; cached: boolean
}

export interface WalletBalances {
  wallet_id: string
  addresses: { network: string; address: string; verification_status: string | null; balances: BalanceRow[]; error: { code: string; message: string } | null }[]
}

export interface Health {
  network: string; status: string; head_block: number | null; final_block: number | null
  indexer?: { status: string; lag_blocks: number | null } | null
}

export interface TxDetail extends Transaction {
  block_number: number | null; block_time: string | null; finality: string; confirmations_required: number
  expected: { from: string; to: string; amount_raw: string } | null
  events?: { log_index: number; contract: string; from_address: string; to_address: string; amount: string; amount_raw: string; removed: boolean }[]
  history?: { from_status: string | null; to_status: string; reason: string | null; at: string; confirmations: number | null }[]
}

async function authed (path: string): Promise<Response> {
  await api.me() // refreshes the access token first if it has expired
  const t = await tokens.get()
  return fetch('/api/v1' + path, { headers: t ? { Authorization: `Bearer ${t.access_token}` } : {} })
}

export const extra = {
  networks: () => api.networks() as Promise<NetworkInfo[]>,
  tokens: () => api.tokens_() as Promise<TokenInfo[]>,
  health: () => api.health() as Promise<Health[]>,
  walletBalances: (id: string) => api.walletBalances(id) as Promise<WalletBalances>,
  transaction: (id: string) => api.transaction(id) as Promise<TxDetail>,
  async exportCsv (query: string) {
    const r = await authed('/transactions/export?' + query)
    if (!r.ok) throw new Error(`Export failed (${r.status})`)
    return r.blob()
  },
}

export function errorText (e: unknown): string {
  if (e instanceof ApiError) {
    const msg = e.message.replace(/^[a-z_]+: /, '')
    const first = Array.isArray(e.details) ? (e.details[0] as { loc?: string[]; msg?: string }) : null
    return first?.msg ? `${msg}: ${first.loc?.slice(-1)[0] ?? ''} ${first.msg}`.trim() : msg
  }
  if (e instanceof Error) return e.message
  return String(e)
}
