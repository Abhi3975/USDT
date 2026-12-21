import { useState } from 'react'
import { extra } from '../api.ts'
import { loadBalances, loadContext, loadHistory } from '../data.ts'
import { addAmounts, ClassBadge, ErrorBox, fmtTime, groupDigits, TxModal, TxTable, useLoad } from '../ui.tsx'

interface Card {
  network: string; name: string; symbol: string; decimals: number; classification: string
  balance: string | null; unavailable: string | null; block: number | null; at: string | null
  received: string; sent: string; pending: number
}

async function load () {
  const ctx = await loadContext()
  const [balances, history, health] = await Promise.all([loadBalances(ctx.wallets), loadHistory(), extra.health().catch(() => [])])
  const cards: Card[] = []
  for (const tok of ctx.tokens) {
    const n = ctx.networks.find(x => x.key === tok.network)
    if (!n) continue
    const c: Card = {
      network: n.key, name: n.name, symbol: tok.symbol, decimals: tok.decimals, classification: tok.classification,
      balance: null, unavailable: null, block: null, at: null, received: '0', sent: '0', pending: 0,
    }
    for (const wb of balances) {
      for (const a of wb.addresses.filter(x => x.network === n.key)) {
        if (a.error) { c.unavailable = a.error.message; continue }
        for (const b of a.balances.filter(b => b.token_contract === tok.contract_address)) {
          c.balance = addAmounts(c.balance ?? '0', b.balance, tok.decimals)
          c.block = Math.max(c.block ?? 0, b.block_number); c.at = b.fetched_at
        }
      }
    }
    for (const t of history.filter(t => t.network === n.key && t.token?.contract === tok.contract_address)) {
      if (['PENDING', 'CONFIRMED'].includes(t.status)) c.pending++
      if (t.status !== 'FINALIZED' || !t.amount) continue
      if (t.direction === 'incoming') c.received = addAmounts(c.received, t.amount, tok.decimals)
      if (t.direction === 'outgoing') c.sent = addAmounts(c.sent, t.amount, tok.decimals)
    }
    cards.push(c)
  }
  return { cards, history, health, sources: ctx.sources.length }
}

export function Dashboard ({ name, go }: { name: string; go: (page: string) => void }) {
  const { data, error, loading, reload } = useLoad(load)
  const [open, setOpen] = useState<string | null>(null)
  // Only networks with a usable USDT token matter here (mainnet stays disabled until go-live).
  const relevant = data?.health.filter(h => data.cards.some(c => c.network === h.network)) ?? []
  const down = relevant.filter(h => h.status === 'down')
  const slow = relevant.filter(h => h.indexer && ['lagging', 'stalled', 'not_running'].includes(h.indexer.status))

  return <>
    <div className="page-head">
      <h1>Welcome{name ? `, ${name}` : ''}</h1>
      <button className="ghost" onClick={() => void reload()} disabled={loading}>{loading ? 'Refreshing…' : 'Refresh'}</button>
    </div>
    <ErrorBox>{error}</ErrorBox>
    {down.map(h => <div key={h.network} className="notice bad">{h.network}: the network can't be reached right now. Balances there are unavailable, not zero.</div>)}
    {slow.map(h => <div key={h.network} className="notice">{h.network}: incoming transfers may show late (indexer {h.indexer!.status}).</div>)}
    {data && data.sources === 0 && <div className="notice">
      No verified wallet yet. <button className="link" onClick={() => go('wallets')}>Connect your wallet</button> to see its balances.
    </div>}

    <div className="cards">
      {data?.cards.map(c => <div className="card stat" key={c.network}>
        <div className="card-top"><span>{c.symbol} · {c.name}</span><ClassBadge c={c.classification} /></div>
        <div className="big-num">{c.unavailable ? <span className="bad small">Unavailable</span> : c.balance === null ? <span className="muted">—</span> : groupDigits(c.balance)}</div>
        <div className="muted small">{c.block ? `Read from chain at block ${c.block.toLocaleString()} · ${fmtTime(c.at)}` : c.unavailable ?? 'No verified address on this network'}</div>
        <div className="mini">
          <div><span className="muted small">Received</span><b>{groupDigits(c.received)}</b></div>
          <div><span className="muted small">Sent</span><b>{groupDigits(c.sent)}</b></div>
          <div><span className="muted small">In progress</span><b>{c.pending}</b></div>
        </div>
      </div>)}
    </div>
    <p className="muted small">Received and sent count completed (final) transfers only.</p>

    <section className="panel">
      <div className="panel-head"><h2>Recent transactions</h2><button className="link" onClick={() => go('history')}>View all →</button></div>
      {data ? <TxTable items={data.history.slice(0, 8)} onOpen={setOpen} /> : !error && <p className="muted pad">Loading…</p>}
    </section>
    {open && <TxModal id={open} onClose={() => setOpen(null)} />}
  </>
}
