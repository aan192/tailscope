#!/usr/bin/env python3
"""TailScope — Solana long-tail market analytics, powered by CoinGecko API.

TailScope scans the Solana long tail in bulk — trending pools, brand-new
pools and the deepest pools — and turns raw CoinGecko onchain data into a
market-structure report: where liquidity actually sits, how hard each pool
is turning over, whether flow is buying or selling, how concentrated the
tail is, and which newborn pools are attracting real traders.

Every number in the output is computed from CoinGecko API responses and
carries its source endpoint. Nothing is invented: if the API is
unreachable, TailScope falls back to a small built-in SAMPLE dataset that
is labelled as such everywhere it appears.

Usage:
    cp .env.example .env        # put your CoinGecko API key in .env
    python3 tailscope.py        # writes output/report.md,
                                # output/dashboard.html, output/snapshot.json

Python 3 standard library only — no pip install.
Data by CoinGecko (https://www.coingecko.com/en/api).
"""

import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

PRO_BASE = "https://pro-api.coingecko.com/api/v3"
PUBLIC_BASE = "https://api.coingecko.com/api/v3"
NETWORK = "solana"

# (path, pages, label) — the three lenses TailScope scans the tail through.
FEEDS = [
    ("trending_pools", 3, "trending"),
    ("new_pools", 2, "new"),
    ("pools", 2, "top"),
]


# --------------------------------------------------------------------------
# API access
# --------------------------------------------------------------------------

def load_key():
    key = os.environ.get("COINGECKO_API_KEY", "").strip()
    if key:
        return key
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    try:
        with open(env_path) as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("COINGECKO_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def fetch_json(url, key, timeout=30, retries=3):
    headers = {"Accept": "application/json", "User-Agent": "TailScope/1.0"}
    if key:
        # Analyst/Pro keys go to the pro host with this header.
        headers["x-cg-pro-api-key"] = key
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # network, HTTP, JSON — all retryable here
            last_err = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed: {last_err}")


def scan(key):
    """Fetch all feeds; return (pools_by_address, provenance list)."""
    base = PRO_BASE if key else PUBLIC_BASE
    pools = {}
    provenance = []
    for feed, pages, label in FEEDS:
        for page in range(1, pages + 1):
            path = f"/onchain/networks/{NETWORK}/{feed}?page={page}"
            payload = fetch_json(base + path, key)
            rows = payload.get("data", [])
            provenance.append({"endpoint": path, "pools_returned": len(rows)})
            for row in rows:
                addr = row.get("attributes", {}).get("address")
                if not addr:
                    continue
                if addr in pools:
                    pools[addr]["feeds"].add(label)
                else:
                    pools[addr] = {"row": row, "feeds": {label}}
    return pools, provenance


# --------------------------------------------------------------------------
# Analytics
# --------------------------------------------------------------------------

def fnum(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def pool_metrics(entry, now):
    row, feeds = entry["row"], entry["feeds"]
    a = row.get("attributes", {})
    rel = row.get("relationships", {})
    dex = (rel.get("dex", {}).get("data", {}) or {}).get("id", "unknown")
    base_id = (rel.get("base_token", {}).get("data", {}) or {}).get("id", "")
    mint = base_id.split("_", 1)[1] if "_" in base_id else base_id

    reserve = fnum(a.get("reserve_in_usd"))
    volume24 = fnum((a.get("volume_usd") or {}).get("h24"))
    tx24 = (a.get("transactions") or {}).get("h24") or {}
    buys, sells = int(tx24.get("buys") or 0), int(tx24.get("sells") or 0)
    traders = int(tx24.get("unique_traders") or 0)
    fdv = fnum(a.get("fdv_usd"))
    mcap = fnum(a.get("market_cap_usd"))
    change = a.get("price_change_percentage") or {}

    age_hours = None
    created = a.get("pool_created_at")
    if created:
        try:
            born = datetime.fromisoformat(created.replace("Z", "+00:00"))
            age_hours = max(0.0, (now - born).total_seconds() / 3600)
        except ValueError:
            pass

    turnover = volume24 / reserve if reserve > 0 else 0.0
    buy_pressure = buys / (buys + sells) if (buys + sells) > 0 else None
    vol_fdv = volume24 / fdv if fdv > 0 else None
    # Heat: transparent composite — how hard the pool turns over, scaled by
    # how many distinct traders showed up. Documented in the README.
    heat = turnover * math.log10(traders + 1) if traders > 0 else 0.0

    return {
        "name": a.get("name", "?"),
        "address": a.get("address", ""),
        "mint": mint,
        "dex": dex,
        "feeds": sorted(feeds),
        "reserve_usd": reserve,
        "volume24_usd": volume24,
        "turnover": turnover,
        "buys24": buys,
        "sells24": sells,
        "unique_traders24": traders,
        "buy_pressure": buy_pressure,
        "fdv_usd": fdv,
        "market_cap_usd": mcap,
        "vol_fdv": vol_fdv,
        "price_usd": fnum(a.get("base_token_price_usd")),
        "change_h1": fnum(change.get("h1")),
        "change_h6": fnum(change.get("h6")),
        "change_h24": fnum(change.get("h24")),
        "age_hours": age_hours,
        "heat": heat,
    }


def segment(p):
    """Market-structure segment for one pool (rules documented in README)."""
    if p["age_hours"] is not None and p["age_hours"] < 24:
        return "newborn"
    if p["reserve_usd"] >= 100_000 and p["turnover"] >= 1:
        return "deep & active"
    if p["reserve_usd"] < 25_000 and p["turnover"] >= 5:
        return "thin & hot"
    if p["turnover"] < 0.2:
        return "quiet"
    return "mid-tail"


def analyse(pools):
    for p in pools:
        p["segment"] = segment(p)
    total_reserve = sum(p["reserve_usd"] for p in pools)
    total_volume = sum(p["volume24_usd"] for p in pools)
    by_reserve = sorted(pools, key=lambda p: -p["reserve_usd"])
    top5_share = (
        sum(p["reserve_usd"] for p in by_reserve[:5]) / total_reserve
        if total_reserve else 0.0
    )
    dexes = {}
    for p in pools:
        d = dexes.setdefault(p["dex"], {"pools": 0, "reserve_usd": 0.0,
                                         "volume24_usd": 0.0})
        d["pools"] += 1
        d["reserve_usd"] += p["reserve_usd"]
        d["volume24_usd"] += p["volume24_usd"]
    segments = {}
    for p in pools:
        segments[p["segment"]] = segments.get(p["segment"], 0) + 1
    turnovers = [p["turnover"] for p in pools if p["reserve_usd"] > 0]
    pressures = [p["buy_pressure"] for p in pools if p["buy_pressure"] is not None]
    return {
        "pool_count": len(pools),
        "total_reserve_usd": total_reserve,
        "total_volume24_usd": total_volume,
        "aggregate_turnover": total_volume / total_reserve if total_reserve else 0.0,
        "median_turnover": statistics.median(turnovers) if turnovers else 0.0,
        "median_buy_pressure": statistics.median(pressures) if pressures else None,
        "top5_liquidity_share": top5_share,
        "dex_share": dexes,
        "segments": segments,
    }


# --------------------------------------------------------------------------
# Formatting helpers
# --------------------------------------------------------------------------

def usd(v):
    if v >= 1_000_000:
        return f"${v/1_000_000:,.2f}M"
    if v >= 1_000:
        return f"${v/1_000:,.1f}K"
    return f"${v:,.0f}"


def pct(v, digits=1):
    return "—" if v is None else f"{v*100:.{digits}f}%"


def signed(v):
    return f"{v:+.1f}%"


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


# --------------------------------------------------------------------------
# Markdown report
# --------------------------------------------------------------------------

def render_report(pools, agg, provenance, generated_at, sample):
    label = " — SAMPLE DATA (API unreachable)" if sample else ""
    lines = [
        f"# TailScope — Solana long-tail market report{label}",
        "",
        f"Generated {generated_at} · {agg['pool_count']} unique pools scanned "
        f"(trending + new + deepest) · Data by CoinGecko",
        "",
        "## Market structure at a glance",
        "",
        f"- Liquidity scanned: **{usd(agg['total_reserve_usd'])}** across "
        f"{agg['pool_count']} pools",
        f"- 24h volume scanned: **{usd(agg['total_volume24_usd'])}** "
        f"(aggregate turnover {agg['aggregate_turnover']:.2f}× reserves)",
        f"- Median pool turnover: **{agg['median_turnover']:.2f}×** "
        f"(24h volume ÷ reserves)",
        f"- Median buy pressure: **{pct(agg['median_buy_pressure'])}** "
        f"of trades are buys",
        f"- Concentration: top 5 pools hold "
        f"**{pct(agg['top5_liquidity_share'])}** of scanned liquidity",
        "",
        "### Where the liquidity sits (by DEX)",
        "",
        "| DEX | Pools | Liquidity | Share | 24h volume |",
        "|---|---|---|---|---|",
    ]
    for dex, d in sorted(agg["dex_share"].items(),
                         key=lambda kv: -kv[1]["reserve_usd"]):
        share = d["reserve_usd"] / agg["total_reserve_usd"] if agg["total_reserve_usd"] else 0
        lines.append(f"| {dex} | {d['pools']} | {usd(d['reserve_usd'])} | "
                     f"{pct(share)} | {usd(d['volume24_usd'])} |")
    lines += ["", "### Segments", ""]
    for seg, n in sorted(agg["segments"].items(), key=lambda kv: -kv[1]):
        lines.append(f"- **{seg}**: {n} pools")

    def table(title, rows, note):
        out = ["", f"## {title}", "", note, "",
               "| Pool | DEX | Liquidity | 24h vol | Turnover | Buy % | "
               "Traders | Δ24h | Age |",
               "|---|---|---|---|---|---|---|---|---|"]
        for p in rows:
            age = f"{p['age_hours']:.0f}h" if p["age_hours"] is not None else "—"
            out.append(
                f"| {p['name']} | {p['dex']} | {usd(p['reserve_usd'])} | "
                f"{usd(p['volume24_usd'])} | {p['turnover']:.1f}× | "
                f"{pct(p['buy_pressure'], 0)} | {p['unique_traders24']:,} | "
                f"{signed(p['change_h24'])} | {age} |")
        return out

    rankable = [p for p in pools if p["reserve_usd"] >= 1000]
    by_heat = sorted(rankable, key=lambda p: -p["heat"])[:10]
    lines += table("Hottest pools (heat = turnover × log₁₀(traders+1))",
                   by_heat,
                   "High heat = reserves turning over fast with many distinct "
                   "traders behind the flow. Pools under $1K reserves are "
                   "excluded from turnover rankings (dust reserves make "
                   "turnover meaningless).")
    thin_hot = [p for p in sorted(rankable, key=lambda p: -p["turnover"])
                if p["segment"] == "thin & hot"][:10]
    if thin_hot:
        lines += table("Thin & hot — handle with care", thin_hot,
                       "Under $25K liquidity but turning over ≥5× a day: "
                       "moves here are cheap to make and expensive to exit.")
    newborns = [p for p in sorted(pools, key=lambda p: -p["unique_traders24"])
                if p["segment"] == "newborn"][:10]
    if newborns:
        lines += table("Newborn pools attracting traders (<24h old)", newborns,
                       "Ranked by distinct traders in the last 24h — the "
                       "earliest honest signal a new pool has.")
    deep = sorted(pools, key=lambda p: -p["reserve_usd"])[:10]
    lines += table("Deepest pools in the scan", deep,
                   "Where size can actually get in and out.")

    lines += ["", "## Provenance", "",
              "Every figure above is computed from these CoinGecko API "
              "responses (network `solana`):", ""]
    for item in provenance:
        lines.append(f"- `GET /api/v3{item['endpoint']}` — "
                     f"{item['pools_returned']} pools")
    lines += ["",
              "Metrics: turnover = 24h volume ÷ reserves; buy pressure = "
              "buys ÷ (buys+sells); heat = turnover × log₁₀(unique traders+1). "
              "Segments: newborn <24h old; deep & active ≥$100K reserves and "
              "turnover ≥1×; thin & hot <$25K reserves and turnover ≥5×; "
              "quiet turnover <0.2×; otherwise mid-tail.",
              "",
              "*Data by [CoinGecko](https://www.coingecko.com/en/api). "
              "TailScope is read-only analytics — not financial advice.*",
              ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# HTML dashboard (self-contained, inline SVG charts, no external assets)
# --------------------------------------------------------------------------

def bar_chart(items, width=640, row_h=26, color="#4ade80", fmt=usd):
    """items: [(label, value)] — horizontal bars as inline SVG."""
    if not items:
        return ""
    vmax = max(v for _, v in items) or 1
    label_w, value_w = 170, 90
    bar_max = width - label_w - value_w
    height = row_h * len(items) + 8
    parts = [f'<svg width="{width}" height="{height}" '
             f'viewBox="0 0 {width} {height}" role="img">']
    for i, (label, value) in enumerate(items):
        y = i * row_h + 4
        w = max(2, bar_max * value / vmax)
        parts.append(
            f'<text x="0" y="{y + 15}" fill="#cbd5e1" font-size="13">'
            f'{esc(label[:26])}</text>'
            f'<rect x="{label_w}" y="{y + 3}" width="{w:.0f}" height="16" '
            f'rx="3" fill="{color}"/>'
            f'<text x="{label_w + w + 8:.0f}" y="{y + 15}" fill="#94a3b8" '
            f'font-size="13">{esc(fmt(value))}</text>')
    parts.append("</svg>")
    return "".join(parts)


def pool_rows(rows):
    out = []
    for p in rows:
        age = f"{p['age_hours']:.0f}h" if p["age_hours"] is not None else "—"
        cls = "up" if p["change_h24"] >= 0 else "down"
        out.append(
            f"<tr><td>{esc(p['name'])}</td><td>{esc(p['dex'])}</td>"
            f"<td class='num'>{usd(p['reserve_usd'])}</td>"
            f"<td class='num'>{usd(p['volume24_usd'])}</td>"
            f"<td class='num'>{p['turnover']:.1f}×</td>"
            f"<td class='num'>{pct(p['buy_pressure'], 0)}</td>"
            f"<td class='num'>{p['unique_traders24']:,}</td>"
            f"<td class='num {cls}'>{signed(p['change_h24'])}</td>"
            f"<td class='num'>{age}</td></tr>")
    return "".join(out)


def render_dashboard(pools, agg, generated_at, sample):
    banner = ('<div class="banner">SAMPLE DATA — CoinGecko API unreachable, '
              'showing the built-in demo dataset.</div>') if sample else ""
    dex_items = [(dex, d["reserve_usd"]) for dex, d in
                 sorted(agg["dex_share"].items(),
                        key=lambda kv: -kv[1]["reserve_usd"])[:8]]
    rankable = [p for p in pools if p["reserve_usd"] >= 1000]
    heat_items = [(p["name"], p["heat"]) for p in
                  sorted(rankable, key=lambda p: -p["heat"])[:10]]
    seg_items = sorted(agg["segments"].items(), key=lambda kv: -kv[1])
    by_heat = sorted(rankable, key=lambda p: -p["heat"])[:12]
    newborns = [p for p in sorted(pools, key=lambda p: -p["unique_traders24"])
                if p["segment"] == "newborn"][:8]
    head = ("<tr><th>Pool</th><th>DEX</th><th class='num'>Liquidity</th>"
            "<th class='num'>24h vol</th><th class='num'>Turnover</th>"
            "<th class='num'>Buy %</th><th class='num'>Traders</th>"
            "<th class='num'>Δ24h</th><th class='num'>Age</th></tr>")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TailScope — Solana long-tail analytics</title>
<style>
 body{{background:#0b1220;color:#e2e8f0;font-family:system-ui,-apple-system,
   'Segoe UI',sans-serif;margin:0;padding:32px 20px;}}
 .wrap{{max-width:980px;margin:0 auto;}}
 h1{{font-size:34px;margin:0 0 4px;}} h1 span{{color:#4ade80;}}
 .sub{{color:#94a3b8;margin-bottom:24px;}}
 .banner{{background:#7f1d1d;color:#fecaca;padding:10px 14px;border-radius:8px;
   margin-bottom:20px;font-weight:600;}}
 .cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));
   gap:14px;margin-bottom:28px;}}
 .card{{background:#111c30;border:1px solid #1e293b;border-radius:12px;
   padding:16px;}}
 .card .k{{color:#94a3b8;font-size:13px;text-transform:uppercase;
   letter-spacing:.06em;}}
 .card .v{{font-size:26px;font-weight:700;margin-top:6px;}}
 .card .n{{color:#94a3b8;font-size:13px;margin-top:4px;}}
 section{{background:#111c30;border:1px solid #1e293b;border-radius:12px;
   padding:20px;margin-bottom:20px;overflow-x:auto;}}
 h2{{margin:0 0 6px;font-size:20px;}} .note{{color:#94a3b8;margin:0 0 14px;
   font-size:14px;}}
 table{{border-collapse:collapse;width:100%;font-size:14px;}}
 th,td{{padding:7px 10px;border-bottom:1px solid #1e293b;text-align:left;
   white-space:nowrap;}}
 th{{color:#94a3b8;font-weight:600;}} .num{{text-align:right;}}
 .up{{color:#4ade80;}} .down{{color:#f87171;}}
 footer{{color:#64748b;font-size:13px;margin-top:8px;}}
 a{{color:#4ade80;}}
</style></head><body><div class="wrap">
<h1>Tail<span>Scope</span></h1>
<div class="sub">Solana long-tail market analytics · generated {esc(generated_at)}
 · {agg['pool_count']} unique pools scanned · Data by CoinGecko</div>
{banner}
<div class="cards">
 <div class="card"><div class="k">Liquidity scanned</div>
  <div class="v">{usd(agg['total_reserve_usd'])}</div>
  <div class="n">across {agg['pool_count']} pools</div></div>
 <div class="card"><div class="k">24h volume</div>
  <div class="v">{usd(agg['total_volume24_usd'])}</div>
  <div class="n">{agg['aggregate_turnover']:.2f}× aggregate turnover</div></div>
 <div class="card"><div class="k">Median turnover</div>
  <div class="v">{agg['median_turnover']:.2f}×</div>
  <div class="n">24h volume ÷ reserves, per pool</div></div>
 <div class="card"><div class="k">Median buy pressure</div>
  <div class="v">{pct(agg['median_buy_pressure'])}</div>
  <div class="n">of trades are buys</div></div>
 <div class="card"><div class="k">Top-5 concentration</div>
  <div class="v">{pct(agg['top5_liquidity_share'])}</div>
  <div class="n">of scanned liquidity in 5 pools</div></div>
</div>
<section><h2>Where the liquidity sits</h2>
<p class="note">Scanned reserves by DEX — the tail's centre of gravity.</p>
{bar_chart(dex_items)}</section>
<section><h2>Hottest pools</h2>
<p class="note">Heat = turnover × log₁₀(unique traders + 1): fast-turning
reserves with many distinct traders behind the flow.</p>
{bar_chart(heat_items, color="#facc15", fmt=lambda v: f"{v:.1f}")}
<table>{head}{pool_rows(by_heat)}</table></section>
<section><h2>Newborn pools attracting traders</h2>
<p class="note">Pools under 24h old, ranked by distinct traders — the earliest
honest signal a new pool has.</p>
<table>{head}{pool_rows(newborns)}</table></section>
<section><h2>Segments</h2>
<p class="note">Newborn &lt;24h · deep &amp; active ≥$100K &amp; turnover ≥1× ·
thin &amp; hot &lt;$25K &amp; turnover ≥5× · quiet turnover &lt;0.2× ·
otherwise mid-tail.</p>
{bar_chart(seg_items, color="#38bdf8", fmt=lambda v: f"{v:.0f} pools")}</section>
<footer>Data by <a href="https://www.coingecko.com/en/api">CoinGecko</a> ·
onchain endpoints, network <code>solana</code> · TailScope is read-only
analytics, not financial advice.</footer>
</div></body></html>
"""


# --------------------------------------------------------------------------
# Sample fallback (clearly labelled; only used when the API is unreachable)
# --------------------------------------------------------------------------

SAMPLE = [
    # name, dex, reserve, volume24, buys, sells, traders, fdv, ch24, age_h
    ("SAMPLE-A / SOL", "pumpswap", 92000, 3100000, 24600, 20600, 9200, 1400000, 40.9, 30),
    ("SAMPLE-B / SOL", "raydium", 480000, 960000, 5200, 4900, 3100, 8200000, 6.2, 900),
    ("SAMPLE-C / SOL", "orca", 1250000, 610000, 2100, 2050, 1400, 45000000, 1.8, 4000),
    ("SAMPLE-D / SOL", "pumpswap", 8400, 210000, 3900, 3100, 1750, 260000, 122.0, 5),
    ("SAMPLE-E / SOL", "meteora", 66000, 88000, 640, 590, 420, 1900000, -3.4, 300),
    ("SAMPLE-F / SOL", "raydium", 31000, 402000, 6100, 5800, 2900, 980000, 18.7, 60),
]


def sample_pools(now):
    pools = []
    for name, dex, reserve, volume, buys, sells, traders, fdv, ch24, age in SAMPLE:
        turnover = volume / reserve
        pools.append({
            "name": name, "address": "SAMPLE", "mint": "SAMPLE", "dex": dex,
            "feeds": ["sample"], "reserve_usd": float(reserve),
            "volume24_usd": float(volume), "turnover": turnover,
            "buys24": buys, "sells24": sells, "unique_traders24": traders,
            "buy_pressure": buys / (buys + sells), "fdv_usd": float(fdv),
            "market_cap_usd": 0.0, "vol_fdv": volume / fdv, "price_usd": 0.0,
            "change_h1": 0.0, "change_h6": 0.0, "change_h24": ch24,
            "age_hours": float(age),
            "heat": turnover * math.log10(traders + 1),
        })
    return pools


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main():
    here = os.path.dirname(os.path.abspath(__file__))
    out_dir = os.path.join(here, "output")
    os.makedirs(out_dir, exist_ok=True)
    now = datetime.now(timezone.utc)
    generated_at = now.strftime("%Y-%m-%d %H:%M UTC")
    key = load_key()

    sample = False
    try:
        raw, provenance = scan(key)
        pools = [pool_metrics(entry, now) for entry in raw.values()]
        if not pools:
            raise RuntimeError("API returned zero pools")
    except Exception as exc:
        print(f"WARNING: CoinGecko API unreachable ({exc}); "
              f"falling back to labelled SAMPLE dataset.", file=sys.stderr)
        sample = True
        pools = sample_pools(now)
        provenance = [{"endpoint": f"/onchain/networks/{NETWORK}/{feed}?page=1",
                       "pools_returned": 0} for feed, _, _ in FEEDS]

    agg = analyse(pools)
    report = render_report(pools, agg, provenance, generated_at, sample)
    dashboard = render_dashboard(pools, agg, generated_at, sample)
    snapshot = {
        "generated_at": generated_at,
        "sample_data": sample,
        "source": "CoinGecko API onchain endpoints, network solana",
        "provenance": provenance,
        "aggregate": {k: v for k, v in agg.items()},
        "pools": sorted(pools, key=lambda p: -p["heat"]),
    }
    with open(os.path.join(out_dir, "report.md"), "w") as fh:
        fh.write(report)
    with open(os.path.join(out_dir, "dashboard.html"), "w") as fh:
        fh.write(dashboard)
    with open(os.path.join(out_dir, "snapshot.json"), "w") as fh:
        json.dump(snapshot, fh, indent=2)

    mode = "SAMPLE" if sample else "LIVE"
    print(f"TailScope [{mode}] scanned {agg['pool_count']} pools · "
          f"liquidity {usd(agg['total_reserve_usd'])} · "
          f"24h volume {usd(agg['total_volume24_usd'])} · "
          f"median turnover {agg['median_turnover']:.2f}x")
    print(f"Wrote output/report.md, output/dashboard.html, output/snapshot.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
