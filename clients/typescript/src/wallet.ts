// A self-custody wallet created on the device with Tether's WDK.
//
// Keys and the seed phrase live ONLY on the device. Nothing in this file talks to the backend:
// the backend only ever receives public addresses, ownership signatures and transaction hashes.
import WalletManagerEvm from '@tetherto/wdk-wallet-evm'
import WalletManagerTron from '@tetherto/wdk-wallet-tron'
import type { Checked } from './checks.ts'

export interface Rpc {
  evm?: Record<string, string> // network key -> RPC URL, e.g. { 'ethereum-sepolia': 'https://...' }
  tron?: Record<string, string> // e.g. { 'tron-nile': 'https://nile.trongrid.io' }
}

// Refuse to sign if the network fee would exceed this (base units). Tune per release.
const MAX_FEE: Record<string, bigint> = {
  ethereum: 20_000_000_000_000_000n, // 0.02 ETH
  'ethereum-sepolia': 20_000_000_000_000_000n,
  tron: 40_000_000n, // 40 TRX
  'tron-nile': 40_000_000n,
}

export class LocalWallet {
  private readonly seed: string
  private readonly rpc: Rpc
  private readonly managers = new Map<string, WalletManagerEvm | WalletManagerTron>()

  /** A new random BIP-39 phrase. Show it once, have the user write it down and confirm it. */
  static createSeedPhrase (words: 12 | 24 = 12): string {
    return WalletManagerEvm.getRandomSeedPhrase(words)
  }

  static isValidSeedPhrase (phrase: string): boolean {
    return WalletManagerEvm.isValidSeedPhrase(phrase.trim().toLowerCase().split(/\s+/).join(' '))
  }

  /** Same phrase -> same addresses on every chain (m/44'/60'/0'/0/0 and m/44'/195'/0'/0/0). */
  static restore (phrase: string, rpc: Rpc = {}): LocalWallet {
    const normalised = phrase.trim().toLowerCase().split(/\s+/).join(' ')
    if (!LocalWallet.isValidSeedPhrase(normalised)) throw new Error('Invalid recovery phrase')
    return new LocalWallet(normalised, rpc)
  }

  private constructor (seed: string, rpc: Rpc) { this.seed = seed; this.rpc = rpc }

  private manager (family: 'evm' | 'tron', network?: string) {
    const provider = network ? this.rpc[family]?.[network] : undefined
    const key = `${family}:${network ?? ''}`
    let m = this.managers.get(key)
    if (!m) {
      const cfg = { provider, transferMaxFee: network ? MAX_FEE[network] : undefined }
      m = family === 'evm' ? new WalletManagerEvm(this.seed, cfg) : new WalletManagerTron(this.seed, cfg)
      this.managers.set(key, m)
    }
    return m
  }

  private account (family: 'evm' | 'tron', network?: string) {
    return this.manager(family, network).getAccount(0)
  }

  async address (family: 'evm' | 'tron'): Promise<string> {
    return (await this.account(family)).getAddress()
  }

  /**
   * Sign a backend ownership challenge. EVM: EIP-191 personal_sign; TRON: TIP-191 signMessageV2.
   * Pass the challenge's `message` exactly as received.
   */
  async signChallenge (family: 'evm' | 'tron', message: string): Promise<string> {
    return (await this.account(family)).sign(message)
  }

  /**
   * Build, sign and broadcast the transfer ON THE DEVICE from values that passed checkPrepared.
   * The backend's unsigned transaction is used for review only; the wallet builds its own, so a
   * tampered server response cannot change what gets signed. Returns the transaction hash.
   */
  async send (network: string, checked: Checked): Promise<string> {
    const { token, to, amountRaw } = checked
    const account = await this.account(token.family, network)
    const result = await account.transfer({ token: token.contract, recipient: to, amount: amountRaw })
    return result.hash
  }

  /** Wipe key material from memory (call when the app backgrounds or the user locks it). */
  dispose (): void {
    for (const m of this.managers.values()) m.dispose()
    this.managers.clear()
  }
}
