// Driven by the backend's acceptance suite (tests/acceptance). Reads one JSON command on stdin,
// writes one JSON result on stdout. The phrase travels over stdin, never argv.
//   {"cmd":"wallet"}                                     create + restore a wallet
//   {"cmd":"sign","phrase","family","message"}           sign an ownership challenge
//   {"cmd":"send","phrase","network","rpc","prepared","intended"}  check + sign + broadcast
import { checkPrepared } from '../src/checks.ts'
import { LocalWallet } from '../src/wallet.ts'

const chunks: Buffer[] = []
for await (const c of process.stdin) chunks.push(c as Buffer)
const req = JSON.parse(Buffer.concat(chunks).toString('utf8'))

async function run () {
  if (req.cmd === 'wallet') {
    const phrase = LocalWallet.createSeedPhrase(12)
    const a = LocalWallet.restore(phrase)
    const b = LocalWallet.restore(phrase) // the recovery flow: a fresh restore from the words
    const out = {
      phrase,
      evm: await a.address('evm'), tron: await a.address('tron'),
      restored_evm: await b.address('evm'), restored_tron: await b.address('tron'),
    }
    a.dispose(); b.dispose()
    return out
  }
  const family = req.family ?? (req.network?.startsWith('tron') ? 'tron' : 'evm')
  const w = LocalWallet.restore(req.phrase, { [family]: { [req.network ?? '']: req.rpc } })
  try {
    if (req.cmd === 'address') return { address: await w.address(family) }
    if (req.cmd === 'sign') return { signature: await w.signChallenge(family, req.message) }
    if (req.cmd === 'send') {
      const checked = checkPrepared(req.prepared, req.intended)
      return { hash: await w.send(req.network, checked) }
    }
    throw new Error('unknown cmd ' + req.cmd)
  } finally { w.dispose() }
}

run().then(r => process.stdout.write(JSON.stringify(r)), e => {
  process.stdout.write(JSON.stringify({ error: String(e?.message ?? e) }))
  process.exitCode = 1
})
