// Used by the backend's tests/test_client_contract.py: run checkPrepared on fixture files given as
// arguments; exit non-zero if any is refused.
import { readFileSync } from 'node:fs'
import { checkPrepared } from '../src/checks.ts'

for (const f of process.argv.slice(2)) {
  const { prepared, intended } = JSON.parse(readFileSync(f, 'utf8'))
  checkPrepared(prepared, intended)
  console.log('ok', f)
}
