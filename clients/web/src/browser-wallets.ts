// The user's own browser wallets. Keys never leave them: we ask the wallet to sign a message
// (ownership proof) or to sign and broadcast a transfer that we build from checked values.
import { Interface, hexlify, toUtf8Bytes } from 'ethers'
import type { Checked } from '@client/checks.ts'
import type { Prepared, TronUnsigned, EvmUnsigned } from '@client/types.ts'

interface Eip1193 {
  request (args: { method: string; params?: unknown[] }): Promise<unknown>
  isMetaMask?: boolean
}

interface TronWebLike {
  defaultAddress: { base58: string | false }
  fullNode?: { host?: string }
  trx: {
    signMessageV2 (message: string): Promise<string>
    sign (tx: unknown): Promise<unknown>
    sendRawTransaction (tx: unknown): Promise<{ result?: boolean; txid?: string; code?: string; message?: string }>
  }
  transactionBuilder: {
    triggerSmartContract (contract: string, fn: string, opts: { feeLimit: number; callValue: number },
      params: { type: string; value: string }[], issuer: string): Promise<{ result?: { result?: boolean }; transaction: { txID: string } }>
  }
}

declare global {
  interface Window {
    ethereum?: Eip1193
    tronLink?: { request (args: { method: string }): Promise<unknown>; tronWeb?: TronWebLike }
    tronWeb?: TronWebLike
  }
}

export class WalletError extends Error {}

// TRON node each backend network expects TronLink to be on.
const TRON_HOSTS: Record<string, string> = {
  tron: 'api.trongrid.io',
  'tron-nile': 'nile.trongrid.io',
}

export function hasMetaMask () { return Boolean(window.ethereum) }
export function hasTronLink () { return Boolean(window.tronLink || window.tronWeb) }

function eth (): Eip1193 {
  if (!window.ethereum) throw new WalletError('No Ethereum wallet found. Install MetaMask and reload the page.')
  return window.ethereum
}

async function tron (network: string): Promise<TronWebLike> {
  if (!window.tronLink && !window.tronWeb) throw new WalletError('TronLink not found. Install TronLink and reload the page.')
  if (window.tronLink) {
    const r = await window.tronLink.request({ method: 'tron_requestAccounts' }) as { code?: number; message?: string } | undefined
    if (r && r.code !== undefined && r.code !== 200) throw new WalletError(r.message || 'TronLink refused the connection')
  }
  const tw = window.tronLink?.tronWeb ?? window.tronWeb
  if (!tw || !tw.defaultAddress.base58) throw new WalletError('Unlock TronLink and allow this site, then try again.')
  const want = TRON_HOSTS[network]
  const host = tw.fullNode?.host ?? ''
  if (want && host && !host.includes(want)) {
    throw new WalletError(`TronLink is on ${host}. Switch it to ${network === 'tron' ? 'TRON Mainnet' : 'the Nile testnet'} and try again.`)
  }
  return tw
}

async function ensureChain (chainId: number) {
  const hex = '0x' + chainId.toString(16)
  const current = await eth().request({ method: 'eth_chainId' }) as string
  if (parseInt(current, 16) === chainId) return
  try {
    await eth().request({ method: 'wallet_switchEthereumChain', params: [{ chainId: hex }] })
  } catch {
    throw new WalletError(`Switch your wallet to chain ${chainId} and try again.`)
  }
}

/** Ask the wallet for the account to register. */
export async function connectAccount (family: 'evm' | 'tron', network: string): Promise<string> {
  if (family === 'evm') {
    const accounts = await eth().request({ method: 'eth_requestAccounts' }) as string[]
    if (!accounts?.length) throw new WalletError('The wallet returned no account')
    return accounts[0]
  }
  const tw = await tron(network)
  return tw.defaultAddress.base58 as string
}

/** Sign the backend's ownership challenge, byte for byte. */
export async function signChallenge (family: 'evm' | 'tron', network: string, address: string, message: string): Promise<string> {
  if (family === 'evm') {
    return await eth().request({ method: 'personal_sign', params: [hexlify(toUtf8Bytes(message)), address] }) as string
  }
  const tw = await tron(network)
  if (tw.defaultAddress.base58 !== address) throw new WalletError(`Select ${address} in TronLink first.`)
  return tw.trx.signMessageV2(message)
}

const ERC20 = new Interface(['function transfer(address to, uint256 amount)'])

/**
 * Sign and broadcast in the user's wallet. The call is rebuilt here from the values the user
 * typed (already matched against the server's prepare by checkPrepared); the server's own
 * calldata is never forwarded blindly.
 */
export async function sendTransfer (p: Prepared, checked: Checked): Promise<string> {
  if (checked.token.family === 'evm') {
    const u = p.unsigned_transaction as EvmUnsigned
    await ensureChain(checked.token.chainId!)
    const accounts = await eth().request({ method: 'eth_requestAccounts' }) as string[]
    if (!accounts.map(a => a.toLowerCase()).includes(p.from_address.toLowerCase())) {
      throw new WalletError(`Select ${p.from_address} in your wallet first.`)
    }
    const data = ERC20.encodeFunctionData('transfer', [checked.to, checked.amountRaw])
    return await eth().request({
      method: 'eth_sendTransaction',
      params: [{ from: p.from_address, to: checked.token.contract, data, value: '0x0', gas: '0x' + BigInt(u.gas_limit).toString(16) }],
    }) as string
  }
  const u = p.unsigned_transaction as TronUnsigned
  const tw = await tron(p.network)
  if (tw.defaultAddress.base58 !== p.from_address) throw new WalletError(`Select ${p.from_address} in TronLink first.`)
  const built = await tw.transactionBuilder.triggerSmartContract(
    checked.token.contract, 'transfer(address,uint256)', { feeLimit: u.fee_limit, callValue: 0 },
    [{ type: 'address', value: checked.to }, { type: 'uint256', value: checked.amountRaw.toString() }],
    p.from_address)
  if (built.result && built.result.result === false) throw new WalletError('TronLink could not build the transfer')
  const signed = await tw.trx.sign(built.transaction)
  const sent = await tw.trx.sendRawTransaction(signed)
  if (!sent.result) throw new WalletError(`Broadcast refused: ${sent.code ?? ''} ${sent.message ?? ''}`.trim())
  return sent.txid ?? built.transaction.txID
}
