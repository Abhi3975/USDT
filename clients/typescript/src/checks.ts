// Pre-sign checks: decode what the backend prepared and make sure it is exactly the transfer the
// user asked for. Run this before showing the confirm screen and before handing anything to a
// wallet. Any mismatch is a hard stop, never a warning.
import { getAddress, isAddress } from 'ethers'
import { findPinned, type PinnedToken } from './pinned.ts'
import { tronFromBytes20, tronToBytes20 } from './tron-address.ts'
import type { Prepared } from './types.ts'
import { parseUnits } from './units.ts'

const TRANSFER_SELECTOR = 'a9059cbb' // transfer(address,uint256)
const UINT256_MAX = (1n << 256n) - 1n

export class PreSignCheckError extends Error {}

export interface Intended {
  network: string
  from: string // the user's own address, from the local wallet
  to: string // as the user typed or scanned it
  amount: string // decimal string as the user typed it
  tokenContract: string
}

export interface Checked {
  token: PinnedToken
  to: string // normalised recipient
  amountRaw: bigint
}

function fail (msg: string): never { throw new PreSignCheckError(msg) }

/** Validate a recipient for the network family; returns the canonical form. */
export function normaliseRecipient (family: 'evm' | 'tron', addr: string): string {
  if (family === 'evm') {
    if (!isAddress(addr)) fail('Recipient is not a valid EVM address')
    const a = getAddress(addr) // throws on a bad mixed-case checksum
    if (a === '0x0000000000000000000000000000000000000000') fail('Recipient is the zero address')
    return a
  }
  try { tronToBytes20(addr) } catch { fail('Recipient is not a valid TRON address') }
  return addr
}

/** ABI words of transfer(address,uint256): returns [recipient20hex, amount]. */
function decodeTransferArgs (argsHex: string): [string, bigint] {
  if (!/^[0-9a-f]{128}$/i.test(argsHex)) fail('Unexpected transfer arguments length')
  const addrWord = argsHex.slice(0, 64).toLowerCase()
  if (!/^0{24}/.test(addrWord)) fail('Malformed recipient word')
  const amount = BigInt('0x' + argsHex.slice(64))
  if (amount > UINT256_MAX) fail('Malformed amount')
  return [addrWord.slice(24), amount]
}

export function checkPrepared (p: Prepared, want: Intended): Checked {
  const token = findPinned(want.network, want.tokenContract)
  if (!token) fail('Token is not in the app\'s pinned list')
  if (p.network !== want.network) fail('Network differs from the one requested')
  const to = normaliseRecipient(token.family, want.to)
  const amountRaw = parseUnits(want.amount, token.decimals)
  if (amountRaw <= 0n) fail('Amount must be positive')

  // The human-readable echo must agree too (it is what the confirm screen shows).
  if (p.token.decimals !== token.decimals) fail('Token decimals differ from the pinned value')
  if (BigInt(p.amount_raw) !== amountRaw) fail('Prepared amount differs from the amount entered')
  const u = p.unsigned_transaction

  if (token.family === 'evm') {
    if (u.type !== 'evm_contract_call') fail('Wrong transaction type for an EVM network')
    if (u.chain_id !== token.chainId || p.chain_id !== token.chainId) fail('Chain id differs from the pinned network')
    if (getAddress(u.from) !== getAddress(want.from)) fail('Sender is not this wallet')
    if (getAddress(u.to) !== getAddress(token.contract)) fail('Transaction is not addressed to the pinned token contract')
    if (BigInt(u.value) !== 0n) fail('Transaction would also send ETH')
    const data = u.data.replace(/^0x/, '').toLowerCase()
    if (data.slice(0, 8) !== TRANSFER_SELECTOR) fail('Call is not transfer(address,uint256)')
    const [rcpt, amt] = decodeTransferArgs(data.slice(8))
    if (getAddress('0x' + rcpt) !== to) fail('Encoded recipient differs from the recipient entered')
    if (amt !== amountRaw) fail('Encoded amount differs from the amount entered')
  } else {
    if (u.type !== 'tron_trigger_smart_contract') fail('Wrong transaction type for a TRON network')
    if (u.owner_address !== want.from) fail('Sender is not this wallet')
    if (u.contract_address !== token.contract) fail('Transaction is not addressed to the pinned token contract')
    if (u.function_selector !== 'transfer(address,uint256)') fail('Call is not transfer(address,uint256)')
    if (u.call_value !== 0) fail('Transaction would also send TRX')
    const [rcpt, amt] = decodeTransferArgs(u.parameter)
    if (tronFromBytes20(rcpt) !== to) fail('Encoded recipient differs from the recipient entered')
    if (amt !== amountRaw) fail('Encoded amount differs from the amount entered')
  }
  if (p.to_address.toLowerCase() !== to.toLowerCase()) fail('Echoed recipient differs')
  if (Date.parse(p.expires_at) < Date.now()) fail('This prepared transfer has expired; prepare it again')
  return { token, to, amountRaw }
}
