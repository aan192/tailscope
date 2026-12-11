# TailScope — Solana long-tail market analytics

**Track:** Long Tail Hackathon (CoinGecko × Superteam) — Analytics, Data & Media.
**Built:** 11 Dec 2026, inside the 1–15 Dec build window. Original build —
not a reskin of the Long Tail Builder Kit recipe.

The Solana long tail is where most of the action is and almost none of the
visibility. Thousands of pools churn every day; a trader or researcher who
wants to know *where liquidity actually sits, how hard it is turning over,
whether flow is buying or selling, and which newborn pools are attracting
real traders* has to stitch that picture together by hand.

**TailScope** does it in one run. It scans the tail through three lenses —
trending pools, brand-new pools, and the deepest pools — dedupes them
(~130 unique pools per scan), computes market-structure metrics for each,
and publishes a dashboard + markdown report + JSON snapshot. Every number
is computed from CoinGecko API responses and carries its source endpoint.
Nothing is invented: if the API is unreachable, TailScope falls back to a
small built-in SAMPLE dataset that is labelled as such everywhere it
appears.

![TailScope overview](assets/screenshot-1-overview.png)

## What it computes

- **Turnover** — 24h volume ÷ reserves: how many times a pool's liquidity
  changed hands today. The tail's vital sign.
- **Buy pressure** — buys ÷ (buys + sells) from 24h transaction counts.
- **Heat** — turnover × log₁₀(unique traders + 1): fast-turning reserves
  with many distinct traders behind the flow. (Pools under $1K reserves are
  excluded from turnover rankings — dust reserves make turnover meaningless.)
- **Concentration** — share of scanned liquidity held by the top 5 pools,
  and liquidity/volume share by DEX.
- **Segments** — newborn (<24h old) · deep & active (≥$100K reserves,
  turnover ≥1×) · thin & hot (<$25K reserves, turnover ≥5× — moves here are
  cheap to make and expensive to exit) · quiet (turnover <0.2×) · mid-tail.

A real scan on 11 Dec 2026 found 130 pools holding $71.2M of liquidity
turning over $335.3M in 24h — with pumpswap hosting half the pools and
$152M of the volume on just $8.1M of reserves, while orca held 44.7% of
the liquidity. That asymmetry *is* the long tail, and TailScope surfaces it
in seconds. (Full example output: [`output/report.md`](output/report.md).)

![Hottest pools](assets/screenshot-2-hottest.png)
![Newborn pools and segments](assets/screenshot-3-newborn-segments.png)

## Setup

```bash
git clone https://github.com/aan192/tailscope
cd tailscope
cp .env.example .env     # put your CoinGecko API key in .env — NEVER commit it
python3 tailscope.py
```

Python 3 standard library only — no `pip install`. Output lands in
`output/`:

- `dashboard.html` — self-contained dashboard (inline SVG charts, no
  external assets; open it in any browser)
- `report.md` — the same analysis as a markdown report
- `snapshot.json` — every pool's computed metrics + endpoint provenance,
  for downstream tooling

Demo video: [`assets/tailscope-demo.mp4`](assets/tailscope-demo.mp4).

## How CoinGecko API is used

CoinGecko's onchain endpoints are the product's only data source — remove
them and there is no TailScope:

- `GET /api/v3/onchain/networks/solana/trending_pools` (3 pages) — where
  attention is right now.
- `GET /api/v3/onchain/networks/solana/new_pools` (2 pages) — pools born in
  the last hours, before any aggregator lists them.
- `GET /api/v3/onchain/networks/solana/pools` (2 pages) — the deepest
  pools, the tail's liquidity anchor.

From each pool response TailScope uses reserves, 24h volume, buy/sell and
unique-trader counts, FDV/market cap, price-change windows and pool
creation time to compute the metrics above. The complimentary Analyst key
from the hackathon claim form is read from the `COINGECKO_API_KEY`
environment variable (or `.env`) and sent as `x-cg-pro-api-key` to the pro
host; the key is never committed to this repo. Data is attributed to
CoinGecko wherever it is shown, per the CoinGecko attribution guide.

## How Solana is used

- Every pool scanned is a Solana pool (network id `solana`): SPL-token
  pairs across pumpswap, raydium, orca, meteora and other Solana DEXes.
- The analytics are Solana-market-structure analytics: pool reserves,
  turnover, trader counts and pool age are read from Solana onchain data
  via CoinGecko's onchain endpoints, and segmenting the tail by liquidity
  depth vs. churn is only meaningful because Solana's pool creation is
  permissionless and near-instant.
- Read-only: no wallet connection, no signing, no transactions.

---

*Data by [CoinGecko](https://www.coingecko.com/en/api). TailScope is
read-only analytics — not financial advice.*
