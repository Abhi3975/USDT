// Response shapes of the backend (subset the mobile app needs). Amounts are always strings.

export type Family = 'evm' | 'tron'
export type TxStatus = 'CREATED' | 'PENDING' | 'CONFIRMED' | 'FINALIZED' | 'FAILED' | 'DROPPED' | 'REPLACED'

export interface TokenPair { access_token: string; refresh_token: string; token_type: string; expires_in: number; session_id: string }

export interface Network {
  key: string; name: string; family: Family; chain_id: number | null; is_testnet: boolean
  native_symbol: string; enabled: boolean
}

export interface TokenRef {
  symbol: string; contract: string; decimals: number
  classification: 'tether_issued' | 'bridged_pegged' | 'test_token'; issuer: string
}

export interface Challenge {
  challenge_id: string; network: string; address: string
  message: string // sign exactly this text, byte for byte
  signing_method: string; expires_at: string
}

export interface WalletAddress {
  id: string; network: string; address: string
  verification_status: 'unverified' | 'verified' | 'revoked'
}
export interface Wallet { id: string; wallet_type: 'connected' | 'created'; label: string | null; status: string; addresses: WalletAddress[] }

export interface EvmUnsigned {
  type: 'evm_contract_call'; chain_id: number; from: string; to: string; value: string; data: string; gas_limit: string
}
export interface TronUnsigned {
  type: 'tron_trigger_smart_contract'; owner_address: string; contract_address: string
  function_selector: string; parameter: string; call_value: number; fee_limit: number
}

export interface Prepared {
  intent_id: string; expires_at: string; network: string; chain_id: number | null; token: TokenRef
  from_address: string; to_address: string; amount: string; amount_raw: string
  token_balance: string
  fee: { symbol: string; fee: string; fee_raw: string; native_balance: string; sufficient: boolean }
  unsigned_transaction: EvmUnsigned | TronUnsigned
  warnings: string[]
}

export interface Transaction {
  id: string; network: string; tx_hash: string | null; status: TxStatus
  direction: 'outgoing' | 'incoming' | 'self' | 'other' | null
  token: TokenRef | null; from_address: string | null; to_address: string | null
  amount: string | null; amount_raw: string | null; confirmations: number
  is_final: boolean; failure_reason: string | null; explorer_url: string | null; created_at: string
}

export interface Page<T> { items: T[]; total: number; limit: number; offset: number; next_cursor?: string | null }

export interface Balance {
  network: string; token_symbol: string; token_contract: string
  token_classification: TokenRef['classification']; token_issuer: string; wallet_address: string
  balance_raw: string; decimals: number; balance: string; block_number: number
}
