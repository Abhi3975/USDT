# Web dashboard

A browser front end for the non-custodial USDT backend. Everything it shows is read from the
blockchain through the backend; it has no balances or transfers of its own.

| Screen | What it does |
|---|---|
| Sign in / Create account | The backend's own auth (`/auth/*`). Tokens live in `sessionStorage`. |
| Dashboard | USDT balance per network, summed over your **verified** addresses and read on chain at a stated block. Received and sent totals count completed (final) transfers only. Network or indexer problems show as warnings, and an unreadable network shows "Unavailable", never 0. |
| Wallets | Connect MetaMask (Ethereum) or TronLink (TRON) and prove ownership by signing the backend's one-time message. Shows each address's on-chain balance and which provider and block it came from. |
| Send | `prepare` (the backend checks recipient, token, on-chain balance and fee) → review → `checkPrepared` (the reference client's hard stop: the transfer must match exactly what you typed, on a pinned token contract) → signed and broadcast **in your wallet** → `submit` → status tracked until final. |
| History | Filters (network, type, status, dates), cursor paging, CSV export, and a detail view with the token transfers as logged on chain and the status history. |

The site never asks for a recovery phrase or private key. The transfer sent to the wallet is
rebuilt in the browser from the values you typed; the server's calldata is not forwarded blindly.

## Run

Start the backend first (see the main README). Then:

```bash
cd clients/web
npm install
npm run dev            # http://localhost:5173
```

The dev server proxies `/api` to `http://127.0.0.1:8000`. Point it elsewhere with
`API_URL=http://127.0.0.1:8010 npm run dev`.

Start the listener and verification workers too, or the dashboard warns that incoming
transfers may show late (and they will not be detected until the listener runs).

## Build

```bash
npm run build          # type-checks, then writes dist/
```

Serve `dist/` from the same origin as the API (a reverse proxy routing `/api` to the backend), or
add the site's origin to `CORS_ORIGINS` on the backend.

## Wallets

* **Ethereum networks:** any EIP-1193 wallet (MetaMask). The page asks the wallet to switch to the
  network's chain id before sending.
* **TRON networks:** TronLink. Select the matching node in TronLink (Mainnet, or the Nile testnet)
  before connecting; the page refuses if TronLink is on a different network.
* Test tokens are labelled "Test token · no value". BSC is not offered until it is approved,
  and would be labelled "pegged, not issued by Tether".

## Code

`src/` holds the screens. API calls, pinned token contracts, unit handling and the pre-sign check come
from the tested reference client in `../typescript/src` (Vite alias `@client`).
