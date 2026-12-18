# Reference client (TypeScript)

What a mobile app needs in order to use the backend without giving it custody, in one small
package:

| File | What it does |
|---|---|
| `src/api.ts` | `UsdtApi`: every endpoint the app uses; single-flight token refresh; typed `ApiError` with the request id |
| `src/wallet.ts` | `LocalWallet`: create / restore a self-custody wallet with Tether WDK; sign ownership challenges; build, sign and broadcast transfers **on the device** |
| `src/checks.ts` | `checkPrepared`: decode the backend's prepared transfer and refuse to sign unless it is exactly what the user asked for |
| `src/pinned.ts` | Token contracts the app itself trusts |
| `src/units.ts`, `src/tron-address.ts` | Decimal-string money and TRON address helpers (no floats, no TronWeb) |
| `examples/demo.ts` | Full walk-through against a running backend on Sepolia and Nile |

```bash
npm install
npm test           # unit tests, tampered-response tests, backend contract fixtures
npm run typecheck
BACKEND_URL=http://localhost:8000 npm run demo            # dry run
BACKEND_URL=http://localhost:8000 npm run demo -- --send  # broadcasts 1 test USDT per network
```

`--send` needs test funds on the demo addresses it prints: Sepolia ETH and the Sepolia test USDT
from the Aave faucet; Nile TRX and Nile USDT from the Nile faucet. The demo keeps its recovery
phrase in `demo.seed` (git-ignored) so the same addresses can be funded once. Never do that with
a real wallet.

Runs on Node 22.6+ (`--experimental-strip-types`, no build step). In React Native, copy `src/`
and swap the WDK imports for `@tetherto/wdk-react-native-provider`. See
[`docs/mobile-integration.md`](../../docs/mobile-integration.md).
