"""Provisional chart stops for manual GOAT ticket review. No broker connection."""
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import requests

SNAPSHOT = Path.home() / ".config" / "goat-hero-mt5.json"
# Broker contract and external chart. A proxy supplies a distance only.
MARKETS = {
    "XAUUSD": ("XAUUSD", "GC=F"), "XAGUSD": ("XAGUSD", "SI=F"),
    "DJ30": ("US30", "^DJI"), "US500": ("SPX500", "^GSPC"),
    "USTEC.V": ("NAS100", "^NDX"), "DE30.V": ("GER40", "^GDAXI"),
    "UK100.V": ("UK100", "^FTSE"), "JPN225.V": ("JAP225", "^N225"),
    "BTCUSDT": ("BTCUSD", "BTC-USD"), "ETHUSDT": ("ETHUSD", "ETH-USD"),
    "FB.OQ": ("META", "META"),
}
FX = set("AUD CAD CHF EUR GBP JPY NZD USD ZAR SEK MXN NOK TRY CZK HUF".split())


def number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) and n > 0 else None
    except (TypeError, ValueError):
        return None


def market(symbol):
    if symbol in MARKETS:
        return MARKETS[symbol]
    if len(symbol) == 6 and symbol[:3] in FX and symbol[3:] in FX:
        return symbol, symbol + "=X"
    if symbol.endswith(".OQ"):
        name = symbol.split(".")[0]
        return name, name
    return symbol, None


def chart(symbol):
    _, ticker = market(symbol)
    if not ticker:
        return None
    try:
        r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/" + quote(ticker, safe=""),
                         params={"range": "5d", "interval": "15m"},
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=(3, 6))
        r.raise_for_status()
        j = r.json()["chart"]["result"][0]
        q = j["indicators"]["quote"][0]
        now = time.time()
        bars = []
        for ts, hi, lo, cl in zip(j["timestamp"], q["high"], q["low"], q["close"]):
            if ts % 900 == 0 and ts + 900 <= now and all(number(v) for v in (hi, lo, cl)) and lo <= cl <= hi:
                bars.append((ts, hi, lo, cl))
        bars = bars[-9:]
        if len(bars) != 9 or now - bars[-1][0] > 2100 or any(b[0]-a[0] != 900 for a,b in zip(bars,bars[1:])):
            return None
        return bars
    except (OSError, ValueError, TypeError, KeyError, IndexError, requests.RequestException):
        return None


def review_context(groups):
    try:
        data = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    symbols = sorted({k[0] for k in groups})
    with ThreadPoolExecutor(max_workers=5) as pool:
        charts = dict(zip(symbols, pool.map(chart, symbols)))
    return data, charts


def price(v):
    return f"{v:.{2 if v >= 100 else 5}f}"


def stop_review(trade, context):
    data, charts = context
    symbol = str(trade.get("Symbol", "")).upper().replace("/", "").strip()
    broker, ticker = market(symbol)
    bars = charts.get(symbol)
    if not bars:
        return "WATCH | Own SL unavailable: no recent complete chart."
    direction = str(trade.get("Direction", "")).upper()
    if not direction.startswith(("BUY", "SELL")):
        return "WATCH | Unknown side."
    buy = direction.startswith("BUY")
    # Eight completed M15 candles and one prior close for the first true range.
    ranges = [max(b[1]-b[2], abs(b[1]-a[3]), abs(b[2]-a[3])) for a,b in zip(bars,bars[1:])]
    buffer = sum(ranges) / len(ranges) * .1
    stop = min(b[2] for b in bars[1:])-buffer if buy else max(b[1] for b in bars[1:])+buffer
    pending = str(trade.get("Status", "")).upper() == "PENDING"
    proxy = symbol in MARKETS and ticker != broker
    if pending and proxy:
        return f"WATCH pending | Review own SL at trigger; {ticker} is a reference market."
    entry = number(trade.get("Open price")) if pending else bars[-1][3]
    if not entry or buffer <= 0 or stop <= 0:
        return "WATCH | Own SL unavailable."
    width = (entry-stop) if buy else (stop-entry)
    if width <= 0:
        return "SKIP | Planned entry already beyond the chart stop."
    if proxy:
        offset = "-" if buy else "+"
        levels = f"Own SL reference {price(stop)} ({ticker}); GOAT fill {offset} {price(width)} if swing matches."
    else:
        levels = f"Ref entry {price(entry)} / own SL {price(stop)}."
    spec = (data.get("contracts") or {}).get(broker+".x", {})
    point, minimum, step = [number(spec.get(k)) for k in ("point_usd","min_lot","step")]
    if not all((point, minimum, step)):
        return levels + " WATCH: GOAT contract unverified."
    if minimum > .01 or abs((.01-minimum)/step-round((.01-minimum)/step)) > 1e-7:
        return levels + " SKIP: GOAT cannot trade 0.01 lot."
    risk = math.ceil(width * point * .01 * 100) / 100
    balance = number(data.get("balance"))
    if not balance:
        return levels + " WATCH: account budget unknown."
    budget = min(5000, balance)*.0025
    label = "SKIP" if risk >= budget else "CHECK on MT5"
    return f"{levels} {label} | 0.01 lot ~${risk:.2f} before costs / ${budget:.2f} budget."
