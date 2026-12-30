<h1 align="center">DexScreener API Alternative for Solana: Self-Hosted Token Price and Liquidity</h1>

<p align="center">
  <b>Get any Solana token's price, liquidity and pools over HTTP, read straight from the chain by a server you run.</b><br>
  <sub>Python standard library only. Works on the public Solana RPC with no key, or on <a href="https://nolimitnodes.com/products/rpc-nodes">NoLimitNodes Solana RPC</a> for production traffic.</sub>
</p>

<p align="center">
  <a href="./LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/license-MIT-lightgrey?style=flat-square"></a>
  <a href="#quickstart"><img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-blue?style=flat-square"></a>
  <a href="#quickstart"><img alt="No dependencies" src="https://img.shields.io/badge/dependencies-none-green?style=flat-square"></a>
  <a href="./openapi.json"><img alt="OpenAPI 3.1" src="https://img.shields.io/badge/OpenAPI-3.1-green?style=flat-square"></a>
  <a href="https://nolimitnodes.com"><img alt="Powered by NoLimitNodes" src="https://img.shields.io/badge/powered%20by-NoLimitNodes-FBDE00?style=flat-square&labelColor=000000"></a>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#endpoints">Endpoints</a> ·
  <a href="#supported-dexes">DEXes</a> ·
  <a href="#how-the-price-is-calculated">Price method</a> ·
  <a href="#limits">Limits</a> ·
  <a href="#faq">FAQ</a>
</p>

---

> [!NOTE]
> Independent project, not affiliated with DexScreener, and it does not call DexScreener. It is read-only: it never signs transactions or asks for a private key. Nothing here is financial advice.

## What this is

A small HTTP server for apps, bots and dashboards that need Solana token prices without depending on a third-party price API. It finds a token's pools on each DEX, decodes the pool accounts and works out the price and liquidity itself.

## Quickstart

```bash
git clone https://github.com/no-limit-nodes/dexscreener-api-alternative
cd dexscreener-api-alternative
python3 server.py
```

Then ask for a token by its mint address:

```bash
curl "http://127.0.0.1:8080/tokens/DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263?limit=1"
```

A real response from 28 December 2026, shortened:

```json
{
  "mint": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
  "symbol": "Bonk",
  "price_usd": 1.8498521801692122e-06,
  "price_sol": 3.1541017021336244e-08,
  "liquidity_usd": 606742.5743854471,
  "fdv_usd": 162776197.4216523,
  "sol_usd": 58.649097425040566,
  "pool_count": 180,
  "pools": [
    {
      "address": "5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9",
      "dex": "orca-whirlpool",
      "quote_symbol": "SOL",
      "price_usd": 1.8498521801692122e-06,
      "quote_amount": 1009.3826336,
      "liquidity_usd": 203037.0290429032
    }
  ]
}
```

One token from the command line, without the server: `python3 solana_pools.py <MINT>`

### Choose an RPC

| Setting | RPC used |
|---|---|
| `NLN_API_KEY=...` | NoLimitNodes, `https://rpc.mainnet.solana.nolimitnodes.com`, key sent as `x-api-key` |
| `SOLANA_RPC_URL=...` | Any other Solana RPC you choose |
| neither | The public Solana RPC, fine for trying it out |

Each new token costs 12 `getProgramAccounts` calls, one per DEX and side of the pair. The public RPC throttles that quickly. The NoLimitNodes Pro plan allows 10 `getProgramAccounts` calls a second; see [rate limits](https://nolimitnodes.com/rate-limits) and [pricing](https://nolimitnodes.com/pricing).

## Endpoints

| Endpoint | Returns |
|---|---|
| `GET /tokens/{mint}` | Name, symbol, supply, price in USD and SOL, total liquidity, fully diluted value and pools |
| `GET /pools/{address}` | Price and balances of one pool |
| `GET /health` | `{"status": "ok"}` |
| `GET /openapi.json` | The [OpenAPI description](./openapi.json) |

`/tokens/{mint}` takes `min_liquidity_usd` (default 1000) and `limit` (default 20) to trim the pool list. They do not change the price or the totals.

Errors are JSON, `{"error": "..."}`: 400 for a bad address, 404 when nothing is there and 502 when the Solana RPC fails.

## Supported DEXes

| `dex` value | Program |
|---|---|
| `pumpfun-curve` | pump.fun bonding curve, before graduation |
| `pumpswap` | PumpSwap |
| `raydium-amm-v4`, `raydium-cpmm`, `raydium-clmm` | Raydium |
| `orca-whirlpool` | Orca Whirlpools |
| `meteora-dlmm` | Meteora DLMM |

Pools paired with SOL, USDC or USDT are used. [How Solana pool types work](https://nolimitnodes.com/academy/solana-amm-pool-types-raydium-orca-meteora-pumpswap) explains the differences.

## How the price is calculated

1. **Each pool is priced from its own account.** Constant-product pools use their balances minus unclaimed fees. Concentrated pools use the stored square-root price, and Meteora DLMM uses its active bin.
2. **The headline price is a weighted median.** Each pool counts by the SOL, USDC or USDT it holds, so a tiny or stale pool cannot move the price. A fake token balance adds nothing, because only the quote side counts.
3. **USD values come from the chain too**, using Orca's SOL/USDC pool. USDC and USDT count as $1.

On 28 December 2026 we compared six tokens and SOL with a separate price API. SOL and five of the tokens were within 1%. The sixth, a pump.fun coin with almost no liquidity, was 3.4% apart.

## Use it from Python

```python
from solana_pools import Rpc, get_token

token = get_token(Rpc(), "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263")
print(token["price_usd"], token["liquidity_usd"])
```

## Limits

- **Current state only.** There is no 24-hour volume, price change, trade list or candles, because pool accounts do not store them. Build those from a trade stream: [Raydium](https://nolimitnodes.com/products/raydium-data), [PumpSwap](https://nolimitnodes.com/products/pumpswap-data) or [Jupiter swaps](https://nolimitnodes.com/products/jupiter-swap-data).
- **Solana only**, and only the DEXes above. Meteora's older pools and smaller DEXes are not read.
- **Check `incomplete`.** It names any DEX search your RPC refused. The public RPC often refuses the PumpSwap search; a graduated pump.fun coin's main PumpSwap pool is still found, because its address can be calculated.
- **Prices are spot prices** before fees and slippage. Answers are cached for 5 seconds (`--cache`).
- **No login.** It listens on `127.0.0.1` by default. Put it behind your own proxy before exposing it.

## Run the tests

```bash
python3 -m unittest discover -s tests   # 11 tests, offline
```

They run against real mainnet accounts saved in `tests/fixtures.json`, one pool per DEX.

## FAQ

<details>
<summary><b>Is there a DexScreener API alternative I can host myself?</b></summary>

Yes, this one, for Solana prices and liquidity. It runs on your machine and reads the chain through any Solana RPC, so your request limits are those of the RPC you choose.
</details>

<details>
<summary><b>Do I need an API key?</b></summary>

No. Without a key it uses the public Solana RPC, which is fine for testing. For steady traffic, set `NLN_API_KEY` to use NoLimitNodes.
</details>

<details>
<summary><b>How do I get a Solana token's price in USD?</b></summary>

Call `/tokens/{mint}` and read `price_usd`. `price_pool` tells you which pool it came from, so you can check it.
</details>

<details>
<summary><b>Does it work for pump.fun tokens?</b></summary>

Yes, both on the bonding curve and after graduation to PumpSwap. For curve progress and trades, use [pumpfun-api](https://github.com/no-limit-nodes/pumpfun-api).
</details>

<details>
<summary><b>Why is the price null?</b></summary>

The token has no pool with SOL, USDC or USDT on a supported DEX, or your RPC refused the searches. Check `incomplete`.
</details>

## Learn more

- [Ways to get real-time Solana data, compared](https://nolimitnodes.com/academy/ways-to-get-real-time-solana-data-compared)
- [Fixing Solana RPC 429 errors](https://nolimitnodes.com/academy/solana-rpc-429-rate-limits)
- [New liquidity pool stream](https://nolimitnodes.com/products/pool-creations): pool launches across DEXes as they happen
- [solana-token-holders](https://github.com/no-limit-nodes/solana-token-holders): every holder of a token
- [solana-token-risk-scanner](https://github.com/no-limit-nodes/solana-token-risk-scanner): check a token's authorities

## Contributing

Issues and pull requests are welcome. Run the tests first, and update `openapi.json` when you change a response.

## License

[MIT](./LICENSE)

## Related repositories

More open-source tools from NoLimitNodes:

- [pumpfun-api](https://github.com/no-limit-nodes/pumpfun-api): Self-hosted pump.fun API for price, bonding curve, trades and launches
- [pumpfun-historical-data](https://github.com/no-limit-nodes/pumpfun-historical-data): Pump.fun historical data sample with DuckDB backtesting recipes
- [pumpfun-sniper-bot](https://github.com/no-limit-nodes/pumpfun-sniper-bot): Open-source pump.fun sniper bot with paper trading by default
- [pumpfun-telegram-alert-bot](https://github.com/no-limit-nodes/pumpfun-telegram-alert-bot): Pump.fun launch, graduation and whale alerts to Telegram or Discord
- [solana-token-risk-scanner](https://github.com/no-limit-nodes/solana-token-risk-scanner): Check mint authority, freeze authority and risky Token-2022 extensions

See [all NoLimitNodes repositories](https://github.com/no-limit-nodes).

---

<p align="center">
  <b>Need more than the public RPC allows?</b><br>
  <a href="https://nolimitnodes.com/products/rpc-nodes">Get a NoLimitNodes Solana RPC endpoint →</a>
</p>
