// End-to-end walk-through of what the mobile app does, against a running backend and live testnets.
//
//   BACKEND_URL=http://localhost:8000 npm run demo            # everything except broadcasting
//   BACKEND_URL=http://localhost:8000 npm run demo -- --send  # also sends 1 test USDT (needs test funds)
//
// The recovery phrase is kept in ./demo.seed (git-ignored, mode 600) so the same test addresses can
// be funded from faucets and reused. Never do this with a real wallet: on a phone the phrase goes
// to the iOS Keychain / Android Keystore behind biometrics, or is only written down by the user.
import { randomUUID } from 'node:crypto'
import { chmodSync, existsSync, readFileSync, writeFileSync } from 'node:fs'
import { ApiError, UsdtApi } from '../src/api.ts'
import { checkPrepared, PreSignCheckError } from '../src/checks.ts'
import { findPinned } from '../src/pinned.ts'
import { LocalWallet } from '../src/wallet.ts'

const BACKEND = process.env.BACKEND_URL ?? 'http://localhost:8000'
const SEND = process.argv.includes('--send')
const SEED_FILE = new URL('../demo.seed', import.meta.url)
const NETS = [
  { network: 'ethereum-sepolia', family: 'evm' as const, token: '0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0', rpc: process.env.SEPOLIA_RPC ?? 'https://ethereum-sepolia-rpc.publicnode.com' },
  { network: 'tron-nile', family: 'tron' as const, token: 'TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf', rpc: process.env.NILE_RPC ?? 'https://nile.trongrid.io' },
]
// Burn-free recipients: well-known test addresses that are not the sender.
const RECIPIENT: Record<string, string> = {
  'ethereum-sepolia': '0x000000000000000000000000000000000000dEaD',
  'tron-nile': 'TNPeeaaFB7K9cmo4uQpcU32zGK8G1NYqeL',
}

const step = (s: string) => console.log(`\n== ${s}`)

// 1. Wallet on the device -------------------------------------------------------------------------
step('1. Self-custody wallet (created or restored on the device)')
let phrase: string
if (existsSync(SEED_FILE)) {
  phrase = readFileSync(SEED_FILE, 'utf8')
  console.log('restored from demo.seed')
} else {
  phrase = LocalWallet.createSeedPhrase(12)
  writeFileSync(SEED_FILE, phrase); chmodSync(SEED_FILE, 0o600)
  console.log('created a new 12-word phrase (saved to demo.seed; the phrase is never sent anywhere)')
}
const wallet = LocalWallet.restore(phrase, {
  evm: { 'ethereum-sepolia': NETS[0].rpc }, tron: { 'tron-nile': NETS[1].rpc },
})
const addr = { evm: await wallet.address('evm'), tron: await wallet.address('tron') }
console.log('EVM address :', addr.evm)
console.log('TRON address:', addr.tron)

// 2. Account ------------------------------------------------------------------------------------
step('2. Backend account')
const api = new UsdtApi(BACKEND)
const email = process.env.DEMO_EMAIL ?? `demo-${Date.now()}@example.com`
const password = process.env.DEMO_PASSWORD ?? `Demo-${randomUUID()}`
if (!process.env.DEMO_EMAIL) await api.register(email, password, 'Demo user')
await api.login(email, password, { device_id: 'demo-device-0001', platform: 'node', app_version: '0.1.0' })
console.log('signed in as', (await api.me()).email)

// 3. Ownership proof ----------------------------------------------------------------------------
step('3. Prove ownership of each address (sign the backend\'s one-time message on the device)')
let walletId: string | undefined
for (const n of NETS) {
  const ch = await api.connectWallet({ network: n.network, address: addr[n.family], wallet_id: walletId, wallet_type: 'created', label: 'Demo wallet', provider: 'wdk' })
  const signature = await wallet.signChallenge(n.family, ch.message)
  const w = await api.verifyOwnership(ch.challenge_id, signature)
  walletId = w.id
  const a = w.addresses.find(x => x.network === n.network)!
  console.log(`${n.network.padEnd(17)} ${a.address}  ${a.verification_status} (${ch.signing_method})`)
}

// 4. Balances, straight from the chain ----------------------------------------------------------
step('4. Balances (read from the chain by the backend)')
for (const n of NETS) {
  try {
    for (const b of await api.balances(n.network, addr[n.family])) {
      console.log(`${n.network.padEnd(17)} ${b.balance} ${b.token_symbol}  [${b.token_classification}] at block ${b.block_number}`)
    }
  } catch (e) { console.log(`${n.network}: ${(e as Error).message}`) }
}

// 5. Send: prepare -> check -> sign on device -> submit -> wait ----------------------------------
step(`5. Transfer 1 test USDT${SEND ? '' : ' (dry run: add --send to broadcast)'}`)
for (const n of NETS) {
  const want = { network: n.network, from: addr[n.family], to: RECIPIENT[n.network], amount: '1', tokenContract: n.token }
  console.log(`-- ${n.network}: ${findPinned(n.network, n.token)?.label}`)
  let prepared
  try {
    prepared = await api.prepare({ network: n.network, wallet_id: walletId!, token_contract: n.token, to_address: want.to, amount: want.amount }, randomUUID())
  } catch (e) {
    if (e instanceof ApiError) { console.log(`   prepare refused: ${e.message}`); continue }
    throw e
  }
  let checked
  try { checked = checkPrepared(prepared, want) } catch (e) {
    if (e instanceof PreSignCheckError) { console.log('   REFUSED TO SIGN:', e.message); continue }
    throw e
  }
  console.log(`   checked: ${prepared.amount} to ${checked.to}; fee ~${prepared.fee.fee} ${prepared.fee.symbol}${prepared.warnings.length ? '; ' + prepared.warnings.join('; ') : ''}`)
  if (!SEND) continue
  const hash = await wallet.send(n.network, checked)
  console.log('   broadcast:', hash)
  const tx = await api.submit({ network: n.network, wallet_id: walletId!, transaction_hash: hash, intent_id: prepared.intent_id })
  const final = await api.waitForFinal(tx.id, { onUpdate: t => console.log(`   status: ${t.status} (${t.confirmations} confirmations)`) })
  console.log(`   final: ${final.status} ${final.explorer_url ?? ''}`)
}

// 6. History and notifications -----------------------------------------------------------------
step('6. History and notifications')
const page = await api.history({ limit: 10 })
console.log(`${page.total} transaction(s)`)
for (const t of page.items) console.log(` ${t.network} ${t.status} ${t.direction} ${t.amount ?? ''} ${t.tx_hash ?? ''}`)
const notes = await api.notifications()
console.log(`${notes.unread} unread notification(s)`)

wallet.dispose()
await api.logout()
console.log('\ndone')
