// Token contracts the APP itself trusts, shipped inside the app binary.
//
// The backend's registry decides what it will report, but the app must never sign a transfer to a
// contract just because a server response named it: a compromised or impersonated backend could
// otherwise make the user sign a call to a malicious contract. Update this list with app releases,
// after checking each address against Tether's published list and trusted explorers.

export interface PinnedToken {
  network: string
  family: 'evm' | 'tron'
  chainId: number | null
  contract: string
  symbol: string
  decimals: number
  label: string // what the UI must show
}

export const PINNED_TOKENS: PinnedToken[] = [
  { network: 'ethereum', family: 'evm', chainId: 1, contract: '0xdAC17F958D2ee523a2206206994597C13D831ec7', symbol: 'USDT', decimals: 6, label: 'USDT (Ethereum, ERC-20, issued by Tether)' },
  { network: 'tron', family: 'tron', chainId: null, contract: 'TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t', symbol: 'USDT', decimals: 6, label: 'USDT (TRON, TRC-20, issued by Tether)' },
  // Testnets: test tokens with no value.
  { network: 'ethereum-sepolia', family: 'evm', chainId: 11155111, contract: '0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0', symbol: 'USDT', decimals: 6, label: 'Test USDT (Sepolia, no value)' },
  { network: 'tron-nile', family: 'tron', chainId: null, contract: 'TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf', symbol: 'USDT', decimals: 6, label: 'Test USDT (Nile, no value)' },
  // BSC (Binance-Peg BSC-USD, 18 decimals, issued by Binance, NOT Tether) is deliberately absent
  // until the client approves BSC; if added, its label must say "pegged, not issued by Tether".
]

export function findPinned (network: string, contract: string): PinnedToken | undefined {
  return PINNED_TOKENS.find(t => t.network === network &&
    (t.family === 'evm' ? t.contract.toLowerCase() === contract.toLowerCase() : t.contract === contract))
}
