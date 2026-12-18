// TRON addresses: base58check of 0x41 + 20 bytes. Pure, no TronWeb needed.
import { decodeBase58, encodeBase58, getBytes, hexlify, sha256, toBeHex } from 'ethers'

function checksum (payload: Uint8Array): Uint8Array {
  return getBytes(sha256(getBytes(sha256(payload)))).slice(0, 4)
}

/** 20-byte hex (no 0x41 prefix) -> "T..." */
export function tronFromBytes20 (hex20: string): string {
  const body = getBytes('0x41' + hex20.replace(/^0x/, '').padStart(40, '0'))
  const full = new Uint8Array([...body, ...checksum(body)])
  let s = encodeBase58(full)
  // encodeBase58 drops nothing here: the first byte is 0x41, never zero.
  return s
}

/** "T..." -> 20-byte lowercase hex without 0x. Throws on a bad checksum. */
export function tronToBytes20 (addr: string): string {
  const full = getBytes(toBeHex(decodeBase58(addr), 25))
  const body = full.slice(0, 21)
  const sum = full.slice(21)
  const expect = checksum(body)
  if (body[0] !== 0x41 || sum.some((b, i) => b !== expect[i])) throw new Error(`Invalid TRON address: ${addr}`)
  return hexlify(body.slice(1)).slice(2)
}

export function isTronAddress (addr: string): boolean {
  try { tronToBytes20(addr); return /^T[1-9A-HJ-NP-Za-km-z]{33}$/.test(addr) } catch { return false }
}
