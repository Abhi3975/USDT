import { useState, type FormEvent } from 'react'
import { api, errorText } from '../api.ts'
import { ErrorBox } from '../ui.tsx'

function deviceId () {
  let id = localStorage.getItem('usdt.device')
  if (!id) { id = crypto.randomUUID(); localStorage.setItem('usdt.device', id) }
  return id
}

export function Login () {
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [name, setName] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit (e: FormEvent) {
    e.preventDefault(); setError(null); setBusy(true)
    try {
      if (mode === 'register') await api.register(email, password, name || undefined)
      await api.login(email, password, { device_id: deviceId(), platform: 'web', device_name: navigator.platform || 'browser' })
    } catch (err) { setError(errorText(err)) } finally { setBusy(false) }
  }

  return <div className="auth-page">
    <form className="auth-card" onSubmit={submit}>
      <div className="brand big"><span className="logo">₮</span> USDT Wallet</div>
      <p className="muted small">Self-custody: your keys stay in your own wallet. Balances and transfers are read from the blockchain.</p>
      <div className="seg">
        <button type="button" className={mode === 'login' ? 'on' : ''} onClick={() => setMode('login')}>Sign in</button>
        <button type="button" className={mode === 'register' ? 'on' : ''} onClick={() => setMode('register')}>Create account</button>
      </div>
      {mode === 'register' && <label>Name<input value={name} onChange={e => setName(e.target.value)} autoComplete="name" /></label>}
      <label>Email<input type="email" required value={email} onChange={e => setEmail(e.target.value)} autoComplete="email" /></label>
      <label>Password<input type="password" required value={password} onChange={e => setPassword(e.target.value)}
        autoComplete={mode === 'login' ? 'current-password' : 'new-password'} minLength={mode === 'register' ? 10 : 1} /></label>
      {mode === 'register' && <p className="muted small">At least 10 characters, mixing letters with numbers or symbols.</p>}
      <ErrorBox>{error}</ErrorBox>
      <button className="primary" disabled={busy}>{busy ? 'Please wait…' : mode === 'login' ? 'Sign in' : 'Create account'}</button>
    </form>
  </div>
}
