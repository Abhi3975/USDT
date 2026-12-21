import { useState } from 'react'
import { api, errorText } from '../api.ts'
import { connectAccount, hasMetaMask, hasTronLink, signChallenge } from '../browser-wallets.ts'
import { loadBalances, loadContext } from '../data.ts'
import { ClassBadge, Copy, ErrorBox, groupDigits, useLoad } from '../ui.tsx'

async function load () {
  const ctx = await loadContext()
  const balances = await loadBalances(ctx.wallets)
  return { ...ctx, balances }
}

export function Wallets () {
  const { data, error, reload } = useLoad(load)
  const [network, setNetwork] = useState('')
  const [target, setTarget] = useState('')
  const [step, setStep] = useState<string | null>(null)
  const [fail, setFail] = useState<string | null>(null)

  const nets = data?.networks ?? []
  const net = nets.find(n => n.key === network) ?? nets[0]
  const family = net?.family
  const walletName = family === 'evm' ? 'MetaMask' : 'TronLink'
  const installed = family === 'evm' ? hasMetaMask() : hasTronLink()

  async function connect () {
    if (!net) return
    setFail(null)
    try {
      setStep(`Waiting for ${walletName}: choose the account to connect…`)
      const address = await connectAccount(net.family, net.key)
      setStep('Asking the server for a one-time ownership message…')
      const ch = await api.connectWallet({
        network: net.key, address, wallet_type: 'connected', provider: net.family === 'evm' ? 'metamask' : 'tronlink',
        ...(target ? { wallet_id: target } : {}),
      })
      setStep(`Sign the message in ${walletName}. Signing a message costs nothing and moves no funds.`)
      const sig = await signChallenge(net.family, net.key, ch.address, ch.message)
      setStep('Checking the signature…')
      await api.verifyOwnership(ch.challenge_id, sig)
      setStep(null)
      await reload()
    } catch (e) { setStep(null); setFail(errorText(e)) }
  }

  return <>
    <div className="page-head"><h1>Wallets</h1></div>
    <ErrorBox>{error}</ErrorBox>

    <section className="panel">
      <h2>Connect a wallet</h2>
      <p className="muted small">You prove the address is yours by signing a one-time message in your wallet. Your recovery phrase and private key never leave it, and this site never asks for them.</p>
      <div className="row">
        <label>Network
          <select value={net?.key ?? ''} onChange={e => setNetwork(e.target.value)}>
            {nets.map(n => <option key={n.key} value={n.key}>{n.name}{n.is_testnet ? ' (testnet)' : ''}</option>)}
          </select>
        </label>
        <label>Add to
          <select value={target} onChange={e => setTarget(e.target.value)}>
            <option value="">A new wallet</option>
            {data?.wallets.filter(w => w.status === 'active').map(w => <option key={w.id} value={w.id}>{w.label ?? 'Wallet'} · {w.addresses.map(a => a.network).join(', ') || 'empty'}</option>)}
          </select>
        </label>
        <button className="primary" onClick={() => void connect()} disabled={!net || !!step || !installed}>Connect {walletName}</button>
      </div>
      {net && !installed && <p className="notice">{walletName} isn't installed in this browser. Install it, then reload this page.</p>}
      {step && <p className="notice">{step}</p>}
      <ErrorBox>{fail}</ErrorBox>
    </section>

    {data?.wallets.filter(w => w.status === 'active').map(w => {
      const wb = data.balances.find(b => b.wallet_id === w.id)
      return <section className="panel" key={w.id}>
        <div className="panel-head"><h2>{w.label ?? 'Wallet'}</h2><span className="muted small">{w.wallet_type === 'created' ? 'Created in the app' : 'Connected'}</span></div>
        {!w.addresses.length && <p className="muted">No addresses yet.</p>}
        {w.addresses.map(a => {
          const ab = wb?.addresses.find(x => x.network === a.network && x.address === a.address)
          return <div className="addr" key={a.id}>
            <div>
              <div className="muted small">{a.network}</div>
              <div className="mono break">{a.address} <Copy text={a.address} /></div>
            </div>
            <div className="addr-right">
              {a.verification_status === 'verified'
                ? <span className="badge ok">Ownership verified</span>
                : <span className="badge warn" title="Connect it again above and sign the message">Not verified · not counted</span>}
              {ab?.error && <div className="bad small">Balance unavailable: {ab.error.message}</div>}
              {ab?.balances.map(b => <div key={b.token_contract} className="bal">
                <b className="mono">{groupDigits(b.balance)} {b.token_symbol}</b> <ClassBadge c={b.token_classification} />
                <div className="muted small">block {b.block_number.toLocaleString()} via {b.provider}</div>
              </div>)}
            </div>
          </div>
        })}
      </section>
    })}
  </>
}
