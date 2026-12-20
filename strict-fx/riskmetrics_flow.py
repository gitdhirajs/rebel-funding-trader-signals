"""RiskMetrics for the ordinary Rebel research queue. No network or broker access."""
import json
import os
from pathlib import Path

from rebel_affordable import FX, fx, grade_label, stats_line, trader_stats
from riskmetrics_preview import Archive, Feed, STEP, Unavailable, instant, quarter


def record_detection(position, trade, observed_at, *, new_ticket):
    """The open-positions ledger survives polls, missing rows and restarts."""
    status = trade["Status"]
    times = position.setdefault("detected_utc", {})
    if not new_ticket and not times:
        # A legacy row predates timestamp collection. Do not relabel it as new.
        old = position.get("status")
        if old in ("OPEN","PENDING"):
            times[old] = None
        else:
            times[status] = None
    if status not in times:
        t = instant(observed_at)
        times[status] = t.isoformat() if t else None
    position["first_seen_at"] = times[status]
    # RF date may be the order's creation time, especially after activation.
    fill = instant(trade.get("Filled at")) if status=="OPEN" else None
    if fill and not position.get("entry_at"):
        position["entry_at"] = fill.isoformat()


class AlertFeed(Archive):
    """Read a fresh local M15 snapshot per scan. Never open the research archive."""
    def __init__(self):
        root = os.environ.get("REBEL_M15_ROOT") or Path(__file__).with_name("m15_feed")
        super().__init__(root)
        self.calendar = None
        self.reference = {}

    def resolve(self, symbol):
        code = fx(symbol)
        if code not in FX or str(symbol).strip().upper() not in (code,code[:3]+"/"+code[3:]):
            raise Unavailable("unverified FX symbol")
        return code[:3]+"/"+code[3:], self.root/"M15"/(code[:3]+"_"+code[3:]+".parquet")

    def _snapshot(self, symbol, cutoff, asof):
        source,path = self.resolve(symbol)
        from rebel_m15_live import path_for, asof as read_asof
        code = fx(source)
        cache = path_for(self.root,code)
        if cache.is_file():
            if code not in self.reference:
                self.reference[code] = json.loads(cache.read_bytes())
            return read_asof(self.reference[code],code,cutoff,asof)
        if not path.is_file():
            raise Unavailable("no timestamped M15 feed for "+fx(source))
        calendar = self.root/"sessions.json"
        if not calendar.is_file():
            raise Unavailable("missing session schedule")
        if self.calendar is None:
            self.calendar = json.loads(calendar.read_bytes())
        sessions = []
        for item in self.calendar.get(source,[]):
            known = instant(item.get("known_at"))
            if known and known<=asof:
                sessions.append((item.get("open"),item.get("close")))
        if not sessions:
            raise Unavailable("no verified session at cutoff")
        # Require aware bar opens AND actual publication instants. Never assume
        # that a candle downloaded later was available at a boundary.
        self.feeds[source] = Feed(None,tuple(sessions))
        return super()._snapshot(symbol,cutoff,asof)


def snapshot(provider,symbol,when,*,before=False):
    try:
        b = provider.snapshot(symbol,when,before=before)
        digits = 3 if fx(symbol).endswith("JPY") else 5
        return dict(cutoff=b.cutoff.isoformat(),end=b.end.isoformat(),
                    reference=fx(symbol) in getattr(provider,'reference',{}),
                    interval=f"{b.low:.{digits}f}–{b.high:.{digits}f}",
                    sigma=f"{b.sigma:.3%}",regime=b.regime)
    except Unavailable as exc:
        return {"error":str(exc)}
    except Exception as exc:
        # Market context can fail without holding up a closure or changing risk.
        return {"error":f"M15 provider unavailable ({type(exc).__name__})"}


def freeze(report):
    """Reconstruct the detection cutoff after the primary alert using publication times."""
    feed = AlertFeed()
    saved = report["riskmetrics"] = {}
    completed = instant(report["completed_at"])
    for key in report["fx_keys"]:
        pos = report["masters"][key]
        seen = instant(pos.get("first_seen_at"))
        opened = instant(pos.get("opened_at"))
        fill = instant(pos.get("entry_at")) if pos.get('status')=="OPEN" else None
        sym = pos["symbol"]
        row = saved[key] = dict(symbol=fx(sym),status=pos["status"])
        if not (seen and completed and opened and opened<=seen<=completed):
            row["seen"] = {"error":"first detection missing or inconsistent"}
            continue
        if fill and (fill>seen or fill<opened):
            row["seen"] = {"error":"inconsistent fill time"}
            continue
        row["seen_at"] = seen.isoformat()
        row["seen"] = snapshot(feed,sym,seen)
        if fill:
            row["entry_at"] = fill.isoformat()
            row["before"] = snapshot(feed,sym,fill,before=True)


def review(report, at):
    """Tracker processing time, never a claim about when a human read a card."""
    feed = AlertFeed()
    for key in report["fx_keys"]:
        row = report.get("riskmetrics",{}).get(key)
        if not row or row.get("review_at"):
            continue
        seen = instant(row.get("seen_at"))
        if not seen or at<seen:
            continue
        row["review_at"] = at.isoformat()
        if quarter(at)>quarter(seen) or ("error" in row["seen"] and at>seen):
            refreshed = snapshot(feed,report["masters"][key]["symbol"],at)
            if quarter(at)>quarter(seen) or "error" not in refreshed:
                row["refresh"] = refreshed


def _tables(job,items):
    """One context per ticket so rows never have to be joined across tables."""
    from rebel_affordable import table
    from discord_messages import clean
    def clock(t):
        return t.strftime('%H:%M:%S') if t else '—'
    sections=[]
    for _,key in items:
        p=job["masters"][key]
        row=job["riskmetrics"][key]
        symbol=fx(p["symbol"])
        ticket=clean(key.rsplit('_',1)[1],24)
        tier=job.get('grades',{}).get(key)
        header=f"**{symbol} {clean(p['direction'],12)}**"
        if grade_label(tier):
            header+=' · '+grade_label(tier)
        labels=[p['status'],f"Ticket {ticket}"]
        if p.get('sl_source')=='FXCM':
            labels.append('**REFERENCE ONLY · FXCM**')
        elif p.get('sl_source')=='MT5':
            labels.append('MT5 risk')
        parts=[header,' · '.join(s for s in labels if s)]
        if key in job.get('stats',{}):
            parts.append(stats_line(job['stats'][key]))
        if row.get('symbol')!=symbol or row.get('status')!=p['status']:
            sections.append('\n'.join(parts+['Range unavailable · mismatched snapshot']))
            continue
        seen,fill,at=[instant(row.get(k)) for k in ('seen_at','entry_at','review_at')]
        review_time=at.strftime('%d %b %H:%M:%S') if at and seen and at.date()!=seen.date() else clock(at)
        if seen:
            timing=f"Seen {seen:%d %b %H:%M:%S} · Review {review_time} UTC"
            if p['status']=='OPEN':
                timing+='\nFill '+(clock(fill)+' UTC' if fill else 'unverified')
            parts.append(timing)
        expired=at and seen and at>=quarter(seen)+STEP
        bands,errors=[],[]
        for field,label in [('before','Pre'),('seen','Seen*' if expired else 'Seen'),('refresh','Now')]:
            value=row.get(field)
            if not value:continue
            if 'error' in value:
                errors.append(f"{label} unavailable · "+clean(value['error'],120))
                continue
            start,end=instant(value['cutoff']),instant(value['end'])
            bands.append([label,f"{start:%H:%M}→{end:%H:%M}",value['interval'],value['sigma'],value['regime']])
        if bands:
            parts.append(table(['Stage','UTC window','90% range','σ','Regime'],bands,(3,)))
        sections.append('\n'.join(parts+errors))
    return '\n\n'.join(sections)


def job_for(report,channel_id):
    """Only tickets that survived the last normal delivery checks."""
    keys = list(report["fx_keys"])
    stats = {k:report["traders"][k.rsplit("_",1)[0]]["performance"] for k in keys}
    ranks = {k:s["shortlist"] for k,s in stats.items()}
    grades = {k:s.get("grade") for k,s in stats.items()}
    fields = ("symbol","direction","status","first_seen_at","entry_at","opened_at","sl_source")
    return dict(channel_id=channel_id,completed_at=report["completed_at"],fx_keys=keys,
                masters={k:{f:report["masters"][k].get(f) for f in fields} for k in keys},
                ranks=ranks,grades=grades,next=0,
                stats={k:trader_stats(report["traders"][k.rsplit("_",1)[0]]) for k in keys})


def followup_batches(job, at):
    """Separate report with no vote, mention, chart or trade suggestion."""
    from discord_messages import card, clean, embed_batches, GREY
    freeze(job)
    review(job,at)
    title = "RiskMetrics M15 · FX follow-up"
    reference = any(row.get(field,{}).get("reference") for row in job["riskmetrics"].values()
                    for field in ("seen","before","refresh"))
    source = "Yahoo Finance FX reference · may lag or differ from broker.\n" if reference else ""
    note=(source+"UTC · Pre = retrospective pre-fill · Seen* = elapsed · Now = refreshed\n"
          "Experimental 90% range · σ vs prior 500 · Research only, no new signal.")
    pages=[]
    items=[]
    for item in enumerate(job['fx_keys'],1):
        if items and (len(items)>=10 or len(_tables(job,items+[item]))+len(note)>3800):
            pages.append(card(title,_tables(job,items)+'\n'+note,GREY))
            items=[]
        items.append(item)
    if items:
        pages.append(card(title,_tables(job,items)+'\n'+note,GREY))
    return embed_batches(pages)
