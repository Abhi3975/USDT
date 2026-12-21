import { useEffect, useState } from 'react'
import type { Transaction } from '@client/types.ts'
import { api, errorText, extra, type NetworkInfo } from '../api.ts'
import { ErrorBox, TxModal, TxTable } from '../ui.tsx'

interface Filter { network: string; direction: string; status: string; since: string; until: string }
const EMPTY: Filter = { network: '', direction: '', status: '', since: '', until: '' }

function params (f: Filter) {
  return {
    network: f.network || undefined,
    direction: (f.direction || undefined) as 'incoming' | 'outgoing' | 'self' | undefined,
    status: f.status ? f.status.split(',') : undefined,
    since: f.since ? new Date(f.since + 'T00:00:00').toISOString() : undefined,
    until: f.until ? new Date(f.until + 'T23:59:59.999').toISOString() : undefined,
  }
}

export function History () {
  const [networks, setNetworks] = useState<NetworkInfo[]>([])
  const [draft, setDraft] = useState<Filter>(EMPTY)
  const [filter, setFilter] = useState<Filter>(EMPTY)
  const [items, setItems] = useState<Transaction[]>([])
  const [total, setTotal] = useState(0)
  const [cursor, setCursor] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState<string | null>(null)

  useEffect(() => { extra.networks().then(setNetworks).catch(() => {}) }, [])

  async function page (f: Filter, after: string | null) {
    setBusy(true); setError(null)
    try {
      const p = await api.history({ ...params(f), limit: 25 }, after ?? undefined)
      setItems(prev => after ? [...prev, ...p.items] : p.items)
      setTotal(p.total); setCursor(p.next_cursor ?? null)
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }

  useEffect(() => { void page(filter, null) }, [filter])

  async function exportCsv () {
    setError(null)
    try {
      const q = new URLSearchParams()
      for (const [k, v] of Object.entries(params(filter))) if (v !== undefined) q.set(k, Array.isArray(v) ? v.join(',') : v)
      const blob = await extra.exportCsv(q.toString())
      const a = document.createElement('a')
      a.href = URL.createObjectURL(blob); a.download = 'transactions.csv'; a.click()
      setTimeout(() => URL.revokeObjectURL(a.href), 5000)
    } catch (e) { setError(errorText(e)) }
  }

  const set = (k: keyof Filter) => (e: { target: { value: string } }) => setDraft({ ...draft, [k]: e.target.value })

  return <>
    <div className="page-head"><h1>Transaction history</h1><button className="ghost" onClick={() => void exportCsv()}>Export CSV</button></div>
    <form className="filters" onSubmit={e => { e.preventDefault(); setFilter(draft) }}>
      <select value={draft.network} onChange={set('network')} aria-label="Network">
        <option value="">All networks</option>
        {networks.map(n => <option key={n.key} value={n.key}>{n.name}</option>)}
      </select>
      <select value={draft.direction} onChange={set('direction')} aria-label="Type">
        <option value="">Sent and received</option><option value="outgoing">Sent</option><option value="incoming">Received</option><option value="self">To self</option>
      </select>
      <select value={draft.status} onChange={set('status')} aria-label="Status">
        <option value="">Any status</option><option value="FINALIZED">Completed</option><option value="PENDING,CONFIRMED">In progress</option>
        <option value="FAILED,DROPPED,REPLACED">Failed / not sent</option>
      </select>
      <label className="inline">From <input type="date" value={draft.since} onChange={set('since')} /></label>
      <label className="inline">To <input type="date" value={draft.until} onChange={set('until')} /></label>
      <button className="primary">Apply</button>
      <button type="button" className="link" onClick={() => { setDraft(EMPTY); setFilter(EMPTY) }}>Clear</button>
    </form>
    <ErrorBox>{error}</ErrorBox>
    <section className="panel">
      <p className="muted small">{total} transaction{total === 1 ? '' : 's'}. Statuses are verified against the blockchain; click a row for the on-chain details.</p>
      <TxTable items={items} onOpen={setOpen} empty={busy ? 'Loading…' : 'No transactions match.'} />
      {cursor && <button className="ghost" onClick={() => void page(filter, cursor)} disabled={busy}>{busy ? 'Loading…' : 'Load more'}</button>}
    </section>
    {open && <TxModal id={open} onClose={() => setOpen(null)} />}
  </>
}
