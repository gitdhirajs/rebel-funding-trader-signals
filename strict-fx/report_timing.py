"""Report freshness at dispatch, separate from the age of individual positions."""
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import socket

import report_store

IST = timezone(timedelta(hours=5,minutes=30))
ROOT = Path(__file__).resolve().parent
FRESH = 15 * 60
DELAY = 10 * 60


def heartbeat():
    target = os.getenv('NOTIFY_SOCKET')
    if not target or not hasattr(socket,'AF_UNIX'):
        return
    if target.startswith('@'):
        target = '\0' + target[1:]
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as sock:
            sock.settimeout(.3)
            sock.sendto(b'WATCHDOG=1',target)
    except OSError as exc:
        print(f'[HEALTH] Watchdog notification failed ({type(exc).__name__})', flush=True)


def elapsed(seconds):
    if seconds < 60:
        return f'{int(seconds)}s'
    if seconds < 3600:
        return f'{int(seconds//60)}m {int(seconds%60)}s'
    return f'{int(seconds//3600)}h {int(seconds%3600//60)}m'


def dispatch(report, keys, now, own=False, closures=False):
    """Never call a late scan or a previously opened position a new opening."""
    scan = datetime.fromisoformat(report['completed_at'])
    wait = max(0, (now-scan).total_seconds())
    duration = max(0, report.get('scan_seconds',0))
    delayed = wait+duration >= DELAY
    text = (f"Scan {scan.astimezone(IST):%H:%M:%S} IST · took {elapsed(duration)}"
            f" · queued {elapsed(wait)}")
    old_board = now.timestamp()-report.get('source_first_seen',now.timestamp())>=1800
    if old_board:
        text += ' · leaderboard unchanged ≥30m'
    if delayed:
        text = '**DELAYED · historical snapshot** · '+text
    recent = 0
    for k in keys:
        try:
            opened = datetime.fromisoformat(report['masters'][k]['opened_at'].replace('Z','+00:00'))
            if opened.tzinfo is not None and 0 <= (now-opened).total_seconds() <= FRESH:
                recent += 1
        except (ValueError,KeyError,TypeError,AttributeError):
            continue
    if keys:
        text += f' · {recent}/{len(keys)} detected orders ≤15m old'
        if recent<len(keys):
            text += ' (others older or time unverified)'
    # A linked personal closure always retains its notification, even after downtime.
    notify = own or (not delayed and (closures or recent>0))
    return text, notify


def delivered(report):
    now = datetime.now(timezone.utc)
    seconds = (now-datetime.fromisoformat(report['completed_at'])).total_seconds()
    try:
        report_store.atomic_json(ROOT/'last_report_delivery.json',dict(
            id=report['id'], at=now.isoformat(), after_scan_seconds=round(seconds,2)))
    except OSError as exc:
        print(f'[HEALTH] Delivery timing unavailable ({type(exc).__name__})')


def feed_pause(now):
    import gzip
    from rebel_snapshot import ROOT as feed
    try:
        q=json.loads(gzip.decompress((feed/'health.json.gz').read_bytes()))
        if q['until']>now.timestamp():
            retry=datetime.fromtimestamp(q['until'],IST)
            return f"HTTP {q['status']} · paused until {retry:%d %b %H:%M:%S} IST"
    except (ValueError,KeyError,TypeError,OSError,EOFError,OverflowError):
        pass
    return ''


def status(now=None,root=ROOT,*,as_table=False):
    now = now or datetime.now(timezone.utc)
    try:
        s=json.loads((root/'top10_scan_status.json').read_bytes())
        scan=datetime.fromisoformat(s['completed_at'])
        age=(now-scan).total_seconds()
        below=s.get('screened_out',0)
        coverage=f"{len(s['checked_traders'])+below}/{s['selected_count']} checked"
        if below:
            coverage+=f" · {len(s['checked_traders'])} full · {below} below minimum ({s.get('cached_below',0)} cached)"
        if s.get('fx_pool'):
            p=s['fx_pool']
            coverage=f"{p['total']} enrolled · {p['fresh']} fresh · {p['waiting']} waiting · {p['missing']} unavailable"
            if p.get('dynamic'):
                coverage=(f"{p['total']} eligible · {p['fresh']} fresh · {p['waiting']} rotating · "
                          f"{p['pending']}/{p['candidates']} awaiting screening")
        lines=[('**SCAN OVERDUE**' if age>=DELAY else 'Last scan')+
               f" · {scan.astimezone(IST):%d %b %H:%M:%S} IST · {elapsed(age)} ago",
               f"{coverage} in {elapsed(s['scan_seconds'])} · 5m schedule",
               f"Leaderboard stamp {s['source_updated_at']} (source clock) · unchanged for {elapsed(max(0,now.timestamp()-s['source_first_seen']))}"]
    except (OSError,ValueError,KeyError,TypeError):
        return 'No valid completed scan timestamp available.'
    pause=feed_pause(now)
    if pause:lines.insert(0,pause)
    pending=list((root/'report_queue').glob('*.json'))
    lines.append(f'{len(pending)} scans awaiting processing')
    delivery='No delivery timed yet'
    try:
        d=json.loads((root/'last_report_delivery.json').read_bytes())
        sent=datetime.fromisoformat(d['at'])
        delivery=f"{sent.astimezone(IST):%d %b %H:%M:%S} IST (+{elapsed(d['after_scan_seconds'])})"
        lines.append(f"Last Discord delivery {sent.astimezone(IST):%d %b %H:%M:%S} IST · {elapsed(d['after_scan_seconds'])} after scan")
    except (OSError,ValueError,KeyError,TypeError):
        lines.append('No delivery timed yet.')
    if as_table:
        from rebel_affordable import table
        return table(['Scanner','Status'],[
            *([['Feed',pause]] if pause else []),
            ['Last scan',f"{scan.astimezone(IST):%d %b %H:%M:%S} IST"],
            ['Age',elapsed(age)+(' · SCAN OVERDUE' if age>=DELAY else '')],
            ['Traders',coverage],
            ['Duration',elapsed(s['scan_seconds'])],
            ['Queue',f"{len(pending)} waiting"],
            ['Source clock',s['source_updated_at']],
            ['Unchanged',elapsed(max(0,now.timestamp()-s['source_first_seen']))],
            ['Last delivery',delivery]])
    return '\n'.join(lines+['Unchanged scans stay quiet. AGE measures time since the latest order in a row.'])
