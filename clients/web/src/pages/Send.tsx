import { useMemo, useRef, useState, type FormEvent } from 'react'
import { checkPrepared, PreSignCheckError } from '@client/checks.ts'
import { findPinned } from '@client/pinned.ts'
import type { Prepared, Transaction } from '@client/types.ts'
import { api, errorText } from '../api.ts'
import { sendTransfer } from '../browser-wallets.ts'
import { loadContext } from '../data.ts'
import { ClassBadge, ErrorBox, groupDigits, StatusBadge, useLoad } from '../ui.tsx'

type Stage = 'form' | 'review' | 'signing' | 'tracking'

export function Send () {
  const { data, error } = useLoad(loadContext)
  const [src, setSrc] = useState(0)
  const [to, setTo] = useState('')
  const [amount, setAmount] = useState('')
  const [stage, setStage] = useState<Stage>('form')
  const [prepared, setPrepared] = useState<Prepared | null>(null)
  const [tx, setTx] = useState<Transaction | null>(null)
  const [hash, setHash] = useState<string | null>(null)
  const [fail, setFail] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const key = useRef<string | null>(null) // one Idempotency-Key per send attempt, reused on retries

  const sources = data?.sources ?? []
  const source = sources[src]
  const token = useMemo(() => data?.tokens.find(t => t.network === source?.network.key), [data, source])
  const pinned = token && findPinned(token.network, token.contract_address)
  const wallet = source?.network.family === 'evm' ? 'MetaMask' : 'TronLink'

  function edit () { key.current = null; setPrepared(null); setStage('form') }

  async function review (e: FormEvent) {
    e.preventDefault(); setFail(null)
    if (!source || !token) return
    setBusy(true)
    try {
      key.current ??= crypto.randomUUID()
      const p = await api.prepare({
        network: source.network.key, wallet_id: source.wallet.id, token_contract: token.contract_address, to_address: to.trim(), amount: amount.trim(),
      }, key.current)
      setPrepared(p); setStage('review')
    } catch (err) { setFail(errorText(err)) } finally { setBusy(false) }
  }

  async function sign () {
    if (!prepared || !source || !token) return
    setFail(null)
    let checked
    try {
      // Hard stop: what goes to the wallet must be exactly what the user typed, on a pinned token.
      checked = checkPrepared(prepared, { network: source.network.key, from: source.address, to: to.trim(), amount: amount.trim(), tokenContract: token.contract_address })
    } catch (err) {
      setFail(err instanceof PreSignCheckError ? `Refused before signing: ${err.message}` : errorText(err)); return
    }
    setStage('signing')
    let h: string
    try {
      h = await sendTransfer(prepared, checked)
    } catch (err) { setStage('review'); setFail(errorText(err)); return }
    setHash(h); setStage('tracking')
    try {
      const t = await api.submit({ network: source.network.key, wallet_id: source.wallet.id, transaction_hash: h, intent_id: prepared.intent_id })
      setTx(t)
      await api.waitForFinal(t.id, { onUpdate: setTx })
    } catch (err) {
      setFail(`${errorText(err)}. The transfer was broadcast; it will still appear in your history once the backend sees it on chain.`)
    }
  }

  function again () { key.current = null; setPrepared(null); setTx(null); setHash(null); setTo(''); setAmount(''); setFail(null); setStage('form') }

  return <>
    <div className="page-head"><h1>Send USDT</h1></div>
    <ErrorBox>{error}</ErrorBox>
    {data && !sources.length && <div className="notice">Connect and verify a wallet first (Wallets page). Transfers are signed in your own wallet.</div>}

    {stage === 'form' && source && <form className="panel narrow" onSubmit={review}>
      <label>From
        <select value={src} onChange={e => { setSrc(Number(e.target.value)); edit() }}>
          {sources.map((s, i) => <option key={`${s.wallet.id}-${s.address}`} value={i}>{s.network.name} · {s.address}</option>)}
        </select>
      </label>
      {token ? <p className="small">{pinned?.label ?? token.name} <ClassBadge c={token.classification} /></p>
        : <p className="notice">No enabled USDT token on {source.network.name}.</p>}
      <label>To address
        <input value={to} onChange={e => { setTo(e.target.value); edit() }} required spellCheck={false}
          placeholder={source.network.family === 'evm' ? '0x…' : 'T…'} className="mono" />
      </label>
      <label>Amount ({token?.symbol ?? 'USDT'})
        <input value={amount} onChange={e => { setAmount(e.target.value.replace(',', '.')); edit() }} required inputMode="decimal" pattern="\d+(\.\d+)?" placeholder="0.00" className="mono" />
      </label>
      <ErrorBox>{fail}</ErrorBox>
      <button className="primary" disabled={busy || !token}>{busy ? 'Checking on chain…' : 'Review transfer'}</button>
    </form>}

    {(stage === 'review' || stage === 'signing') && prepared && <div className="panel narrow">
      <h2>Review</h2>
      <dl className="kv">
        <dt>Send</dt><dd className="mono"><b>{groupDigits(prepared.amount)} {prepared.token.symbol}</b> <ClassBadge c={prepared.token.classification} /></dd>
        <dt>To</dt><dd className="mono break">{prepared.to_address}</dd>
        <dt>From</dt><dd className="mono break">{prepared.from_address}</dd>
        <dt>Network</dt><dd>{source?.network.name}</dd>
        <dt>Network fee</dt><dd>≈ {prepared.fee.fee} {prepared.fee.symbol} {!prepared.fee.sufficient && <span className="bad small">· not enough {prepared.fee.symbol} for the fee</span>}</dd>
        <dt>Balance now</dt><dd className="mono">{groupDigits(prepared.token_balance)} {prepared.token.symbol}</dd>
      </dl>
      {prepared.warnings.map(w => <p key={w} className="notice">{w}</p>)}
      <p className="muted small">Your wallet will show the same recipient and amount. Check them there before you approve. Blockchain transfers can't be reversed.</p>
      <ErrorBox>{fail}</ErrorBox>
      <div className="row">
        <button className="ghost" onClick={edit} disabled={stage === 'signing'}>Edit</button>
        <button className="primary" onClick={() => void sign()} disabled={stage === 'signing'}>
          {stage === 'signing' ? `Approve in ${wallet}…` : `Sign in ${wallet}`}
        </button>
      </div>
    </div>}

    {stage === 'tracking' && <div className="panel narrow">
      <h2>Transfer sent</h2>
      <p className="mono break small">{hash}</p>
      {tx ? <>
        <p><StatusBadge tx={tx} /> {tx.is_final ? <b>Final on chain.</b> : <span className="muted">Waiting for the chain… you can leave this page; it keeps verifying.</span>}</p>
        {tx.failure_reason && <p className="bad">{tx.failure_reason}</p>}
        {tx.explorer_url && <p><a href={tx.explorer_url} target="_blank" rel="noreferrer noopener">View on the block explorer ↗</a></p>}
      </> : !fail && <p className="muted">Registering with the backend…</p>}
      <ErrorBox>{fail}</ErrorBox>
      <button className="ghost" onClick={again}>New transfer</button>
    </div>}
  </>
}
