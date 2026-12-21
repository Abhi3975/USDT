import { useCallback, useEffect, useState, type ReactNode } from 'react'
import type { Transaction, TxStatus } from '@client/types.ts'
import { errorText, extra, type TxDetail } from './api.ts'

export function useLoad<T> (fn: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const load = useCallback(async () => {
    setLoading(true); setError(null)
    try { setData(await fn()) } catch (e) { setError(errorText(e)) } finally { setLoading(false) }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)
  useEffect(() => { void load() }, [load])
  return { data, error, loading, reload: load }
}

export const short = (s: string | null | undefined, n = 6) => !s ? '—' : s.length <= 2 * n + 1 ? s : `${s.slice(0, n)}…${s.slice(-4)}`

export function fmtTime (iso: string | null | undefined) {
  if (!iso) return '—'
  return new Date(iso).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

/** Add decimal strings exactly (bigint), for totals shown to the user. */
export function addAmounts (a: string, b: string, decimals: number): string {
  const toRaw = (s: string) => {
    const [i, f = ''] = s.split('.')
    return BigInt(i + f.padEnd(decimals, '0').slice(0, decimals))
  }
  const raw = toRaw(a) + toRaw(b)
  const str = raw.toString().padStart(decimals + 1, '0')
  const int = str.slice(0, str.length - decimals); const frac = str.slice(str.length - decimals).replace(/0+$/, '')
  return frac ? `${int}.${frac}` : int
}

export function groupDigits (amount: string) {
  const [i, f = ''] = amount.split('.')
  const g = i.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
  return `${g}.${f.padEnd(2, '0')}`
}

const STATUS_TEXT: Record<TxStatus, string> = {
  CREATED: 'Draft', PENDING: 'Sending…', CONFIRMED: 'Confirmed', FINALIZED: 'Completed',
  FAILED: 'Failed', DROPPED: 'Not sent', REPLACED: 'Replaced',
}

export function StatusBadge ({ tx }: { tx: Pick<Transaction, 'status' | 'confirmations'> }) {
  const label = STATUS_TEXT[tx.status] ?? tx.status
  return <span className={`badge s-${tx.status.toLowerCase()}`} title={tx.status}>
    {label}{tx.status === 'CONFIRMED' ? ` · ${tx.confirmations}` : ''}
  </span>
}

export function ClassBadge ({ c }: { c: string }) {
  if (c === 'test_token') return <span className="badge muted" title="Testnet token with no monetary value">Test token · no value</span>
  if (c === 'bridged_pegged') return <span className="badge warn" title="Not issued by Tether">Pegged · not Tether-issued</span>
  return <span className="badge ok">Issued by Tether</span>
}

export function ErrorBox ({ children }: { children: ReactNode }) {
  return children ? <div className="error" role="alert">{children}</div> : null
}

export function Copy ({ text }: { text: string }) {
  const [done, setDone] = useState(false)
  return <button className="link small" type="button" onClick={() => { void navigator.clipboard.writeText(text); setDone(true); setTimeout(() => setDone(false), 1200) }}>
    {done ? 'Copied' : 'Copy'}
  </button>
}

export function directionText (d: Transaction['direction']) {
  return d === 'incoming' ? 'Received' : d === 'outgoing' ? 'Sent' : d === 'self' ? 'To self' : '—'
}

export function TxTable ({ items, onOpen, empty = 'No transactions yet.' }: { items: Transaction[]; onOpen: (id: string) => void; empty?: string }) {
  if (!items.length) return <p className="muted pad">{empty}</p>
  return <div className="table-wrap"><table>
    <thead><tr><th>Date</th><th>Network</th><th>Type</th><th>Counterparty</th><th className="num">Amount</th><th>Status</th><th>Tx hash</th></tr></thead>
    <tbody>{items.map(t => {
      const other = t.direction === 'incoming' ? t.from_address : t.to_address
      return <tr key={t.id} onClick={() => onOpen(t.id)} className="clickable">
        <td>{fmtTime(t.created_at)}</td>
        <td>{t.network}</td>
        <td className={`dir-${t.direction ?? 'none'}`}>{directionText(t.direction)}</td>
        <td className="mono">{short(other)}</td>
        <td className="num mono">{t.amount ? `${groupDigits(t.amount)} ${t.token?.symbol ?? ''}` : '—'}</td>
        <td><StatusBadge tx={t} /></td>
        <td className="mono" onClick={e => e.stopPropagation()}>
          {t.tx_hash ? (t.explorer_url ? <a href={t.explorer_url} target="_blank" rel="noreferrer noopener">{short(t.tx_hash, 8)}</a> : short(t.tx_hash, 8)) : '—'}
        </td>
      </tr>
    })}</tbody>
  </table></div>
}

export function TxModal ({ id, onClose }: { id: string; onClose: () => void }) {
  const { data: t, error } = useLoad<TxDetail>(() => extra.transaction(id), [id])
  useEffect(() => {
    const k = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', k); return () => window.removeEventListener('keydown', k)
  }, [onClose])
  return <div className="modal-bg" onClick={onClose}>
    <div className="modal" onClick={e => e.stopPropagation()} role="dialog" aria-modal="true">
      <div className="modal-head"><h3>Transaction</h3><button className="link" onClick={onClose} aria-label="Close">✕</button></div>
      <ErrorBox>{error}</ErrorBox>
      {!t && !error && <p className="muted">Loading…</p>}
      {t && <>
        <dl className="kv">
          <dt>Status</dt><dd><StatusBadge tx={t} /> {t.is_final ? <span className="muted small">final</span> : <span className="muted small">not final yet</span>}</dd>
          <dt>Network</dt><dd>{t.network}</dd>
          <dt>Amount</dt><dd className="mono">{t.amount ? `${groupDigits(t.amount)} ${t.token?.symbol ?? ''}` : '—'} {t.token && <ClassBadge c={t.token.classification} />}</dd>
          <dt>From</dt><dd className="mono break">{t.from_address ?? '—'}</dd>
          <dt>To</dt><dd className="mono break">{t.to_address ?? '—'}</dd>
          <dt>Tx hash</dt><dd className="mono break">{t.tx_hash ?? '—'} {t.tx_hash && <Copy text={t.tx_hash} />}</dd>
          <dt>Block</dt><dd>{t.block_number ?? '—'} {t.block_time && <span className="muted small">({fmtTime(t.block_time)})</span>}</dd>
          <dt>Confirmations</dt><dd>{t.confirmations} <span className="muted small">({t.finality})</span></dd>
          {t.failure_reason && <><dt>Reason</dt><dd className="bad">{t.failure_reason}</dd></>}
        </dl>
        {t.explorer_url && <p><a href={t.explorer_url} target="_blank" rel="noreferrer noopener">View on the block explorer ↗</a></p>}
        {!!t.events?.length && <>
          <h4>Token transfers in this transaction (as logged on chain)</h4>
          <table className="compact"><thead><tr><th>#</th><th>From</th><th>To</th><th className="num">Amount</th></tr></thead>
            <tbody>{t.events.map(e => <tr key={e.log_index} className={e.removed ? 'removed' : ''}>
              <td>{e.log_index}</td><td className="mono">{short(e.from_address)}</td><td className="mono">{short(e.to_address)}</td>
              <td className="num mono">{groupDigits(e.amount)}{e.removed ? ' (reorged out)' : ''}</td></tr>)}</tbody></table>
        </>}
        {!!t.history?.length && <>
          <h4>Status history</h4>
          <ol className="timeline">{t.history.map((h, i) => <li key={i}>
            <b>{h.to_status}</b> <span className="muted small">{fmtTime(h.at)}</span>{h.reason && <div className="small">{h.reason}</div>}
          </li>)}</ol>
        </>}
      </>}
    </div>
  </div>
}
