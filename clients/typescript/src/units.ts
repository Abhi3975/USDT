// Decimal strings <-> integer base units. Never use floating point for money.

export function parseUnits (amount: string, decimals: number): bigint {
  if (!/^(0|[1-9][0-9]*)(\.[0-9]+)?$/.test(amount)) throw new Error(`Not a decimal amount: ${amount}`)
  const [whole, frac = ''] = amount.split('.')
  if (frac.length > decimals) throw new Error(`Too many decimal places (max ${decimals})`)
  return BigInt(whole) * 10n ** BigInt(decimals) + BigInt(frac.padEnd(decimals, '0') || '0')
}

export function formatUnits (raw: bigint | string, decimals: number): string {
  const v = BigInt(raw)
  const neg = v < 0n
  const abs = neg ? -v : v
  const base = 10n ** BigInt(decimals)
  const frac = (abs % base).toString().padStart(decimals, '0').replace(/0+$/, '')
  return (neg ? '-' : '') + (abs / base).toString() + (frac ? '.' + frac : '')
}
