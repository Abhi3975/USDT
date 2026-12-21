import { useEffect, useState } from 'react'
import { api, tokens } from './api.ts'
import { Dashboard } from './pages/Dashboard.tsx'
import { History } from './pages/History.tsx'
import { Login } from './pages/Login.tsx'
import { Send } from './pages/Send.tsx'
import { Wallets } from './pages/Wallets.tsx'

const PAGES = { dashboard: 'Dashboard', wallets: 'Wallets', send: 'Send', history: 'History' } as const
type Page = keyof typeof PAGES

function pageFromHash (): Page {
  const h = location.hash.replace('#/', '') as Page
  return h in PAGES ? h : 'dashboard'
}

export function App () {
  const [signedIn, setSignedIn] = useState<boolean | null>(null)
  const [me, setMe] = useState<{ email: string; full_name: string | null } | null>(null)
  const [page, setPage] = useState<Page>(pageFromHash)

  useEffect(() => {
    const check = async () => {
      if (!(await tokens.get())) { setSignedIn(false); setMe(null); return }
      try { setMe(await api.me()); setSignedIn(true) } catch { await tokens.set(null) }
    }
    void check()
    window.addEventListener('usdt-session', check)
    const onHash = () => setPage(pageFromHash())
    window.addEventListener('hashchange', onHash)
    return () => { window.removeEventListener('usdt-session', check); window.removeEventListener('hashchange', onHash) }
  }, [])

  const go = (p: string) => { location.hash = '#/' + p }

  if (signedIn === null) return <div className="auth-page"><p className="muted">Loading…</p></div>
  if (!signedIn) return <Login />

  return <div className="shell">
    <header className="top">
      <div className="brand"><span className="logo">₮</span> USDT Wallet</div>
      <nav>{(Object.keys(PAGES) as Page[]).map(p =>
        <a key={p} href={'#/' + p} className={p === page ? 'on' : ''}>{PAGES[p]}</a>)}</nav>
      <div className="who"><span className="muted small">{me?.email}</span><button className="ghost" onClick={() => void api.logout()}>Log out</button></div>
    </header>
    <main>
      {page === 'dashboard' && <Dashboard name={me?.full_name ?? ''} go={go} />}
      {page === 'wallets' && <Wallets />}
      {page === 'send' && <Send />}
      {page === 'history' && <History />}
    </main>
    <footer className="muted small">Self-custody: this site never sees your recovery phrase or keys. Balances and statuses come from the blockchain.</footer>
  </div>
}
