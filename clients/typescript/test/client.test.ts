import assert from 'node:assert/strict'
import { test } from 'node:test'
import { AbiCoder, verifyMessage } from 'ethers'
import { checkPrepared, PreSignCheckError, type Intended } from '../src/checks.ts'
import { isTronAddress, tronFromBytes20, tronToBytes20 } from '../src/tron-address.ts'
import type { Prepared } from '../src/types.ts'
import { formatUnits, parseUnits } from '../src/units.ts'
import { LocalWallet } from '../src/wallet.ts'

const SEP_USDT = '0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0'
const NILE_USDT = 'TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf'
const ME = '0x96418EDBd60632152fc6A9B5EC69f5F88D6DB0b4'
const BOB = '0x1111111111111111111111111111111111111111'
const ME_T = 'TXJA9P3QCiadZGwbUmQz9fsNhKLqcxDcvv'
const BOB_T = 'TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t' // any valid address works as a recipient

const args = (to20: string, amount: bigint) =>
  AbiCoder.defaultAbiCoder().encode(['address', 'uint256'], ['0x' + to20, amount]).slice(2)

function evmPrepared (over: Partial<Prepared['unsigned_transaction']> = {}, amountRaw = 12_500_000n): Prepared {
  return {
    intent_id: 'i', expires_at: new Date(Date.now() + 60_000).toISOString(), network: 'ethereum-sepolia',
    chain_id: 11155111, token: { symbol: 'USDT', contract: SEP_USDT, decimals: 6, classification: 'test_token', issuer: 'test' },
    from_address: ME, to_address: BOB, amount: formatUnits(amountRaw, 6), amount_raw: amountRaw.toString(), token_balance: '100',
    fee: { symbol: 'ETH', fee: '0.001', fee_raw: '1', native_balance: '1', sufficient: true },
    unsigned_transaction: { type: 'evm_contract_call', chain_id: 11155111, from: ME, to: SEP_USDT, value: '0x0',
      data: '0xa9059cbb' + args(BOB.slice(2), amountRaw), gas_limit: '0xea60', ...over } as Prepared['unsigned_transaction'],
    warnings: [],
  }
}

function tronPrepared (over: Record<string, unknown> = {}): Prepared {
  return {
    ...evmPrepared(), network: 'tron-nile', chain_id: null, from_address: ME_T, to_address: BOB_T,
    token: { symbol: 'USDT', contract: NILE_USDT, decimals: 6, classification: 'test_token', issuer: 'test' },
    unsigned_transaction: { type: 'tron_trigger_smart_contract', owner_address: ME_T, contract_address: NILE_USDT,
      function_selector: 'transfer(address,uint256)', parameter: args(tronToBytes20(BOB_T), 12_500_000n),
      call_value: 0, fee_limit: 30_000_000, ...over } as Prepared['unsigned_transaction'],
  }
}

const wantEvm: Intended = { network: 'ethereum-sepolia', from: ME, to: BOB, amount: '12.5', tokenContract: SEP_USDT }
const wantTron: Intended = { network: 'tron-nile', from: ME_T, to: BOB_T, amount: '12.5', tokenContract: NILE_USDT }

test('units never use floating point', () => {
  assert.equal(parseUnits('12.5', 6), 12_500_000n)
  assert.equal(parseUnits('0.000001', 6), 1n)
  assert.equal(formatUnits(12_500_000n, 6), '12.5')
  assert.equal(formatUnits(10n ** 30n, 18), '1000000000000')
  assert.throws(() => parseUnits('1.0000001', 6))
  assert.throws(() => parseUnits('1e6', 6))
  assert.throws(() => parseUnits('-1', 6))
})

test('tron addresses round-trip and checksums are enforced', () => {
  assert.equal(tronToBytes20('TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t'), 'a614f803b6fd780986a42c78ec9c7f77e6ded13c')
  assert.equal(tronFromBytes20('a614f803b6fd780986a42c78ec9c7f77e6ded13c'), 'TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t')
  assert.equal(isTronAddress('TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6u'), false)
})

test('a faithful prepared transfer passes on both families', () => {
  assert.equal(checkPrepared(evmPrepared(), wantEvm).amountRaw, 12_500_000n)
  assert.equal(checkPrepared(tronPrepared(), wantTron).to, BOB_T)
})

test('a tampered server response is refused', () => {
  const evil = '0x2222222222222222222222222222222222222222'
  const cases: Array<[string, Prepared, Intended]> = [
    ['recipient swapped in calldata', evmPrepared({ data: '0xa9059cbb' + args(evil.slice(2), 12_500_000n) }), wantEvm],
    ['amount inflated in calldata', evmPrepared({ data: '0xa9059cbb' + args(BOB.slice(2), 99_000_000n) }), wantEvm],
    ['other contract', evmPrepared({ to: evil }), wantEvm],
    ['approve instead of transfer', evmPrepared({ data: '0x095ea7b3' + args(evil.slice(2), 2n ** 255n) }), wantEvm],
    ['sends ETH too', evmPrepared({ value: '0x1' }), wantEvm],
    ['mainnet chain id', evmPrepared({ chain_id: 1 }), wantEvm],
    ['unpinned token requested', evmPrepared(), { ...wantEvm, tokenContract: evil }],
    ['tron recipient swapped', tronPrepared({ parameter: args('22'.repeat(20), 12_500_000n) }), wantTron],
    ['tron sends TRX too', tronPrepared({ call_value: 1 }), wantTron],
    ['tron other function', tronPrepared({ function_selector: 'approve(address,uint256)' }), wantTron],
  ]
  for (const [name, p, want] of cases) assert.throws(() => checkPrepared(p, want), PreSignCheckError, name)
  const expired = { ...evmPrepared(), expires_at: new Date(Date.now() - 1000).toISOString() }
  assert.throws(() => checkPrepared(expired, wantEvm), /expired/)
})

test('local wallet: create, restore, sign', async () => {
  const phrase = LocalWallet.createSeedPhrase()
  assert.equal(phrase.split(' ').length, 12)
  const a = LocalWallet.restore(phrase)
  const b = LocalWallet.restore('  ' + phrase.toUpperCase().replaceAll(' ', '   ') + '\n') // typed sloppily
  assert.equal(await a.address('evm'), await b.address('evm'))
  assert.equal(await a.address('tron'), await b.address('tron'))
  assert.ok(isTronAddress(await a.address('tron')))
  const sig = await a.signChallenge('evm', 'hello')
  assert.equal(verifyMessage('hello', sig), await a.address('evm'))
  assert.throws(() => LocalWallet.restore('not a real phrase at all'))
  a.dispose(); b.dispose()
})

test('real backend prepare responses pass the pre-sign checks (fixtures from tests/test_client_contract.py)', async () => {
  const { readdirSync, readFileSync } = await import('node:fs')
  const dir = new URL('./fixtures/', import.meta.url)
  const files = readdirSync(dir).filter(f => f.endsWith('.json'))
  assert.ok(files.length >= 2)
  for (const f of files) {
    const { prepared, intended } = JSON.parse(readFileSync(new URL(f, dir), 'utf8'))
    prepared.expires_at = new Date(Date.now() + 60_000).toISOString() // fixtures are older than the TTL
    const c = checkPrepared(prepared, intended)
    assert.equal(c.amountRaw.toString(), prepared.amount_raw, f)
    // and a one-unit change anywhere in the amount is caught
    assert.throws(() => checkPrepared(prepared, { ...intended, amount: (Number(intended.amount) + 0.000001).toFixed(6) }), PreSignCheckError, f)
  }
})
