# Try it with real wallets (testnet)

A 15-minute walk-through that proves the last part of the system by hand: a real USDT transfer
signed in a real browser wallet, verified on chain and shown in the dashboard. Everything uses
testnets, so the tokens have no value.

## 0. Start everything

```bash
docker compose up -d postgres redis
docker compose --profile app up -d --build     # API on :8000 + verification, listener, reconciliation, monitor
cd clients/web && npm install && npm run dev   # dashboard on http://localhost:5173
```

If port 8000 is taken on your machine, publish the API elsewhere and point the dashboard at it:
`API_URL=http://127.0.0.1:8010 npm run dev`.

The listener must run: it is what detects incoming transfers. The dashboard warns when it doesn't.

## 1. Wallets

* **Ethereum (Sepolia):** install MetaMask in Chrome. Settings → Advanced → Show test networks,
  then select **Sepolia**.
* **TRON (Nile):** install TronLink. Settings → Node → select **Nile Testnet**.

Use a fresh wallet for testing, never one that holds real funds.

## 2. Test funds (you need both the network coin for fees and test USDT)

| Network | Fee coin | Test USDT contract the app accepts | Where to look |
|---|---|---|---|
| Sepolia | Sepolia ETH (any Sepolia faucet) | `0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0` | Testnet faucets that hand out test stablecoins, e.g. the Aave testnet faucet |
| Nile | Nile TRX | `TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf` | The Nile faucet at nileex.io, or the `!nile_usdt <address>` command of TRON's faucet bot (see TRON's "Getting testnet tokens" docs) |

**Check the contract address** of what the faucet sends against this table. The app only counts
these exact contracts (they are pinned in `clients/typescript/src/pinned.ts`); a token with the
same name at another address is ignored on purpose, and shows as a balance of 0.

If the faucet you can use sends a different test-USDT contract, that is fine for testing: an
admin registers it through the token workflow (runbook §4: add, verify against the explorer,
enable), and a developer adds the same contract to `pinned.ts`. Both are required; the
dashboard refuses to sign for a contract that is not pinned.

Faucets usually ask for a captcha, so this step is yours to do.

## 3. In the dashboard

1. **Create an account** and sign in.
2. **Wallets** → pick *Ethereum Sepolia* → **Connect MetaMask**. Approve the connection, then sign
   the message. Signing is free and moves nothing. The address shows **Ownership verified** and
   its USDT balance, with the block it was read at. Repeat for *TRON Nile* with TronLink.
3. **Dashboard:** the balance cards should match what MetaMask / TronLink show.
4. **Send:** choose the source, enter a recipient (a second test wallet is ideal) and an amount
   such as `1`. **Review transfer** checks your on-chain balance and the fee. **Sign in
   MetaMask/TronLink**: the wallet must show the same recipient and amount; approve it.
5. Watch the status: *Sending…* → *Confirmed* → *Completed*. Completed means final on chain
   (Ethereum's finalized checkpoint, about 13–15 minutes on Sepolia; TRON's solidified block,
   about a minute). The block-explorer link proves it independently.
6. If the recipient is a second wallet connected to another account, it sees the transfer under
   **Received** without doing anything: that is the listener at work.

## 4. Then run the automated proof

The acceptance suite's outgoing-transfer test uses the demo wallet in
`clients/typescript/demo.seed`. Fund its addresses the same way (see the BLOCKED lines in
[acceptance-report.md](acceptance-report.md)), then:

```bash
uv run python scripts/acceptance_report.py
```

## What to expect if something is wrong

| You see | Meaning |
|---|---|
| "On-chain balance is 0.00 USDT" on Review | The source address holds none of the pinned test token |
| "not enough ETH/TRX for the fee" | Get fee coin from the faucet |
| "Refused before signing: …" | The server's prepared transfer didn't match what you typed. Nothing was signed. Report it. |
| "TronLink is on … Switch it to the Nile testnet" | Select the Nile node in TronLink |
| Status **Failed** with a reason | The chain rejected or reverted it; it is never shown as success |
| Status **Not sent** | Never mined (e.g. dropped for a low fee). Prepare again. |
