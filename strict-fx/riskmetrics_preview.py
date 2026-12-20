"""Local research only. No feed requests, order routing or delivery functions."""
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo
from math import exp, isfinite, log, sqrt
from pathlib import Path
from statistics import quantiles
import csv
import re

ROOT = Path(__file__).resolve().parent / "candle_data"
if not ROOT.exists():
    ROOT = ROOT.parent.parent / "candle_data"
UTC = timezone.utc
STEP = timedelta(minutes=15)
Z = 1.64485362695


class Unavailable(ValueError):
    pass


def instant(value):
    """Require an actual instant, never interpret a naive clock as local time."""
    if isinstance(value, str) and re.search(r"[T ]\d\d:\d\d", value):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime) or value != value or value.utcoffset() is None:
        return None
    return value.astimezone(UTC)


def quarter(t):
    return t.replace(minute=t.minute//15*15, second=0, microsecond=0)


@dataclass(frozen=True)
class Band:
    cutoff: datetime
    close: float
    low: float
    high: float
    sigma: float
    p20: float
    p80: float

    @property
    def end(self):
        return self.cutoff + STEP

    @property
    def regime(self):
        return "low" if self.sigma < self.p20 else "high" if self.sigma > self.p80 else "typical"


def calculate(rows, cutoff):
    """Chronological (bar open, close) records on one clock. No returns across breaks."""
    last = prev = variance = None
    sigmas = deque(maxlen=501)
    for start, price in rows:
        if start+STEP > cutoff:
            continue
        if start != quarter(start) or (last is not None and start <= last):
            raise Unavailable("duplicate, unsorted or off-grid candle")
        price = float(price)
        if not isfinite(price) or price <= 0:
            raise Unavailable("invalid M15 close")
        if last is not None and start - last == STEP:
            squared = log(price/prev)**2
            variance = squared if variance is None else .94*variance + .06*squared
            sigmas.append(sqrt(variance))
        elif start + STEP == cutoff:
            raise Unavailable("gap immediately before cutoff")
        last, prev = start, price
    if last is None or last + STEP != cutoff:
        raise Unavailable("stale history or missing cutoff candle")
    if len(sigmas) < 501:
        raise Unavailable("need 501 valid M15 returns")
    sigma = sigmas.pop()
    p20, _, _, p80 = quantiles(sigmas, n=5, method="inclusive")
    return Band(cutoff, prev, prev*exp(-Z*sigma), prev*exp(Z*sigma), sigma, p20, p80)


@dataclass(frozen=True)
class Feed:
    """Explicit provenance for one instrument, supplied independently of prices.

    zone is the IANA zone of naive bar-open times (None requires aware data).
    sessions are known-in-advance uninterrupted intervals, never inferred from
    whether or when a subsequent row appears.
    """
    zone: str | None
    sessions: tuple
    available_on_close: bool = False


class Archive:
    def __init__(self, root=ROOT, feeds=None):
        self.root = Path(root)
        self.feeds = feeds or {}

    def resolve(self, symbol):
        name = str(symbol).strip().upper()
        with (self.root/"symbol_map.csv").open(encoding="utf-8-sig",newline="") as f:
            matches = [r for r in csv.DictReader(f)
                       if name and name in (r["symbol"].upper(),r["broker_name"].upper())]
        if len(matches) != 1:
            raise Unavailable("missing or ambiguous symbol mapping")
        source = matches[0]["symbol"]
        stem = re.sub(r"[./]", "_", source)
        if not re.fullmatch("[A-Za-z0-9_]+",stem):
            raise Unavailable("invalid instrument mapping")
        return source, self.root/"M15"/(stem+".parquet")

    @lru_cache(maxsize=12)
    def load(self, path):
        import pandas as pd
        import pyarrow.parquet as pq
        columns = ["time","symbol","close"]
        if "available_at" in pq.read_schema(path).names:
            columns.append("available_at")
        return pd.read_parquet(path, columns=columns)

    def _snapshot(self, symbol, cutoff, asof):
        import pandas as pd
        source, path = self.resolve(symbol)
        if not path.is_file():
            raise Unavailable("missing M15 history")
        df = self.load(path)
        feed = self.feeds.get(source)
        if feed is None:
            raise Unavailable("unverified bar clock or session mapping")
        if not feed.available_on_close and "available_at" not in df:
            raise Unavailable("bar availability time unverified")
        times = df["time"]
        if not pd.api.types.is_datetime64_any_dtype(times) or times.isna().any():
            raise Unavailable("unknown bar timestamps")
        if times.dt.tz is None:
            if not feed.zone:
                raise Unavailable("naive bars without verified timezone")
            zone = ZoneInfo(feed.zone)
            # A later DST fold must not invalidate an earlier as-of slice.
            local_limit = (cutoff-STEP).astimezone(zone).replace(tzinfo=None)
            if local_limit.replace(tzinfo=zone,fold=0).utcoffset()!=local_limit.replace(tzinfo=zone,fold=1).utcoffset():
                raise Unavailable("ambiguous forecast clock")
            df = df.loc[times <= local_limit]
            times = df["time"].dt.tz_localize(zone, ambiguous="raise", nonexistent="raise")
        opens = times.dt.tz_convert("UTC")
        # Filter by open + 15 min before inspecting prices or instrument labels.
        use = opens <= cutoff-STEP
        if not use.any() or opens[use].max() != cutoff-STEP:
            raise Unavailable("stale history or missing cutoff candle")
        if "available_at" in df:
            # Publication timestamps take precedence over any zero-lag assumption.
            published = df.loc[use,"available_at"]
            if not isinstance(published.dtype,pd.DatetimeTZDtype) or published.isna().any():
                raise Unavailable("unverified publication clock")
            if (published < opens[use]+STEP).any() or (published > asof).any():
                raise Unavailable("history incomplete at observation time")
        if not df.loc[use,"symbol"].eq(source).fillna(False).all():
            raise Unavailable("wrong instrument in candle file")
        for a,b in feed.sessions:
            a,b = instant(a),instant(b)
            if a and b and a <= cutoff-2*STEP and cutoff+STEP <= b:
                break
        else:
            raise Unavailable("forecast crosses a gap or session unverified")
        return calculate(zip(opens[use],df.loc[use,"close"]),cutoff)

    def snapshot(self, symbol, when, *, before=False):
        t = instant(when)
        if not t:
            raise Unavailable("missing timestamp or timezone")
        asof = t-timedelta(microseconds=1) if before else t
        cutoff = quarter(asof)
        try:
            return self._snapshot(symbol,cutoff,asof)
        except Unavailable:
            raise
        except (OSError,KeyError,ValueError,TypeError,ImportError,OverflowError,ArithmeticError) as exc:
            raise Unavailable("unreadable history or clock ("+type(exc).__name__+")") from exc


def clock(t):
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else "unknown"


def describe(archive, symbol, t, label, before=False):
    try:
        band = archive.snapshot(symbol,t,before=before)
    except Unavailable as exc:
        return f"{label} · unavailable ({exc})"
    places = 2 if band.close >= 1000 else 3 if band.close >= 10 else 5
    return (f"{label} · cutoff {band.cutoff:%d %b %H:%M} → next close {band.end:%d %b %H:%M} UTC"
            f" · 90% model range {band.low:.{places}f}–{band.high:.{places}f}"
            f" · {band.regime} σ {band.sigma:.3%}")


def context(position, seen_at, review_at, archive, *, refresh=False):
    """Annotate one observation. Public entry/LAST and side never enter the model."""
    symbol = position["symbol"]
    seen,review = instant(seen_at),instant(review_at)
    pending = position.get("status")=="PENDING"
    opened = instant(position.get("opened_at") if pending else position.get("entry_at"))
    title = "Order placed" if pending else "Trader entry"
    lines = [f"UTC · {title} {clock(opened)} · SEEN {clock(seen)} · Review {clock(review)}"]
    if not seen or not review or seen>review or (opened and opened>seen):
        return lines+["Unavailable · missing timezone, first detection or inconsistent times"]
    if opened and not pending:
        lines.append(describe(archive,symbol,opened,"Pre-entry (retrospective)",before=True))
    expired = review >= quarter(seen)+STEP
    lines.append(describe(archive,symbol,seen,"SEEN (elapsed)" if expired else "SEEN"))
    if refresh and review>seen:
        lines.append(describe(archive,symbol,review,"Refreshed at review"))
    return lines
