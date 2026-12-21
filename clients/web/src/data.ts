// Loads shared by several screens.
import type { Transaction, Wallet } from '@client/types.ts'
import { findPinned } from '@client/pinned.ts'
import { api, extra, type NetworkInfo, type TokenInfo, type WalletBalances } from './api.ts'

export interface Source { wallet: Wallet; network: NetworkInfo; address: string }

export async function loadContext () {
  const [networks, tokens, wallets] = await Promise.all([extra.networks(), extra.tokens(), api.wallets()])
  // A token is usable only if the backend has it enabled AND the app pins the same contract.
  const usable = tokens.filter(t => t.enabled && findPinned(t.network, t.contract_address))
  const sources: Source[] = []
  for (const w of wallets) {
    if (w.status !== 'active') continue
    for (const a of w.addresses) {
      const n = networks.find(x => x.key === a.network)
      if (n && a.verification_status === 'verified') sources.push({ wallet: w, network: n, address: a.address })
    }
  }
  return { networks, tokens: usable, wallets, sources }
}

export async function loadBalances (wallets: Wallet[]): Promise<WalletBalances[]> {
  const withVerified = wallets.filter(w => w.addresses.some(a => a.verification_status === 'verified'))
  return Promise.all(withVerified.map(w => extra.walletBalances(w.id)))
}

export async function loadHistory (max = 500): Promise<Transaction[]> {
  const out: Transaction[] = []
  for await (const t of api.allHistory({ limit: 100 })) { out.push(t); if (out.length >= max) break }
  return out
}

export type { TokenInfo }
