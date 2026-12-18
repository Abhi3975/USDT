# Mobile integration guide

How a mobile app (iOS / Android) uses this backend without ever giving it custody of anything.

A working reference client lives in [`clients/typescript`](../clients/typescript). Its code is
tested; the snippets below come from it unless marked *illustrative*.

```bash
cd clients/typescript && npm install
npm test                                       # unit tests + backend contract fixtures
BACKEND_URL=http://localhost:8000 npm run demo # live walk-through on Sepolia and Nile
```

The machine-readable API is in [`docs/openapi.json`](openapi.json). Regenerate it with
`uv run python scripts/export_openapi.py`; it can feed a typed client generator.

---

## 1. The rules the app must keep

| Rule | Why |
|---|---|
| The recovery phrase and private keys never leave the device. They are not sent to the backend, analytics, crash reports or logs. | The backend is non-custodial by design. It has no endpoint that accepts a key, and must never get one. |
| Every transaction is built and signed on the device (or in the user's external wallet). | The backend never signs. |
| Before signing, the app decodes what it is about to sign and compares it with what the user typed (§6). | A compromised or impersonated backend must not be able to redirect funds. |
| The app ships its own pinned list of token contracts (`src/pinned.ts`). | Never sign a call to a contract just because a server response named it. |
| Balances and statuses shown are the backend's chain-derived values. The app never shows a balance it computed itself. | The blockchain is the source of truth. "Sent" is not the same as "confirmed". |
| Amounts are decimal strings end to end. Never use JavaScript `number` or floats for money. | `0.1 + 0.2`. USDT has 6 decimals; BSC-USD has 18. |
| Pegged tokens are labelled as such (e.g. BSC-USD: "pegged, issued by Binance, not Tether"). | Client spec requirement; use `token.classification` and `token.issuer`. |

## 2. Overall flow

```
 Device                                      Backend                        Chain
 ──────                                      ───────                        ─────
 create / restore wallet (WDK)
 register / login ─────────────────────────▶ tokens (JWT + rotating refresh)
 POST /wallets/connect ────────────────────▶ one-time message
 sign message on device
 POST /wallets/verify-ownership ───────────▶ recovers signer, marks address VERIFIED
 GET  /wallets/{id}/balances ──────────────▶ reads balanceOf at a block ─────▶
 POST /transactions/prepare ───────────────▶ checks balance + fee, returns
                                             unsigned call (review only)
 checkPrepared()  ── mismatch? STOP
 build + sign + broadcast on device ───────────────────────────────────────▶ tx
 POST /transactions/submit (hash) ─────────▶ verifies receipt + Transfer logs
 poll GET /transactions/{id}, or
 read history / notifications ◀───────────── listener + worker move it to
                                             CONFIRMED → FINALIZED (or FAILED…)
```

## 3. Authentication

* `POST /auth/register`, then `POST /auth/login` with a `device` object. Generate the
  `device_id` once per install and keep it in secure storage; users see their sessions per device
  under `GET /users/me/sessions` and can revoke them.
* **Access tokens** are short-lived. **Refresh tokens rotate on every use.** If an old refresh
  token is used again, the backend treats it as theft and ends the session. So:
  * keep both tokens in the **iOS Keychain / Android Keystore** (e.g. `react-native-keychain`,
    `expo-secure-store`), never `AsyncStorage`;
  * run **one refresh at a time**. Concurrent 401s must share one refresh call
    (`UsdtApi.refreshOnce`); otherwise two parallel refreshes log the user out;
  * a refused refresh means "sign in again". Clear the tokens.
* `POST /auth/logout` (`{"all_devices": true}` signs out everywhere).
* Every response carries `X-Request-ID`. Show it in support screens; you may also send your own
  (8–64 chars of `A-Z a-z 0-9 . _ -`).

## 4. Wallets

### 4a. A wallet created in the app (recommended: Tether WDK)

```ts
import { LocalWallet } from './src/wallet.ts'

const phrase = LocalWallet.createSeedPhrase(12)  // show once; user writes it down
const wallet = LocalWallet.restore(phrase, { evm: { ethereum: RPC_ETH }, tron: { tron: RPC_TRON } })
await wallet.address('evm')   // m/44'/60'/0'/0/0   0x…
await wallet.address('tron')  // m/44'/195'/0'/0/0  T…
```

* Packages: `@tetherto/wdk-wallet-evm`, `@tetherto/wdk-wallet-tron` (React Native:
  `@tetherto/wdk-react-native-provider`). They are **beta**; pin exact versions and re-run the
  client tests on every upgrade.
* One phrase gives the same addresses on every chain and on every restore (tested).
* **Backup UX:** show the words once, with screenshots blocked (`FLAG_SECURE` on Android, a
  blurred snapshot on iOS); make the user confirm a few words; never copy the phrase to the
  clipboard automatically.
* **Storage:** encrypt the phrase with a key from the Secure Enclave / StrongBox, gated by
  biometrics. Call `wallet.dispose()` when the app goes to the background.
* **Restore:** `LocalWallet.restore(phrase)` validates the BIP-39 checksum and tolerates extra
  spaces and capitals.
* Register the addresses with `wallet_type: "created"`.

*Native alternative:* Trust Wallet Core (`HDWallet`, `CoinType.ethereum` / `.tron`,
`EthereumMessageSigner`, `TronMessageSigner`). Whatever library signs, the backend's
`/wallets/verify-ownership` is the judge; test against it before release.

### 4b. An existing external wallet (*illustrative*)

**EVM via WalletConnect** (Reown AppKit, `@reown/appkit-react-native`):

```ts
const sig = await provider.request({ method: 'personal_sign',
  params: [ethers.hexlify(ethers.toUtf8Bytes(challenge.message)), address] })
```

**TRON via TronLink** (`@tronweb3/tronwallet-adapter-tronlink`, or WalletConnect for TRON):

```ts
const sig = await adapter.signMessage(challenge.message)   // TIP-191 signMessageV2
```

Register these with `wallet_type: "connected"` and `provider: "walletconnect"` / `"tronlink"`.

### 4c. Proving ownership (both kinds)

```ts
const ch = await api.connectWallet({ network: 'tron', address, wallet_id, wallet_type: 'created' })
const signature = await wallet.signChallenge('tron', ch.message)   // sign ch.message byte for byte
const w = await api.verifyOwnership(ch.challenge_id, signature)     // address → "verified"
```

* Pass `wallet_id` to add a second chain's address to the same wallet.
* Challenges expire (`challenge_expired`, 410) and are single-use (`challenge_used`). After
  repeated bad signatures a challenge locks (`challenge_locked`, 429); request a new one.
* **Only verified addresses count.** Balances, history visibility, `prepare` and the listener
  ignore unverified ones.

## 5. Balances and tokens

* `GET /networks` and `GET /tokens` return only what the backend has **verified and enabled**.
  Show only tokens that are both enabled there **and** in the app's pinned list.
* `GET /wallets/{id}/balances` reads `balanceOf` on chain at a stated `block_number`. Display
  `balance` (already formatted, no floats). Use `balance_raw` for arithmetic.
* Label each balance with `token_classification`:
  * `tether_issued` → "USDT (TRON)", "USDT (Ethereum)";
  * `bridged_pegged` → must say pegged and name the issuer;
  * `test_token` → "Test token, no value".
* `GET /blockchain/health`: if a network's `status` is `down`, show balances as unavailable,
  never as zero. If `indexer.status` is `lagging` or `stalled`, warn that incoming transfers may
  show late.

## 6. Sending USDT

```ts
const key = crypto.randomUUID()                       // once per "Send" tap; reuse on retries
const prepared = await api.prepare({ network, wallet_id, token_contract, to_address, amount }, key)
const checked = checkPrepared(prepared, { network, from: myAddress, to: to_address, amount, tokenContract: token_contract })
// confirm screen: prepared.amount, checked.to, network, prepared.fee.fee + symbol, warnings
const hash = await wallet.send(network, checked)      // built, signed and broadcast ON THE DEVICE
const tx = await api.submit({ network, wallet_id, transaction_hash: hash, intent_id: prepared.intent_id })
await api.waitForFinal(tx.id, { onUpdate: t => render(t.status) })
```

**`prepare`** checks the recipient format, token approval, on-chain balance and fee
(`fee.sufficient`, `warnings`). It records an intent that expires after `expires_at`. The
`Idempotency-Key` header makes retries safe: the same key with the same body returns the same
intent; the same key with a different body is refused (`idempotency_key_reused`).

**`checkPrepared`** (`src/checks.ts`) is a hard stop. It refuses:
* a token not in the pinned list;
* a different contract, chain id or sender;
* a function other than `transfer(address,uint256)`;
* any native value attached;
* an encoded recipient or amount that differs from what the user typed, even by one base unit;
* an expired intent.

It is tested against tampered responses and against real `prepare` output
(`tests/test_client_contract.py` writes the fixtures, so a backend change that breaks the client
fails CI).

**Signing:** with a created wallet, `LocalWallet.send` builds the transfer itself from the
checked values. The server's `unsigned_transaction` is used for review only. With an external
wallet, pass the checked fields:

```ts
// EVM, WalletConnect (illustrative)
await provider.request({ method: 'eth_sendTransaction', params: [{ from, to: u.to, data: u.data, value: '0x0', gas: u.gas_limit }] })
// TRON, TronLink (illustrative)
const { transaction } = await tronWeb.transactionBuilder.triggerSmartContract(
  u.contract_address, 'transfer(address,uint256)', { feeLimit: u.fee_limit, callValue: 0 },
  [{ type: 'address', value: checked.to }, { type: 'uint256', value: checked.amountRaw.toString() }], u.owner_address)
const signed = await adapter.signTransaction(transaction)
await tronWeb.trx.sendRawTransaction(signed)
```

**`submit`** right after broadcasting, with the `intent_id`. If the app dies first, the
listener still finds the transfer on chain and it appears in history. Submitting the same hash
twice is harmless.

## 7. Statuses: what to show

| Status | Meaning | Show |
|---|---|---|
| `CREATED` | Prepared, not broadcast | Draft. Expires. |
| `PENDING` | Hash known, not yet in a block | "Sending…" (spinner) |
| `CONFIRMED` | In a block, verified, not final yet | "Confirmed (n confirmations)". Funds not final yet. |
| `FINALIZED` | Past finality (Ethereum `finalized` tag; TRON solidified) | "Completed" ✓ |
| `FAILED` | Reverted, or not the expected transfer (`failure_reason`) | "Failed": show the reason |
| `DROPPED` | Never mined within the window | "Not sent": offer to try again (prepare anew) |
| `REPLACED` | Another transaction used the same nonce | "Replaced" |

* Treat a transaction as done only when `is_final` is true.
* `CONFIRMED` can still go back to `PENDING` after a reorg; render whatever the backend says.
* Link `explorer_url` for users who want proof.
* Polling: `waitForFinal` backs off from 3 s to 30 s. Stop when `is_final` is true or the screen
  closes. The backend keeps verifying without the app.

## 8. History and notifications

* `GET /transactions`:
  * filters: `network`, `status=PENDING,CONFIRMED`, `direction=incoming|outgoing|self`, `token`,
    `wallet_id`, `since`, `until`;
  * paging: pass back `next_cursor`. It never duplicates or skips rows while new ones arrive.
    `allHistory()` iterates everything.
* `GET /transactions/export` returns CSV for users who want a statement.
* `GET /notifications` (`unread`, `?unread_only=true`), `POST /notifications/{id}/read`,
  `/notifications/read-all`. Events: `transaction.confirmed`, `.finalized`, `.failed`,
  `.dropped`, `.replaced`.
* **Push notifications (FCM / APNs) are not wired yet.** They need the client's Firebase and
  Apple keys. Until then, refresh the feed when the app opens and on pull-to-refresh.
* `GET /users/me/security-events` gives login history and wallet changes, for a "Security" screen.

## 9. Errors

Every error is `{"error": {"code", "message", "details"}}`. Branch on `code`, never on `message`.

| Code | HTTP | App action |
|---|---|---|
| `unauthorized`, `session_expired`, `session_revoked`, `invalid_token` | 401 | Refresh once, else sign in |
| `refresh_token_reused`, `invalid_refresh_token` | 401 | Sign in again (session ended) |
| `rate_limited` | 429 | Wait `Retry-After` seconds, then retry |
| `validation_error` | 422 | Bug or bad input; `details` lists the fields |
| `invalid_address`, `invalid_recipient`, `self_transfer` | 422 | Fix the recipient |
| `invalid_amount`, `too_many_decimals`, `insufficient_balance` | 422 | Fix the amount |
| `transfer_would_fail` | 422 | The chain rejects it (e.g. frozen address); don't sign |
| `token_not_approved`, `unsupported_network` | 422 | Hide that token or network |
| `intent_expired` | 410 | Prepare again |
| `intent_used`, `intent_mismatch`, `idempotency_key_reused` | 409 / 422 | Prepare again with a new key |
| `address_not_verified`, `no_address_on_network`, `wallet_disconnected` | 409 | Run the ownership proof |
| `address_already_registered` | 409 | Already in one of this user's wallets; use that wallet |
| `challenge_expired`, `challenge_used`, `challenge_locked`, `signature_invalid` | 410 / 409 / 429 / 400 | Request a new challenge |
| `hash_already_submitted` | 409 | That hash belongs to another account |
| `chain_unavailable`, `network_not_configured` | 503 | "Network unavailable", retry later; never show zero |
| `not_found` | 404 | Item doesn't exist or isn't yours |

## 10. Release checklist

- [ ] No recovery phrase, private key or full signature in logs, analytics or crash reports
- [ ] Phrase encrypted with a hardware-backed key behind biometrics; screenshots blocked on phrase screens
- [ ] Tokens in Keychain / Keystore; single-flight refresh
- [ ] `checkPrepared` runs before every signature, and failures block signing
- [ ] Pinned token list matches Tether's published contracts; no BSC unless approved and labelled as pegged
- [ ] TLS everywhere (certificate pinning for the API is recommended)
- [ ] Mainnet build points at the production API and mainnet RPCs; test builds show a TESTNET banner
- [ ] Wallet libraries pinned to exact versions; client tests pass on upgrade
